using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Reflection.Emit;
using MCPForUnity.Runtime.Playtest;
using UnityEditor;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnity.Editor.Tools.Playtest
{
    // Conservative eligibility check, not a sandbox. Check compiled calls (including aliases
    // and partial classes) on every behaviour, even disabled children, before instantiation.
    internal static class FixtureRules
    {
        private const BindingFlags Declared = BindingFlags.Public | BindingFlags.NonPublic |
            BindingFlags.DeclaredOnly | BindingFlags.Instance | BindingFlags.Static;

        private static readonly Dictionary<short, OpCode> Codes = typeof(OpCodes)
            .GetFields(BindingFlags.Public | BindingFlags.Static).Where(f => f.FieldType == typeof(OpCode))
            .Select(f => (OpCode)f.GetValue(null)).GroupBy(c => c.Value).ToDictionary(g => g.Key, g => g.First());

        internal static string SoloReason(GameObject prefab)
        {
            try
            {
                var scripts = new HashSet<Type>();
                foreach (var component in prefab.GetComponentsInChildren<Component>(true))
                {
                    if (!component) return "Missing script";
                    if (component is Transform || component is Rigidbody || component is Rigidbody2D ||
                        component is Collider || component is Collider2D) continue;
                    if (!(component is MonoBehaviour)) return "Unsupported component: " + component.GetType().Name;
                    var type = component.GetType();
                    if (type.BaseType != typeof(PlaytestCase) && type.BaseType != typeof(MonoBehaviour))
                        return "Unverified behaviour base: " + type.Name;
                    scripts.Add(type);
                    using var serialized = new SerializedObject(component);
                    using var property = serialized.GetIterator();
                    while (property.Next(true))
                    {
                        if (property.propertyType == SerializedPropertyType.ManagedReference)
                            return "Unverified managed reference: " + property.propertyPath;
                        if (property.propertyType != SerializedPropertyType.ObjectReference) continue;
                        // Unity stores prefab ownership on saved components; nested fields are still user references.
                        switch (property.propertyPath)
                        {
                            case "m_Script":
                            case "m_PrefabAsset":
                            case "m_PrefabInstance":
                            case "m_CorrespondingSourceObject":
                                continue;
                        }
                        var obj = property.objectReferenceValue;
                        if (!obj) continue;
                        var tr = obj is Component c ? c.transform : (obj as GameObject)?.transform;
                        if (!tr || !tr.IsChildOf(prefab.transform)) return "Shared reference: " + property.propertyPath;
                    }
                }

                return CheckScripts(scripts);
            }
            catch (Exception e) { return "Cannot verify fixture: " + e.Message; }
        }

        internal static string CheckScripts(HashSet<Type> scripts)
        {
            foreach (var type in scripts)
            {
                if (type.GetFields(Declared).Any(f => f.IsStatic && !f.IsLiteral))
                    return "Static state: " + type.Name;
                foreach (var method in type.GetMethods(Declared).Cast<MethodBase>().Concat(type.GetConstructors(Declared)))
                {
                    if (type.BaseType == typeof(PlaytestCase) && method.Name == "FixedUpdate")
                        return "Use Step instead of hiding FixedUpdate";
                    if (IsUnverifiedCallback(method))
                        return "Unverified callback: " + type.Name + "." + method.Name;
                    var reason = CheckBody(method, scripts);
                    if (reason != null) return reason;
                }
            }
            return null;
        }

        private static bool IsUnverifiedCallback(MethodBase method)
        {
            // Frame messages can change local state between fixed ticks. An On-prefixed
            // value helper still goes through the same body check as every other method.
            if (method.Name == "Update" || method.Name == "LateUpdate") return true;
            if (!(method is MethodInfo info) || !method.Name.StartsWith("On", StringComparison.Ordinal))
                return false;
            var result = info.ReturnType;
            return result == typeof(void) || (!result.IsValueType && result != typeof(string));
        }

        // Only permit known instance-local operations and pure math. A helper library,
        // coroutine, global query, static store or unknown opcode defaults to a solo run.
        private static string CheckBody(MethodBase method, HashSet<Type> scripts)
        {
            var code = method.GetMethodBody()?.GetILAsByteArray();
            if (code == null) return "No managed body: " + method.Name;
            for (int i = 0; i < code.Length;)
            {
                int op = code[i++];
                if (op == 0xfe) op = 0xfe00 | code[i++];
                var instruction = Codes[unchecked((short)op)];
                switch (instruction.OperandType)
                {
                    case OperandType.InlineNone: break;
                    case OperandType.ShortInlineI:
                    case OperandType.ShortInlineBrTarget:
                    case OperandType.ShortInlineVar: i++; break;
                    case OperandType.InlineVar: i += 2; break;
                    case OperandType.InlineI8:
                    case OperandType.InlineR: i += 8; break;
                    case OperandType.InlineSwitch: i += 4 + 4 * BitConverter.ToInt32(code, i); break;
                    case OperandType.InlineField:
                    case OperandType.InlineMethod:
                        var member = method.Module.ResolveMember(BitConverter.ToInt32(code, i));
                        if (!Allowed(member, scripts)) return "Unverified access: " + member.DeclaringType?.Name + "." + member.Name;
                        i += 4;
                        break;
                    case OperandType.InlineType:
                    case OperandType.InlineBrTarget:
                    case OperandType.InlineI:
                    case OperandType.ShortInlineR:
                    case OperandType.InlineString: i += 4; break;
                    default: return "Unverified instruction: " + instruction.Name;
                }
            }
            return null;
        }

        private static bool Allowed(MemberInfo member, HashSet<Type> scripts)
        {
            var t = member.DeclaringType;
            string n = member.Name;
            if (member is FieldInfo field && field.IsStatic) return false;
            if (scripts.Contains(t)) return true;
            if (t == typeof(PlaytestCase)) return n == ".ctor" || n == "Finish" || n == "get_Steps";
            if (t == typeof(MonoBehaviour)) return n == ".ctor";
            if (t == typeof(UnityEngine.Object)) return n == "op_Equality" || n == "op_Inequality" || n == "op_Implicit";
            if (t == typeof(GameObject) || t == typeof(Component))
                return n == "get_transform" || n == "get_gameObject" || n == "get_scene" ||
                    n == "GetComponent" || n == "GetComponentInChildren" || n == "GetComponentsInChildren";
            if (t == typeof(PhysicsSceneExtensions) || t == typeof(PhysicsSceneExtensions2D))
                return n == "GetPhysicsScene" || n == "GetPhysicsScene2D";
            if (t == typeof(PhysicsScene) || t == typeof(PhysicsScene2D))
                return n.Contains("Cast") || n == "Raycast" || n.StartsWith("Overlap");
            if (t == typeof(Time)) return n == "get_fixedDeltaTime";
            if (t == typeof(string)) return n == "op_Equality" || n == "Concat";
            if (t == typeof(Transform) || t == typeof(Rigidbody) || t == typeof(Rigidbody2D))
                return member is MethodBase m && !m.IsStatic &&
                    (n.StartsWith("get_") || n.StartsWith("set_") || n == "AddForce" || n == "MovePosition");
            return t == typeof(Vector2) || t == typeof(Vector3) || t == typeof(Quaternion) ||
                t == typeof(Mathf) || t == typeof(Math);
        }
    }
}
