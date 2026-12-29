using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal sealed class StepSpec
    {
        public int Frames;
        public JArray Input;
        public bool Autopilot;
        public List<string> Watch;
        public string UntilHook;
        public string UntilOp;
        public JToken UntilValue;
        public bool CaptureEnd;
        public List<int> CaptureFrames = new List<int>();
        public int ImageMaxSize = 640;
        public bool Jpeg = true;
        public bool InlineImage = true;
        public string Camera;
        public string CaptureLabel = "step";
        public double TimeoutS = 25;
        public Action OnDiagnosticPause;
    }

    /// <summary>
    /// Advances a paused play session by N frames with the Debug.Break driver (never wall clock): un-pause, let
    /// PlaytestFrameGate break at the next stop frame (a capture frame or the last one), repeat. Console errors and
    /// warnings of the stepped range are counted from Application.logMessageReceivedThreaded.
    /// </summary>
    internal static class PlaytestStepper
    {
        public static readonly string CaptureDir = Path.Combine(Path.GetDirectoryName(Application.dataPath) ?? ".", "Library", "GamachineCaptures");

        private sealed class Run
        {
            public StepSpec Spec;
            public TaskCompletionSource<JObject> Tcs;
            public string Phase = "pausing";
            public int F0;
            public float TimeBefore;
            public string EditorState;
            public int Target;
            public int SegmentStart;
            public double SegmentStartedAtS;
            public double LastDialogCheckS;
            public HashSet<int> CaptureAt = new HashSet<int>();
            public JArray Captures = new JArray();
            public Stopwatch Clock;
            public int Errors;
            public int Warnings;
            public List<string> FirstErrors = new List<string>();
            public int LastObservedFrame;
            public int MainThreadId;
            public readonly object Lock = new object();
        }

        private static Run s_Run;

        public static bool Running => s_Run != null;

        /// <summary>Parses play_step params (also used for scenario steps). Returns an error or null.</summary>
        public static string Parse(JObject p, out StepSpec spec)
        {
            spec = new StepSpec();
            var framesTok = p["frames"];
            if (framesTok == null) return "'frames' is required (0..3600).";
            if (!int.TryParse(framesTok.ToString(), out spec.Frames) || spec.Frames < 0 || spec.Frames > 3600)
                return $"'frames' must be an integer in 0..3600 (got {framesTok}).";

            if (p["input"] != null && p["input"].Type != JTokenType.Null)
            {
                if (!(p["input"] is JArray inputs)) return "'input' must be a list.";
                foreach (var t in inputs)
                {
                    if (!(t is JObject o)) return "every input entry must be an object.";
                    int rel = o["frame"]?.Value<int?>() ?? 0;
                    if (rel < 0 || rel >= spec.Frames) return $"input frame {rel} is outside 0..{spec.Frames - 1}.";
                }
                spec.Input = inputs;
            }

            spec.Autopilot = p["autopilot"]?.Type == JTokenType.Boolean && p["autopilot"].Value<bool>();

            if (p["watch"] is JArray w) spec.Watch = w.Select(x => x.ToString()).ToList();
            else if (p["watch"] != null && p["watch"].Type != JTokenType.Null) return "'watch' must be a list of hook names.";

            if (p["until"] is JObject until)
            {
                spec.UntilHook = until["hook"]?.ToString();
                spec.UntilOp = until["op"]?.ToString() ?? "==";
                spec.UntilValue = until["value"];
                if (string.IsNullOrEmpty(spec.UntilHook)) return "'until.hook' is required.";
                if (!PlaytestJson.Operators.Contains(spec.UntilOp)) return $"'until.op' must be one of {string.Join(" ", PlaytestJson.Operators)}.";
            }
            else if (p["until"] != null && p["until"].Type != JTokenType.Null) return "'until' must be an object {hook, op, value}.";

            var cap = p["capture"];
            if (cap is JArray frames)
            {
                foreach (var f in frames)
                {
                    int rel = f.Value<int>();
                    if (rel < 0 || rel >= spec.Frames) return $"capture frame {rel} is outside 0..{spec.Frames - 1}.";
                    spec.CaptureFrames.Add(rel);
                }
            }
            else if (cap != null && cap.Type != JTokenType.Null)
            {
                var mode = cap.ToString();
                if (mode == "end") spec.CaptureEnd = true;
                else if (mode != "none") return "'capture' must be \"none\", \"end\" or a list of frames.";
            }

            var parameters = new ToolParams(p);
            var maxSize = parameters.GetRaw("max_size");
            if (maxSize != null) spec.ImageMaxSize = Math.Max(16, Math.Min(1280, maxSize.Value<int>()));
            if (TryReadSeconds(parameters.GetRaw("timeout_seconds"), out var to) && to > 0) spec.TimeoutS = to;
            return null;
        }

        // Numbers are read from the token and strings parsed invariant: ToString()/TryParse are culture-bound ("2.5" is 25 on tr-TR).
        private static bool TryReadSeconds(JToken token, out double seconds)
        {
            seconds = 0;
            if (token == null) return false;
            if (token.Type == JTokenType.Float || token.Type == JTokenType.Integer)
            {
                seconds = token.Value<double>();
                return true;
            }
            return double.TryParse(token.ToString(), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out seconds);
        }

        public static Task<JObject> Start(StepSpec spec)
        {
            var tcs = new TaskCompletionSource<JObject>();
            if (s_Run != null) { tcs.SetResult(Error("a play_step is already running")); return tcs.Task; }
            if (!PlaytestSession.Active || !EditorApplication.isPlaying)
            {
                tcs.SetResult(Error("No active play session in play mode; call play_session start first"));
                return tcs.Task;
            }
            if (EditorApplication.isCompiling)
            {
                tcs.SetResult(Error("Unity is compiling; wait for compilation to finish and retry play_step"));
                return tcs.Task;
            }

            PlaytestHookDiscovery.Ensure();
            var readErr = ReadableError(spec.UntilHook);
            if (readErr == null && spec.Watch != null) readErr = spec.Watch.Select(ReadableError).FirstOrDefault(e => e != null);
            if (readErr != null) { tcs.SetResult(Error(readErr)); return tcs.Task; }

            var dialogTitle = UnityModalDialogProbe.FindOpenDialogTitle();
            if (dialogTitle != null) { tcs.SetResult(Error(DialogBlockedError(dialogTitle))); return tcs.Task; }

            s_Run = new Run
            {
                Spec = spec, Tcs = tcs, Clock = Stopwatch.StartNew(),
                F0 = Time.frameCount, TimeBefore = Time.time, LastObservedFrame = Time.frameCount,
                MainThreadId = System.Threading.Thread.CurrentThread.ManagedThreadId
            };
            if (!EditorApplication.isPaused) EditorApplication.isPaused = true;
            EditorApplication.update += Tick;
            return tcs.Task;
        }

        private static string ReadableError(string hook)
        {
            if (hook == null) return null;
            var kind = GameHooks.KindOf(hook);
            if (kind == null) return GameHooks.UnknownMessage(hook);
            return kind == GameHooks.KindState ? null : GameHooks.NotReadableMessage(hook);
        }

        public static void Abort(string reason)
        {
            if (s_Run != null) Complete("error", reason);
        }

        private static JObject Error(string message)
        {
            var data = new JObject { ["error"] = message };
            RecordProgress(data, Time.frameCount, Time.time);
            return data;
        }

        private static void RecordProgress(JObject data, int frameBefore, float timeBefore)
        {
            data["frame_before"] = frameBefore;
            data["frame"] = Time.frameCount;
            data["frames_stepped"] = Time.frameCount - frameBefore;
            data["time_before"] = PlaytestJson.ToJson(timeBefore);
            data["time"] = PlaytestJson.ToJson(Time.time);
        }

        private static string ObserveEditorState(Run r)
        {
            if (!EditorApplication.isPlaying) return "Unity is outside play mode. Start a play session before retrying.";
            if (EditorApplication.isCompiling) return "Unity is compiling. Wait for compilation to finish before retrying.";
            if (EditorApplication.isPaused && r.Phase == "running" && PlaytestDriver.Armed)
                return "The editor paused while the step was armed. Check the Pause button and debugger before retrying.";
            if (Time.timeScale == 0f) return "Time scale is 0. Check whether the game is paused in a menu.";
            return null;
        }

        private static string DialogBlockedError(string title)
        {
            var titlePart = title.Length > 0 ? $" \"{title}\"" : "";
            return $"Unity is showing a dialog{titlePart} that blocks play mode; no frame can advance until it is closed. Ask the user to close it in Unity, then call play_step again.";
        }

        private static void Begin(Run r)
        {
            r.F0 = Time.frameCount;
            r.TimeBefore = Time.time;
            r.LastObservedFrame = r.F0;
            if (r.Spec.Frames == 0)
            {
                Complete("frames", null);
                return;
            }
            r.Target = r.F0 + r.Spec.Frames;
            if (r.Spec.Input != null)
            {
                foreach (JObject e in r.Spec.Input)
                {
                    int rel = e["frame"]?.Value<int?>() ?? 0;
                    var err = PlaytestInput.Schedule(r.F0 + 1 + rel, e);
                    if (err != null)
                    {
                        PlaytestInput.ClearQueue();
                        Complete(null, "input: " + err);
                        return;
                    }
                }
            }
            foreach (var rel in r.Spec.CaptureFrames) r.CaptureAt.Add(r.F0 + 1 + rel);

            PlaytestDriver.Autopilot = r.Spec.Autopilot;
            PlaytestDriver.ClearErrorFlag();
            PlaytestDriver.ClearAutopilotError();
            Application.logMessageReceivedThreaded += OnLog;
            r.Phase = "running";
            NextSegment(r);
        }

        private static void NextSegment(Run r)
        {
            int now = Time.frameCount;
            int stop = r.Target;
            foreach (var f in r.CaptureAt) if (f > now && f < stop) stop = f;
            r.SegmentStart = now;
            r.SegmentStartedAtS = r.Clock.Elapsed.TotalSeconds;
            PlaytestDriver.Arm(stop, r.Spec.UntilHook, r.Spec.UntilOp, r.Spec.UntilValue);
            PlayModeFocusGuard.BeforeResume();
            EditorApplication.isPaused = false;
        }

        private static void Tick()
        {
            var r = s_Run;
            if (r == null) { EditorApplication.update -= Tick; return; }
            try
            {
                lock (r.Lock) r.LastObservedFrame = Time.frameCount;
                if (!EditorApplication.isPlaying || !PlaytestDriver.Installed || EditorApplication.isCompiling)
                {
                    r.EditorState = ObserveEditorState(r);
                    Complete("error", "The playtest driver cannot advance; resume or restart the play session");
                    return;
                }
                if (r.Clock.Elapsed.TotalSeconds > r.Spec.TimeoutS)
                {
                    r.EditorState = ObserveEditorState(r) ?? (EditorApplication.isPaused
                        ? "The editor was paused when the step hit its time limit."
                        : "The editor was unpaused when the step hit its time limit.");
                    EditorApplication.isPaused = true;
                    var message = $"The step timed out after {r.Spec.TimeoutS:0.#}s at frame {Time.frameCount - r.F0}/{r.Spec.Frames}. Check the editor before retrying, or split very long runs into several play_step calls.";
                    var dialogTitle = UnityModalDialogProbe.FindOpenDialogTitle();
                    if (dialogTitle != null)
                    {
                        var titlePart = dialogTitle.Length > 0 ? $" \"{dialogTitle}\"" : "";
                        message += $" Unity is showing a dialog{titlePart} that blocks play mode; ask the user to close it.";
                    }
                    Complete("error", message);
                    return;
                }
                if (r.Phase == "pausing")
                {
                    if (EditorApplication.isPaused) Begin(r);
                    return;
                }
                double elapsedS = r.Clock.Elapsed.TotalSeconds;
                if (!EditorApplication.isPaused && Time.frameCount <= r.SegmentStart && elapsedS - r.SegmentStartedAtS >= 2.0
                    && elapsedS - r.LastDialogCheckS >= 0.5)
                {
                    r.LastDialogCheckS = elapsedS;
                    var dialogTitle = UnityModalDialogProbe.FindOpenDialogTitle();
                    if (dialogTitle != null)
                    {
                        EditorApplication.isPaused = true;
                        Complete("error", DialogBlockedError(dialogTitle));
                        return;
                    }
                }
                if (!EditorApplication.isPaused || PlaytestDriver.Armed) return;
                if (Time.frameCount <= r.SegmentStart && !PlaytestDriver.UntilHit && !PlaytestDriver.ErrorBreak) return;

                int f = Time.frameCount;
                // Resume the same step target after diagnostic captures. The input queue and held
                // controls belong to the run and must survive a pause inside its first segment.
                r.Spec.OnDiagnosticPause?.Invoke();
                if (r.CaptureAt.Remove(f)) r.Captures.Add(CaptureEntry(r, 0, out _));
                if (PlaytestDriver.ErrorBreak) Complete("error", null);
                else if (PlaytestDriver.UntilHit) Complete("until", null);
                else if (f >= r.Target) Complete("frames", null);
                else NextSegment(r);
            }
            catch (Exception e)
            {
                Complete("error", $"{e.GetType().Name}: {e.Message}");
            }
        }

        private static JObject CaptureEntry(Run r, int inlineSize, out JObject inlineImage)
        {
            inlineImage = null;
            try
            {
                var cam = PlaytestCapture.FindCamera(r.Spec.Camera, out var err);
                if (cam == null) return new JObject { ["frame"] = Time.frameCount, ["error"] = err };
                var o = new JObject();
                var c = CaptureDiagnosis.Capture(cam, CaptureDir, r.Spec.CaptureLabel, inlineSize, r.Spec.Jpeg, o);
                o["frame"] = c.Frame;
                o["path"] = c.Path;
                o["hud_canvases"] = c.HudCanvases;
                if (c.ImageBase64 != null)
                {
                    inlineImage = (JObject)o.DeepClone();
                    inlineImage["width"] = c.ImageWidth;
                    inlineImage["height"] = c.ImageHeight;
                    inlineImage["full_width"] = c.Width;
                    inlineImage["full_height"] = c.Height;
                    inlineImage["image_base64"] = c.ImageBase64;
                    inlineImage["mime"] = c.Mime;
                }
                return o;
            }
            catch (Exception e)
            {
                inlineImage = null;
                return new JObject { ["frame"] = Time.frameCount, ["error"] = e.GetBaseException().Message };
            }
        }

        private static void OnLog(string condition, string stackTrace, LogType type)
        {
            var r = s_Run;
            if (r == null) return;
            lock (r.Lock)
            {
                if (type == LogType.Warning) r.Warnings++;
                else if (type == LogType.Error || type == LogType.Exception || type == LogType.Assert)
                {
                    r.Errors++;
                    if (r.FirstErrors.Count < 3) r.FirstErrors.Add($"{type}: {condition}");
                    PlaytestDriver.NotifyErrorLogged();
                }
            }
        }

        private static void Complete(string stoppedBy, string error)
        {
            var r = s_Run;
            s_Run = null;
            EditorApplication.update -= Tick;
            Application.logMessageReceivedThreaded -= OnLog;
            if (r != null && (stoppedBy == "error" || (r.Spec.Frames > 0 && stoppedBy != "until"
                && Time.frameCount <= r.F0 && Time.time <= r.TimeBefore)))
                r.EditorState ??= ObserveEditorState(r);
            PlaytestDriver.Disarm();
            PlaytestDriver.Autopilot = false;
            if (r == null) return;

            if (stoppedBy == null)
            {
                var failure = new JObject { ["error"] = error };
                RecordProgress(failure, r.F0, r.TimeBefore);
                r.Tcs.TrySetResult(failure);
                return;
            }

            var data = new JObject { ["stopped_by"] = stoppedBy, ["captures"] = r.Captures };
            try
            {
                RecordProgress(data, r.F0, r.TimeBefore);
                if (r.EditorState != null) data["editor_state"] = r.EditorState;
                if (error != null) data["stop_reason"] = error;
                if (PlaytestDriver.AutopilotError != null) data["autopilot_error"] = PlaytestDriver.AutopilotError;
                if (r.Spec.Autopilot && !GameHooks.Exists("autopilot")) data["autopilot_missing"] = true;
                data["state"] = ReadState(r.Spec.Watch);
                lock (r.Lock)
                {
                    data["errors"] = r.Errors;
                    data["warnings"] = r.Warnings;
                    data["first_errors"] = new JArray(r.FirstErrors);
                }
                if (r.Spec.CaptureEnd && EditorApplication.isPlaying)
                {
                    r.Captures.Add(CaptureEntry(r, r.Spec.InlineImage ? r.Spec.ImageMaxSize : 0, out var inlineImage));
                    if (inlineImage != null) data["image"] = inlineImage;
                }
            }
            catch (Exception e)
            {
                data["result_error"] = $"{e.GetType().Name}: {e.Message}";
            }
            r.Tcs.TrySetResult(data);
        }

        public static JObject ReadState(List<string> names)
        {
            var state = new JObject();
            foreach (var n in names ?? GameHooks.StateNames())
                state[n] = GameHooks.TryGet(n, out var v, out var err) ? v : new JObject { ["error"] = err };
            return state;
        }
    }
}
