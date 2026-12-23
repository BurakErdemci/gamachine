using System;
using System.Collections;
using System.Reflection;
using System.Collections.Generic;
using MCPForUnity.Runtime.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.Rendering;
using UnityEngine;
using UnityEngine.Rendering;
using Object = UnityEngine.Object;
using static MCPForUnity.Editor.Tools.Playtest.NoEffect;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal static class CaptureDiagnosis
    {
        private const int MaxShaderErrors = 5;

        internal static PlaytestCapture.Result Capture(Camera camera, string directory, string label,
            int inlineMaxSize, bool jpeg, JObject fields, bool includeOverlay = true, bool includeNoEffect = true,
            Vector2Int? resolution = null)
        {
            bool blank = false;
            var capture = PlaytestCapture.Capture(camera, directory, label, inlineMaxSize, jpeg, image =>
            {
                try { blank = IsFlat(image); }
                catch (Exception ex) { AddError(fields, ex); }
            }, includeOverlay, resolution);

            if (capture.UiPanels > 0) fields["ui_panels"] = capture.UiPanels;
            if (capture.HudNote != null) fields["hud_note"] = capture.HudNote;
            AddSceneDiagnosis(camera, blank && capture.BlankReason == null, fields, includeNoEffect);
            if (capture.BlankReason != null)
            {
                fields["blank"] = true;
                fields["blank_reason"] = new JArray(capture.BlankReason);
            }
            return capture;
        }

        internal static bool IsFlat(Texture2D image)
        {
            var pixels = image.GetRawTextureData<Color32>();
            Color32 first = pixels[0];
            int columns = Math.Min(64, image.width);
            int rows = Math.Min(36, image.height);
            for (int row = 0; row < rows; row++)
            {
                int y = row * (image.height - 1) / Math.Max(1, rows - 1);
                for (int column = 0; column < columns; column++)
                {
                    int x = column * (image.width - 1) / Math.Max(1, columns - 1);
                    if (Differs(pixels[y * image.width + x], first)) return false;
                }
            }
            // A uniform grid can miss thin or distant shapes between its sample points.
            int pixelCount = image.width * image.height;
            for (int i = 1; i < pixelCount; i++)
                if (Differs(pixels[i], first)) return false;
            return true;
        }

        private static bool Differs(Color32 pixel, Color32 reference) =>
            Math.Abs(pixel.r - reference.r) > 2 || Math.Abs(pixel.g - reference.g) > 2
            || Math.Abs(pixel.b - reference.b) > 2 || Math.Abs(pixel.a - reference.a) > 2;

        internal static void AddSceneDiagnosis(Camera camera, bool blank, JObject fields, bool includeNoEffect = true)
        {
            Renderer[] renderers = null;
            var reasons = new JArray();
            if (blank) fields["blank"] = true;
            try
            {
                renderers = UnityFindObjectsCompat.FindAll<Renderer>(true);
                var planes = blank ? GeometryUtility.CalculateFrustumPlanes(camera) : null;
                var materials = new List<Material>();
                var shaderMessages = new Dictionary<Shader, string>();
                var brokenMaterials = new HashSet<Material>();
                var errors = new JArray();
                var brokenInView = new HashSet<Material>();
                var errorsInView = new List<string>();
                int enabled = 0, inFrustum = 0, visible = 0, forcedOff = 0;
                int cullingMask = camera.cullingMask;
                string containingBounds = null;
                Vector3 position = camera.transform.position;
                foreach (var renderer in renderers)
                {
                    if (!renderer.enabled || !renderer.gameObject.activeInHierarchy) continue;
                    enabled++;
                    bool inView = false;
                    if (blank)
                    {
                        var bounds = renderer.bounds;
                        if (GeometryUtility.TestPlanesAABB(planes, bounds))
                        {
                            inFrustum++;
                            inView = true;
                            if (renderer.forceRenderingOff)
                                forcedOff++;
                            else if ((cullingMask & (1 << renderer.gameObject.layer)) != 0)
                            {
                                visible++;
                                if (containingBounds == null && bounds.Contains(position))
                                    containingBounds = renderer.name;
                            }
                        }
                    }

                    renderer.GetSharedMaterials(materials);
                    foreach (var material in materials)
                    {
                        if (material == null) continue;
                        var shader = material.shader;
                        if (shader == null) continue;
                        if (!shaderMessages.TryGetValue(shader, out var message))
                        {
                            message = ShaderError(shader);
                            shaderMessages.Add(shader, message);
                        }
                        if (message == null) continue;
                        string error = $"Material '{material.name}' on '{renderer.name}' uses shader '{shader.name}', which has a compile error on line {message}.";
                        if (brokenMaterials.Add(material) && errors.Count < MaxShaderErrors) errors.Add(error);
                        // Only what this camera looks at can explain its flat picture.
                        if (inView && brokenInView.Add(material) && errorsInView.Count < MaxShaderErrors) errorsInView.Add(error);
                    }
                }

                if (errors.Count != 0) fields["shader_errors"] = errors;
                if (brokenMaterials.Count > errors.Count) fields["shader_error_count"] = brokenMaterials.Count;
                if (blank)
                {
                    if (cullingMask == 0) reasons.Add($"Camera '{camera.name}' has culling mask 0.");
                    if (visible == 0)
                    {
                        reasons.Add($"Camera '{camera.name}' has no enabled renderer in view on a visible layer "
                            + $"({renderers.Length} in scene, {enabled} enabled, {inFrustum} in frustum).");
                    }
                    if (forcedOff > 0)
                        reasons.Add($"Camera '{camera.name}' has {forcedOff} forced off by forceRenderingOff in its frustum.");
                    if (containingBounds != null)
                        reasons.Add($"Camera '{camera.name}' is inside the render bounds of '{containingBounds}'.");
                    foreach (var error in errorsInView) reasons.Add(error);
                }
            }
            catch (Exception ex)
            {
                AddError(fields, ex);
                if (blank) reasons.Add("The blank image checks could not finish.");
            }
            if (blank)
            {
                if (reasons.Count == 0) reasons.Add("None of the checks explains the flat image.");
                fields["blank_reason"] = reasons;
            }
            if (includeNoEffect && renderers != null) AddNoEffect(camera, fields, renderers);
        }

        internal static void AddNoEffect(Camera camera, JObject fields, Renderer[] renderers = null,
            NoEffectNotes sharedReport = null, Camera sourceCamera = null)
        {
            try
            {
                var report = sharedReport ?? new NoEffectNotes();
                NoEffect.Inspect(camera, renderers ?? UnityFindObjectsCompat.FindAll<Renderer>(), report, sourceCamera);
                if (sharedReport == null)
                {
                    var notes = report.ToArray();
                    if (notes.Count != 0) fields["no_effect"] = notes;
                }
            }
            catch (Exception ex) { AddError(fields, ex); }
        }

        internal sealed class NoEffectNotes
        {
            private sealed class Finding
            {
                internal string Kind, Detail;
                internal readonly HashSet<Object> Subjects = new HashSet<Object>();
                internal readonly List<string> Names = new List<string>(3);
            }

            private readonly Dictionary<string, Finding> byCause = new Dictionary<string, Finding>();
            private readonly List<Finding> ordered = new List<Finding>(6);

            internal void Add(string cause, Object subject, string kind, string detail)
            {
                if (!byCause.TryGetValue(cause, out var finding))
                {
                    if (ordered.Count == 6) return;
                    finding = new Finding { Kind = kind, Detail = detail };
                    byCause.Add(cause, finding);
                    ordered.Add(finding);
                }

                if (finding.Subjects.Add(subject) && finding.Names.Count < 3)
                {
                    string name = Name(subject);
                    if (!finding.Names.Contains(name)) finding.Names.Add(name);
                }
            }

            internal JArray ToArray()
            {
                var result = new JArray();
                foreach (var finding in ordered)
                {
                    string names = string.Join(", ", finding.Names);
                    if (finding.Subjects.Count > 1)
                        names += $" ({finding.Subjects.Count} affected)";
                    result.Add($"{finding.Kind} {names} {finding.Detail}");
                }
                return result;
            }
        }

        internal static string Name(Object item)
        {
            string name = item.name.Replace('\r', ' ').Replace('\n', ' ');
            return $"'{(name.Length <= 70 ? name : name.Substring(0, 67) + "...")}'";
        }

        private static readonly Type VolumeType = Type.GetType("UnityEngine.Rendering.Volume, Unity.RenderPipelines.Core.Runtime");
        private static readonly Type PostProcessType = Type.GetType(
            "UnityEngine.Rendering.IPostProcessComponent, Unity.RenderPipelines.Core.Runtime");
        private static readonly MethodInfo IsPostProcessActive = PostProcessType?.GetMethod("IsActive");

        internal static void CheckCameraSettings(Camera camera, RenderPipelineAsset pipeline, bool urp, NoEffectNotes notes, Camera sourceCamera)
        {
            bool playing = Application.isPlaying;
            if (!playing && camera.clearFlags == CameraClearFlags.Skybox && RenderSettings.skybox == null)
            {
                var skybox = camera.GetComponent<Skybox>();
                if (skybox == null || !skybox.enabled || skybox.material == null)
                    notes.Add("skybox", sourceCamera, "Camera", "clears to Skybox without a skybox material, so assign one in Lighting or on the camera.");
            }
            if (!urp || VolumeType == null) return;

            var data = camera.GetComponent("UniversalAdditionalCameraData");
            if (Member(data, "renderType")?.ToString() == "Overlay") return;
            if (Member(data, "m_Cameras") is IList overlays && overlays.Count > 0) return;
            if (data != null && !(Member(data, "volumeLayerMask") is LayerMask)) return;
            int mask = Member(data, "volumeLayerMask") is LayerMask layers ? layers.value : 1;
            bool postOff = data == null || Member(data, "renderPostProcessing") is false;
            var renderer = RendererForCamera(pipeline, data);
            bool missingData = TryMember(renderer, "postProcessData", out var postData) && (Object)postData == null;
            var trigger = Member(data, "volumeTrigger") as Transform;
            var origin = trigger != null ? trigger.position : camera.transform.position;

            foreach (var item in UnityFindObjectsCompat.FindAll(VolumeType))
            {
                if (!(item is Behaviour volume) || !volume.isActiveAndEnabled
                    || (mask & (1 << volume.gameObject.layer)) == 0
                    || !(Member(volume, "weight") is float weight) || !(weight > 0f)
                    || !(Member(volume, "isGlobal") is bool global)) continue;

                bool hasCollider = global, reaches = global;
                if (!global)
                {
                    var colliders = Member(volume, "colliders") as IEnumerable ?? volume.GetComponents<Collider>();
                    foreach (var candidate in colliders)
                    {
                        if (!(candidate is Collider collider) || collider == null || !collider.enabled) continue;
                        hasCollider = true;
                        bool supported = collider is BoxCollider || collider is SphereCollider || collider is CapsuleCollider
                            || collider is MeshCollider mesh && mesh.convex;
                        if (supported && collider.bounds.Contains(origin)
                            && (collider.ClosestPoint(origin) - origin).sqrMagnitude < 1e-10f) reaches = true;
                    }
                    if (hasCollider ? !reaches : (volume.transform.position - origin).sqrMagnitude > 1e-6f) continue;
                }

                bool instantiated = VolumeType.GetMethod("HasInstantiatedProfile")?.Invoke(volume, null) is true;
                var profile = Member(volume, instantiated ? "profile" : "sharedProfile") as Object;
                bool active = false, overridden = false, postActive = false;
                if (profile != null && Member(profile, "components") is IEnumerable components)
                    foreach (var component in components)
                    {
                        if (!(Member(component, "active") is true)) continue;
                        active = true;
                        if (!HasOverride(component)) continue;
                        overridden = true;
                        postActive |= PostProcessType != null && PostProcessType.IsInstanceOfType(component)
                            && IsPostProcessActive?.Invoke(component, null) is true;
                    }

                if (hasCollider && postActive)
                {
                    if (postOff && !playing)
                        notes.Add("cameraPost", sourceCamera, "Camera", "has Post Processing off while a volume applies, so turn it on.");
                    if (missingData)
                        notes.Add("rendererPost", renderer, "Renderer asset", "has no Post-process Data while a volume applies, so assign the data.");
                }

                if (playing || postOff || missingData) continue;
                if (!hasCollider)
                {
                    if (postActive)
                        notes.Add("volumeCollider", volume, "Local volume", "has no enabled collider, so add one around its volume trigger.");
                }
                else if (profile == null)
                    notes.Add("volumeProfile", volume, "Volume", "is enabled without a profile, so assign a Volume Profile.");
                else if (!active)
                    notes.Add("volumeActive", volume, "Volume", "has no active override, so activate the intended override.");
                else if (!overridden)
                    notes.Add("volumeOverride", volume, "Volume", "has no checked override parameter, so check the parameter to apply.");
            }
        }

        private static Object RendererForCamera(RenderPipelineAsset asset, Component data)
        {
            if (!(Member(asset, "m_RendererDataList") is IList renderers)
                || !(Member(asset, "m_DefaultRendererIndex") is int index)) return null;
            if (Member(data, "m_RendererIndex") is int requested && requested >= 0
                && requested < renderers.Count && renderers[requested] is Object chosen && chosen != null) return chosen;
            return index >= 0 && index < renderers.Count ? renderers[index] as Object : null;
        }

        private static bool HasOverride(object component)
        {
            if (component.GetType().GetMethod("AnyPropertiesIsOverridden", Type.EmptyTypes)?.Invoke(component, null) is bool result)
                return result;
            if (Member(component, "parameters") is IEnumerable parameters)
                foreach (var parameter in parameters)
                    if (Member(parameter, "overrideState") is true) return true;
            return false;
        }

        private static string ShaderError(Shader shader)
        {
            if (!ShaderUtil.ShaderHasError(shader)) return null;
            foreach (var message in ShaderUtil.GetShaderMessages(shader))
            {
                if (message.severity == ShaderCompilerMessageSeverity.Error)
                    return $"{message.line}: {OneLine(message.message).TrimEnd('.')}";
            }
            return null;
        }

        private static void AddError(JObject fields, Exception error)
        {
            if (fields["diagnosis_error"] == null)
                fields["diagnosis_error"] = $"Capture diagnosis failed: {OneLine(error.GetBaseException().Message)}";
        }

        private static string OneLine(string text) => (text ?? "").Replace('\r', ' ').Replace('\n', ' ').Trim();
    }
}
