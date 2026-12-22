using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using MCPForUnity.Editor.Services;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnity.Editor.Tools.SceneVisits
{
    [McpForUnityTool("scene_visit", AutoRegister = false)]
    public static class SceneVisitCommand
    {
        private static readonly Regex RequestIdPattern = new(@"\A[A-Za-z0-9_-]{8,64}\z", RegexOptions.Compiled);
        private static string runningId;

        public static object HandleCommand(JObject parameters)
        {
            string id = parameters?["requestId"]?.Type == JTokenType.String ? (string)parameters["requestId"] : null;
            if (id == null || !RequestIdPattern.IsMatch(id))
                return Refuse(id, "bad_request", "A valid requestId is required.");

            string action = parameters["action"]?.Type == JTokenType.String ? (string)parameters["action"] : null;
            try
            {
                if (action == "status")
                    return Status(id);

                string hash = SceneVisitStore.HashRequest(parameters);
                var entry = SceneVisitStore.Find(id);
                if (entry != null)
                {
                    if ((string)entry["hash"] != hash)
                        return Refuse(id, "id_reused", "This requestId was already used with different content.");
                    var replay = (JObject)entry["reply"];
                    replay["data"]["replayed"] = true;
                    return replay;
                }

                if (runningId != null || SceneVisitJournal.Pending || EditorApplication.isPlayingOrWillChangePlaymode ||
                    EditorApplication.isCompiling || EditorApplication.isUpdating || TestRunStatus.IsRunning ||
                    FixtureRunner.Running || PlaytestRunner.Running || PlaytestSession.Busy || PlaytestSession.Active ||
                    PlaytestStepper.Running || PlaytestRun.Running)
                    return Refuse(id, "busy", "The editor is busy.");

                if (PrefabStageUtility.GetCurrentPrefabStage() != null)
                    return Refuse(id, "prefab_stage", "Close the prefab stage before visiting a scene.");

                string target = parameters["target"]?.Type == JTokenType.String ? (string)parameters["target"] : null;
                if (!SceneVisitPolicy.TryGetSceneFile(target, out string file))
                    return Refuse(id, "bad_target", "Target must be an unlinked .unity path under Assets/.");

                switch (action)
                {
                    case "edit":
                        return Edit(parameters, id, hash, target, file);
                    case "copy":
                    case "publish":
                    case "discard":
                        runningId = id;
                        try
                        {
                            return SceneVisitCopies.Run(action, parameters, id, hash, target, file);
                        }
                        finally
                        {
                            runningId = null;
                        }
                    default:
                        return Refuse(id, "bad_request", "Unknown scene visit action.");
                }
            }
            catch (Exception ex)
            {
                return Refuse(id, "exception", ex.Message);
            }
        }

        private static JObject Status(string id)
        {
            var reply = SceneVisitStore.Find(id)?["reply"];
            var data = new JObject
            {
                ["requestId"] = id,
                ["status"] = runningId == id ? "running" : reply != null ? "finished" : "unknown"
            };
            if (reply != null)
                data["reply"] = reply;
            return Reply(true, "Scene visit status.", data);
        }

        internal static JObject Refuse(string id, string kind, string message, JObject details = null)
        {
            var data = details ?? new JObject();
            data["requestId"] = id;
            data["kind"] = kind;
            data["saved"] = false;
            data["replayed"] = false;
            return Reply(false, message, data);
        }

        internal static JObject Reply(bool success, string message, JObject data)
        {
            var reply = new JObject { ["success"] = success, ["message"] = message, ["data"] = data };
            if (!success)
                reply["error"] = (string)data["kind"];
            return reply;
        }

        internal static JObject Unsaved(string id, string[] scenes) =>
            Refuse(id, "user_unsaved", "Save the open scenes before visiting.",
                new JObject { ["scenes"] = new JArray(scenes) });

        private static JObject Edit(JObject parameters, string id, string hash, string target, string file)
        {
            var dirty = SceneVisitJournal.UnsavedScenes();
            if (dirty.Length != 0)
                return Unsaved(id, dirty);
            if (!File.Exists(file) || AssetDatabase.LoadAssetAtPath<SceneAsset>(target) == null)
                return Refuse(id, "not_found", "Target scene does not exist.");

            JToken requestedSteps = parameters["steps"];
            var steps = requestedSteps as JArray ?? new JArray();
            if ((requestedSteps != null && requestedSteps is not JArray) || steps.Count > 60)
                return Refuse(id, "bad_step", "Provide at most 60 steps.",
                    new JObject { ["index"] = steps.Count > 60 ? 60 : 0 });

            for (int i = 0; i < steps.Count; i++)
            {
                string reason = SceneVisitPolicy.CheckStep(steps[i]);
                if (reason != null)
                    return Refuse(id, "bad_step", reason, new JObject { ["index"] = i });
            }

            bool capture = (bool?)parameters["capture"] ?? true;
            int maxResolution = Math.Max(1, Math.Min(4096, (int?)parameters["maxResolution"] ?? 640));
            runningId = id;
            try
            {
                return Visit(id, hash, target, file, steps, capture, maxResolution);
            }
            finally
            {
                runningId = null;
            }
        }

        private static JObject Visit(string id, string hash, string target, string file, JArray steps, bool capture, int maxResolution)
        {
            var timer = Stopwatch.StartNew();
            var data = new JObject
            {
                ["requestId"] = id,
                ["target"] = target,
                ["saved"] = false,
                ["steps"] = new JArray(),
                ["hierarchy"] = new JObject { ["roots"] = 0, ["objects"] = 0 },
                ["console"] = new JArray(),
                ["restored"] = false,
                ["replayed"] = false
            };

            using var guard = SceneVisitSaveGuard.Begin(target);
            var journal = SceneVisitJournal.Capture(id, hash, target, File.ReadAllBytes(file));
            var errors = (JArray)data["console"];
            void RecordError(string message, string stack, LogType type)
            {
                if (errors.Count < 10 && (type == LogType.Error || type == LogType.Exception || type == LogType.Assert))
                    errors.Add(new JObject { ["type"] = type.ToString(), ["message"] = message, ["stackTrace"] = stack });
            }

            string kind = null;
            string problem = null;
            bool checkedForOutsideChanges = false;
            Application.logMessageReceived += RecordError;
            try
            {
                var scene = EditorSceneManager.OpenScene(target, OpenSceneMode.Single);
                if (!scene.IsValid() || !scene.isLoaded)
                    throw new IOException("Target scene did not open.");

                var pending = CommandStepRunner.RunAsync(steps, failFast: true,
                    beforeInvoke: (tool, args) => SceneVisitPolicy.CheckResolvedStep(scene, tool, args),
                    outsideSave: () => guard.RefusedPaths.Count != 0, requireCompleted: true);
                if (!pending.IsCompleted)
                    throw new InvalidOperationException("The scene visit step runner did not finish synchronously.");
                var run = pending.GetAwaiter().GetResult();
                data["steps"] = JArray.FromObject(run.Results);
                guard.DetectChanges();
                checkedForOutsideChanges = true;
                if (run.FailureCount != 0)
                {
                    kind = "step_failed";
                    problem = "A scene visit step failed.";
                }
                else if (guard.RefusedPaths.Count == 0)
                {
                    var count = Count(scene);
                    data["hierarchy"] = JObject.FromObject(new { roots = count.Roots, objects = count.Objects });
                    checkedForOutsideChanges = false;
                    bool saved = guard.SaveTarget(scene);
                    guard.DetectChanges();
                    checkedForOutsideChanges = true;
                    if (!saved)
                    {
                        kind = "save_failed";
                        problem = "The target scene could not be saved.";
                    }
                    else if (guard.RefusedPaths.Count == 0)
                    {
                        scene = EditorSceneManager.OpenScene(target, OpenSceneMode.Single);
                        if (!scene.IsValid() || !scene.isLoaded || Count(scene) != count)
                        {
                            kind = "save_mismatch";
                            problem = "The saved scene did not reopen with the same object counts.";
                        }
                        else if (capture)
                        {
                            try
                            {
                                foreach (var field in ManageScene.CaptureVisitImage(scene, maxResolution))
                                    data[field.Key] = field.Value == null ? JValue.CreateNull() : JToken.FromObject(field.Value);
                            }
                            catch (Exception ex)
                            {
                                data["capture_error"] = ex.GetBaseException().Message;
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                kind = "exception";
                problem = ex.Message;
            }
            finally
            {
                try
                {
                    try
                    {
                        if (!checkedForOutsideChanges)
                            guard.DetectChanges();
                        if (guard.RefusedPaths.Count != 0)
                            kind = "outside_target";
                        if (kind != null)
                            journal.RollBack();
                    }
                    finally
                    {
                        try
                        {
                            guard.RestoreOutsideChanges();
                        }
                        finally
                        {
                            journal.Restore();
                        }
                    }
                    data["restored"] = true;
                }
                catch (Exception ex)
                {
                    kind = "restore_failed";
                    problem = ex.Message;
                }
                finally
                {
                    Application.logMessageReceived -= RecordError;
                }
            }

            if (guard.RefusedPaths.Count != 0)
            {
                if (kind == null)
                {
                    journal.RollBack();
                    journal.Restore();
                }
                if (kind == "restore_failed")
                    data["restoreError"] = problem;
                kind = "outside_target";
                problem = "A scene visit step touched an object or file outside the target scene.";
                data["paths"] = new JArray(guard.RefusedPaths.OrderBy(path => path, StringComparer.Ordinal));
            }

            data["durationMs"] = timer.Elapsed.TotalMilliseconds;
            if (kind != null)
                data["kind"] = kind;
            data["saved"] = kind == null;

            var reply = Reply(kind == null, problem ?? "Scene visit completed.", data);
            if ((bool)data["restored"])
            {
                try
                {
                    SceneVisitStore.Put(id, hash, reply);
                }
                catch
                {
                    if (kind == null)
                    {
                        try
                        {
                            journal.RollBack();
                        }
                        finally
                        {
                            journal.Restore();
                        }
                    }
                    SceneVisitJournal.Clear();
                    throw;
                }
                SceneVisitJournal.Clear();
            }
            return reply;
        }

        private static (int Roots, int Objects) Count(Scene scene)
        {
            var roots = scene.GetRootGameObjects();
            return (roots.Length, roots.Sum(root => root.GetComponentsInChildren<Transform>(true).Length));
        }
    }
}
