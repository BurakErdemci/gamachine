using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;

namespace MCPForUnity.Editor.Helpers
{
    public static class MaterialOps
    {
        private static readonly MethodInfo GetCustomEditor = typeof(ShaderUtil).GetMethod(
            "GetCurrentCustomEditor", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
            null, new[] { typeof(Shader) }, null);
        private static readonly MethodInfo CreateShaderGui = typeof(ShaderGUI).Assembly
            .GetType("UnityEditor.ShaderGUIUtility")?.GetMethod(
                "CreateShaderGUI", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                null, new[] { typeof(string) }, null);

        public static bool ApplyProperties(Material mat, JObject properties, JsonSerializer serializer) =>
            ApplyProperties(mat, properties, serializer, out _);

        public static bool ApplyProperties(Material mat, JObject properties, JsonSerializer serializer,
            out JArray notApplied)
        {
            var rejected = new JArray();
            notApplied = rejected;
            if (mat == null || properties == null) return false;

            var applied = new HashSet<string>(StringComparer.Ordinal);
            var shader = properties.GetValue("shader", StringComparison.OrdinalIgnoreCase);
            bool shaderApplied = false;
            if (shader != null)
            {
                var resolved = shader.Type == JTokenType.String && !string.IsNullOrWhiteSpace(shader.ToString())
                    ? RenderPipelineUtility.ResolveShader(shader.ToString())
                    : null;
                if (resolved == null)
                    rejected.Add(BadValue("shader"));
                else
                {
                    if (mat.shader != resolved) mat.shader = resolved;
                    shaderApplied = true;
                }
            }

            foreach (var entry in properties.Properties())
            {
                string name = entry.Name;
                JToken value = entry.Value;
                switch (entry.Name.ToLowerInvariant())
                {
                    case "shader":
                        continue;
                    case "color":
                        if (value is JObject color && color.ContainsKey("value"))
                        {
                            name = color["name"]?.ToString() ?? GetMainColorPropertyName(mat);
                            value = color["value"];
                        }
                        else
                            name = GetMainColorPropertyName(mat);
                        break;
                    case "float":
                        name = (value as JObject)?["name"]?.ToString() ?? "";
                        value = (value as JObject)?["value"];
                        break;
                    case "texture":
                        var texture = value as JObject;
                        name = (texture?["name"] ?? texture?["Name"])?.ToString() ?? "_BaseMap";
                        value = texture?["path"] ?? texture?["Path"];
                        break;
                }

                string property = ResolvePropertyName(mat, name);
                if (string.IsNullOrEmpty(property))
                    rejected.Add(BadValue(entry.Name));
                else if (!mat.HasProperty(property))
                    rejected.Add(MissingProperty(mat, name));
                else if (TrySetValue(mat, property, value, serializer))
                    applied.Add(property);
                else
                    rejected.Add(BadValue(name));
            }

            if (shaderApplied || applied.Count != 0) ValidateKeywords(mat, applied, shaderApplied);
            return shaderApplied || applied.Count != 0;
        }

        internal static JObject MissingProperty(Material material, string property)
        {
            var result = new JObject { ["property"] = property, ["reason"] = "missing_property" };
            var shader = material.shader;
            if (shader == null) return result;
            var candidates = new List<(string Name, int Distance)>();
            string requested = property.TrimStart('_').ToUpperInvariant();
            int threshold = Math.Max(1, Math.Min(4, requested.Length / 3));
            for (int i = 0; i < shader.GetPropertyCount(); i++)
            {
                string name = shader.GetPropertyName(i);
                int distance = Distance(requested, name.TrimStart('_').ToUpperInvariant());
                if (distance <= threshold) candidates.Add((name, distance));
            }

            var close = candidates.OrderBy(item => item.Distance)
                .ThenBy(item => item.Name, StringComparer.Ordinal).Take(3).Select(item => item.Name).ToArray();
            if (close.Length != 0) result["close"] = new JArray(close);
            return result;
        }

        internal static string MissingPropertyMessage(Material material, string property)
        {
            var close = MissingProperty(material, property)["close"]?.Values<string>();
            string suggestions = close == null ? "" : $" (close: {string.Join(", ", close)})";
            return $"Shader '{material.shader.name}' has no property '{property}'{suggestions}.";
        }

        private static JObject BadValue(string property) =>
            new JObject { ["property"] = property, ["reason"] = "bad_value" };

        private static int Distance(string left, string right)
        {
            var row = new int[right.Length + 1];
            for (int j = 0; j < row.Length; j++) row[j] = j;
            for (int i = 1; i <= left.Length; i++)
            {
                int diagonal = row[0];
                row[0] = i;
                for (int j = 1; j <= right.Length; j++)
                {
                    int previous = row[j];
                    row[j] = Math.Min(Math.Min(row[j - 1] + 1, previous + 1),
                        diagonal + (left[i - 1] == right[j - 1] ? 0 : 1));
                    diagonal = previous;
                }
            }
            return row[right.Length];
        }

        /// <summary>
        /// Resolves common property aliases (e.g. "metallic" -> "_Metallic").
        /// </summary>
        public static string ResolvePropertyName(Material mat, string name)
        {
            if (mat == null || string.IsNullOrEmpty(name)) return name;
            string[] candidates;
            var lower = name.ToLowerInvariant();
            switch (lower)
            {
                case "_color": candidates = new[] { "_Color", "_BaseColor" }; break;
                case "_basecolor": candidates = new[] { "_BaseColor", "_Color" }; break;
                case "_maintex": candidates = new[] { "_MainTex", "_BaseMap" }; break;
                case "_basemap": candidates = new[] { "_BaseMap", "_MainTex" }; break;
                case "_glossiness": candidates = new[] { "_Glossiness", "_Smoothness" }; break;
                case "_smoothness": candidates = new[] { "_Smoothness", "_Glossiness" }; break;
                // Friendly names → shader property names
                case "metallic": candidates = new[] { "_Metallic" }; break;
                case "smoothness": candidates = new[] { "_Smoothness", "_Glossiness" }; break;
                case "albedo": candidates = new[] { "_BaseMap", "_MainTex" }; break;
                default: candidates = new[] { name }; break; // keep original as-is
            }
            foreach (var candidate in candidates)
            {
                if (mat.HasProperty(candidate)) return candidate;
            }
            return name;
        }

        /// <summary>
        /// Auto-detects the main color property name for a material's shader.
        /// </summary>
        public static string GetMainColorPropertyName(Material mat)
        {
            if (mat == null || mat.shader == null)
                return "_Color";

            string[] commonColorProps = { "_BaseColor", "_Color", "_MainColor", "_Tint", "_TintColor" };
            foreach (var prop in commonColorProps)
            {
                if (mat.HasProperty(prop))
                    return prop;
            }
            return "_Color";
        }

        public static bool TrySetShaderProperty(Material material, string propertyName, JToken value, JsonSerializer serializer)
        {
            if (!TrySetValue(material, propertyName, value, serializer)) return false;
            ValidateKeywords(material, new[] { propertyName });
            return true;
        }

        private static bool TrySetValue(Material material, string property, JToken value, JsonSerializer serializer)
        {
            if (material == null || string.IsNullOrEmpty(property) || value == null) return false;
            var shader = material.shader;
            int index = shader != null ? shader.FindPropertyIndex(property) : -1;
            if (index < 0) return false;

            try
            {
                if (value.Type == JTokenType.String)
                {
                    string text = value.ToString().TrimStart();
                    if (text.StartsWith("[", StringComparison.Ordinal) || text.StartsWith("{", StringComparison.Ordinal))
                        value = JToken.Parse(text);
                }

                switch (shader.GetPropertyType(index))
                {
                    case ShaderPropertyType.Color:
                        if (!(value is JArray) && !(value is JObject)) return false;
                        var color = ParseColor(value, serializer);
                        if (!IsFinite(color.r) || !IsFinite(color.g) || !IsFinite(color.b) || !IsFinite(color.a))
                            return false;
                        material.SetColor(property, color);
                        return true;
                    case ShaderPropertyType.Vector:
                        if (!(value is JArray) && !(value is JObject)) return false;
                        var vector = value is JArray array && array.Count == 2
                            ? new Vector4((float)array[0], (float)array[1], 0, 0)
                            : value is JArray triple && triple.Count == 3
                                ? new Vector4((float)triple[0], (float)triple[1], (float)triple[2], 1)
                                : value.ToObject<Vector4>(serializer);
                        if (!IsFinite(vector.x) || !IsFinite(vector.y) || !IsFinite(vector.z) || !IsFinite(vector.w))
                            return false;
                        material.SetVector(property, vector);
                        return true;
                    case ShaderPropertyType.Float:
                    case ShaderPropertyType.Range:
                        if (value.Type != JTokenType.Integer && value.Type != JTokenType.Float && value.Type != JTokenType.Boolean)
                            return false;
                        float number = value.Type == JTokenType.Boolean ? (value.Value<bool>() ? 1f : 0f) : value.Value<float>();
                        if (!IsFinite(number)) return false;
                        material.SetFloat(property, number);
                        return true;
                    case ShaderPropertyType.Int:
                        if (value.Type != JTokenType.Integer && value.Type != JTokenType.Boolean) return false;
                        material.SetInteger(property, value.Type == JTokenType.Boolean ? (value.Value<bool>() ? 1 : 0) : value.Value<int>());
                        return true;
                    case ShaderPropertyType.Texture:
                        Texture texture = null;
                        if (value.Type == JTokenType.String && value.ToString().Contains("/"))
                        {
                            string path = AssetPathUtility.SanitizeAssetPath(value.ToString());
                            texture = AssetDatabase.LoadAssetAtPath<Texture>(path);
                        }
                        else if (value is JObject)
                            texture = value.ToObject<Texture>(serializer);
                        if (texture == null && value.Type != JTokenType.Null) return false;
                        return TrySetTexture(material, property, texture);
                    default:
                        return false;
                }
            }
            catch (Exception)
            {
                return false;
            }
        }

        internal static bool TrySetTexture(Material material, string property, Texture texture)
        {
            if (!material.HasTexture(property)) return false;
            if (texture != null)
            {
                int index = material.shader.FindPropertyIndex(property);
                var dimension = material.shader.GetPropertyTextureDimension(index);
                if (dimension != TextureDimension.Any && dimension != texture.dimension) return false;
            }
            material.SetTexture(property, texture);
            return true;
        }

        private static bool IsFinite(float value) => !float.IsNaN(value) && !float.IsInfinity(value);

        internal static bool IsStandard(Shader shader) =>
            shader.name == "Standard" || shader.name == "Standard (Specular setup)";

        internal static bool IsUrpLit(Shader shader) =>
            shader.name == "Universal Render Pipeline/Lit";

        internal static string TextureKeyword(Shader shader, string property)
        {
            string keyword;
            switch (property)
            {
                case "_BumpMap": keyword = "_NORMALMAP"; break;
                case "_MetallicGlossMap":
                    keyword = IsUrpLit(shader) ? "_METALLICSPECGLOSSMAP" : "_METALLICGLOSSMAP";
                    break;
                case "_OcclusionMap": keyword = "_OCCLUSIONMAP"; break;
                case "_ParallaxMap": keyword = "_PARALLAXMAP"; break;
                default: return null;
            }
            return shader.keywordSpace.FindKeyword(keyword).isValid ? keyword : null;
        }

        internal static void ValidateKeywords(Material material, IEnumerable<string> properties, bool shaderChanged = false)
        {
            var shader = material.shader;
            if (shader == null) return;
            bool lit = IsStandard(shader) || IsUrpLit(shader);
            bool emissionChanged = lit && properties.Any(property => property == "_EmissionColor" || property == "_EmissionMap");
            if (emissionChanged && material.HasColor("_EmissionColor"))
            {
                // Setting a non-black colour is equivalent to enabling Emission in the Inspector.
                // Retain the choice of realtime or baked global illumination.
                var flags = material.globalIlluminationFlags;
                if (material.GetColor("_EmissionColor").maxColorComponent > 0f)
                    flags &= ~MaterialGlobalIlluminationFlags.EmissiveIsBlack;
                else
                    flags |= MaterialGlobalIlluminationFlags.EmissiveIsBlack;
                material.globalIlluminationFlags = flags;
            }

            bool validated = TryValidateInspector(material);
            if (!lit) return;
            if (emissionChanged && material.HasColor("_EmissionColor"))
            {
                // Some Inspector versions keep the previous toggle when the change bypasses OnGUI.
                SetKeyword(material, "_EMISSION", material.GetColor("_EmissionColor").maxColorComponent > 0f);
            }

            IEnumerable<string> changed = shaderChanged
                ? new[] { "_EmissionColor", "_BumpMap", "_MetallicGlossMap", "_OcclusionMap", "_ParallaxMap" }
                : properties;
            if (validated) return;
            foreach (string property in changed)
            {
                if (property == "_EmissionColor" || property == "_EmissionMap")
                {
                    if (material.HasColor("_EmissionColor"))
                        SetKeyword(material, "_EMISSION", material.GetColor("_EmissionColor").maxColorComponent > 0f);
                    continue;
                }
                string keyword = TextureKeyword(shader, property);
                if (keyword == null || !material.HasTexture(property)) continue;
                if (IsUrpLit(shader) && property == "_MetallicGlossMap" && material.GetFloat("_WorkflowMode") < 0.5f)
                    continue;
                bool enabled = material.GetTexture(property) != null;
                if (property == "_BumpMap" && IsStandard(shader))
                    enabled |= material.GetTexture("_DetailNormalMap") != null;
                SetKeyword(material, keyword, enabled);
            }
        }

        private static bool TryValidateInspector(Material material)
        {
            try
            {
                if (GetCustomEditor?.Invoke(null, new object[] { material.shader }) is string editor
                    && !string.IsNullOrEmpty(editor)
                    && CreateShaderGui?.Invoke(null, new object[] { editor }) is ShaderGUI gui
                    && gui.GetType().GetMethod(nameof(ShaderGUI.ValidateMaterial))?.DeclaringType != typeof(ShaderGUI))
                {
                    gui.ValidateMaterial(material);
                    return true;
                }
            }
            catch (Exception ex)
            {
                McpLog.Warn($"[MaterialOps] Shader Inspector validation failed for '{material.name}': {ex.GetBaseException().Message}");
            }
            return false;
        }

        private static void SetKeyword(Material material, string name, bool enabled)
        {
            var keyword = material.shader.keywordSpace.FindKeyword(name);
            if (keyword.isValid) material.SetKeyword(keyword, enabled);
        }

        /// <summary>
        /// Helper to parse color from JToken (array or object).
        /// </summary>
        public static Color ParseColor(JToken token, JsonSerializer serializer)
        {
            if (token.Type == JTokenType.String)
            {
                string s = token.ToString();
                if (s.TrimStart().StartsWith("[") || s.TrimStart().StartsWith("{"))
                {
                    try
                    {
                        return ParseColor(JToken.Parse(s), serializer);
                    }
                    catch { }
                }
            }

            if (token is JArray jArray)
            {
                if (jArray.Count == 4)
                {
                    return new Color(
                        (float)jArray[0],
                        (float)jArray[1],
                        (float)jArray[2],
                        (float)jArray[3]
                    );
                }
                else if (jArray.Count == 3)
                {
                    return new Color(
                        (float)jArray[0],
                        (float)jArray[1],
                        (float)jArray[2],
                        1f
                    );
                }
                else
                {
                    throw new ArgumentException("Color array must have 3 or 4 elements.");
                }
            }

            try
            {
                return token.ToObject<Color>(serializer);
            }
            catch (Exception ex)
            {
                McpLog.Warn($"[MaterialOps] Failed to parse color from token: {ex.Message}");
                throw;
            }
        }
    }
}
