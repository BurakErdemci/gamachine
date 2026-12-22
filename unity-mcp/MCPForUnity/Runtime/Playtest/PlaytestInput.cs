using System;
using System.Collections.Generic;
using System.Globalization;
using Newtonsoft.Json.Linq;
using UnityEngine;
#if MCP_FOR_UNITY_INPUT_SYSTEM
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.Controls;
using UnityEngine.InputSystem.LowLevel;
#endif

namespace MCPForUnity.Runtime.Playtest
{
    /// <summary>
    /// Generic input path of a playtest session: session-owned virtual Keyboard/Mouse/Gamepad whose events for
    /// frame k are queued in InputSystem.onBeforeUpdate of frame k (Dynamic update), so polling
    /// (wasPressedThisFrame) and callbacks both see them in that frame. Measured in P2: this only reaches the game
    /// with backgroundBehavior = IgnoreFocus and editorInputBehaviorInPlayMode = AllDeviceInputAlwaysGoesToGameView,
    /// and never through the physical keyboard (the Input System disables it when the editor loses focus).
    /// </summary>
    public static class PlaytestInput
    {
        private sealed class Change
        {
            public string Kind;   // key | button | axis
            public string Name;
            public float Value;
        }

        private static readonly SortedDictionary<int, List<Change>> s_Queue = new SortedDictionary<int, List<Change>>();
        private static int s_LastPrologueFrame = -1;
        private static bool s_WarnedUnsupportedAutopilotInput;

        internal static bool MovementHeld
        {
            get
            {
#if MCP_FOR_UNITY_INPUT_SYSTEM
                foreach (var held in s_HeldControls)
                {
                    if (Mathf.Abs(held.Value) < 0.15f) continue;
                    if (held.Key is KeyControl key)
                    {
                        switch (key.keyCode)
                        {
                            case Key.W: case Key.A: case Key.S: case Key.D:
                            case Key.UpArrow: case Key.LeftArrow: case Key.DownArrow: case Key.RightArrow:
                                return true;
                        }
                    }
                    else if (held.Key.device == s_Gamepad)
                    {
                        for (var parent = held.Key.parent; parent != null && parent != s_Gamepad; parent = parent.parent)
                            if (parent == s_Gamepad.leftStick || parent == s_Gamepad.dpad) return true;
                    }
                }
#endif
                return false;
            }
        }

        public const string UnsupportedMessage =
            "The Input System package (com.unity.inputsystem >= 1.1) is not installed, so key/button/axis input " +
            "is unsupported; drive input through the game's input.* hooks instead.";

#if MCP_FOR_UNITY_INPUT_SYSTEM
        public static bool Supported => true;

        private static bool s_SessionActive;
        private static bool s_Subscribed;
        private static InputSettings.BackgroundBehavior s_OrigBackground;
        private static InputSettings.EditorInputBehaviorInPlayMode s_OrigEditorBehavior;
        private static Keyboard s_Keyboard;
        private static Mouse s_Mouse;
        private static Gamepad s_Gamepad;
        private static readonly Dictionary<InputControl<float>, float> s_HeldControls = new Dictionary<InputControl<float>, float>();
        private static readonly HashSet<InputControl<float>> s_PendingReleases = new HashSet<InputControl<float>>();
        private static bool s_WarnedUnsupportedRelease;

        /// <summary>True when frame prologues come from the Input System before-update hook (then the early Update skips).</summary>
        public static bool DrivesPrologue => s_Subscribed && InputSystem.settings.updateMode == InputSettings.UpdateMode.ProcessEventsInDynamicUpdate;

        public static UnityEngine.Object SettingsObject => InputSystem.settings;

        public static JObject BeginSession()
        {
            s_HeldControls.Clear();
            s_PendingReleases.Clear();
            s_WarnedUnsupportedRelease = false;
            var settings = InputSystem.settings;
            if (!s_SessionActive && !LoadOriginals())
            {
                s_OrigBackground = settings.backgroundBehavior;
                s_OrigEditorBehavior = settings.editorInputBehaviorInPlayMode;
                SaveOriginals();
            }
            // Property setters apply the change in memory without dirtying the settings asset.
            settings.backgroundBehavior = InputSettings.BackgroundBehavior.IgnoreFocus;
            settings.editorInputBehaviorInPlayMode = InputSettings.EditorInputBehaviorInPlayMode.AllDeviceInputAlwaysGoesToGameView;
            s_SessionActive = true;
            EnsureKeyboard();
            if (!s_Subscribed)
            {
                InputSystem.onBeforeUpdate += OnBeforeUpdate;
                InputSystem.onAfterUpdate += OnAfterUpdate;
                s_Subscribed = true;
            }
            return new JObject
            {
                ["background_behavior_before"] = s_OrigBackground.ToString(),
                ["editor_input_behavior_before"] = s_OrigEditorBehavior.ToString(),
                ["update_mode"] = settings.updateMode.ToString(),
            };
        }

        public static void EndSession()
        {
            if (s_Subscribed)
            {
                InputSystem.onBeforeUpdate -= OnBeforeUpdate;
                InputSystem.onAfterUpdate -= OnAfterUpdate;
            }
            s_Subscribed = false;
            s_Queue.Clear();
            s_HeldControls.Clear();
            s_PendingReleases.Clear();
            RemoveDevice(ref s_Keyboard);
            RemoveDevice(ref s_Mouse);
            RemoveDevice(ref s_Gamepad);
            RemoveUnreferencedSessionDevices();
            if (s_SessionActive || LoadOriginals())
            {
                var settings = InputSystem.settings;
                settings.backgroundBehavior = s_OrigBackground;
                settings.editorInputBehaviorInPlayMode = s_OrigEditorBehavior;
            }
            ForgetOriginals();
            s_SessionActive = false;
            s_LastPrologueFrame = -1;
        }

        // The originals live in SessionState because a domain reload during a session clears these statics while the
        // changed settings stay in effect: they must be neither lost nor recaptured as new originals.
        private const string OriginalsKey = "MCPForUnity.Playtest.InputOriginals";

        private static bool LoadOriginals()
        {
#if UNITY_EDITOR
            var parts = UnityEditor.SessionState.GetString(OriginalsKey, "").Split('|');
            if (parts.Length == 2
                && Enum.TryParse<InputSettings.BackgroundBehavior>(parts[0], out var background)
                && Enum.TryParse<InputSettings.EditorInputBehaviorInPlayMode>(parts[1], out var editorBehavior))
            {
                s_OrigBackground = background;
                s_OrigEditorBehavior = editorBehavior;
                return true;
            }
#endif
            return false;
        }

        private static void SaveOriginals()
        {
#if UNITY_EDITOR
            UnityEditor.SessionState.SetString(OriginalsKey, $"{s_OrigBackground}|{s_OrigEditorBehavior}");
#endif
        }

        /// <summary>Drops the saved originals of a session that ended without <see cref="EndSession"/>.</summary>
        public static void ForgetOriginals()
        {
#if UNITY_EDITOR
            UnityEditor.SessionState.EraseString(OriginalsKey);
#endif
        }

        private static void RemoveDevice<T>(ref T device) where T : InputDevice
        {
            if (device != null && device.added) InputSystem.RemoveDevice(device);
            device = null;
        }

        /// <summary>Virtual devices added before a domain reload outlive it, but the references to them do not.</summary>
        private static void RemoveUnreferencedSessionDevices()
        {
            var leftovers = new List<InputDevice>();
            foreach (var device in InputSystem.devices)
                if (IsSessionDeviceName(device.name)) leftovers.Add(device);
            foreach (var device in leftovers) InputSystem.RemoveDevice(device);
        }

        private static bool IsSessionDeviceName(string name)
        {
            foreach (var prefix in new[] { "PlaytestKeyboard", "PlaytestMouse", "PlaytestGamepad" })
            {
                if (name == null || !name.StartsWith(prefix, StringComparison.Ordinal)) continue;
                for (int i = prefix.Length; i < name.Length; i++)
                    if (!char.IsDigit(name[i])) return false;
                return true;
            }
            return false;
        }

        private static Keyboard EnsureKeyboard()
        {
            if (s_Keyboard == null || !s_Keyboard.added)
            {
                s_Keyboard = InputSystem.AddDevice<Keyboard>("PlaytestKeyboard");
                s_Keyboard.MakeCurrent();
            }
            return s_Keyboard;
        }

        private static Mouse EnsureMouse()
        {
            if (s_Mouse == null || !s_Mouse.added)
            {
                s_Mouse = InputSystem.AddDevice<Mouse>("PlaytestMouse");
                s_Mouse.MakeCurrent();
            }
            return s_Mouse;
        }

        private static Gamepad EnsureGamepad()
        {
            if (s_Gamepad == null || !s_Gamepad.added)
            {
                s_Gamepad = InputSystem.AddDevice<Gamepad>("PlaytestGamepad");
                s_Gamepad.MakeCurrent();
            }
            return s_Gamepad;
        }

        private static InputControl<float> Resolve(string kind, string name, out string error)
        {
            error = null;
            InputControl control = null;
            switch (kind)
            {
                case "key":
                    if (!Enum.TryParse<Key>(name, true, out var key) || key == Key.None)
                    {
                        error = $"unknown key '{name}' (use Input System Key names, e.g. space, a, leftArrow)";
                        return null;
                    }
                    control = EnsureKeyboard()[key];
                    break;
                case "button":
                    switch (name.ToLowerInvariant())
                    {
                        case "mouse0": control = EnsureMouse().leftButton; break;
                        case "mouse1": control = EnsureMouse().rightButton; break;
                        case "mouse2": control = EnsureMouse().middleButton; break;
                        default: control = EnsureGamepad().TryGetChildControl(name); break;
                    }
                    break;
                case "axis":
                    control = name.StartsWith("mouse/", StringComparison.OrdinalIgnoreCase)
                        ? EnsureMouse().TryGetChildControl(name.Substring(6))
                        : EnsureGamepad().TryGetChildControl(name);
                    break;
            }
            if (control == null)
            {
                error = $"unknown {kind} '{name}'";
                return null;
            }
            if (control is InputControl<float> f) return f;
            error = $"{kind} '{name}' is a {control.valueType.Name} control; address a float component (e.g. leftStick/x)";
            return null;
        }

        private static void OnBeforeUpdate()
        {
            if (InputState.currentUpdateType != InputUpdateType.Dynamic) return;
            FramePrologue();
        }

        private static void OnAfterUpdate()
        {
            // Any update that processes events (Dynamic, Fixed or Manual) has applied the queued releases;
            // clearing only after Dynamic left them pending forever in Fixed update mode.
            var update = InputState.currentUpdateType;
            if (update != InputUpdateType.Editor && update != InputUpdateType.BeforeRender) s_PendingReleases.Clear();
        }

        private static bool TryWriteRelease(InputControl<float> control, InputEventPtr eventPtr)
        {
            try
            {
                control.WriteValueIntoEvent(0f, eventPtr);
                return true;
            }
            catch (Exception ex)
            {
                if (!s_WarnedUnsupportedRelease)
                {
                    s_WarnedUnsupportedRelease = true;
                    Debug.LogWarning($"[Playtest] Skipping unsupported release for '{control.path}' ({control.GetType().Name}): {ex.Message}");
                }
                return false;
            }
        }

        private static void Dispatch(List<Change> changes)
        {
            var byDevice = new Dictionary<InputDevice, List<(InputControl<float> control, float value)>>();
            foreach (var c in changes)
            {
                var control = Resolve(c.Kind, c.Name, out var error);
                if (control == null)
                {
                    Debug.LogError("[Playtest] input: " + error);
                    continue;
                }
                if (!byDevice.TryGetValue(control.device, out var list)) byDevice[control.device] = list = new List<(InputControl<float>, float)>();
                list.Add((control, c.Value));
            }
            // One state event per device, seeded from the device's current state so held controls stay held.
            foreach (var kv in byDevice)
            {
                using (StateEvent.From(kv.Key, out var eventPtr))
                {
                    // Before-update dispatch can run before queued releases have reached the device state.
                    foreach (var control in s_PendingReleases)
                        if (control.device == kv.Key) TryWriteRelease(control, eventPtr);
                    foreach (var (control, value) in kv.Value)
                    {
                        control.WriteValueIntoEvent(value, eventPtr);
                        if (control is ButtonControl || control.device is Gamepad)
                        {
                            if (value == 0f) s_HeldControls.Remove(control);
                            else s_HeldControls[control] = value;
                        }
                    }
                    InputSystem.QueueEvent(eventPtr);
                }
            }
        }
#else
        public static bool Supported => false;
        public static bool DrivesPrologue => false;
        public static UnityEngine.Object SettingsObject => null;
        public static JObject BeginSession() => new JObject { ["input_system"] = false };
        public static void ForgetOriginals() { }
        public static void EndSession()
        {
            s_Queue.Clear();
            s_LastPrologueFrame = -1;
        }
#endif

        public static int PendingCount
        {
            get
            {
                int n = 0;
                foreach (var kv in s_Queue) n += kv.Value.Count;
                return n;
            }
        }

        public static void ClearQueue() => s_Queue.Clear();

        /// <summary>Releases held controls on session-owned devices without ending the session.</summary>
        public static void ReleaseAll()
        {
#if MCP_FOR_UNITY_INPUT_SYSTEM
            var byDevice = new Dictionary<InputDevice, List<InputControl<float>>>();
            foreach (var control in s_HeldControls.Keys)
            {
                if (!control.device.added) continue;
                if (!byDevice.TryGetValue(control.device, out var list)) byDevice[control.device] = list = new List<InputControl<float>>();
                list.Add(control);
            }
            foreach (var kv in byDevice)
            {
                using (StateEvent.From(kv.Key, out var eventPtr))
                {
                    bool written = false;
                    foreach (var control in s_PendingReleases)
                        if (control.device == kv.Key) written |= TryWriteRelease(control, eventPtr);
                    foreach (var control in kv.Value)
                    {
                        if (!TryWriteRelease(control, eventPtr)) continue;
                        s_PendingReleases.Add(control);
                        written = true;
                    }
                    if (written) InputSystem.QueueEvent(eventPtr);
                }
            }
            s_HeldControls.Clear();
#endif
        }

        /// <summary>
        /// Schedules one input entry ({key|button|axis, do: press|release|tap, value?}) for absolute frame
        /// <paramref name="frame"/>; tap = press at frame, release at frame + 1. Returns an error or null.
        /// </summary>
        public static string Schedule(int frame, JObject entry)
        {
            if (entry == null) return "input entry must be an object";
            string kind = entry["key"] != null ? "key" : entry["button"] != null ? "button" : entry["axis"] != null ? "axis" : null;
            if (kind == null) return "input entry needs one of key, button, axis";
            string name = entry[kind]?.ToString();
            if (string.IsNullOrEmpty(name)) return $"input entry has an empty {kind}";
            string op = entry["do"]?.ToString()?.ToLowerInvariant() ?? "tap";
            if (op != "press" && op != "release" && op != "tap") return $"input do must be press, release or tap (got '{op}')";
            float value = 1f;
            if (entry["value"] != null && entry["value"].Type != JTokenType.Null)
            {
                // JValue.ToString() formats with the current culture ("161,2237" on a Turkish OS),
                // so numeric tokens are read directly and only strings go through the invariant parse.
                var v = entry["value"];
                if (v.Type == JTokenType.Float || v.Type == JTokenType.Integer) value = v.Value<float>();
                else if (!float.TryParse(v.ToString(), NumberStyles.Float, CultureInfo.InvariantCulture, out value))
                    return $"input value '{entry["value"]}' is not a number";
            }
#if MCP_FOR_UNITY_INPUT_SYSTEM
            if (Resolve(kind, name, out var error) == null) return error;
#else
            return UnsupportedMessage;
#endif
#pragma warning disable CS0162 // unreachable without the Input System
            if (op == "press" || op == "tap") Enqueue(frame, new Change { Kind = kind, Name = name, Value = value });
            if (op == "release") Enqueue(frame, new Change { Kind = kind, Name = name, Value = 0f });
            if (op == "tap") Enqueue(frame + 1, new Change { Kind = kind, Name = name, Value = 0f });
            return null;
#pragma warning restore CS0162
        }

        private static void Enqueue(int frame, Change c)
        {
            if (!s_Queue.TryGetValue(frame, out var list)) s_Queue[frame] = list = new List<Change>();
            list.Add(c);
        }

        /// <summary>Per-frame hook: autopilot first, then this frame's queued input (stale frames are flushed too).</summary>
        internal static void FramePrologue()
        {
            int frame = Time.frameCount;
            if (frame == s_LastPrologueFrame) return;
            s_LastPrologueFrame = frame;

            var auto = PlaytestDriver.RunAutopilot();
            if (auto != null)
            {
                foreach (var item in auto)
                {
                    var err = Schedule(frame, item as JObject);
                    if (err != null && !(err == UnsupportedMessage && s_WarnedUnsupportedAutopilotInput))
                    {
                        if (err == UnsupportedMessage) s_WarnedUnsupportedAutopilotInput = true;
                        Debug.LogError("[Playtest] autopilot input: " + err);
                    }
                }
            }

            if (s_Queue.Count == 0) return;
            var due = new List<Change>();
            var done = new List<int>();
            foreach (var kv in s_Queue)
            {
                if (kv.Key > frame) break;
                due.AddRange(kv.Value);
                done.Add(kv.Key);
            }
            foreach (var f in done) s_Queue.Remove(f);
#if MCP_FOR_UNITY_INPUT_SYSTEM
            if (due.Count > 0) Dispatch(due);
#endif
        }
    }
}
