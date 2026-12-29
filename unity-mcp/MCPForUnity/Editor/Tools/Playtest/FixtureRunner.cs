using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnity.Editor.Tools.Playtest
{
    [InitializeOnLoad]
    internal static class FixtureRunner
    {
        private const string Key = "MCPForUnity.Playtest.Fixtures";
        private const int MaxCases = 10;
        private const double RunSeconds = 60;

        // These settings can survive a domain reload. Store vector components because
        // Unity's Vector.normalized property would recurse under Json.NET.
        internal sealed class RuntimeSettings
        {
            public float scale, fixedDt, captureDt;
            public bool background;
            public float gravityX, gravityY, gravityZ, gravity2DX, gravity2DY;

            internal static RuntimeSettings Capture()
            {
                var gravity = UnityEngine.Physics.gravity;
                var gravity2D = Physics2D.gravity;
                return new RuntimeSettings
                {
                    scale = Time.timeScale, fixedDt = Time.fixedDeltaTime, captureDt = Time.captureDeltaTime,
                    background = Application.runInBackground,
                    gravityX = gravity.x, gravityY = gravity.y, gravityZ = gravity.z,
                    gravity2DX = gravity2D.x, gravity2DY = gravity2D.y
                };
            }

            internal void Restore()
            {
                if (Time.timeScale != scale) Time.timeScale = scale;
                if (Time.fixedDeltaTime != fixedDt) Time.fixedDeltaTime = fixedDt;
                if (Time.captureDeltaTime != captureDt) Time.captureDeltaTime = captureDt;
                if (Application.runInBackground != background) Application.runInBackground = background;
                var gravity = new Vector3(gravityX, gravityY, gravityZ);
                var gravity2D = new Vector2(gravity2DX, gravity2DY);
                if (!UnityEngine.Physics.gravity.Equals(gravity)) UnityEngine.Physics.gravity = gravity;
                if (!Physics2D.gravity.Equals(gravity2D)) Physics2D.gravity = gravity2D;
            }
        }

        internal sealed class Job
        {
            public string id = Guid.NewGuid().ToString("N"), original, phase;
            public string error;
            public bool ownsScene;
            public double started, deadline, elapsed;
            public string[] paths, reasons;
            public JObject[] results;
            public List<int[]> queue = new List<int[]>();
            public int[] current;
            public RuntimeSettings settings;

            // Index is the identity. A helper can submit the same path more than once.
            public void Schedule()
            {
                settings = RuntimeSettings.Capture();
                var together = new List<int>();
                for (int i = 0; i < paths.Length; i++)
                {
                    if (results[i] != null) continue;
                    if (reasons[i] == null) together.Add(i);
                    else queue.Add(new[] { i });
                }
                if (together.Count > 0) queue.Insert(0, together.ToArray());
            }

            public bool RetryAlone(string failure)
            {
                if (current.Length < 2 || failure == null) return false;
                // A shared log or stall has no trustworthy owner. Discard all verdicts.
                foreach (int i in current)
                {
                    reasons[i] = failure;
                    queue.Add(new[] { i });
                }
                return true;
            }
        }

        private static Job job;
        private static readonly List<PlaytestCase> Cases = new List<PlaytestCase>();
        private static string playError;
        private static double Now => EditorApplication.timeSinceStartup;
        internal static bool Running => job != null && job.phase != "done";

        static FixtureRunner()
        {
            var saved = SessionState.GetString(Key, "");
            if (saved.Length > 0) job = JsonConvert.DeserializeObject<Job>(saved);
            EditorApplication.update += Tick;
            EditorApplication.playModeStateChanged += Changed;
        }

        private static void Save() => SessionState.SetString(Key, JsonConvert.SerializeObject(job));

        internal static void ClearFinished()
        {
            if (Running) return;
            SessionState.EraseString(Key);
            job = null;
        }

        internal static string Start(JObject p)
        {
            if (Running || PlaytestRunner.Running || PlaytestRun.Running || PlaytestSession.Busy ||
                PlaytestSession.Active || EditorApplication.isPlayingOrWillChangePlaymode ||
                EditorApplication.isCompiling || EditorApplication.isUpdating)
                return "Wait for a quiet editor in edit mode before starting fixtures.";
            if (EditorSettings.enterPlayModeOptionsEnabled && EditorSettings.enterPlayModeOptions != EnterPlayModeOptions.None)
                return "Enable both scene and domain reload for isolated fixture runs.";
            var scene = SceneManager.GetActiveScene();
            if (SceneManager.sceneCount != 1 || scene.isDirty || string.IsNullOrEmpty(scene.path) ||
                EditorSceneManager.playModeStartScene != null || PrefabStageUtility.GetCurrentPrefabStage() != null)
                return "Open one saved, clean scene, close Prefab Mode and clear any Play Mode Start Scene.";
            if (!(p["fixtures"] is JArray list) || list.Count < 1 || list.Count > MaxCases ||
                p["sequential"] != null && p["sequential"].Type != JTokenType.Boolean ||
                p["path"] != null || p["glob"] != null || p["seed_override"] != null)
                return "Use 1..10 fixture prefab paths and optional sequential boolean only.";

            var plan = new Job { original = scene.path, phase = "ready", started = Now,
                paths = new string[list.Count], reasons = new string[list.Count], results = new JObject[list.Count] };
            if (Guid.TryParseExact(p.Value<string>("job_id"), "N", out var requestId)) plan.id = requestId.ToString("N");
            for (int i = 0; i < list.Count; i++)
            {
                var path = list[i].ToString();
                if (list[i].Type != JTokenType.String || !path.StartsWith("Assets/", StringComparison.Ordinal) ||
                    !path.EndsWith(".prefab", StringComparison.Ordinal) || path.Contains("\\") ||
                    path.Split('/').Any(part => part == "" || part == "." || part == "..") ||
                    PlaytestRunner.ConfineToAssets(Path.GetDirectoryName(Application.dataPath), path, out _) == null)
                    return $"Invalid fixture {i}. Use a project-relative Assets/...prefab path.";
                plan.paths[i] = path;
                var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(path);
                var driver = prefab ? prefab.GetComponent<PlaytestCase>() : null;
                if (!driver || !driver.enabled || !prefab.activeSelf || prefab.GetComponentsInChildren<PlaytestCase>(true).Length != 1)
                {
                    plan.results[i] = Result(i, path, "invalid", false, "Expected one enabled PlaytestCase on the active prefab root.");
                    continue;
                }
                plan.reasons[i] = p.Value<bool>("sequential") ? "Sequential requested" : FixtureRules.SoloReason(prefab);
            }
            plan.Schedule();
            job = plan;
            Save();
            return null;
        }

        internal static JObject Status()
        {
            if (job == null) return null;
            int done = job.results.Count(r => r != null);
            var d = new JObject { ["job_id"] = job.id, ["status"] = Running ? "running" : "done",
                ["done"] = done, ["total"] = job.paths.Length, ["phase"] = job.phase,
                ["current"] = string.Join(", ", (job.current ?? Array.Empty<int>()).Select(i => job.paths[i])) };
            if (!Running)
            {
                d["seconds"] = job.elapsed;
                if (job.error != null) d["error"] = job.error;
                d["results"] = new JArray(job.results);
                d["passed"] = job.results.Count(r => r.Value<bool>("passed"));
                d["failed"] = done - d.Value<int>("passed");
            }
            return d;
        }

        private static JObject Result(int index, string path, string mode, bool passed, string message) =>
            new JObject { ["index"] = index, ["scenario"] = path, ["mode"] = mode, ["passed"] = passed,
                ["message"] = message.Length > 1024 ? message.Substring(0, 1024) : message };

        private static void Tick()
        {
            if (!Running) return;
            try
            {
                if (job.phase == "ready")
                {
                    if (EditorApplication.isPlayingOrWillChangePlaymode || EditorApplication.isCompiling ||
                        SceneManager.sceneCount != 1 || SceneManager.GetActiveScene().isDirty)
                    {
                        Finish("Editor changed during fixture batch.");
                        return;
                    }
                    if (job.queue.Count == 0) { Finish(null); return; }
                    if (!job.ownsScene && SceneManager.GetActiveScene().path == job.original)
                    {
                        EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                        job.ownsScene = true;
                    }
                    if (!job.ownsScene || SceneManager.GetActiveScene().path != "" || SceneManager.GetActiveScene().rootCount != 0)
                    {
                        Finish("Unexpected scene change.");
                        return;
                    }
                    job.current = job.queue[0];
                    job.queue.RemoveAt(0);
                    Cases.Clear();
                    job.phase = "enter";
                    job.deadline = Now + RunSeconds;
                    Save();
                    PlayModeFocusGuard.BeforePlay();
                    EditorApplication.EnterPlaymode();
                    return;
                }
                if (job.phase == "play")
                {
                    // A domain reload can race the EnteredEditMode subscription.
                    if (!EditorApplication.isPlaying)
                    {
                        if (!EditorApplication.isPlayingOrWillChangePlaymode || Now > job.deadline)
                            Finish("Play interrupted.");
                        return;
                    }
                    if (playError != null || Cases.Count != job.current.Length || Cases.Any(c => !c) ||
                        job.current.Length > 1 && (Time.timeScale != 1 || SceneManager.sceneCount != Cases.Count + 1))
                        Exit(playError ?? "Fixture isolation lost or driver destroyed.");
                    else if (Cases.All(c => c.Done)) Exit(null);
                    else if (Now > job.deadline) Exit("Real-time limit exceeded.");
                    return;
                }
                if (Now <= job.deadline) return;
                if (job.phase == "enter") Exit("Play mode entry timed out.");
                else if (!EditorApplication.isPlayingOrWillChangePlaymode) CompleteExit();
                else
                {
                    EditorApplication.ExitPlaymode();
                    Finish("Play mode exit timed out.");
                }
            }
            catch (Exception ex)
            {
                if (job.phase == "play") Exit(ex.Message);
                else Finish(ex.Message);
            }
        }

        private static void Changed(PlayModeStateChange change)
        {
            if (!Running) return;
            if (change == PlayModeStateChange.EnteredEditMode)
            {
                if (job.phase != "exit") { Finish("Play interrupted."); return; }
                CompleteExit();
            }
            if (change != PlayModeStateChange.EnteredPlayMode || job.phase != "enter") return;
            job.phase = "play";
            job.deadline = Now + RunSeconds;
            Save();
            playError = null;
            Application.logMessageReceived += OnLog;
            bool local = job.current.Length > 1;
            try
            {
                foreach (int i in job.current)
                {
                    var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(job.paths[i]);
                    if (!prefab) throw new InvalidOperationException("Fixture disappeared.");
                    var parent = new GameObject("Fixture root").transform;
                    if (local)
                    {
                        var reason = FixtureRules.SoloReason(prefab);
                        if (reason != null) throw new InvalidOperationException(reason);
                        var scene = SceneManager.CreateScene("Fixture_" + i,
                            new CreateSceneParameters(LocalPhysicsMode.Physics3D | LocalPhysicsMode.Physics2D));
                        SceneManager.MoveGameObjectToScene(parent.gameObject, scene);
                    }
                    var driver = UnityEngine.Object.Instantiate(prefab, parent).GetComponent<PlaytestCase>();
                    if (driver.gameObject.scene != parent.gameObject.scene)
                        throw new InvalidOperationException("Wrong physics scene.");
                    driver.BeginCase(local);
                    Cases.Add(driver);
                }
            }
            catch (Exception ex) { playError = ex.Message; }
        }

        private static void OnLog(string message, string stack, LogType type)
        {
            if (type == LogType.Error || type == LogType.Assert || type == LogType.Exception)
                playError ??= message;
        }

        private static void Exit(string error)
        {
            Application.logMessageReceived -= OnLog;
            bool shared = job.current.Length > 1;
            bool retry = job.RetryAlone(error);
            for (int k = 0; !retry && k < job.current.Length; k++)
            {
                int i = job.current[k];
                var c = k < Cases.Count ? Cases[k] : null;
                var result = Result(i, job.paths[i], shared ? "parallel" : "solo",
                    error == null && c && c.Done && c.Passed, error ?? c?.Message ?? "Missing result");
                result["steps"] = c ? c.Steps : 0;
                if (job.reasons[i] != null) result["solo_reason"] = job.reasons[i];
                job.results[i] = result;
            }
            job.phase = "exit";
            job.deadline = Now + RunSeconds;
            Save();
            if (EditorApplication.isPlayingOrWillChangePlaymode) EditorApplication.ExitPlaymode();
            else CompleteExit();
        }

        private static void CompleteExit()
        {
            // OnDisable and OnDestroy may have changed the settings again on exit.
            job.settings?.Restore();
            job.phase = "ready";
            job.current = null;
            Save();
        }

        private static void Finish(string error)
        {
            Application.logMessageReceived -= OnLog;
            job.settings?.Restore();
            job.phase = "done";
            job.error = error;
            job.elapsed = Now - job.started;
            for (int i = 0; i < job.paths.Length; i++)
                job.results[i] ??= Result(i, job.paths[i], "aborted", false, error ?? "Missing result");
            Save();
            var scene = SceneManager.GetActiveScene();
            if (!job.ownsScene) return;
            if (!EditorApplication.isPlayingOrWillChangePlaymode && SceneManager.sceneCount == 1 &&
                !scene.isDirty && scene.path == "" && scene.rootCount == 0)
            {
                try
                {
                    EditorSceneManager.OpenScene(job.original, OpenSceneMode.Single);
                    return;
                }
                catch (Exception e) { job.error = e.Message; }
            }
            job.error = $"Could not restore {job.original}. {job.error}";
            Save();
        }
    }
}
