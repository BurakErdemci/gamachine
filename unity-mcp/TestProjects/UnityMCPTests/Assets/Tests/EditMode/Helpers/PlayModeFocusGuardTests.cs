using MCPForUnity.Editor.Helpers;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;

namespace MCPForUnityTests.EditMode.Helpers
{
    public class PlayModeFocusGuardTests
    {
        private const string Game = "UnityEditor.GameView/0";
        private const string Other = "UnityEditor.DeviceSimulation.SimulatorWindow/0";

        [Test]
        public void InactivePlayProtectsGameViewUntilEditMode()
        {
            var type = typeof(EditorWindow).Assembly.GetType("UnityEditor.GameView", true);
            var mode = type.GetProperty("enterPlayModeBehavior",
                System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public |
                System.Reflection.BindingFlags.NonPublic);
            var view = ScriptableObject.CreateInstance(type);
            try
            {
                mode.SetValue(view, System.Enum.Parse(mode.PropertyType, "PlayFocused"));
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.ExitingEditMode, active: false);
                Assert.AreEqual("PlayUnfocused", mode.GetValue(view).ToString());
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredPlayMode, active: false);
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.ExitingPlayMode, active: false);
                Assert.AreEqual("PlayUnfocused", mode.GetValue(view).ToString());
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredEditMode, active: false);
                Assert.AreEqual("PlayFocused", mode.GetValue(view).ToString());
            }
            finally
            {
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredEditMode, active: false);
                Object.DestroyImmediate(view);
            }
        }

        [TestCase(true)]
        [TestCase(false)]
        public void MissingRunFinishedRestoresBackgroundAndLeavesNextManualPlayAlone(bool original)
        {
            bool previous = Application.runInBackground;
            try
            {
                Application.runInBackground = original;
                PlayModeFocusGuard.SetTestRun(true);
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredPlayMode, active: false);
                Assert.IsTrue(Application.runInBackground);
                Application.runInBackground = !original;
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.ExitingPlayMode, active: false);
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredEditMode, active: false);
                Assert.AreEqual(original, Application.runInBackground);

                Application.runInBackground = false;
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.ExitingEditMode, active: true);
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredPlayMode, active: true);
                Assert.IsFalse(Application.runInBackground);
            }
            finally
            {
                PlayModeFocusGuard.OnStateChanged(PlayModeStateChange.EnteredEditMode, active: true);
                Application.runInBackground = previous;
            }
        }

        [Test]
        public void ReloadPreservesEachViewsFirstSettingAcrossSteps()
        {
            var backup = new PlayModeFocusGuard.Backup();
            Assert.IsTrue(backup.Remember(10, Game, "PlayFocused"));
            Assert.IsTrue(backup.Remember(20, Other, "PlayMaximized"));
            Assert.IsFalse(backup.Remember(30, "Game/1", "PlayUnfocused"));

            var loaded = JsonUtility.FromJson<PlayModeFocusGuard.Backup>(JsonUtility.ToJson(backup));
            Assert.IsFalse(loaded.Remember(10, Game, "PlayUnfocused"));
            Assert.AreEqual("PlayFocused", loaded.Original(10, Game, "PlayUnfocused", false));
            Assert.AreEqual("PlayMaximized", loaded.Original(20, Other, "PlayUnfocused", false));
            Assert.IsNull(loaded.Original(30, "Game/1", "PlayUnfocused", false));
            Assert.IsNull(loaded.Original(40, Game, "PlayUnfocused", false));
        }

        [Test]
        public void UserChangeWinsEvenWhenFollowedByAnotherStep()
        {
            var backup = new PlayModeFocusGuard.Backup();
            backup.Remember(10, Game, "PlayFocused");
            Assert.IsNull(backup.Original(10, Game, "PlayMaximized", false));
            backup.Remember(10, Game, "PlayMaximized");
            Assert.AreEqual("PlayMaximized", backup.Original(10, Game, "PlayUnfocused", false));
        }

        [Test]
        public void RestartUsesLayoutSlotsInsteadOfRecycledNativeIds()
        {
            var backup = new PlayModeFocusGuard.Backup();
            backup.Remember(10, Game, "PlayMaximized");
            var loaded = JsonUtility.FromJson<PlayModeFocusGuard.Backup>(JsonUtility.ToJson(backup));
            Assert.AreEqual("PlayMaximized", loaded.Original(99, Game, "PlayUnfocused", true));
            Assert.IsNull(loaded.Original(10, Other, "PlayUnfocused", true));
            Assert.IsNull(loaded.Original(99, Game, "PlayFocused", true));
        }
    }
}
