using System;
using System.IO;
using System.Linq;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal sealed class SceneVisitJournal
    {
        internal static string JournalPath => Path.Combine(SceneVisitStore.Folder, "scene-visit.json");
        private static string BackupPath => Path.Combine(SceneVisitStore.Folder, "scene-visit-backup.unity");
        internal static bool Pending => File.Exists(JournalPath);

        public string RequestId;
        public string Hash;
        public string Target;
        public SceneSetup[] Setup;
        public string[] Selected;
        public string ActiveSelection;

        internal static SceneVisitJournal Capture(string id, string hash, string target, byte[] original)
        {
            var journal = new SceneVisitJournal
            {
                RequestId = id,
                Hash = hash,
                Target = target,
                Setup = EditorSceneManager.GetSceneManagerSetup(),
                Selected = Selection.objects.Select(obj => GlobalObjectId.GetGlobalObjectIdSlow(obj).ToString()).ToArray(),
                ActiveSelection = Selection.activeObject != null
                    ? GlobalObjectId.GetGlobalObjectIdSlow(Selection.activeObject).ToString() : null
            };

            SceneVisitStore.WriteAtomic(BackupPath, original);
            SceneVisitStore.WriteAtomic(JournalPath, Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(journal)));
            return journal;
        }

        internal static string[] UnsavedScenes() =>
            Enumerable.Range(0, SceneManager.sceneCount).Select(SceneManager.GetSceneAt)
                .Where(scene => scene.isDirty || (string.IsNullOrEmpty(scene.path) && scene.rootCount != 0))
                .Select(scene => string.IsNullOrEmpty(scene.path) ? "Untitled" : scene.path).ToArray();

        internal void RollBack()
        {
            if (!SceneVisitPolicy.TryGetSceneFile(Target, out string file))
                throw new IOException($"Cannot restore scene bytes at '{Target}'.");

            byte[] original = File.ReadAllBytes(BackupPath);
            if (File.Exists(file) && original.SequenceEqual(File.ReadAllBytes(file)))
                return;

            SceneVisitStore.WriteAtomic(file, original);
            AssetDatabase.ImportAsset(Target, ImportAssetOptions.ForceSynchronousImport);
        }

        internal void Restore()
        {
            var blank = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            var named = Setup.Where(scene => !string.IsNullOrEmpty(scene.path)).ToArray();
            if (named.Any(scene => scene.isLoaded))
            {
                EditorSceneManager.RestoreSceneManagerSetup(named);
                blank = default;
            }
            else
            {
                foreach (var scene in named)
                    EditorSceneManager.OpenScene(scene.path, OpenSceneMode.AdditiveWithoutLoading);
            }

            for (int i = 0; i < Setup.Length; i++)
            {
                if (!string.IsNullOrEmpty(Setup[i].path))
                    continue;

                if (!blank.IsValid())
                    blank = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Additive);
                if (i == 0 && SceneManager.GetSceneAt(0) != blank)
                    EditorSceneManager.MoveSceneBefore(blank, SceneManager.GetSceneAt(0));
                else if (i != 0 && SceneManager.GetSceneAt(i - 1) != blank)
                    EditorSceneManager.MoveSceneAfter(blank, SceneManager.GetSceneAt(i - 1));
                if (Setup[i].isActive)
                    SceneManager.SetActiveScene(blank);
                blank = default;
            }

            var selected = (Selected ?? Array.Empty<string>()).Select(ResolveSelection).Where(obj => obj != null).ToArray();
            var active = ResolveSelection(ActiveSelection);
            Selection.objects = selected;
            if (active != null && Selection.activeObject != active)
                Selection.activeObject = active;
        }

        private static UnityEngine.Object ResolveSelection(string text) =>
            !string.IsNullOrEmpty(text) && GlobalObjectId.TryParse(text, out var id)
                ? GlobalObjectId.GlobalObjectIdentifierToObjectSlow(id)
                : null;

        internal static void Clear()
        {
            File.Delete(JournalPath);
            File.Delete(BackupPath);
        }

        [InitializeOnLoadMethod]
        private static void ScheduleRecovery()
        {
            if (Pending)
                EditorApplication.update += RecoverWhenReady;
        }

        private static void RecoverWhenReady()
        {
            try
            {
                if (TryRecover())
                    EditorApplication.update -= RecoverWhenReady;
            }
            catch (Exception ex)
            {
                EditorApplication.update -= RecoverWhenReady;
                Debug.LogError($"Scene visit recovery failed: {ex}");
            }
        }

        internal static bool TryRecover()
        {
            if (!Pending)
                return true;
            if (EditorApplication.isPlayingOrWillChangePlaymode || EditorApplication.isCompiling ||
                EditorApplication.isUpdating || PrefabStageUtility.GetCurrentPrefabStage() != null || UnsavedScenes().Length != 0)
                return false;

            var journal = JsonConvert.DeserializeObject<SceneVisitJournal>(File.ReadAllText(JournalPath));
            var previous = SceneVisitStore.Find(journal.RequestId);
            var reply = previous?["reply"] as JObject;
            bool saved = (bool?)reply?["data"]?["saved"] == true;
            if (!saved)
                journal.RollBack();

            journal.Restore();
            if (reply == null || !saved)
            {
                reply = SceneVisitCommand.Reply(false, "Scene visit was interrupted.", new JObject
                {
                    ["requestId"] = journal.RequestId,
                    ["target"] = journal.Target,
                    ["kind"] = "interrupted",
                    ["saved"] = false,
                    ["restored"] = true,
                    ["replayed"] = false
                });
                SceneVisitStore.Put(journal.RequestId, journal.Hash, reply);
            }
            Clear();
            return true;
        }
    }
}
