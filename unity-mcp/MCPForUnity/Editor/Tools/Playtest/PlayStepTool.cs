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

            var data = await PlaytestStepper.Start(spec);
            if (data["error"] != null && data["stopped_by"] == null) return PlaytestReplyLimit.Apply(new ErrorResponse(data["error"].ToString()), PlaytestStepper.CaptureDir);
            string msg = $"Stepped {data["frames_stepped"]} frames (stopped by {data["stopped_by"]}); errors {data["errors"]}.";
            return PlaytestReplyLimit.Apply(new SuccessResponse(msg, data), PlaytestStepper.CaptureDir);
        }
    }
}
