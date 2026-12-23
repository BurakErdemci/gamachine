using System.Reflection;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class FixtureRunnerTests
    {
        private const string Key = "MCPForUnity.Playtest.Fixtures";
        private const BindingFlags Private = BindingFlags.Static | BindingFlags.NonPublic;
        private static readonly FieldInfo JobField = typeof(FixtureRunner).GetField("job", Private);
        private object savedJob;
        private string savedJson;
        private FixtureRunner.Job job;

        [SetUp]
        public void SetUp()
        {
            savedJob = JobField.GetValue(null);
            savedJson = SessionState.GetString(Key, "");
            job = new FixtureRunner.Job
            {
                paths = new[] { "Assets/A.prefab", "Assets/B.prefab" },
                reasons = new string[2], results = new JObject[2],
                current = new[] { 0, 1 }, phase = "enter", deadline = -1
            };
            JobField.SetValue(null, job);
        }

        [TearDown]
        public void TearDown()
        {
            JobField.SetValue(null, savedJob);
            SessionState.SetString(Key, savedJson);
        }

        private static void Tick() => typeof(FixtureRunner).GetMethod("Tick", Private).Invoke(null, null);

        [Test]
        public void FixtureBatchBlocksHookCodeAndCapture()
        {
            job.phase = "play";
            foreach (string action in new[] { "call", "get" })
            {
                var response = GameHooksTool.HandleCommand(new JObject { ["action"] = action, ["name"] = "test" });
                StringAssert.Contains("fixture batch", (response as ErrorResponse)?.Error);
            }
            var capture = PlayCaptureTool.HandleCommand(new JObject());
            StringAssert.Contains("fixture batch", (capture as ErrorResponse)?.Error);
        }

        [Test]
        public void ExplicitNullFixturesReachesScenarioStartGuard()
        {
            var response = RunPlaytestTool.HandleCommand(new JObject
            {
                ["action"] = "start", ["fixtures"] = JValue.CreateNull(), ["path"] = "Assets/Test.playtest.json"
            });
            StringAssert.Contains("fixture batch", (response as ErrorResponse)?.Error);
        }

        [Test]
        public void ExpiredSharedEntryInEditModePersistsTwoSoloRetries()
        {
            Tick();
            var restored = JsonConvert.DeserializeObject<FixtureRunner.Job>(SessionState.GetString(Key, ""));
            Assert.AreEqual("ready", restored.phase);
            Assert.IsNull(restored.current);
            Assert.AreEqual(2, restored.queue.Count);
            CollectionAssert.AreEqual(new[] { 0 }, restored.queue[0]);
            CollectionAssert.AreEqual(new[] { 1 }, restored.queue[1]);
            Assert.IsNull(restored.results[0]);
            Assert.IsNull(restored.results[1]);
            StringAssert.Contains("timed out", restored.reasons[0]);
        }

        [Test]
        public void SoloSettingsCannotLeakPastReloadIntoTheNextSession()
        {
            float scale = Time.timeScale, fixedDt = Time.fixedDeltaTime, captureDt = Time.captureDeltaTime;
            bool background = Application.runInBackground;
            var gravity = UnityEngine.Physics.gravity;
            var gravity2D = Physics2D.gravity;
            try
            {
                job.reasons[0] = job.reasons[1] = "Solo";
                job.Schedule();
                job.current = job.queue[0];
                job.queue.RemoveAt(0);
                job.phase = "exit";
                var saved = JsonConvert.SerializeObject(job);
                Time.timeScale = 0;
                Time.fixedDeltaTime = 0.05f;
                Time.captureDeltaTime = 0.1f;
                Application.runInBackground = !background;
                UnityEngine.Physics.gravity = new Vector3(1, 2, 3);
                Physics2D.gravity = new Vector2(4, 5);

                job = JsonConvert.DeserializeObject<FixtureRunner.Job>(saved);
                JobField.SetValue(null, job);
                typeof(FixtureRunner).GetMethod("Changed", Private).Invoke(null,
                    new object[] { PlayModeStateChange.EnteredEditMode });

                Assert.AreEqual("ready", job.phase);
                CollectionAssert.AreEqual(new[] { 1 }, job.queue[0]);
                Assert.AreEqual(scale, Time.timeScale);
                // Unity 6000.6 stores this as a fraction, so it comes back a rounding step away.
                Assert.AreEqual(fixedDt, Time.fixedDeltaTime, 1e-6f);
                Assert.AreEqual(captureDt, Time.captureDeltaTime);
                Assert.AreEqual(background, Application.runInBackground);
                Assert.AreEqual(gravity, UnityEngine.Physics.gravity);
                Assert.AreEqual(gravity2D, Physics2D.gravity);
            }
            finally
            {
                Time.timeScale = scale;
                Time.fixedDeltaTime = fixedDt;
                Time.captureDeltaTime = captureDt;
                Application.runInBackground = background;
                UnityEngine.Physics.gravity = gravity;
                Physics2D.gravity = gravity2D;
            }
        }

        [Test]
        public void MissedEditModeEventCannotLeavePlayRunning()
        {
            job.phase = "play";
            Tick();
            Assert.IsFalse(FixtureRunner.Running);
            var status = FixtureRunner.Status();
            StringAssert.Contains("interrupted", status.Value<string>("error"));
            Assert.AreEqual("aborted", status["results"][0].Value<string>("mode"));
            Assert.AreEqual("Assets/B.prefab", status["results"][1].Value<string>("scenario"));
        }

        [Test]
        public void MissedExitEventStillCompletesTheTransition()
        {
            job.phase = "exit";
            Tick();
            Assert.AreEqual("ready", job.phase);
            Assert.IsNull(job.current);
        }

        [Test]
        public void ExpiredSoloEntryFailsOnlyThatFixture()
        {
            job.current = new[] { 0 };
            job.queue.Add(new[] { 1 });
            Tick();
            Assert.AreEqual("ready", job.phase);
            Assert.AreEqual(1, job.queue.Count);
            CollectionAssert.AreEqual(new[] { 1 }, job.queue[0]);
            Assert.IsFalse(job.results[0].Value<bool>("passed"));
            Assert.AreEqual("solo", job.results[0].Value<string>("mode"));
            Assert.IsNull(job.results[1]);
        }
    }
}
