using System.Linq;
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
            int original = MCPForUnity.Runtime.Playtest.PlaytestDriver.ObserverCount;
            Assert.Throws<System.InvalidOperationException>(() =>
            {
                using (MCPForUnity.Runtime.Playtest.PlaytestDriver.ObserveFrames(null, null, null))
                {
                    Assert.That(MCPForUnity.Runtime.Playtest.PlaytestDriver.ObserverCount, Is.EqualTo(original + 1));
                    throw new System.InvalidOperationException("Test teardown");
                }
            });
            Assert.That(MCPForUnity.Runtime.Playtest.PlaytestDriver.ObserverCount, Is.EqualTo(original));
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
