using System;
using System.Collections.Generic;
using MCPForUnity.Runtime.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.Rendering;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal static class CaptureDiagnosis
    {
        private const int MaxShaderErrors = 5;

        internal static PlaytestCapture.Result Capture(Camera camera, string directory, string label,
            int inlineMaxSize, bool jpeg, JObject fields, bool includeOverlay = true, bool includeNoEffect = true)
        {
            bool blank = false;
            var capture = PlaytestCapture.Capture(camera, directory, label, inlineMaxSize, jpeg, image =>
            {
                try { blank = IsFlat(image); }
                catch (Exception ex) { AddError(fields, ex); }
            }, includeOverlay);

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
                int enabled = 0, inFrustum = 0, visible = 0, forcedOff = 0;
                int cullingMask = camera.cullingMask;
                string containingBounds = null;
                Vector3 position = camera.transform.position;
                foreach (var renderer in renderers)
                {
                    if (!renderer.enabled || !renderer.gameObject.activeInHierarchy) continue;
                    enabled++;
                    if (blank)
                    {
                        var bounds = renderer.bounds;
                        if (GeometryUtility.TestPlanesAABB(planes, bounds))
                        {
                            inFrustum++;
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
                        if (message != null && brokenMaterials.Add(material) && errors.Count < MaxShaderErrors)
                            errors.Add($"Material '{material.name}' on '{renderer.name}' uses shader '{shader.name}', which has a compile error on line {message}.");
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
                    foreach (var error in errors) reasons.Add(error.DeepClone());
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

        internal static void AddNoEffect(Camera camera, JObject fields, Renderer[] renderers = null)
        {
            try
            {
                var notes = NoEffect.Inspect(camera, renderers ?? UnityFindObjectsCompat.FindAll<Renderer>());
                if (notes.Count != 0) fields["no_effect"] = notes;
            }
            catch (Exception ex) { AddError(fields, ex); }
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
