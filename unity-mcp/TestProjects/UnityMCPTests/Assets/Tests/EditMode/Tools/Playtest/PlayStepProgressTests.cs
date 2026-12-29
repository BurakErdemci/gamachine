using System.Collections.Generic;
using System.Reflection;
using System.Threading.Tasks;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    [NonParallelizable]
    public sealed class PlayStepProgressTests
    {
        private static JObject StepData(int frames, double elapsed, string stop)
        {
            return new JObject
            {
                ["frame_before"] = 10,
                ["frame"] = 10 + frames,
                ["frames_stepped"] = frames,
                ["time_before"] = 2.0,
                ["time"] = 2.0 + elapsed,
                ["stopped_by"] = stop,
                ["errors"] = 0,
                ["captures"] = new JArray(new JObject { ["path"] = "earlier.png" })
            };
        }

        [TestCase("error", 0, 0)]
        [TestCase("frames", 0, 0)]
        [TestCase("error", 1, 0.1)]
        public void FailedStepReportsReasonAndKeepsCaptures(string stop, int frames, double elapsed)
        {
            var data = StepData(frames, elapsed, stop);
            if (stop == "error") data["stop_reason"] = "The step timed out. Check the editor before retrying.";
            data["editor_state"] = "The editor paused while the step was armed.";

            var reply = JObject.FromObject(PlayStepTool.FormatReply(new StepSpec { Frames = 2 }, data));

            Assert.That(reply.Value<bool>("success"), Is.False);
            string message = reply.Value<string>("message");
            Assert.That(message, Does.Contain("editor paused"));
            if (frames == 0) Assert.That(message, Does.Contain("Neither frames nor game time advanced"));
            if (stop == "error") Assert.That(message, Does.Contain("timed out"));
            Assert.That(reply["data"]["captures"][0].Value<string>("path"), Is.EqualTo("earlier.png"));
        }

        [TestCase("frames", 2, 2, 0.2)]
        [TestCase("frames", 2, 2, 0)]
        [TestCase("until", 2, 0, 0)]
        [TestCase("frames", 0, 0, 0)]
        public void ValidStepReportsItsFrameAndTimeEndpoints(string stop, int requested, int frames, double elapsed)
        {
            var reply = JObject.FromObject(PlayStepTool.FormatReply(
                new StepSpec { Frames = requested }, StepData(frames, elapsed, stop)));

            Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
            Assert.That(reply["data"].Value<int>("frame_before"), Is.EqualTo(10));
            Assert.That(reply["data"].Value<int>("frame"), Is.EqualTo(10 + frames));
            Assert.That(reply["data"].Value<double>("time_before"), Is.EqualTo(2.0));
            Assert.That(reply["data"].Value<double>("time"), Is.EqualTo(2.0 + elapsed));
            if (frames > 0 && elapsed == 0)
                Assert.That(reply.Value<string>("message"), Does.Contain("game time stood still"));
        }

        [TestCase(true, 0, 1)]
        [TestCase(false, 1, 2)]
        public async Task BatchCountsStalledStepAndHonorsFailFast(bool failFast, int succeeded, int calls)
        {
            const string tool = "play_step";
            CommandRegistry.Initialize();
            var field = typeof(CommandRegistry).GetField("_handlers", BindingFlags.NonPublic | BindingFlags.Static);
            var handlers = (Dictionary<string, HandlerInfo>)field.GetValue(null);
            handlers.TryGetValue(tool, out var previous);
            var failedStep = StepData(0, 0, "error");
            failedStep["stop_reason"] = "The step timed out. Check the editor before retrying.";
            int invoked = 0;
            handlers[tool] = new HandlerInfo(tool, null, _ => Task.FromResult(PlayStepTool.FormatReply(
                new StepSpec { Frames = 2 }, ++invoked == 1 ? failedStep : StepData(2, 0.2, "frames"))));

            try
            {
                var request = new JObject
                {
                    ["failFast"] = failFast,
                    ["commands"] = new JArray(
                        new JObject { ["tool"] = tool, ["params"] = new JObject { ["frames"] = 2 } },
                        new JObject { ["tool"] = tool, ["params"] = new JObject { ["frames"] = 2 } })
                };
                var reply = JObject.FromObject(await BatchExecute.HandleCommand(request));

                Assert.That(reply.Value<bool>("success"), Is.False);
                Assert.That(reply["data"].Value<int>("callFailureCount"), Is.EqualTo(1));
                Assert.That(reply["data"].Value<int>("callSuccessCount"), Is.EqualTo(succeeded));
                var rows = (JArray)reply["data"]["results"];
                Assert.That(rows.Count, Is.EqualTo(calls));
                Assert.That(rows[0].Value<bool>("callSucceeded"), Is.False);
                Assert.That(rows[0]["result"]["data"]["captures"][0].Value<string>("path"), Is.EqualTo("earlier.png"));
            }
            finally
            {
                if (previous != null) handlers[tool] = previous;
                else handlers.Remove(tool);
            }
        }

        [Test]
        public void BridgeGivesBlankFailureAndBatchExceptionARemedyMessage()
        {
            var body = JObject.Parse(@"{
                'status': 'success',
                'result': {'success': false, 'code': 'batch_failed', 'error': ' ',
                           'data': {'results': [{'tool': 'play_step', 'callSucceeded': false, 'error': ' '}]}}
            }");

            var reply = JObject.Parse(BridgeResponse.Serialize(body, "batch_execute"));
            var batch = reply["result"];
            Assert.That(batch.Value<string>("message"), Is.EqualTo("batch_execute failed without a reason (batch_failed)."));
            Assert.That(batch.Value<string>("error"), Is.EqualTo(" "));
            Assert.That(batch["data"]["results"][0].Value<string>("message"), Is.EqualTo("play_step failed without a reason."));
            Assert.That(body["result"]["message"], Is.Null);
        }
    }
}
