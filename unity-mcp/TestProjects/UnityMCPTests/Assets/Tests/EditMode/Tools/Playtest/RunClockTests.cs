using System.Linq;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEngine.LowLevel;
using MCPForUnity.Editor.Tools.Playtest;
using NUnit.Framework;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    public class RunClockTests
    {
        [Test]
        public void DistributionUsesMedianAndMeanOfTheSlowestOnePercent()
        {
            var samples = Enumerable.Repeat(4d, 198).Concat(new[] { 20d, 10d }).ToArray();
            var result = RunClock.Statistics(samples, samples.Length, "editor_frame_wall");
            Assert.That((double)result["median"], Is.EqualTo(4));
            Assert.That((double)result["slowest_1_percent"], Is.EqualTo(15));
            Assert.That((string)result["source"], Is.EqualTo("editor_frame_wall"));
        }

        [Test]
        public void ObserverScopeSurvivesExceptionsWithoutLeavingCallbacks()
        {
            int original = PlaytestDriver.ObserverCount;
            var originalLoop = PlayerLoop.GetCurrentPlayerLoop().subSystemList.Select(entry => entry.type).ToArray();
            int sampled = 0;
            Assert.Throws<System.InvalidOperationException>(() =>
            {
                using (PlaytestDriver.ObserveFrames(null, () => sampled++, null))
                {
                    Assert.That(PlaytestDriver.ObserverCount, Is.EqualTo(original + 1));
                    PlaytestDriver.Arm(int.MaxValue, null, null, null);
                    try { InvokePlaytestLoop(); }
                    finally { PlaytestDriver.Disarm(); }
                    throw new System.InvalidOperationException("Test teardown");
                }
            });
            Assert.That(sampled, Is.EqualTo(1));
            Assert.That(PlaytestDriver.ObserverCount, Is.EqualTo(original));
            Assert.That(PlayerLoop.GetCurrentPlayerLoop().subSystemList.Select(entry => entry.type), Is.EqualTo(originalLoop));
        }

        [Test]
        public void ClockReportsPlayedFramesAndWithholdsTrustAfterAnImport()
        {
            using var clock = new RunClock(60);
            for (int i = 0; i < 60; i++)
            {
                clock.BeginFrame();
                clock.EndFrame();
            }
            RunClock.MarkImport();
            var row = new JObject();
            clock.Report(row);
            Assert.That(row["frame_ms"]["median"].Type, Is.Not.EqualTo(JTokenType.Null));
            Assert.That((bool)row["trust"], Is.False);
            Assert.That((string)row["trust_reason"], Does.Contain("imported"));
        }

        private static void InvokePlaytestLoop()
        {
            foreach (var entry in PlayerLoop.GetCurrentPlayerLoop().subSystemList)
                if (entry.type?.DeclaringType == typeof(PlaytestDriver)) entry.updateDelegate();
        }

        [Test]
        public void EmptyDistributionHasNoInventedFrameTime()
        {
            var result = RunClock.Statistics(new double[0], 0, "editor_frame_wall");
            Assert.That(result["median"].Type, Is.EqualTo(Newtonsoft.Json.Linq.JTokenType.Null));
            Assert.That(result["slowest_1_percent"].Type, Is.EqualTo(Newtonsoft.Json.Linq.JTokenType.Null));
        }
    }
}
