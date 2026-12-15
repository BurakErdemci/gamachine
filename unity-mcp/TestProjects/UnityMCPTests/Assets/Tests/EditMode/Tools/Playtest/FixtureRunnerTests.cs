using System.Reflection;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;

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
