using System.Threading.Tasks;
using MCPForUnity.Editor.Helpers;
using Newtonsoft.Json.Linq;

namespace MCPForUnity.Editor.Tools.Playtest
{
    /// <summary>
    /// play_step {frames, input?, autopilot?, watch?, until?, capture?}: advances the paused session frame-exactly and
    /// returns the watched state, console error counts and captures.
    /// </summary>
    [McpForUnityTool("play_step", AutoRegister = false, Group = "playtest")]
    public static class PlayStepTool
    {
        public static async Task<object> HandleCommand(JObject @params)
        {
            if (PlaytestRun.Running) return new ErrorResponse("a play_run job is running; call play_run stop or wait first.");
            @params ??= new JObject();
            var err = PlaytestStepper.Parse(@params, out var spec);
            if (err != null) return PlaytestReplyLimit.Apply(new ErrorResponse(err), PlaytestStepper.CaptureDir);
            if (@params["max_size"] != null) spec.ImageMaxSize = System.Math.Max(16, System.Math.Min(1280, @params["max_size"].Value<int>()));
            if (@params["format"]?.ToString() == "png") spec.Jpeg = false;
            spec.Camera = @params["camera"]?.ToString();

            return FormatReply(spec, await PlaytestStepper.Start(spec));
        }

        internal static object FormatReply(StepSpec spec, JObject data)
        {
            string stop = data.Value<string>("stopped_by");
            string error = data.Value<string>("error");
            bool framesAdvanced = data.Value<int?>("frames_stepped") > 0;
            bool timeAdvanced = data.Value<double?>("time") > data.Value<double?>("time_before");
            bool stalled = spec.Frames > 0 && stop != "until" && !framesAdvanced && !timeAdvanced;

            if (error != null || stop == "error" || stalled || data["result_error"] != null)
            {
                string reason = error ?? data.Value<string>("stop_reason") ?? data.Value<string>("autopilot_error")
                    ?? (data["first_errors"] as JArray)?.First?.Value<string>() ?? data.Value<string>("result_error");
                string progress = stalled ? "Neither frames nor game time advanced. " : "";
                string observed = data.Value<string>("editor_state");
                string details = observed == null ? "" : $" {observed}";
                string next = "Check the Unity Console and play session before retrying play_step.";
                string message = reason == null ? $"{progress}{next}{details}" : $"{progress}{reason.TrimEnd('.')}.{details}";
                if (reason != null && observed == null && stop == "error" && data["stop_reason"] == null)
                    message += $" {next}";
                return PlaytestReplyLimit.Apply(new ErrorResponse("play_step_failed", message, data), PlaytestStepper.CaptureDir);
            }

            string messageOk = $"Stepped {data["frames_stepped"]} frames (stopped by {stop}); errors {data["errors"]}.";
            if (framesAdvanced && !timeAdvanced) messageOk += " Scaled game time stood still.";
            return PlaytestReplyLimit.Apply(new SuccessResponse(messageOk, data), PlaytestStepper.CaptureDir);
        }
    }
}
