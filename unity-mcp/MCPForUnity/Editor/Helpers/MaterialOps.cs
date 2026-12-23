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

        private static readonly string[] LegacyProperties = { "color", "float", "texture" };
        private static readonly HashSet<string> ShaderAliases = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "lit", "default", "default_lit", "standard", "unlit", "urp_lit", "built_in_lit"
        };

        internal static Shader FindRequestedShader(string name)
        {
            if (string.IsNullOrWhiteSpace(name)) return null;
            name = name.Trim();
            return ShaderAliases.Contains(name) ? RenderPipelineUtility.ResolveShader(name) : Shader.Find(name);
        }

        internal static JObject MissingShader(string name) =>
            new JObject { ["property"] = "shader", ["reason"] = "missing_shader", ["requested"] = name };

        public static bool ApplyProperties(Material mat, JObject properties, JsonSerializer serializer) =>
            ApplyProperties(mat, properties, serializer, out _);

        public static bool ApplyProperties(Material mat, JObject properties, JsonSerializer serializer,
            out JArray notApplied, Action persist = null)
        {
            var rejected = new JArray();
            notApplied = rejected;
            if (mat == null || properties == null) return false;

            var applied = new Dictionary<string, (string Requested, object Value)>(StringComparer.Ordinal);
            var shader = properties.GetValue("shader", StringComparison.OrdinalIgnoreCase);
            Shader appliedShader = null;
            if (shader != null)
            {
                var name = shader.Type == JTokenType.String ? shader.Value<string>() : null;
                var resolved = FindRequestedShader(name);
                if (resolved == null)
                    rejected.Add(string.IsNullOrWhiteSpace(name) ? BadValue("shader") : MissingShader(name));
                else
                {
                    if (mat.shader != resolved) mat.shader = resolved;
                    appliedShader = resolved;
                }
            }

            int entryFailures = 0;
            var direct = properties.Properties().Where(entry =>
                !string.Equals(entry.Name, "shader", StringComparison.OrdinalIgnoreCase)
                && !LegacyProperties.Contains(entry.Name, StringComparer.OrdinalIgnoreCase));
            foreach (var key in LegacyProperties)
            {
                var entry = properties.Property(key, StringComparison.OrdinalIgnoreCase);
                if (entry != null) Apply(entry);
            }
            foreach (var entry in direct) Apply(entry);

            if (applied.Count != 0)
            {
                ValidateKeywords(mat, applied.Keys);
                foreach (var entry in applied) KeepValue(mat, entry.Key, entry.Value.Value);
            }

            // Creating or saving a material can run Unity's import-time material validation.
            if (persist != null && (appliedShader != null || applied.Count != 0 || rejected.Count == 0))
            {
                persist();
                bool restored = false;
                foreach (var entry in applied)
                {
                    if (mat.HasProperty(entry.Key) && !ValueMatches(mat, entry.Key, entry.Value.Value))
                        restored |= KeepValue(mat, entry.Key, entry.Value.Value);
                }
                if (restored) Save(mat);
            }
            foreach (var entry in applied)
            {
                if (mat.HasProperty(entry.Key) && ValueMatches(mat, entry.Key, entry.Value.Value)) continue;
                rejected.Add(ValueDidNotStick(entry.Value.Requested));
                entryFailures++;
            }
            bool shaderApplied = appliedShader != null && mat.shader == appliedShader;
            if (appliedShader != null && !shaderApplied) rejected.Add(ValueDidNotStick("shader"));
            return shaderApplied || applied.Count > entryFailures;

            void Apply(JProperty entry)
            {
                string name = entry.Name;
                JToken value = entry.Value;
                switch (entry.Name.ToLowerInvariant())
                {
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
                else if (TrySetValue(mat, property, value, serializer, out var expected))
                    applied[property] = (name, expected);
                else
                    rejected.Add(BadValue(name));
            }
        }

        internal static void Save(Material material)
        {
            EditorUtility.SetDirty(material);
            if (!EditorUtility.IsPersistent(material)) return;
            AssetDatabase.SaveAssetIfDirty(material);
            // Newer URP copies _BaseColor into the legacy _Color at the first read after a save. Store that copy too.
            if (material.HasColor("_Color")) material.GetColor("_Color");
            AssetDatabase.SaveAssetIfDirty(material);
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

        public static bool TrySetShaderProperty(Material material, string propertyName, JToken value, JsonSerializer serializer) =>
            TrySetShaderProperty(material, propertyName, value, serializer, out _);

        internal static bool TrySetShaderProperty(Material material, string property, JToken value, JsonSerializer serializer,
            out JObject rejection, Action persist = null)
        {
            if (!TrySetValue(material, property, value, serializer, out var expected))
            {
                rejection = BadValue(property);
                return false;
            }
            return FinishProperty(material, property, expected, out rejection, persist);
        }

        internal static bool TrySetTexture(Material material, string property, Texture texture, out JObject rejection, Action persist)
        {
            if (!AcceptsTexture(material, property, texture))
            {
                rejection = BadValue(property);
                return false;
            }
            material.SetTexture(property, texture);
            return FinishProperty(material, property, texture, out rejection, persist);
        }

        private static bool FinishProperty(Material material, string property, object expected, out JObject rejection, Action persist)
        {
            ValidateKeywords(material, new[] { property });
            bool kept = KeepValue(material, property, expected);
            if (kept && persist != null)
            {
                persist();
                if (material.HasProperty(property) && !ValueMatches(material, property, expected)
                    && KeepValue(material, property, expected)) Save(material);
                kept = material.HasProperty(property) && ValueMatches(material, property, expected);
            }
            rejection = kept ? null : ValueDidNotStick(property);
            return rejection == null;
        }

        private static JObject ValueDidNotStick(string property) =>
            new JObject { ["property"] = property, ["reason"] = "value_did_not_stick" };

        private static bool KeepValue(Material material, string property, object expected)
        {
            if (!material.HasProperty(property)) return false;
            if (ValueMatches(material, property, expected)) return true;
            WriteValue(material, property, expected);
            return ValueMatches(material, property, expected);
        }

        private static bool ValueMatches(Material material, string property, object expected)
        {
            switch (expected)
            {
                case Color color: return material.GetColor(property) == color;
                case Vector4 vector: return material.GetVector(property).Equals(vector);
                case float number: return material.GetFloat(property).Equals(number);
                case int integer: return material.GetInteger(property) == integer;
                default: return material.GetTexture(property) == (Texture)expected;
            }
        }

        private static void WriteValue(Material material, string property, object value)
        {
            switch (value)
            {
                case Color color: material.SetColor(property, color); break;
                case Vector4 vector: material.SetVector(property, vector); break;
                case float number: material.SetFloat(property, number); break;
                case int integer: material.SetInteger(property, integer); break;
                default: material.SetTexture(property, (Texture)value); break;
            }
        }

        private static bool TrySetValue(Material material, string property, JToken value, JsonSerializer serializer,
            out object expected)
        {
            expected = null;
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
                        expected = color;
                        break;
                    case ShaderPropertyType.Vector:
                        if (!(value is JArray) && !(value is JObject)) return false;
                        var vector = value is JArray array && array.Count == 2
                            ? new Vector4((float)array[0], (float)array[1], 0, 0)
                            : value is JArray triple && triple.Count == 3
                                ? new Vector4((float)triple[0], (float)triple[1], (float)triple[2], 1)
                                : value.ToObject<Vector4>(serializer);
                        if (!IsFinite(vector.x) || !IsFinite(vector.y) || !IsFinite(vector.z) || !IsFinite(vector.w))
                            return false;
                        expected = vector;
                        break;
                    case ShaderPropertyType.Float:
                    case ShaderPropertyType.Range:
                        if (value.Type != JTokenType.Integer && value.Type != JTokenType.Float && value.Type != JTokenType.Boolean)
                            return false;
                        float number = value.Type == JTokenType.Boolean ? (value.Value<bool>() ? 1f : 0f) : value.Value<float>();
                        if (!IsFinite(number)) return false;
                        expected = number;
                        break;
                    case ShaderPropertyType.Int:
                        if (value.Type != JTokenType.Integer && value.Type != JTokenType.Boolean) return false;
                        expected = value.Type == JTokenType.Boolean ? (value.Value<bool>() ? 1 : 0) : value.Value<int>();
                        break;
                    case ShaderPropertyType.Texture:
                        Texture texture = null;
                        if (value.Type == JTokenType.String)
                        {
                            string path = AssetPathUtility.SanitizeAssetPath(value.ToString());
                            if (path != null) texture = AssetDatabase.LoadAssetAtPath<Texture>(path);
                        }
                        else if (value is JObject)
                            texture = value.ToObject<Texture>(serializer);
                        if (texture == null && value.Type != JTokenType.Null) return false;
                        if (!AcceptsTexture(material, property, texture)) return false;
                        expected = texture;
                        break;
                    default:
                        return false;
                }
                WriteValue(material, property, expected);
                return true;
            }
            catch (Exception)
            {
                return false;
            }
        }

        private static bool AcceptsTexture(Material material, string property, Texture texture)
        {
            if (!material.HasTexture(property)) return false;
            if (texture == null) return true;
            int index = material.shader.FindPropertyIndex(property);
            var dimension = material.shader.GetPropertyTextureDimension(index);
            return dimension == TextureDimension.Any || dimension == texture.dimension;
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

        private static readonly string[] Maps = { "_BumpMap", "_MetallicGlossMap", "_OcclusionMap", "_ParallaxMap" };

        internal static void FindInactiveLitProperties(Material material, List<(string Cause, string Detail)> issues)
        {
            issues.Clear();
            var shader = material.shader;
            if (material.HasColor("_EmissionColor") && KeywordOff(material, "_EMISSION")
                && (material.globalIlluminationFlags & MaterialGlobalIlluminationFlags.EmissiveIsBlack) == 0)
            {
                var emission = material.GetColor("_EmissionColor");
                if (emission.maxColorComponent > 0f)
                    issues.Add(("_EMISSION", "has emission colour set but _EMISSION is off, so enable _EMISSION."));
            }

            bool urp = IsUrpLit(shader);
            foreach (string map in Maps)
            {
                if (urp && map == "_MetallicGlossMap" && material.GetFloat("_WorkflowMode") < 0.5f) continue;
                string strength = map == "_BumpMap" ? "_BumpScale"
                    : map == "_OcclusionMap" ? "_OcclusionStrength"
                    : map == "_ParallaxMap" ? "_Parallax" : null;
                if (strength != null && material.HasFloat(strength) && material.GetFloat(strength) == 0f) continue;
                string keyword = MaterialOps.TextureKeyword(shader, map);
                if (keyword != null && material.HasTexture(map) && material.GetTexture(map) != null && KeywordOff(material, keyword))
                    issues.Add((keyword, $"has {map} assigned but {keyword} is off, so enable {keyword}."));
            }

            string color = urp ? "_BaseColor" : "_Color";
            string surface = urp ? "_Surface" : "_Mode";
            if (material.HasColor(color) && material.HasFloat(surface) && material.GetFloat(surface) == 0f
                && !material.IsKeywordEnabled("_ALPHATEST_ON")
                && !material.IsKeywordEnabled("_SURFACE_TYPE_TRANSPARENT")
                && !material.IsKeywordEnabled("_ALPHABLEND_ON")
                && !material.IsKeywordEnabled("_ALPHAPREMULTIPLY_ON")
                && !(material.HasFloat("_AlphaClip") && material.GetFloat("_AlphaClip") > 0f)
                && material.GetColor(color).a < 1f)
                issues.Add(("opaqueAlpha", "has base colour alpha below 1 on an opaque surface, so use Transparent to show opacity."));
        }

        private static bool KeywordOff(Material material, string name)
        {
            var keyword = material.shader.keywordSpace.FindKeyword(name);
            return keyword.isValid && !material.IsKeywordEnabled(keyword)
                && (!keyword.isOverridable || !Shader.IsKeywordEnabled(name));
        }

        private static bool IsEmissionProperty(string property) => property == "_EmissionColor" || property == "_EmissionMap";

        private static void ValidateKeywords(Material material, IEnumerable<string> properties)
        {
            var shader = material.shader;
            bool urp = IsUrpLit(shader);
            if (!urp && !IsStandard(shader)) return;
            if (!properties.Any(property => IsEmissionProperty(property) || TextureKeyword(shader, property) != null
                || (urp ? property == "_Surface" || property == "_AlphaClip" || property == "_WorkflowMode"
                    : property == "_Mode" || property == "_DetailNormalMap" || property == "_SpecGlossMap")))
                return;
            bool emissionChanged = properties.Any(IsEmissionProperty);
            if (emissionChanged && material.HasColor("_EmissionColor"))
            {
                // Setting a non-black colour is equivalent to enabling Emission in the Inspector.
                // Retain the choice of realtime or baked global illumination.
                var flags = material.globalIlluminationFlags;
                if (material.GetColor("_EmissionColor").maxColorComponent > 0f)
                {
                    flags &= ~MaterialGlobalIlluminationFlags.EmissiveIsBlack;
                    // The Lit Inspector defaults newly enabled emission to Baked GI.
                    if ((flags & MaterialGlobalIlluminationFlags.AnyEmissive) == 0)
                        flags |= MaterialGlobalIlluminationFlags.BakedEmissive;
                }
                else
                    flags |= MaterialGlobalIlluminationFlags.EmissiveIsBlack;
                material.globalIlluminationFlags = flags;
            }

            bool validated = TryValidateInspector(material);
            if (emissionChanged && material.HasColor("_EmissionColor"))
            {
                // Some Inspector versions keep the previous toggle when the change bypasses OnGUI.
                SetKeyword(material, "_EMISSION", material.GetColor("_EmissionColor").maxColorComponent > 0f);
            }

            if (validated) return;
            foreach (string property in properties)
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
