using MCPForUnity.Editor.Helpers;
using NUnit.Framework;
using UnityEngine;

namespace MCPForUnityTests.EditMode.Helpers
{
    public class PlayModeFocusGuardTests
    {
        private const string Game = "UnityEditor.GameView/0";
        private const string Other = "UnityEditor.DeviceSimulation.SimulatorWindow/0";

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
