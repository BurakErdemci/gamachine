using System;
using System.Reflection;
using MCPForUnity.Editor.Tools.Playtest;
using MCPForUnity.Runtime.Playtest;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class PlaytestSessionTests
    {
        private const string SessionKey = "MCPForUnity.Playtest.Session";
        private const BindingFlags Private = BindingFlags.NonPublic | BindingFlags.Static;

        private FieldInfo _stateField;
        private object _savedState;
        private string _savedJson;
        private float _captureDt;
        private float _fixedDt;
        private bool _runInBackground;

        [SetUp]
        public void SetUp()
        {
            _stateField = typeof(PlaytestSession).GetField("s", Private);
            _savedState = _stateField.GetValue(null);
            _savedJson = SessionState.GetString(SessionKey, "");
            _captureDt = Time.captureDeltaTime;
            _fixedDt = Time.fixedDeltaTime;
            _runInBackground = Application.runInBackground;
        }

        [TearDown]
        public void TearDown()
        {
            Time.captureDeltaTime = _captureDt;
            Time.fixedDeltaTime = _fixedDt;
            Application.runInBackground = _runInBackground;
            _stateField.SetValue(null, _savedState);
            SessionState.SetString(SessionKey, _savedJson);
        }

        private object NewState(params (string field, object value)[] values)
        {
            var state = Activator.CreateInstance(_savedState.GetType());
            foreach (var (field, value) in values) state.GetType().GetField(field).SetValue(state, value);
            _stateField.SetValue(null, state);
            return state;
        }

        [TestCase(true)]
        [TestCase(false)]
        public void Stop_RestoresAdditiveScenesAcrossReload(bool explicitStop)
        {
            var previous = EditorSceneManager.GetSceneManagerSetup();
            string folder = "PlaySetup-" + Guid.NewGuid().ToString("N");
            AssetDatabase.CreateFolder("Assets", folder);
            string Save(string name, NewSceneMode mode)
            {
                var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, mode);
                string path = $"Assets/{folder}/{name}.unity";
                Assert.IsTrue(EditorSceneManager.SaveScene(scene, path));
                return path;
            }

            try
            {
                NewState();
                string target = Save("Target", NewSceneMode.Single);
                string first = Save("First", NewSceneMode.Single);
                string second = Save("Second", NewSceneMode.Additive);
                SceneManager.SetActiveScene(SceneManager.GetSceneByPath(second));
                Assert.IsNull(PlaytestSession.BeginStart(target, 1, 0.02f, true, 60, true));
                Assert.AreEqual(target, SceneManager.GetActiveScene().path);
                var state = JsonUtility.FromJson(SessionState.GetString(SessionKey, ""), _savedState.GetType());
                _stateField.SetValue(null, state);
                state.GetType().GetField("op").SetValue(state, "");
                if (explicitStop)
                {
                    Assert.IsNull(PlaytestSession.BeginStop());
                    state.GetType().GetField("phase").SetValue(state, "exit_requested");
                    typeof(PlaytestSession).GetMethod("TickStop", Private).Invoke(null, null);
                }
                else
                {
                    typeof(PlaytestSession).GetMethod("OnPlayModeChanged", Private)
                        .Invoke(null, new object[] { PlayModeStateChange.EnteredEditMode });
                }
                var setup = EditorSceneManager.GetSceneManagerSetup();
                Assert.AreEqual(2, setup.Length);
                Assert.AreEqual(first, setup[0].path);
                Assert.AreEqual(second, setup[1].path);
                Assert.IsTrue(setup[0].isLoaded && setup[1].isLoaded && setup[1].isActive);
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                if (Array.Exists(previous, item => item.isLoaded && !string.IsNullOrEmpty(item.path)))
                    EditorSceneManager.RestoreSceneManagerSetup(previous);
                AssetDatabase.DeleteAsset("Assets/" + folder);
            }
        }

        [Test]
        public void FailedStop_ReportsOnceAndNextSessionRestoresItsOwnScene()
        {
            var previous = EditorSceneManager.GetSceneManagerSetup();
            string folder = "PlayRestore-" + Guid.NewGuid().ToString("N");
            AssetDatabase.CreateFolder("Assets", folder);
            string target = $"Assets/{folder}/Target.unity";
            string next = $"Assets/{folder}/Next.unity";

            void StopInEditMode()
            {
                var state = _stateField.GetValue(null);
                state.GetType().GetField("op").SetValue(state, "");
                Assert.IsNull(PlaytestSession.BeginStop());
                state.GetType().GetField("phase").SetValue(state, "exit_requested");
                typeof(PlaytestSession).GetMethod("Tick", Private).Invoke(null, null);
            }

            try
            {
                NewState();
                var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                Assert.IsTrue(EditorSceneManager.SaveScene(scene, target));
                scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                Assert.IsTrue(EditorSceneManager.SaveScene(scene, $"Assets/{folder}/First.unity"));
                Assert.IsNull(PlaytestSession.BeginStart(target, 1, 0.02f, true, 60, true));
                Assert.IsTrue(EditorSceneManager.MarkSceneDirty(SceneManager.GetActiveScene()));
                StopInEditMode();
                Assert.IsTrue(PlaytestSession.TakeOutcome(out _, out var failed, out var message));
                Assert.IsTrue(failed);
                StringAssert.Contains("unsaved changes", message);
                Assert.IsFalse(PlaytestSession.TakeOutcome(out _, out _, out _));
                Assert.AreEqual(target, SceneManager.GetActiveScene().path);

                Assert.IsTrue(EditorSceneManager.SaveScene(SceneManager.GetActiveScene(), next));
                EditorSceneManager.OpenScene(next, OpenSceneMode.Single);
                var saved = JsonUtility.FromJson(SessionState.GetString(SessionKey, ""), _savedState.GetType());
                _stateField.SetValue(null, saved);
                Assert.AreEqual("", saved.GetType().GetField("restoreSetup").GetValue(saved));
                Assert.IsNull(PlaytestSession.BeginStart(target, 1, 0.02f, true, 60, true));
                Assert.AreEqual(target, SceneManager.GetActiveScene().path);
                StopInEditMode();
                Assert.IsTrue(PlaytestSession.TakeOutcome(out _, out failed, out message));
                Assert.IsFalse(failed, message);
                Assert.AreEqual(next, SceneManager.GetActiveScene().path);
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                if (Array.Exists(previous, item => item.isLoaded && !string.IsNullOrEmpty(item.path)))
                    EditorSceneManager.RestoreSceneManagerSetup(previous);
                AssetDatabase.DeleteAsset("Assets/" + folder);
            }
        }

        [Test]
        public void FailedStart_RestoresRuntimeSettings()
        {
            var state = NewState(
                ("op", PlaytestSession.OpStart), ("phase", "apply"), ("timeout", 60.0),
                ("opStarted", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0),
                ("active", true), ("origCaptureDt", _captureDt), ("origFixedDt", _fixedDt),
                ("origRunInBackground", _runInBackground));
            Time.captureDeltaTime = 1f / 30f;
            Time.fixedDeltaTime = 1f / 30f;
            Application.runInBackground = !_runInBackground;

            typeof(PlaytestSession).GetMethod("Fail", Private).Invoke(null, new object[] { "level.restart failed: boom" });

            Assert.AreEqual(_captureDt, Time.captureDeltaTime, 1e-6f);
            Assert.AreEqual(_fixedDt, Time.fixedDeltaTime, 1e-6f);
            Assert.AreEqual(_runInBackground, Application.runInBackground);
            Assert.IsFalse((bool)state.GetType().GetField("active").GetValue(state));
            Assert.IsFalse(PlaytestSession.Busy);
            Assert.IsTrue(PlaytestSession.TakeOutcome(out _, out var isError, out var message));
            Assert.IsTrue(isError);
            StringAssert.Contains("level.restart failed", message);
        }

        [Test]
        public void StaleSessionInEditMode_RestoresRuntimeAndInputOriginals()
        {
            var state = NewState(
                ("active", true), ("origCaptureDt", _captureDt), ("origFixedDt", _fixedDt),
                ("origRunInBackground", _runInBackground));
            Time.captureDeltaTime = 1f / 30f;
            Time.fixedDeltaTime = 1f / 30f;
            Application.runInBackground = !_runInBackground;

            object settings = null;
            PropertyInfo background = null, editorBehavior = null;
            object background0 = null, editorBehavior0 = null;
            if (PlaytestInput.Supported)
            {
                settings = PlaytestInput.SettingsObject;
                background = settings.GetType().GetProperty("backgroundBehavior");
                editorBehavior = settings.GetType().GetProperty("editorInputBehaviorInPlayMode");
                background0 = background.GetValue(settings);
                editorBehavior0 = editorBehavior.GetValue(settings);
                PlaytestInput.BeginSession();
                // A domain reload clears PlaytestInput's statics; only the SessionState originals remain.
                typeof(PlaytestInput).GetField("s_SessionActive", Private).SetValue(null, false);
                typeof(PlaytestInput).GetField("s_Keyboard", Private).SetValue(null, null);
            }

            try
            {
                typeof(PlaytestSession).GetMethod("CloseStaleSession", Private).Invoke(null, null);

                Assert.AreEqual(_captureDt, Time.captureDeltaTime, 1e-6f);
                Assert.AreEqual(_fixedDt, Time.fixedDeltaTime, 1e-6f);
                Assert.AreEqual(_runInBackground, Application.runInBackground);
                Assert.IsFalse((bool)state.GetType().GetField("active").GetValue(state));
                if (settings != null)
                {
                    Assert.AreEqual(background0, background.GetValue(settings));
                    Assert.AreEqual(editorBehavior0, editorBehavior.GetValue(settings));
                    Assert.AreEqual("", SessionState.GetString("MCPForUnity.Playtest.InputOriginals", ""));
                }
            }
            finally
            {
                if (settings != null)
                {
                    PlaytestInput.EndSession();
                    background.SetValue(settings, background0);
                    editorBehavior.SetValue(settings, editorBehavior0);
                }
            }
        }
    }
}
