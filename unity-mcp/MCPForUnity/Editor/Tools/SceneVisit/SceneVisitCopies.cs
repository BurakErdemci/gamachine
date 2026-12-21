using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    internal static class SceneVisitCopies
    {
        private sealed class CopyInfo
        {
            public string Source;
            public string SourceGuid;
            public string Hash;
        }

        internal static JObject Run(string action, JObject parameters, string id, string hash, string target, string file)
        {
            if (action == "copy")
                return Copy(parameters, id, hash, target, file);

            string guid = AssetDatabase.AssetPathToGUID(target);
            string record = RecordFolder(guid);
            if (!File.Exists(file) || string.IsNullOrEmpty(guid) || !File.Exists(Path.Combine(record, "info.json")))
                return SceneVisitCommand.Refuse(id, "not_found", "Target has no scene copy record.");

            if (EditorSceneManager.GetSceneManagerSetup().Any(scene =>
                    string.Equals(scene.path, target, StringComparison.OrdinalIgnoreCase)))
                return SceneVisitCommand.Refuse(id, "open_in_editor", $"Close the scene copy '{target}' before running {action}.");

            var dirty = SceneVisitJournal.UnsavedScenes();
            if ((action == "publish" && dirty.Length != 0) || dirty.Contains(target))
                return SceneVisitCommand.Unsaved(id, dirty);

            if (action == "discard")
            {
                if (!AssetDatabase.DeleteAsset(target))
                    return SceneVisitCommand.Refuse(id, "discard_failed", "Could not delete the scene copy.");

                Directory.Delete(record, recursive: true);
                return Complete(id, hash, target, null, action, saved: false);
            }

            var info = JsonConvert.DeserializeObject<CopyInfo>(File.ReadAllText(Path.Combine(record, "info.json")));
            string source = AssetDatabase.GUIDToAssetPath(info.SourceGuid);
            if (!SceneVisitPolicy.TryGetSceneFile(source, out string sourceFile) || !File.Exists(sourceFile) ||
                string.Equals(source, target, StringComparison.OrdinalIgnoreCase))
                return SceneVisitCommand.Refuse(id, "not_found", "Scene copy source could not be found.");

            return Publish(id, hash, target, file, record, info, source, sourceFile);
        }

        private static JObject Copy(JObject parameters, string id, string hash, string target, string file)
        {
            if (File.Exists(file) || Directory.Exists(file) || AssetDatabase.LoadMainAssetAtPath(target) != null)
                return SceneVisitCommand.Refuse(id, "bad_target", "Scene copy target already exists.");

            string source = parameters["source"]?.Type == JTokenType.String ? (string)parameters["source"] : null;
            if (!SceneVisitPolicy.TryGetSceneFile(source, out string sourceFile))
                return SceneVisitCommand.Refuse(id, "bad_target", "Source must be an unlinked .unity path under Assets/.");
            if (!File.Exists(sourceFile) || AssetDatabase.LoadAssetAtPath<SceneAsset>(source) == null)
                return SceneVisitCommand.Refuse(id, "not_found", "Source scene does not exist.");
            if (SceneVisitJournal.UnsavedScenes().Any(path => string.Equals(path, source, StringComparison.OrdinalIgnoreCase)))
                return SceneVisitCommand.Unsaved(id, new[] { source });

            byte[] original = File.ReadAllBytes(sourceFile);
            if (!AssetDatabase.CopyAsset(source, target))
                return SceneVisitCommand.Refuse(id, "copy_failed", "AssetDatabase failed to copy the scene.");

            string guid = AssetDatabase.AssetPathToGUID(target);
            string record = RecordFolder(guid);
            try
            {
                if (string.IsNullOrEmpty(guid))
                    throw new IOException("The scene copy has no GUID.");
                SceneVisitStore.WriteAtomic(Path.Combine(record, "base.unity"), original);
                var info = new CopyInfo { Source = source, SourceGuid = AssetDatabase.AssetPathToGUID(source), Hash = SceneVisitStore.Hash(original) };
                SceneVisitStore.WriteAtomic(Path.Combine(record, "info.json"), Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(info)));
                return Complete(id, hash, target, source, "copy", saved: true);
            }
            catch
            {
                if (AssetDatabase.DeleteAsset(target) && !string.IsNullOrEmpty(guid) && Directory.Exists(record))
                    Directory.Delete(record, recursive: true);
                throw;
            }
        }

        private static JObject Publish(string id, string hash, string target, string file, string record, CopyInfo info, string source, string sourceFile)
        {
            string baseFile = Path.Combine(record, "base.unity");
            byte[] before = File.ReadAllBytes(sourceFile);
            byte[] mergeBase = File.ReadAllBytes(baseFile);
            if (SceneVisitStore.Hash(mergeBase) != info.Hash)
                return SceneVisitCommand.Refuse(id, "conflict", "The recorded merge base no longer matches its hash.");

            byte[] published = before.SequenceEqual(mergeBase)
                ? File.ReadAllBytes(file)
                : Merge(record, baseFile, file, sourceFile);
            if (published == null)
                return SceneVisitCommand.Refuse(id, "conflict", "UnityYAMLMerge could not merge both scene versions.");

            const string backupDirectory = "Library/Gamachine/scene-backups";
            string timestamp = DateTime.UtcNow.ToString("yyyyMMddTHHmmssfffffffZ", CultureInfo.InvariantCulture);
            string backup = $"{backupDirectory}/{info.SourceGuid}-{timestamp}.unity";
            var journal = SceneVisitJournal.Capture(id, hash, source, before);
            JObject result;
            try
            {
                SceneVisitStore.WriteAtomic(sourceFile, published);
                AssetDatabase.ImportAsset(source, ImportAssetOptions.ForceSynchronousImport);
                var scene = EditorSceneManager.OpenScene(source, OpenSceneMode.Single);
                if (!scene.IsValid() || !scene.isLoaded)
                    throw new IOException("The merged scene did not load.");
                journal.Restore();
                SceneVisitStore.WriteAtomic(backup, before);
                // A crash from here on keeps the published source, so the copy may go only after this is stored.
                result = Complete(id, hash, target, source, "publish", saved: true, backup: backup);
            }
            catch (Exception ex)
            {
                journal.RollBack();
                journal.Restore();
                SceneVisitJournal.Clear();
                return SceneVisitCommand.Refuse(id, "broken_merge", ex.Message);
            }

            SceneVisitJournal.Clear();
            if (!AssetDatabase.DeleteAsset(target))
            {
                result["message"] = "Scene published, but its copy could not be deleted. Discard the copy.";
                return result;
            }

            Directory.Delete(record, recursive: true);
            PruneBackups(backupDirectory);
            return result;
        }

        private static void PruneBackups(string directory)
        {
            try
            {
                var backups = Directory.EnumerateFiles(directory, "*.unity")
                    .Select(path => (Path: path, Name: Path.GetFileNameWithoutExtension(path)))
                    .Where(file => file.Name.Length > 33 && file.Name[32] == '-' &&
                        Guid.TryParseExact(file.Name.Substring(0, 32), "N", out _))
                    .OrderByDescending(file => file.Name.Substring(33), StringComparer.Ordinal)
                    .ThenByDescending(file => file.Name, StringComparer.Ordinal)
                    .Skip(10).ToArray();

                foreach (var file in backups)
                    File.Delete(file.Path);
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException)
            {
                UnityEngine.Debug.LogWarning($"Could not prune scene backups: {ex.Message}");
            }
        }

        private static byte[] Merge(string record, string baseFile, string theirs, string mine)
        {
            string exe = Path.Combine(EditorApplication.applicationContentsPath, "Tools",
                Application.platform == RuntimePlatform.WindowsEditor ? "UnityYAMLMerge.exe" : "UnityYAMLMerge");
            if (!File.Exists(exe))
                return null;

            string output = Path.Combine(record, "merge-" + Guid.NewGuid().ToString("N") + ".unity");
            try
            {
                var start = new ProcessStartInfo(exe)
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WorkingDirectory = record,
                    Arguments = "merge -h -p --force " +
                        string.Join(" ", new[] { baseFile, theirs, mine, output }.Select(path => "\"" + path + "\""))
                };
                using var process = Process.Start(start);
                if (process == null)
                    return null;
                if (!process.WaitForExit(20000))
                {
                    process.Kill();
                    process.WaitForExit();
                    return null;
                }
                return process.ExitCode == 0 && File.Exists(output) ? File.ReadAllBytes(output) : null;
            }
            finally
            {
                if (File.Exists(output))
                    File.Delete(output);
            }
        }

        private static string RecordFolder(string guid) => Path.Combine(SceneVisitStore.Folder, "scene-copies", guid);

        private static JObject Complete(string id, string hash, string target, string source, string action, bool saved, string backup = null)
        {
            var data = new JObject
            {
                ["requestId"] = id,
                ["target"] = target,
                ["saved"] = saved,
                ["restored"] = true,
                ["replayed"] = false
            };
            if (source != null)
                data["source"] = source;
            if (backup != null)
                data["backup"] = backup;
            var reply = SceneVisitCommand.Reply(true, $"Scene {action} completed.", data);
            SceneVisitStore.Put(id, hash, reply);
            return reply;
        }
    }
}
