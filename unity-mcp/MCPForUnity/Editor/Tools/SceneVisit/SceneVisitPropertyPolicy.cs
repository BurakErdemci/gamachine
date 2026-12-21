using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Cameras;
using MCPForUnity.Editor.Tools.GameObjects;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.SceneManagement;
using Object = UnityEngine.Object;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal static class SceneVisitPropertyPolicy
    {
        private const BindingFlags PublicMember = BindingFlags.Instance | BindingFlags.Public | BindingFlags.IgnoreCase;

        internal static void CheckGameObjectProperties(Scene scene, string action, GameObject target, JObject parameters)
        {
            if (action is not ("create" or "modify"))
                return;

            if (action == "modify")
            {
                var map = parameters["componentProperties"];
                if (map?.Type == JTokenType.String)
                    map = JObject.Parse((string)map);
                if (map is JObject components)
                {
                    foreach (var entry in components.Properties())
                    {
                        ComponentResolver.TryResolve(entry.Name, out Type type, out _);
                        var component = type == null ? null : target?.GetComponent(type);
                        CheckProperties(scene, type, component, entry.Value as JObject, reflectedPaths: true);
                    }
                }
            }

            if (parameters["componentsToAdd"] is JArray additions)
            {
                foreach (var entry in additions.OfType<JObject>())
                {
                    ComponentResolver.TryResolve((string)entry["typeName"], out Type type, out _);
                    CheckProperties(scene, type, null, entry["properties"] as JObject, reflectedPaths: true);
                }
            }
        }

        internal static void CheckComponentProperties(Scene scene, string action, GameObject target, JObject parameters)
        {
            if (action is not ("add" or "set_property"))
                return;

            string name = ParamCoercion.CoerceString(parameters["componentType"], null);
            if (string.IsNullOrEmpty(name))
                return;

            ComponentResolver.TryResolve(name, out Type type, out _);
            Component component = null;
            if (action == "set_property" && type != null && target != null)
            {
                int? index = new ToolParams(parameters).GetInt("componentIndex");
                if (index.HasValue)
                {
                    var matches = target.GetComponents(type);
                    if (index.Value >= 0 && index.Value < matches.Length)
                        component = matches[index.Value];
                }
                else
                {
                    component = target.GetComponent(type);
                }
            }

            var properties = parameters["properties"] as JObject;
            if (action == "add")
                properties ??= parameters["componentProperties"] as JObject;
            CheckProperties(scene, type, component, properties, reflectedPaths: false);

            if (action == "set_property" && parameters["value"] is JToken value)
            {
                string path = ParamCoercion.CoerceString(parameters["property"], null);
                if (!string.IsNullOrEmpty(path))
                {
                    using var serialized = component != null ? new SerializedObject(component) : null;
                    CheckProperty(scene, type, serialized, path, value, reflectedPaths: false);
                }
            }
        }

        internal static void CheckCameraProperties(Scene scene, string action, GameObject target, JObject properties)
        {
            if (properties == null)
                return;

            string stage = action == "set_body" ? "Body" : action == "set_aim" ? "Aim" : null;
            string typeKey = action switch
            {
                "set_body" => "bodyType",
                "set_aim" => "aimType",
                "add_extension" => "extensionType",
                _ => null
            };
            string snakeKey = typeKey == null ? null : StringCaseUtility.ToSnakeCase(typeKey);
            string typeName = action == "set_noise" ? "CinemachineBasicMultiChannelPerlin"
                : typeKey == null ? null : ParamCoercion.CoerceString(properties[typeKey] ?? properties[snakeKey], null);

            var camera = target.GetComponent(CameraHelpers.CinemachineCameraType);
            Type type = typeName == null ? null : CameraHelpers.ResolveComponentType(typeName);
            Component component = type != null ? target.GetComponent(type)
                : stage != null && camera != null ? CameraHelpers.GetPipelineComponent(camera, stage) : null;
            type ??= component?.GetType();
            if (type == null || action == "add_extension" && component != null)
                return;

            using var serialized = component != null ? new SerializedObject(component) : null;
            foreach (var entry in properties.Properties())
            {
                if (!string.Equals(entry.Name, typeKey, StringComparison.OrdinalIgnoreCase) &&
                    !string.Equals(entry.Name, snakeKey, StringComparison.OrdinalIgnoreCase))
                    CheckProperty(scene, type, serialized, entry.Name, entry.Value, reflectedPaths: false);
            }
        }

        private static void CheckProperties(Scene scene, Type type, Component component, JObject properties, bool reflectedPaths)
        {
            if (properties == null)
                return;

            using var serialized = component != null ? new SerializedObject(component) : null;
            foreach (var entry in properties.Properties())
                CheckProperty(scene, type, serialized, entry.Name, entry.Value, reflectedPaths);
        }

        private static void CheckProperty(Scene scene, Type type, SerializedObject serialized, string path, JToken value,
            bool reflectedPaths)
        {
            string key = ParamCoercion.NormalizePropertyName(path);
            bool nested = path.IndexOfAny(new[] { '.', '[' }) >= 0;
            var property = serialized?.FindProperty(path) ?? serialized?.FindProperty(key);
            Type memberType;
            if (nested && reflectedPaths)
            {
                memberType = SafeReflectedPathType(type, path);
                if (memberType == null)
                    throw new InvalidOperationException($"Property '{path}' may traverse a reference outside the visited scene.");
            }
            else
            {
                if (nested && property == null)
                    throw new InvalidOperationException($"Property '{path}' is not a serialized path on the scene component.");
                memberType = MemberType(type, path) ?? MemberType(type, key);
            }

            CheckValue(scene, memberType, property, value);
        }

        private static Type SafeReflectedPathType(Type type, string path)
        {
            var parts = path.Split('.');
            for (int i = 0; i < parts.Length - 1 && type != null; i++)
            {
                string part = parts[i];
                int bracket = part.IndexOf('[');
                string name = bracket < 0 ? part : part.Substring(0, bracket);
                var property = type.GetProperty(name, PublicMember);
                Type next = property?.PropertyType ?? type.GetField(name, PublicMember)?.FieldType;
                if (bracket >= 0)
                    next = ElementType(next);

                // Built-in owner and hierarchy properties stay within the same scene.
                bool local = bracket < 0 && (property?.DeclaringType == typeof(Component) &&
                    (property.Name == "gameObject" || property.Name == "transform") ||
                    property?.DeclaringType == typeof(GameObject) && property.Name == "transform" ||
                    property?.DeclaringType == typeof(Transform) &&
                    (property.Name == "parent" || property.Name == "root"));
                if (!local && (next == null || !next.IsValueType))
                    return null;
                type = next;
            }

            return MemberType(type, parts[parts.Length - 1]);
        }

        private static Type MemberType(Type type, string name)
        {
            var member = type?.GetProperty(name, PublicMember)?.PropertyType ?? type?.GetField(name, PublicMember)?.FieldType;
            if (member != null)
                return member;
            for (var current = type; current != null; current = current.BaseType)
            {
                var field = current.GetField(name, BindingFlags.Instance | BindingFlags.NonPublic |
                    BindingFlags.DeclaredOnly | BindingFlags.IgnoreCase);
                if (field != null && field.IsDefined(typeof(SerializeField), inherit: false))
                    return field.FieldType;
            }
            return null;
        }

        private static Type ElementType(Type type) => type?.IsArray == true ? type.GetElementType()
            : type?.IsGenericType == true && type.GetGenericTypeDefinition() == typeof(List<>)
                ? type.GetGenericArguments()[0] : null;

        private static void CheckValue(Scene scene, Type type, SerializedProperty property, JToken value)
        {
            if (value.Type == JTokenType.Null)
                return;

            if (type != null && typeof(Object).IsAssignableFrom(type))
                SceneVisitPolicy.CheckObject(scene, PropertyConversion.TryConvertToType(value, type) as Object);

            if (property?.propertyType == SerializedPropertyType.ObjectReference)
            {
                // Resolve using the tool's own rules on a SerializedObject that is never applied.
                if (ComponentOps.SetObjectReference(property, value, out _))
                    SceneVisitPolicy.CheckObject(scene, property.objectReferenceValue);
                return;
            }

            if (value is JArray array)
            {
                var elementType = ElementType(type);
                for (int i = 0; i < array.Count; i++)
                {
                    var element = property?.isArray == true && i < property.arraySize ? property.GetArrayElementAtIndex(i) : null;
                    CheckValue(scene, elementType, element, array[i]);
                }
            }
            else if (value is JObject obj)
            {
                foreach (var entry in obj.Properties())
                    CheckValue(scene, MemberType(type, entry.Name), property?.FindPropertyRelative(entry.Name), entry.Value);
            }
        }
    }
}
