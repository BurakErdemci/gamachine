using System;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using NUnit.Framework;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class PlaytestReplyLimitTests
    {
        private string _directory;

        [SetUp]
        public void SetUp()
        {
            _directory = Path.Combine(Path.GetTempPath(), "playtest-reply-" + Guid.NewGuid().ToString("N"));
        }

        [TearDown]
        public void TearDown()
        {
            if (Directory.Exists(_directory)) Directory.Delete(_directory, recursive: true);
        }

        [Test]
        public void AtLimit_ReplyIsUnchangedAndImageBytesDoNotCount()
        {
            var image = new JObject { ["path"] = "frame.png" };
            var data = new JObject { ["state"] = "", ["image"] = image };
            var response = new SuccessResponse("Stepped.", data);
            data["state"] = new string('v', PlaytestReplyLimit.MaxCharacters - Json(response).Length);
            image["image_base64"] = new string('A', 30_000);
            string original = Json(response);

            object limited = PlaytestReplyLimit.Apply(response, _directory);

            Assert.AreSame(response, limited);
            Assert.AreEqual(original, Json(limited));
            Assert.IsFalse(Directory.Exists(_directory));
        }

        [Test]
        public void ManySamples_KeepsEvenlySpacedSamplesIncludingEndpoints()
        {
            var data = SampledRun(700);
            var output = Limit(new SuccessResponse("Finished.", data));
            var limited = (JObject)output["data"];
            var row = limited["results"][0];
            Assert.AreEqual("until", row.Value<string>("stopped_by"));
            Assert.AreEqual(2, row.Value<int>("errors"));
            Assert.AreEqual("fault.png", row["motion_faults"][0].Value<string>("path"));
            Assert.AreEqual("end.png", row["captures"][0].Value<string>("path"));
            StringAssert.Contains("samples", limited.Value<string>("reply_limit"));
            var frames = row["timeline"].Values<int>("frame").ToArray();
            Assert.That(frames.Length, Is.InRange(3, 699));
            Assert.AreEqual(0, frames.First());
            Assert.AreEqual(699, frames.Last());
            var intervals = frames.Zip(frames.Skip(1), (first, second) => second - first).ToArray();
            Assert.LessOrEqual(intervals.Max() - intervals.Min(), 1);
        }

        [Test]
        public void ManySeeds_KeepsEachSeedVerdictAndFinalCapture()
        {
            var rows = new JArray(Enumerable.Range(100, 50).Select(seed => new JObject
            {
                ["index"] = seed - 100,
                ["seed"] = seed,
                ["stopped_by"] = "until",
                ["errors"] = seed % 4,
                ["final_state"] = new JObject { ["watch"] = new string('w', 2_000) },
                ["timeline"] = new JArray(new JObject { ["frame"] = 0 }, new JObject { ["frame"] = 60 }),
                ["captures"] = new JArray(new JObject { ["path"] = $"seed-{seed}.png", ["why"] = "end" })
            }));
            var data = new JObject { ["status"] = "done", ["results"] = rows, ["summary"] = new JObject { ["runs"] = 50 } };
            var limited = Limit(new SuccessResponse("Finished.", data))["data"];

            Assert.AreEqual(50, limited["summary"].Value<int>("runs"));
            Assert.AreEqual(50, limited["results"].Count());
            foreach (var row in limited["results"])
            {
                int seed = row.Value<int>("seed");
                Assert.AreEqual(seed - 100, row.Value<int>("index"));
                Assert.AreEqual("until", row.Value<string>("stopped_by"));
                Assert.AreEqual(seed % 4, row.Value<int>("errors"));
                CollectionAssert.AreEqual(new[] { 0, 60 }, row["timeline"].Values<int>("frame"));
                Assert.AreEqual($"seed-{seed}.png", row["captures"][0].Value<string>("path"));
            }
            CollectionAssert.AreEqual(Enumerable.Range(100, 50), limited["results"].Values<int>("seed"));
        }

        [Test]
        public void HugeLog_PreservesErrorCountAndReportsOriginalLength()
        {
            string log = string.Concat(Enumerable.Repeat("\"\\\n", 10_000));
            var data = new JObject { ["errors"] = 1, ["first_errors"] = new JArray(log), ["stopped_by"] = "error" };
            var limited = Limit(new SuccessResponse("Stepped.", data))["data"];

            Assert.AreEqual(1, limited.Value<int>("errors"));
            Assert.AreEqual("error", limited.Value<string>("stopped_by"));
            string preview = limited["first_errors"][0].Value<string>();
            StringAssert.StartsWith(log.Substring(0, 40), preview);
            StringAssert.Contains($"original length: {log.Length} chars", preview);
            Assert.Less(preview.Length, log.Length);
            Assert.IsTrue(JToken.DeepEquals(data, ReadArchive(limited)));
        }

        [Test]
        public void UnwritableDirectory_ReturnsShortenedDataWithFailureNotice()
        {
            Directory.CreateDirectory(_directory);
            string file = Path.Combine(_directory, "file");
            File.WriteAllText(file, "existing");
            var data = SampledRun(700);

            var limited = Limit(new SuccessResponse("Finished.", data), file)["data"];

            Assert.IsNull(limited["full_data_path"]);
            StringAssert.Contains("Full data could not be written", limited.Value<string>("reply_limit"));
            Assert.AreEqual("until", limited["results"][0].Value<string>("stopped_by"));
            Assert.AreEqual("existing", File.ReadAllText(file));
        }

        [Test]
        public void Archive_ContainsEveryOriginalEntryAndLeavesSourceIntact()
        {
            var data = SampledRun(700);
            data["last_frame"] = new JObject { ["path"] = "end.png", ["image_base64"] = "AAAA" };
            var source = data.DeepClone();
            var output = Limit(new SuccessResponse("Finished.", data));
            var limited = output["data"];

            Assert.IsTrue(JToken.DeepEquals(source, data));
            Assert.IsTrue(JToken.DeepEquals(source, ReadArchive(limited)));
            Assert.AreEqual("AAAA", limited["last_frame"].Value<string>("image_base64"));
            Assert.AreEqual("end.png", limited["last_frame"].Value<string>("path"));
            Assert.That(Directory.GetFiles(_directory, "playreply_*.json"), Has.Length.EqualTo(1));
            StringAssert.Contains("703 array entries", limited.Value<string>("reply_limit"));
        }

        [Test]
        public void PendingBatch_KeepsPollingEnvelope()
        {
            var data = SampledRun(700);
            data["completed_results"] = data["results"].DeepClone();
            data.Remove("results");
            data["status"] = "running";

            var output = Limit(new PendingResponse("Running.", 1.0, data));

            Assert.AreEqual("pending", output.Value<string>("_mcp_status"));
            Assert.AreEqual(1.0, output.Value<double>("_mcp_poll_interval"));
            Assert.AreEqual("running", output["data"].Value<string>("status"));
            Assert.IsTrue(JToken.DeepEquals(data, ReadArchive(output["data"])));
        }

        private JObject Limit(object response, string directory = null)
        {
            var output = JObject.Parse(Json(PlaytestReplyLimit.Apply(response, directory ?? _directory)));
            var text = (JObject)output.DeepClone();
            (text["data"] as JObject)?.Remove("image_base64");
            (text["data"]?["image"] as JObject)?.Remove("image_base64");
            (text["data"]?["last_frame"] as JObject)?.Remove("image_base64");
            Assert.LessOrEqual(Json(text).Length, PlaytestReplyLimit.MaxCharacters);
            return output;
        }

        private static JObject ReadArchive(JToken data) => JObject.Parse(File.ReadAllText(data.Value<string>("full_data_path")));

        private static string Json(object value) => JsonConvert.SerializeObject(value);

        private static JObject SampledRun(int count)
        {
            return new JObject
            {
                ["status"] = "done",
                ["results"] = new JArray(new JObject
                {
                    ["stopped_by"] = "until",
                    ["errors"] = 2,
                    ["timeline"] = new JArray(Enumerable.Range(0, count).Select(frame => new JObject
                    {
                        ["frame"] = frame,
                        ["values"] = new JObject { ["watch"] = new string('s', 100) }
                    })),
                    ["captures"] = new JArray(new JObject { ["path"] = "end.png", ["why"] = "end" }),
                    ["motion_faults"] = new JArray(new JObject { ["kind"] = "jump", ["path"] = "fault.png", ["severity"] = 2 })
                })
            };
        }
    }
}
