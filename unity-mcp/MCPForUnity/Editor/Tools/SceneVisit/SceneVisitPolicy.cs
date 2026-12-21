using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.UIElements;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal static class SceneVisitPolicy
    {
        private static readonly HashSet<string> AssetInputs = new(StringComparer.Ordinal)
        {
            "prefabPath", "materialPath", "sourceAsset", "panelSettings", "scenePath"
        };

        private static readonly Dictionary<string, Dictionary<string, string[]>> Tools = new(StringComparer.Ordinal)
        {
            ["manage_gameobject"] = Actions("modify delete duplicate move_relative look_at",
                ("create", new[] { "saveAsPrefab" })),
            ["manage_components"] = Actions("add remove set_property"),
            ["find_gameobjects"] = Actions(""),
            ["manage_scene"] = Actions("get_hierarchy", ("validate", new[] { "autoRepair" })),
            ["manage_prefabs"] = Actions("get_info get_hierarchy"),
            ["manage_material"] = Actions("assign_material_to_renderer set_renderer_color"),
            ["manage_physics"] = Actions("get_rigidbody configure_rigidbody assign_physics_material add_joint configure_joint remove_joint"),
            ["manage_camera"] = Actions("create_camera set_target set_lens set_priority ensure_brain set_body set_aim set_noise add_extension remove_extension set_blend"),
            ["manage_ui"] = Actions("attach_ui_document detach_ui_document")
        };

        private static Dictionary<string, string[]> Actions(string actions, params (string Action, string[] Flags)[] rules)
        {
            var result = actions.Split(' ').ToDictionary(action => action, _ => Array.Empty<string>(), StringComparer.Ordinal);
            foreach (var rule in rules)
                result.Add(rule.Action, rule.Flags);
            return result;
        }

        internal static string CheckStep(JToken token)
        {
            if (token is not JObject step || step["tool"]?.Type != JTokenType.String ||
                !Tools.TryGetValue((string)step["tool"], out var actions))
                return "Tool is not allowed during a scene visit.";

            if (step["params"] != null && step["params"] is not JObject)
                return "Step parameters must be a JSON object.";

            var raw = step["params"] as JObject ?? new JObject();
            string collision = StringCaseUtility.FindNormalizedKeyCollision(raw.Properties().Select(p => p.Name), StringCaseUtility.ToCamelCase);
            if (collision != null)
                return collision;
            return CheckParameters((string)step["tool"], CommandStepRunner.NormalizeParameterKeys(raw), actions);
        }

        private static string CheckParameters(string tool, JObject parameters, Dictionary<string, string[]> actions)
        {
            var actionToken = parameters["action"];
            if (actionToken != null && actionToken.Type != JTokenType.String)
                return "Action must be a literal string.";
            string action = ((string)actionToken ?? "").ToLowerInvariant();
            if (!actions.TryGetValue(action, out var refusedFlags))
                return "Action is not allowed during a scene visit.";

            foreach (string flag in refusedFlags)
            {
                var value = parameters[flag];
                if (value != null && value.Type != JTokenType.Null &&
                    !(bool.TryParse(value.ToString(), out bool enabled) && !enabled))
                    return $"'{flag}' is not allowed during a scene visit.";
            }

            foreach (var parameter in parameters.Properties())
            {
                string key = parameter.Name;
                if (AssetInputs.Contains(key))
                    continue;
                if (key.EndsWith("Path", StringComparison.OrdinalIgnoreCase) ||
                    key.EndsWith("File", StringComparison.OrdinalIgnoreCase) ||
                    key.EndsWith("Folder", StringComparison.OrdinalIgnoreCase) ||
                    key.EndsWith("Directory", StringComparison.OrdinalIgnoreCase) ||
                    key.EndsWith("Asset", StringComparison.OrdinalIgnoreCase))
                    return $"Asset output parameter '{key}' is not allowed during a scene visit.";
            }

            if (tool == "manage_material" && action == "set_renderer_color" &&
                (parameters["mode"]?.Type != JTokenType.String || (string)parameters["mode"] != "instance"))
                return "Renderer color must explicitly use instance mode to persist in the scene.";

            return null;
        }

        internal static void CheckResolvedStep(string target, string tool, JObject parameters)
        {
            // A registry replacement must not yield while the target is open.
            CommandRegistry.GetHandler(tool);

            if (tool == "manage_ui" && string.Equals((string)parameters["action"], "attach_ui_document", StringComparison.OrdinalIgnoreCase)
                && string.IsNullOrEmpty(new ToolParams(parameters).Get("panel_settings")))
            {
                string guid = AssetDatabase.FindAssets("t:PanelSettings").FirstOrDefault();
                if (guid == null || AssetDatabase.LoadAssetAtPath<PanelSettings>(AssetDatabase.GUIDToAssetPath(guid)) == null)
                {
                    const string path = "Assets/UI/DefaultPanelSettings.asset";
                    SceneVisitSaveGuard.Refuse(path);
                    throw new InvalidOperationException($"Attaching this UI document would create '{path}'.");
                }
            }

            if ((tool == "manage_material" || tool == "manage_ui" || tool == "manage_components" || tool == "manage_physics") &&
                parameters["target"] is JValue value)
            {
                string term = value.ToString();
                var instruction = new JObject { ["find"] = term, ["method"] = parameters["searchMethod"]?.DeepClone() };
                GameObject obj = tool == "manage_ui" || tool == "manage_material"
                    ? ObjectResolver.Resolve<GameObject>(instruction)
                    : int.TryParse(term, out int instanceId) ? GameObjectLookup.FindById(instanceId) : null;
                if (obj != null && obj.scene.path != target)
                {
                    string path = AssetDatabase.GetAssetPath(obj);
                    SceneVisitSaveGuard.Refuse(string.IsNullOrEmpty(path) ? obj.scene.path : path);
                    throw new InvalidOperationException("Step target is outside the visited scene.");
                }
            }
        }

        internal static bool TryGetSceneFile(string assetPath, out string fullPath)
        {
            fullPath = null;
            if (string.IsNullOrEmpty(assetPath) || !assetPath.StartsWith("Assets/", StringComparison.Ordinal) ||
                !assetPath.EndsWith(".unity", StringComparison.OrdinalIgnoreCase))
                return false;

            string cursor = Application.dataPath;
            var parts = assetPath.Split('/');
            foreach (string part in parts.Skip(1))
            {
                if (part.Length == 0 || part.EndsWith(".") || part.EndsWith(" ") ||
                    part.IndexOfAny(new[] { '\\', ':', '\0', '*', '?', '"', '<', '>', '|' }) >= 0 ||
                    part.Any(char.IsControl))
                    return false;
            }

            try
            {
                for (int i = 0; i < parts.Length; i++)
                {
                    if (i != 0)
                        cursor = Path.Combine(cursor, parts[i]);
                    try
                    {
                        if ((File.GetAttributes(cursor) & FileAttributes.ReparsePoint) != 0)
                            return false;
                    }
                    catch (FileNotFoundException) { }
                    catch (DirectoryNotFoundException) { }
                }
            }
            catch (Exception ex) when (ex is IOException || ex is ArgumentException || ex is UnauthorizedAccessException)
            {
                return false;
            }

            fullPath = cursor;
            return true;
        }
    }
}
