using System;
using System.Globalization;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.Playtest
{
    /// <summary>
    /// Renders a game camera in edit mode or play mode. Full-resolution PNG under Library/GamachineCaptures,
    /// downscaled image inline as base64.
    /// </summary>
    [McpForUnityTool("play_capture", AutoRegister = false, Group = "playtest")]
    public static class PlayCaptureTool
    {
        internal static string ReadResolution(JToken value, string name, out Vector2Int? resolution)
        {
            resolution = null;
            if (value == null || value.Type == JTokenType.Null) return null;
            if (!(value is JArray sides) || sides.Count != 2
                || !ReadSide(sides[0], out int width) || !ReadSide(sides[1], out int height))
                return $"{name} must be [width, height] with two integers in 64..3840.";
            resolution = new Vector2Int(width, height);
            return null;

            static bool ReadSide(JToken side, out int size)
            {
                size = 0;
                return side.Type == JTokenType.Integer
                    && int.TryParse(side.ToString(Formatting.None), NumberStyles.Integer, CultureInfo.InvariantCulture, out size)
                    && size >= 64 && size <= 3840;
            }
        }

        public static object HandleCommand(JObject @params)
        {
            @params ??= new JObject();
            if (FixtureRunner.Running) return new ErrorResponse("A fixture batch is running. Poll run_playtest status.");
            if (PlaytestStepper.Running) return new ErrorResponse("a play_step is running; capture after it returns.");
            var p = new ToolParams(@params);
            var views = p.GetRaw("views");
            if (views?.Type == JTokenType.Null) views = null;
            int maxSize = p.GetInt("max_size") ?? (views == null ? 640 : 1280);
            if (maxSize < 16 || maxSize > 1280) return new ErrorResponse($"max_size must be in 16..1280 (got {maxSize}).");
            string format = p.Get("format", "jpeg").ToLowerInvariant();
            if (format == "jpg") format = "jpeg";
            if (format != "jpeg" && format != "png") return new ErrorResponse("format must be jpeg or png.");

            var resolutionError = ReadResolution(p.GetRaw("resolution"), "resolution", out var resolution);
            if (resolutionError != null) return new ErrorResponse(resolutionError);

            if (views != null)
            {
                if (p.Get("camera") != null) return new ErrorResponse("Use either camera or views.");
                return CaptureViews.Capture(views, PlaytestStepper.CaptureDir, maxSize, format == "jpeg", resolution);
            }

            var cam = PlaytestCapture.FindCamera(p.Get("camera"), out var err);
            if (cam == null) return new ErrorResponse(err);
            try
            {
                var o = new JObject();
                var c = CaptureDiagnosis.Capture(cam, PlaytestStepper.CaptureDir, "capture", maxSize, format == "jpeg", o,
                    resolution: resolution);
                o["frame"] = c.Frame;
                o["path"] = c.Path;
                o["width"] = c.ImageWidth;
                o["height"] = c.ImageHeight;
                o["full_width"] = c.Width;
                o["full_height"] = c.Height;
                o["camera"] = c.Camera;
                o["hud_canvases"] = c.HudCanvases;
                o["paused"] = EditorApplication.isPaused;
                o["play_mode"] = EditorApplication.isPlaying;
                o["render_ms"] = Math.Round(c.RenderMs, 2);
                o["image_base64"] = c.ImageBase64;
                o["mime"] = c.Mime;
                return new SuccessResponse($"Captured frame {c.Frame} from camera '{c.Camera}'.", o);
            }
            catch (Exception e)
            {
                return new ErrorResponse($"Capture failed: {e.Message}");
            }
        }
    }
}
