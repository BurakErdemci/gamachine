using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Runtime.Helpers;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEditorInternal;
using UnityEngine;
using UnityEngine.SceneManagement;
using Object = UnityEngine.Object;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal sealed class SceneVisitSaveGuard : AssetModificationProcessor, IDisposable
    {
        private const string SettingsFolder = "ProjectSettings";
        private const string TagManagerPath = "ProjectSettings/TagManager.asset";
        private static SceneVisitSaveGuard active;
        private string target;
        private bool savingTarget;
        private HashSet<int> initiallyDirty;
        private HashSet<string> initiallyDirtyPaths;
        private Dictionary<string, byte[]> originalSettings;
        private readonly HashSet<string> changedSettings = new(StringComparer.Ordinal);
        private Object tagManager;
        private string originalTags;
        private readonly Dictionary<string, HashSet<Object>> dirtyAssets = new(StringComparer.Ordinal);
        internal readonly HashSet<string> RefusedPaths = new(StringComparer.Ordinal);

        internal static SceneVisitSaveGuard Begin(string target)
        {
            if (active != null)
                throw new InvalidOperationException("A scene visit is already guarding saves.");

            var guard = new SceneVisitSaveGuard { target = target };
            guard.tagManager = AssetDatabase.LoadAllAssetsAtPath(TagManagerPath).FirstOrDefault();
            guard.originalTags = guard.tagManager != null ? EditorJsonUtility.ToJson(guard.tagManager) : null;
            guard.initiallyDirty = new HashSet<int>();
            guard.initiallyDirtyPaths = new HashSet<string>(StringComparer.Ordinal);
            foreach (var obj in DirtyPersistentObjects())
            {
                guard.initiallyDirty.Add(obj.GetInstanceIDCompat());
                guard.initiallyDirtyPaths.Add(AssetDatabase.GetAssetPath(obj));
            }
            guard.originalSettings = SettingsFiles().ToDictionary(path => path, File.ReadAllBytes, StringComparer.Ordinal);
            return active = guard;
        }

        internal static void Refuse(string path) => active?.RefusedPaths.Add(path);

        private static IEnumerable<Object> DirtyPersistentObjects() =>
            UnityEngine.Resources.FindObjectsOfTypeAll<Object>().Where(obj => obj != null && EditorUtility.IsDirty(obj) && EditorUtility.IsPersistent(obj));

        private static IEnumerable<string> SettingsFiles() =>
            Directory.EnumerateFiles(SettingsFolder, "*.asset").Select(path => path.Replace('\\', '/'));

        private bool IsTarget(string path) => string.Equals(path, target, Application.platform == RuntimePlatform.WindowsEditor
            ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);

        private static bool IsBuiltInResource(string path) => path is
            "Library/unity editor resources" or "Library/unity default resources" or "Resources/unity_builtin_extra";

        internal void DetectChanges()
        {
            foreach (var obj in DirtyPersistentObjects())
            {
                if (initiallyDirty.Contains(obj.GetInstanceIDCompat()))
                    continue;

                string path = AssetDatabase.GetAssetPath(obj);
                if (string.IsNullOrEmpty(path) && obj == tagManager)
                    path = TagManagerPath;
                // Unity also dirties pathless per-user objects when scenes and selection change.
                if (string.IsNullOrEmpty(path) || IsTarget(path) || IsBuiltInResource(path))
                    continue;

                if (!dirtyAssets.TryGetValue(path, out var objects))
                    dirtyAssets[path] = objects = new HashSet<Object>();
                objects.Add(obj);
                RefusedPaths.Add(path);
            }

            foreach (string path in originalSettings.Keys.Union(SettingsFiles(), StringComparer.Ordinal))
            {
                if (!originalSettings.TryGetValue(path, out byte[] previous) ||
                    !File.Exists(path) || !File.ReadAllBytes(path).SequenceEqual(previous))
                {
                    changedSettings.Add(path);
                    RefusedPaths.Add(path);
                }
            }
        }

        internal bool SaveTarget(Scene scene)
        {
            savingTarget = true;
            try
            {
                return EditorSceneManager.SaveScene(scene);
            }
            finally
            {
                savingTarget = false;
            }
        }

        internal void RestoreOutsideChanges()
        {
            foreach (string path in changedSettings)
            {
                if (originalSettings.TryGetValue(path, out byte[] original))
                    SceneVisitStore.WriteAtomic(path, original);
                else
                    File.Delete(path);
            }

            if (tagManager != null && (changedSettings.Contains(TagManagerPath) || dirtyAssets.ContainsKey(TagManagerPath)))
            {
                EditorJsonUtility.FromJsonOverwrite(originalTags, tagManager);
                if (!initiallyDirty.Contains(tagManager.GetInstanceIDCompat()))
                    EditorUtility.ClearDirty(tagManager);
            }

            foreach (var entry in dirtyAssets)
            {
                string path = entry.Key;
                if (path == TagManagerPath)
                    continue;

                if (path.StartsWith("ProjectSettings/", StringComparison.Ordinal))
                {
                    RestoreSerializedObjects(path, entry.Value);
                    continue;
                }

                AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceUpdate | ImportAssetOptions.ForceSynchronousImport);
                bool unloaded = false;
                foreach (var obj in entry.Value)
                {
                    if (obj == null || !EditorUtility.IsDirty(obj) || obj is GameObject || obj is Component)
                        continue;
                    UnityEngine.Resources.UnloadAsset(obj);
                    unloaded = true;
                }
                if (unloaded)
                    AssetDatabase.LoadMainAssetAtPath(path);
            }
        }

        private static void RestoreSerializedObjects(string path, HashSet<Object> objects)
        {
            var originals = InternalEditorUtility.LoadSerializedFileAndForget(path);
            try
            {
                foreach (var obj in objects)
                {
                    if (obj == null)
                        continue;
                    var original = originals.FirstOrDefault(candidate => candidate != null && candidate.GetType() == obj.GetType());
                    if (original == null)
                        continue;
                    EditorUtility.CopySerialized(original, obj);
                    EditorUtility.ClearDirty(obj);
                }
            }
            finally
            {
                foreach (var original in originals)
                {
                    if (original != null && !EditorUtility.IsPersistent(original))
                        Object.DestroyImmediate(original);
                }
            }
        }

        private static string[] OnWillSaveAssets(string[] paths)
        {
            if (active == null)
                return paths;

            var allowed = new List<string>();
            foreach (string path in paths)
            {
                if (active.IsTarget(path))
                    allowed.Add(path);
                // Saving the target also offers Unity's pre-existing dirty assets.
                else if (!IsBuiltInResource(path) && (!active.savingTarget || !active.initiallyDirtyPaths.Contains(path)))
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
