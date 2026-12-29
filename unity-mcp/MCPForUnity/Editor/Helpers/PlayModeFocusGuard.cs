using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using UnityEditor;
using UnityEngine;

namespace MCPForUnity.Editor.Helpers
{
    [InitializeOnLoad]
    internal static class PlayModeFocusGuard
    {
        private const string Unfocused = "PlayUnfocused";
        private const string Marker = "Library/MCPPlayModeFocus.json";
        private const string Session = "MCPForUnity.PlayModeFocus";
        private const string Tests = Session + ".Tests";
        private const string Background = Session + ".Background";
        private static readonly Type GameView = typeof(EditorWindow).Assembly.GetType("UnityEditor.GameView");
        private static readonly Type PlayView = typeof(EditorWindow).Assembly.GetType("UnityEditor.PlayModeView") ?? GameView;
        private static Backup backup;

        [Serializable]
        internal sealed class Backup
        {
            [Serializable]
            public sealed class Entry
            {
                public int id;
                public string slot;
                public string mode;
            }

            public List<Entry> entries = new List<Entry>();

            public bool Remember(int id, string slot, string mode)
            {
                if (mode == Unfocused) return false;
                // A new choice between steps becomes the new value to restore.
                entries.RemoveAll(e => e.id == id);
                entries.Add(new Entry { id = id, slot = slot, mode = mode });
                return true;
            }

            public string Original(int id, string slot, string current, bool restarted)
            {
                if (current != Unfocused) return null;
                // Native window identities survive a reload, but not an editor restart.
                return entries.Find(e => restarted ? e.slot == slot : e.id == id)?.mode;
            }
        }

        static PlayModeFocusGuard()
        {
            if (Application.platform != RuntimePlatform.WindowsEditor || Application.isBatchMode) return;
            EditorApplication.playModeStateChanged += OnStateChanged;
            // Unity can save the guarded layout before quitting. Leave the marker
            // intact until edit mode or the first update of the next editor.
            EditorApplication.update += Recover;
        }

        private static void Recover()
        {
            EditorApplication.update -= Recover;
            try
            {
                if (backup != null || !File.Exists(Marker)) return;
                string json = File.ReadAllText(Marker);
                if (string.IsNullOrEmpty(json)) return;
                backup = JsonUtility.FromJson<Backup>(json);
                if (!SessionState.GetBool(Session, false)) Restore();
                else WatchStart();
            }
            catch (Exception ex) { Report(ex); }
        }

        private static void OnStateChanged(PlayModeStateChange state)
        {
            if (state == PlayModeStateChange.EnteredEditMode) Restore();
            if (state == PlayModeStateChange.ExitingEditMode)
            {
                bool test = SessionState.GetBool(Tests, false);
                if (test || !UnityEditorInternal.InternalEditorUtility.isApplicationActive)
                    Protect(test);
            }
            if (state == PlayModeStateChange.EnteredPlayMode && SessionState.GetBool(Tests, false))
            {
                SessionState.SetBool(Background, Application.runInBackground);
                Application.runInBackground = true;
            }
            if (state == PlayModeStateChange.ExitingPlayMode) RestoreBackground();
        }

        // TestRunnerApi can wait several editor updates before requesting Play.
        internal static void SetTestRun(bool running)
        {
            if (Application.platform != RuntimePlatform.WindowsEditor || Application.isBatchMode) return;
            SessionState.SetBool(Tests, running);
            if (!running) RestoreBackground();
        }

        private static void RestoreBackground()
        {
            if (!SessionState.GetBool(Background, true)) Application.runInBackground = false;
            SessionState.EraseBool(Background);
        }

        internal static void ShowGameView()
        {
            if (GameView == null) throw new TypeLoadException("UnityEditor.GameView");
            var window = EditorWindow.GetWindow(GameView, false, null, false);
            window.ShowTab();
            window.Repaint();
        }

        internal static void BeforePlay() => Protect(true);
        internal static void BeforeResume() => Protect(false);

        private static void Protect(bool showTab)
        {
            if (Application.platform != RuntimePlatform.WindowsEditor || Application.isBatchMode) return;
            try
            {
                if (backup == null) Recover();
                if (showTab) ShowGameView();
                else if (GameView != null && UnityEngine.Resources.FindObjectsOfTypeAll(GameView).Length == 0)
                    EditorWindow.GetWindow(GameView, false, null, false);

                VisitViews((view, slot, property, current) =>
                {
                    backup ??= new Backup();
                    if (!backup.Remember(view.GetHashCode(), slot, current)) return;
                    // Persist before changing the layout, even if the editor never exits cleanly.
                    File.WriteAllText(Marker, JsonUtility.ToJson(backup));
                    SessionState.SetBool(Session, true);
                    property.SetValue(view, Enum.Parse(property.PropertyType, Unfocused));
                });
            }
            catch (Exception ex) { Report(ex); }
            finally
            {
                if (!EditorApplication.isPlaying) WatchStart();
            }
        }

        // A cancelled transition need not emit EnteredEditMode. In an inactive
        // editor delayCall may also be deferred until the next window repaint.
        private static void WatchStart()
        {
            EditorApplication.update -= CheckForFailedStart;
            EditorApplication.update += CheckForFailedStart;
        }

        private static void CheckForFailedStart()
        {
            if (!EditorApplication.isPlaying && EditorApplication.isPlayingOrWillChangePlaymode) return;
            EditorApplication.update -= CheckForFailedStart;
            if (!EditorApplication.isPlaying) Restore();
        }

        private static void Restore()
        {
            if (backup == null) return;
            try
            {
                bool restarted = !SessionState.GetBool(Session, false);
                VisitViews((view, slot, property, current) =>
                {
                    string original = backup.Original(view.GetHashCode(), slot, current, restarted);
                    if (original != null) property.SetValue(view, Enum.Parse(property.PropertyType, original));
                });
                if (backup.entries.Count > 0) File.WriteAllText(Marker, string.Empty);
                SessionState.EraseBool(Session);
                backup = null;
            }
            catch (Exception ex) { Report(ex); }
        }

        private static void VisitViews(Action<EditorWindow, string, PropertyInfo, string> visit)
        {
            if (PlayView == null) throw new TypeLoadException("UnityEditor.PlayModeView");
            var views = UnityEngine.Resources.FindObjectsOfTypeAll(PlayView).OfType<EditorWindow>()
                .OrderBy(v => v.position.x).ThenBy(v => v.position.y);
            foreach (var group in views.GroupBy(v => v.GetType()))
            {
                var property = group.Key.GetProperty("enterPlayModeBehavior",
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
                if (property == null || !property.CanRead || !property.CanWrite ||
                    !property.PropertyType.IsEnum || !Enum.IsDefined(property.PropertyType, Unfocused))
                {
                    Report(new MissingMemberException(group.Key.Name, "enterPlayModeBehavior"));
                    continue;
                }
                int index = 0;
                foreach (var view in group)
                {
                    string slot = group.Key.FullName + "/" + index++;
                    try { visit(view, slot, property, property.GetValue(view).ToString()); }
                    catch (Exception ex) { Report(ex); }
                }
            }
        }

        private static void Report(Exception ex)
        {
            if (SessionState.GetBool(Session + ".Reported", false)) return;
            SessionState.SetBool(Session + ".Reported", true);
            McpLog.Debug($"[PlayModeFocusGuard] {ex.Message}");
        }
    }
}
