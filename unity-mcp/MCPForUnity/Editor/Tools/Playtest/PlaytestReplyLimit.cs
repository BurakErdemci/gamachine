using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal static class PlaytestReplyLimit
    {
        internal const int MaxCharacters = 20_000;
        private const int NoticeBudget = 200;

        internal static object Apply(object response, string directory)
        {
            var reply = JObject.FromObject(response);
            var data = reply["data"] as JObject;
            var images = new[] { data, data?["image"] as JObject, data?["last_frame"] as JObject }
                .Where(owner => owner?.Property("image_base64")?.Value.Type == JTokenType.String)
                .Select(owner => (Owner: owner, Property: owner.Property("image_base64")))
                .ToList();
            foreach (var image in images) image.Property.Remove();
            if (Size(reply) <= MaxCharacters) return response;

            long entries = (data ?? reply).Descendants().OfType<JArray>().Sum(array => (long)array.Count);
            foreach (var image in images) image.Owner.Add(image.Property);
            string path = WriteFullData(data ?? reply, directory);
            foreach (var image in images) image.Property.Remove();

            if (data == null) reply["data"] = data = new JObject();
            if (path != null) data["full_data_path"] = path;
            var shortened = new List<string>();
            int budget = MaxCharacters - NoticeBudget;

            if (Size(reply) > budget)
                ThinLists(reply, budget, shortened, array => IsDiagnosticList(array) || IsRunList(array));
            if (Size(reply) > budget && ShortenText(reply, 384))
                shortened.Add("long text");

            if (Size(reply) > budget)
            {
                KeepDiagnosticDetails(data);
                shortened.Add("row and diagnostic details");
            }
            if (Size(reply) > budget)
                ThinLists(reply, budget, shortened, IsRunList);
            if (Size(reply) > budget && ShortenText(reply, 96) && !shortened.Contains("long text"))
                shortened.Add("long text");

            if (Size(reply) > budget)
                ThinLists(reply, budget, shortened, array => !IsDiagnosticList(array), minimum: 1);
            if (Size(reply) > budget)
            {
                // Keep a verdict and sample endpoints for each seed when the detailed rows cannot all fit.
                int excess = Size(reply) - budget;
                var rows = Runs(data).ToList();
                foreach (string field in new[] { "first_errors", "autopilot_error", "stop_reason", "captures", "motion_faults" })
                {
                    if (excess <= 0) break;
                    var details = rows.Select(row => row.Property(field)).Where(property => property != null)
                        .OrderByDescending(property => Size(property.Value)).ToList();
                    foreach (var detail in details)
                    {
                        var row = detail.Parent;
                        int before = Size(row);
                        detail.Remove();
                        excess -= before - Size(row);
                        if (excess <= 0) break;
                    }
                }
            }

            string removals = shortened.Count == 0 ? "none" : string.Join(", ", shortened);
            data["reply_limit"] = path != null
                ? $"Shortened: {removals}. Full file: {entries} array entries."
                : $"Shortened: {removals}. Full data could not be written ({entries} original array entries).";
            if (Size(reply) > MaxCharacters)
            {
                // A path or another retained diagnostic can itself be larger than the budget.
                Keep(data, "job_id", "status", "stopped_by", "errors", "warnings", "run_index", "runs",
                    "results", "completed_results", "full_data_path", "reply_limit");
                if (Size(reply) > MaxCharacters)
                    Keep(data, "status", "stopped_by", "errors", "full_data_path", "reply_limit");
                if (Size(reply) > MaxCharacters)
                {
                    data.Remove("full_data_path");
                    data["reply_limit"] = $"Shortened: diagnostics. Full file path is too long ({entries} array entries).";
                }
            }

            foreach (var image in images)
                if (image.Owner.Root == reply) image.Owner.Add(image.Property);
            return reply;
        }

        private static int Size(JToken token) => token.ToString(Formatting.None).Length;

        private static string WriteFullData(JObject data, string directory)
        {
            try
            {
                Directory.CreateDirectory(directory);
                string path = Path.Combine(directory, $"playreply_{Guid.NewGuid():N}.json");
                using (var stream = File.Open(path, FileMode.CreateNew, FileAccess.Write))
                using (var writer = new StreamWriter(stream))
                using (var json = new JsonTextWriter(writer))
                    data.WriteTo(json);
                CaptureFolder.AfterWrite(directory);
                return path;
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (ArgumentException) { return null; }
            catch (NotSupportedException) { return null; }
            catch (System.Security.SecurityException) { return null; }
        }

        private static string Name(JToken token) => (token.Parent as JProperty)?.Name;

        private static bool IsRunList(JArray array)
        {
            return Name(array) == "results" || Name(array) == "completed_results";
        }

        private static bool IsDiagnosticList(JArray array)
        {
            switch (Name(array))
            {
                case "first_errors":
                case "motion_faults":
                case "captures":
                case "sheet_order":
                    return true;
                default:
                    return false;
            }
        }

        private static void ThinLists(JObject reply, int budget, List<string> shortened,
            Func<JArray, bool> skip, int minimum = 2)
        {
            int excess = Size(reply) - budget;
            var lists = reply.Descendants().OfType<JArray>().Where(array => array.Count > minimum && !skip(array))
                .OrderByDescending(array => array.Count).ToList();
            foreach (var array in lists)
            {
                if (excess <= 0) break;
                if (array.Root != reply) continue;

                int oldSize = Size(array);
                var entries = array.ToArray();
                // Estimate from the mean entry size, then use the exact serialized size when entries differ.
                int count = Math.Max(minimum, entries.Length - (int)Math.Ceiling((double)excess * entries.Length / oldSize));
                KeepSpaced(array, entries, count);
                int newSize = Size(array);
                for (int attempt = 0; attempt < 3 && oldSize - newSize < excess && count > minimum; attempt++)
                {
                    int deficit = excess - (oldSize - newSize);
                    count = attempt == 2 ? minimum : Math.Max(minimum, count - (int)Math.Ceiling((double)deficit * count / newSize));
                    KeepSpaced(array, entries, count);
                    newSize = Size(array);
                }
                excess -= oldSize - newSize;

                string group = Name(array) == "timeline" ? "samples"
                    : IsDiagnosticList(array) ? "diagnostic lists" : "watch and other lists";
                if (!shortened.Contains(group)) shortened.Add(group);
            }
        }

        private static void KeepSpaced(JArray array, JToken[] entries, int count)
        {
            array.RemoveAll();
            if (count == 1)
            {
                array.Add(Name(array) == "captures" ? entries[entries.Length - 1] : entries[0]);
                return;
            }
            for (int i = 0; i < count; i++)
            {
                int index = (int)((long)i * (entries.Length - 1) / (count - 1));
                array.Add(entries[index]);
            }
        }

        private static bool ShortenText(JObject reply, int maxPrefix)
        {
            bool changed = false;
            foreach (var value in reply.Descendants().OfType<JValue>().Where(value => value.Type == JTokenType.String))
            {
                string name = Name(value);
                if (name == "path" || name == "sheet_path" || name == "full_data_path") continue;
                string text = value.Value<string>();
                if (text.Length <= maxPrefix + 40) continue;
                int end = char.IsHighSurrogate(text[maxPrefix - 1]) ? maxPrefix - 1 : maxPrefix;
                int originalLength = value.Annotation(typeof(int)) as int? ?? text.Length;
                if (originalLength == text.Length) value.AddAnnotation(originalLength);
                value.Value = $"{text.Substring(0, end)}... [original length: {originalLength} chars]";
                changed = true;
            }
            return changed;
        }

        private static IEnumerable<JObject> Runs(JObject data)
        {
            return (data["results"] as JArray ?? data["completed_results"] as JArray ?? new JArray()).OfType<JObject>();
        }

        private static void KeepDiagnosticDetails(JObject data)
        {
            Keep(data, "full_data_path", "job_id", "status", "run_index", "runs", "progress", "headless",
                "elapsed_wall_s", "capture_every_seconds", "results", "completed_results", "summary",
                "frame", "frames_stepped", "time", "stopped_by", "stop_reason", "until", "errors", "warnings",
                "first_errors", "autopilot_error", "autopilot_missing", "result_error", "captures",
                "image", "mime", "sheet_path", "sheet_order", "last_frame");
            foreach (var row in Runs(data))
            {
                Keep(row, "index", "seed", "frames", "game_seconds", "wall_seconds", "stopped_by", "stop_reason",
                    "until", "errors", "warnings", "first_errors", "autopilot_error", "timeline", "captures", "motion_faults");
                foreach (var sample in Objects(row["timeline"]))
                    Keep(sample, "t", "frame");
                KeepCaptures(row["captures"]);
                KeepFaults(row["motion_faults"]);
            }
            if (data["summary"] is JObject summary)
            {
                Keep(summary, "runs", "by_stopped_by", "game_seconds", "errors_total", "runs_with_errors", "motion_faults");
                KeepFaults(summary["motion_faults"]);
            }
            KeepCaptures(data["captures"]);
            KeepCaptures(data["sheet_order"]);
            foreach (string key in new[] { "image", "last_frame" })
                if (data[key] is JObject preview)
                    Keep(preview, "path", "mime", "width", "height", "full_width", "full_height");
        }

        private static IEnumerable<JObject> Objects(JToken token) => (token as JArray ?? new JArray()).OfType<JObject>();

        private static void KeepCaptures(JToken token)
        {
            foreach (var capture in Objects(token))
                Keep(capture, "path", "frame", "t", "why", "fault", "error");
        }

        private static void KeepFaults(JToken token)
        {
            foreach (var fault in Objects(token))
                Keep(fault, "kind", "object", "severity", "frame", "path", "count", "number", "seeds");
        }

        private static void Keep(JObject obj, params string[] fields)
        {
            foreach (var property in obj.Properties().Where(property => !fields.Contains(property.Name)).ToList())
                property.Remove();
        }
    }
}
