using System;
using System.Collections.Generic;
using UnityEditor;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal sealed class SceneVisitSaveGuard : AssetModificationProcessor, IDisposable
    {
        private static SceneVisitSaveGuard active;
        private string target;
        internal readonly HashSet<string> RefusedPaths = new(StringComparer.Ordinal);

        internal static SceneVisitSaveGuard Begin(string target)
        {
            if (active != null)
                throw new InvalidOperationException("A scene visit is already guarding saves.");
            return active = new SceneVisitSaveGuard { target = target };
        }

        internal static void Refuse(string path) => active?.RefusedPaths.Add(path);

        private static string[] OnWillSaveAssets(string[] paths)
        {
            if (active == null)
                return paths;

            var allowed = new List<string>();
            foreach (string path in paths)
            {
                if (string.Equals(path, active.target, Application.platform == RuntimePlatform.WindowsEditor
                    ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal))
                    allowed.Add(path);
                else
                    Refuse(path);
            }
            return allowed.ToArray();
        }

        public void Dispose()
        {
            if (active == this)
                active = null;
        }
    }
}
