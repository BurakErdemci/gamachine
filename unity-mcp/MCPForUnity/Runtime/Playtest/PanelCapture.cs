using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using MCPForUnity.Runtime.Helpers;
using UnityEngine;
using UnityEngine.UIElements;

namespace MCPForUnity.Runtime.Playtest
{
    internal static class PanelCapture
    {
        private const BindingFlags StaticMethods = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;
        private const BindingFlags InstanceMembers = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;

        private static readonly Assembly s_UiAssembly = typeof(UIDocument).Assembly;
        private static readonly Type s_RuntimeUtility = s_UiAssembly.GetType("UnityEngine.UIElements.UIElementsRuntimeUtility");
        private static readonly Type s_RuntimePanel = s_UiAssembly.GetType("UnityEngine.UIElements.BaseRuntimePanel");
        private static readonly MethodInfo s_GetSortedPanels = FindUtilityMethod("GetSortedPlayerPanels", Type.EmptyTypes);
        private static readonly MethodInfo s_RepaintPanel = s_RuntimePanel == null
            ? null : FindUtilityMethod("RepaintPanel", new[] { s_RuntimePanel });
        private static readonly MethodInfo s_RenderPanel = s_RuntimePanel == null
            ? null : FindUtilityMethod("RenderPanel", new[] { s_RuntimePanel, typeof(bool) });
        private static readonly MethodInfo s_ApplySettings = typeof(PanelSettings).GetMethod(
            "ApplyPanelSettings", InstanceMembers, null, Type.EmptyTypes, null);
        private static readonly PropertyInfo s_RenderMode = typeof(PanelSettings).GetProperty("renderMode", InstanceMembers);

        internal static int Draw(RenderTexture target, int display, out string note)
        {
            var panels = new Dictionary<IPanel, PanelSettings>();
            var missing = new HashSet<PanelSettings>();
            foreach (var document in UnityFindObjectsCompat.FindAll<UIDocument>())
            {
                if (!document.isActiveAndEnabled) continue;
                var settings = document.panelSettings;
                if (settings == null || settings.targetTexture != null || settings.targetDisplay != display) continue;
                // Unity versions before world-space panels have no renderMode property.
                if (s_RenderMode?.GetValue(settings)?.ToString() == "WorldSpace") continue;
                var panel = document.rootVisualElement?.panel;
                if (panel == null) missing.Add(settings);
                else panels[panel] = settings;
            }

            missing.ExceptWith(panels.Values);
            var reasons = new List<string>();
            if (missing.Count > 0)
                reasons.Add($"{missing.Count} with no attached runtime visual tree.");

            int drawn = 0;
            if (panels.Count > 0)
            {
                if (s_GetSortedPanels == null || s_RepaintPanel == null || s_RenderPanel == null || s_ApplySettings == null)
                {
                    reasons.Add($"Unity {Application.unityVersion} has no compatible offscreen panel API.");
                }
                else
                {
                    // Unity resolves ties in sortingOrder here. Select only the panels belonging to this capture.
                    string firstError = null;
                    try
                    {
                        var sorted = (IEnumerable)s_GetSortedPanels.Invoke(null, null);
                        foreach (var candidate in sorted)
                        {
                            if (!(candidate is IPanel panel) || !panels.TryGetValue(panel, out var settings)) continue;
                            panels.Remove(panel);
                            try
                            {
                                DrawPanel(panel, settings, target);
                                drawn++;
                            }
                            catch (Exception ex)
                            {
                                missing.Add(settings);
                                if (firstError == null) firstError = ex.GetBaseException().Message;
                            }
                        }
                        if (panels.Count > 0)
                            reasons.Add($"{panels.Count} not registered as runtime panels.");
                    }
                    catch (Exception ex)
                    {
                        if (firstError == null) firstError = ex.GetBaseException().Message;
                    }
                    if (firstError != null) reasons.Add(firstError);
                }
                missing.UnionWith(panels.Values);
            }

            note = null;
            if (missing.Count > 0)
            {
                const int maxNames = 10;
                string names = string.Join(", ", missing.Take(maxNames).Select(settings => $"'{settings.name}'"));
                if (missing.Count > maxNames) names += $", and {missing.Count - maxNames} more";
                note = $"UI Toolkit omitted {missing.Count} panel(s): {names}. {string.Join(" ", reasons.Distinct())}";
            }
            return drawn;
        }

        private static void DrawPanel(IPanel panel, PanelSettings settings, RenderTexture target)
        {
            var originalTarget = settings.targetTexture;
            bool originalClearColor = settings.clearColor;
            bool originalClearDepth = settings.clearDepthStencil;
            var active = RenderTexture.active;
            var currentCamera = Camera.current;
            try
            {
                settings.targetTexture = target;
                // The UI renderer blends into the camera color using its native blend state.
                // Clear the depth and stencil for this panel without erasing the scene or previous panels.
                settings.clearColor = false;
                settings.clearDepthStencil = true;
                s_ApplySettings.Invoke(settings, null);
                s_RepaintPanel.Invoke(null, new object[] { panel });
                s_RenderPanel.Invoke(null, new object[] { panel, true });
            }
            finally
            {
                try
                {
                    if (settings != null)
                    {
                        settings.targetTexture = originalTarget;
                        settings.clearColor = originalClearColor;
                        settings.clearDepthStencil = originalClearDepth;
                        s_ApplySettings.Invoke(settings, null);
                    }
                }
                finally
                {
                    Camera.SetupCurrent(currentCamera);
                    RenderTexture.active = active;
                }
            }
        }

        private static MethodInfo FindUtilityMethod(string name, Type[] parameters) =>
            s_RuntimeUtility?.GetMethod(name, StaticMethods, null, parameters, null);
    }
}
