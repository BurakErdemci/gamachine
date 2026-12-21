using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Cameras;
using MCPForUnity.Editor.Tools.GameObjects;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditorInternal;
using UnityEngine;
using UnityEngine.SceneManagement;
using Object = UnityEngine.Object;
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

            return tool == "manage_gameobject" ? CheckTagAndLayer(action, parameters, allowReferences: true) : null;
        }

        private static string CheckTagAndLayer(string action, JObject parameters, bool allowReferences)
        {
            if (action != "create" && action != "modify")
                return null;

            string tag = parameters["tag"]?.ToString();
            if (!string.IsNullOrEmpty(tag) && tag != "Untagged" &&
                !(allowReferences && CommandStepRunner.IsReference(tag)) && !InternalEditorUtility.tags.Contains(tag))
                return $"Tag '{tag}' does not exist.";

            string layer = parameters["layer"]?.ToString();
            if (!string.IsNullOrEmpty(layer) && !(allowReferences && CommandStepRunner.IsReference(layer)) &&
                LayerMask.NameToLayer(layer) < 0)
                return $"Layer '{layer}' does not exist.";

            return null;
        }

        internal static void CheckResolvedStep(Scene scene, string tool, JObject parameters)
        {
            string action = ((string)parameters["action"] ?? "").ToLowerInvariant();
            var target = parameters["target"];
            string method = (string)parameters["searchMethod"];
            switch (tool)
            {
                case "manage_gameobject":
                    string error = CheckTagAndLayer(action, parameters, allowReferences: false);
                    if (error != null)
                        throw new InvalidOperationException(error);
                    var gameObject = CheckGameObjectStep(scene, action, parameters, target, method?.ToLowerInvariant());
                    SceneVisitPropertyPolicy.CheckGameObjectProperties(scene, action, gameObject, parameters);
                    break;
                case "manage_camera":
                    CheckCameraStep(scene, action, parameters);
                    break;
                case "manage_components":
                    var componentTarget = CameraHelpers.FindTargetGameObject(parameters);
                    CheckObject(scene, componentTarget);
                    SceneVisitPropertyPolicy.CheckComponentProperties(scene, action, componentTarget, parameters);
                    break;
                case "manage_physics":
                    if (action.EndsWith("_joint", StringComparison.Ordinal))
                    {
                        CheckObject(scene, CameraHelpers.FindTargetGameObject(parameters));
                        if (action == "add_joint" && parameters["connectedBody"] is JValue body)
                        {
                            CheckObject(scene, CameraHelpers.FindTargetGameObject(new JObject
                            {
                                ["target"] = body.ToString(),
                                ["searchMethod"] = method
                            }));
                        }
                    }
                    else
                    {
                        CheckObject(scene, GameObjectLookup.FindByTarget(target, method ?? "by_name"));
                    }
                    break;
                case "manage_material":
                    CheckObject(scene, ResolveAssetOrSceneTarget(target, method));
                    break;
                case "manage_ui":
                    CheckObject(scene, ResolveAssetOrSceneTarget(target, null));
                    if (action == "attach_ui_document")
                        CheckPanelSettings(parameters);
                    break;
                case "manage_scene":
                    if (action == "get_hierarchy" && parameters["parent"] is JValue parent)
                    {
                        var parentObject = int.TryParse(parent.ToString(), out int parentId)
                            ? GameObjectLookup.ResolveInstanceID(parentId) : null;
                        CheckObject(scene, parentObject ?? GameObjectLookup.FindByTarget(parent, "by_path", true));
                    }
                    break;
                case "find_gameobjects":
                    if (GameObjectLookup.ParseSearchMethod(method) == GameObjectLookup.SearchMethod.ById &&
                        int.TryParse((string)parameters["searchTerm"] ?? target?.ToString(), out int id))
                        CheckObject(scene, GameObjectLookup.FindById(id));
                    break;
            }
        }

        private static GameObject CheckGameObjectStep(Scene scene, string action, JObject parameters, JToken target, string method)
        {
            if (action is "create" or "modify" or "duplicate")
                CheckGameObjectReference(scene, parameters["parent"], "by_id_or_name_or_path");
            if (action == "move_relative")
                CheckGameObjectReference(scene, parameters["referenceObject"], "by_id_or_name_or_path");
            if (action == "look_at" && parameters["lookAtTarget"] is JToken lookAt && !VectorParsing.ParseVector3(lookAt).HasValue)
                CheckGameObjectReference(scene, lookAt, method);
            if (action == "create")
                return null;

            target ??= parameters["name"];
            if (target == null)
                return null;
            CheckExplicitInstanceId(scene, target, method);
            if (action == "delete")
            {
                foreach (var obj in ManageGameObjectCommon.FindObjectsInternal(target, method, true))
                    CheckObject(scene, obj);
                return null;
            }

            var findParams = action == "modify" && (bool?)parameters["setActive"] == true
                ? new JObject { ["searchInactive"] = true } : null;
            var gameObject = ManageGameObjectCommon.FindObjectInternal(target, method, findParams);
            CheckObject(scene, gameObject);
            return gameObject;
        }

        private static void CheckGameObjectReference(Scene scene, JToken reference, string method)
        {
            if (reference == null || reference.Type == JTokenType.Null || string.IsNullOrEmpty(reference.ToString()))
                return;
            CheckExplicitInstanceId(scene, reference, method);
            CheckObject(scene, ManageGameObjectCommon.FindObjectInternal(reference, method));
        }

        private static void CheckExplicitInstanceId(Scene scene, JToken reference, string method)
        {
            if ((reference.Type == JTokenType.Integer || method is "by_id" or "by_id_or_name_or_path") &&
                int.TryParse(reference.ToString(), out int id))
                CheckObject(scene, GameObjectLookup.FindById(id));
        }

        private static void CheckCameraStep(Scene scene, string action, JObject parameters)
        {
            if (action is "set_blend" or "ensure_brain")
            {
                var brain = CameraHelpers.FindBrain();
                CheckObject(scene, brain);
                if (action == "ensure_brain" && brain == null)
                {
                    string camera = ParamCoercion.CoerceString(CameraHelpers.ExtractProperties(parameters)?["camera"], null);
                    CheckObject(scene, camera == null
                        ? (Object)CameraHelpers.FindMainCamera() : CameraHelpers.ResolveGameObjectRef(camera));
                }
                return;
            }

            var target = action == "create_camera" ? null : CameraHelpers.FindTargetGameObject(parameters);
            CheckObject(scene, target);
            var properties = CameraHelpers.ExtractProperties(parameters);
            if (action is "create_camera" or "set_target")
            {
                CheckObject(scene, CameraHelpers.ResolveGameObjectRef(properties?["follow"]));
                CheckObject(scene, CameraHelpers.ResolveGameObjectRef(properties?["lookAt"] ?? properties?["look_at"]));
            }
            else if (target != null && CameraHelpers.HasCinemachine)
            {
                SceneVisitPropertyPolicy.CheckCameraProperties(scene, action, target, properties);
            }
        }

        private static GameObject ResolveAssetOrSceneTarget(JToken target, string method) =>
            target == null ? null : ObjectResolver.Resolve<GameObject>(new JObject
            {
                ["find"] = target.ToString(),
                ["method"] = method
            });

        private static void CheckPanelSettings(JObject parameters)
        {
            if (!string.IsNullOrEmpty(new ToolParams(parameters).Get("panel_settings")))
                return;
            string guid = AssetDatabase.FindAssets("t:PanelSettings").FirstOrDefault();
            if (guid != null && AssetDatabase.LoadAssetAtPath<PanelSettings>(AssetDatabase.GUIDToAssetPath(guid)) != null)
                return;

            const string path = "Assets/UI/DefaultPanelSettings.asset";
            SceneVisitSaveGuard.Refuse(path);
            throw new InvalidOperationException($"Attaching this UI document would create '{path}'.");
        }

        internal static void CheckObject(Scene scene, Object obj)
        {
            if (obj == null)
                return;

            GameObject go = obj is Component component ? component.gameObject : obj as GameObject;
            if (!EditorUtility.IsPersistent(obj) && go != null && go.scene == scene)
                return;

            string path = AssetDatabase.GetAssetPath(obj);
            if (string.IsNullOrEmpty(path))
                path = go != null && !string.IsNullOrEmpty(go.scene.path) ? go.scene.path : obj.name;
            SceneVisitSaveGuard.Refuse(path);
            throw new InvalidOperationException($"Object '{obj.name}' is outside the visited scene.");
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
