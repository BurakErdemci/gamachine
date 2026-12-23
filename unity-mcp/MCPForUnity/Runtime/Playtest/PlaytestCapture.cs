using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using MCPForUnity.Runtime.Helpers;
using UnityEngine;

namespace MCPForUnity.Runtime.Playtest
{
    /// <summary>
    /// Renders a game camera into a RenderTexture while the game is paused, so the image is the frame just stepped
    /// (P2: 3.5-7 ms, frame-number strip decoded 12/12). Full-resolution PNG on disk, a downscaled JPEG/PNG inline.
    /// </summary>
    public static class PlaytestCapture
    {
        private static readonly Type s_GraphicType = Type.GetType("UnityEngine.UI.Graphic, UnityEngine.UI");

        public sealed class Result
        {
            public int Frame;
            public string Path;
            public int Width;
            public int Height;
            public int ImageWidth;
            public int ImageHeight;
            public string ImageBase64;
            public string Mime;
            public string Camera;
            public double RenderMs;
            public int HudCanvases;
            public int UiPanels;
            public string HudNote;
            public string BlankReason;
        }

        private sealed class CanvasState
        {
            public Canvas Canvas;
            public RenderMode RenderMode;
            public Camera WorldCamera;
            public float PlaneDistance;
            public int SortingLayerID;
            public int SortingOrder;
        }

        public static Camera FindCamera(string name, out string error)
        {
            error = null;
            if (!string.IsNullOrEmpty(name))
            {
                foreach (var cam in Camera.allCameras)
                    if (cam.name == name) return cam;
                error = $"no enabled camera named '{name}'";
                return null;
            }
            if (Camera.main != null) return Camera.main;
            if (Camera.allCamerasCount > 0) return Camera.allCameras[0];
            error = "no enabled camera in the scene";
            return null;
        }

        /// <summary>
        /// Captures <paramref name="cam"/>. <paramref name="inlineMaxSize"/> &lt;= 0 skips the inline image (path only).
        /// </summary>
        public static Result Capture(Camera cam, string directory, string label, int inlineMaxSize, bool jpeg) =>
            Capture(cam, directory, label, inlineMaxSize, jpeg, null);

        public static Result Capture(Camera cam, string directory, string label, int inlineMaxSize, bool jpeg,
            Action<Texture2D> inspectImage, bool includeOverlay = true, Vector2Int? resolution = null)
        {
            if (cam == null) throw new ArgumentNullException(nameof(cam));
            var previousTarget = cam.targetTexture;
            var previousRect = cam.rect;
            var fullRect = new Rect(0, 0, 1, 1);
            bool expandViewport = previousRect != fullRect;
            bool bindTarget = resolution.HasValue || expandViewport;
            float previousAspect = cam.aspect;
            bool setAspect = false;
            bool hadCustomAspect = false;
            var sw = Stopwatch.StartNew();
            RenderTexture rt = null;
            var prevActive = RenderTexture.active;
            int prevCullingMask = cam.cullingMask;
            var canvasStates = new List<CanvasState>();
            Texture2D tex = null, small = null;
            try
            {
                if (expandViewport) cam.rect = fullRect;
                int w = resolution?.x ?? (previousTarget != null ? previousTarget.width
                    : Mathf.Max(1, cam.pixelWidth > 0 ? cam.pixelWidth : Screen.width));
                int h = resolution?.y ?? (previousTarget != null ? previousTarget.height
                    : Mathf.Max(1, cam.pixelHeight > 0 ? cam.pixelHeight : Screen.height));
                rt = RenderTexture.GetTemporary(w, h, 24, RenderTextureFormat.ARGB32);
                if (bindTarget)
                {
                    // Bind before rebuilding the overlay so screen-space canvases use the capture dimensions.
                    cam.targetTexture = rt;
                    float captureAspect = (float)w / h;
                    float boundAspect = cam.aspect;
                    if (boundAspect != captureAspect)
                    {
                        setAspect = true;
                        cam.ResetAspect();
                        hadCustomAspect = cam.aspect != boundAspect;
                        // The aspect setter leaves a user-supplied projection matrix in place.
                        cam.aspect = captureAspect;
                    }
                }

                // Overlay UI is composited after cameras and never reaches their target textures, so retarget it while paused.
                if (includeOverlay)
                {
                    RetargetOverlay(cam, canvasStates);
                }
                int uiPanels = 0;
                string hudNote = null;
                tex = ProvenRender.CaptureWithDiagnosis(cam, rt, out var blankReason,
                    includeOverlay ? new Func<bool>(DrawUiPanels) : null);

                bool DrawUiPanels()
                {
                    try { uiPanels = PanelCapture.Draw(rt, cam.targetDisplay, out hudNote); }
                    catch (Exception ex) { hudNote = $"UI Toolkit capture failed: {ex.GetBaseException().Message}"; }
                    return uiPanels > 0;
                }
                double renderMs = sw.Elapsed.TotalMilliseconds;

                int frame = Time.frameCount;
                Directory.CreateDirectory(directory);
                string safe = string.IsNullOrEmpty(label) ? "capture" : string.Join("_", label.Split(System.IO.Path.GetInvalidFileNameChars()));
                string path = WriteCapture(directory, $"{safe}_f{frame}", tex.EncodeToPNG());
                CaptureFolder.AfterWrite(directory);

                var result = new Result { Frame = frame, Path = path, Width = w, Height = h, Camera = cam.name, RenderMs = renderMs,
                    HudCanvases = canvasStates.Count, UiPanels = uiPanels, HudNote = hudNote, BlankReason = blankReason };
                inspectImage?.Invoke(tex);
                if (inlineMaxSize > 0)
                {
                    var source = tex;
                    if (w > inlineMaxSize || h > inlineMaxSize)
                    {
                        small = ScreenshotUtility.DownscaleTexture(tex, inlineMaxSize);
                        source = small;
                    }
                    result.ImageBase64 = Convert.ToBase64String(jpeg ? source.EncodeToJPG(85) : source.EncodeToPNG());
                    result.Mime = jpeg ? "image/jpeg" : "image/png";
                    result.ImageWidth = source.width;
                    result.ImageHeight = source.height;
                }
                return result;
            }
            finally
            {
                try
                {
                    if (bindTarget) cam.targetTexture = previousTarget;
                    if (expandViewport) cam.rect = previousRect;
                    if (setAspect)
                    {
                        cam.ResetAspect();
                        if (hadCustomAspect || cam.aspect != previousAspect) cam.aspect = previousAspect;
                    }
                }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not restore camera sizing: {ex.Message}"); }
                for (int i = canvasStates.Count - 1; i >= 0; i--)
                {
                    var state = canvasStates[i];
                    if (state.Canvas == null) continue;
                    try
                    {
                        state.Canvas.renderMode = state.RenderMode;
                        state.Canvas.worldCamera = state.WorldCamera;
                        state.Canvas.planeDistance = state.PlaneDistance;
                        state.Canvas.sortingLayerID = state.SortingLayerID;
                        state.Canvas.sortingOrder = state.SortingOrder;
                    }
                    catch (Exception ex)
                    {
                        UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not restore canvas '{state.Canvas.name}': {ex.Message}");
                    }
                    try { RebuildGraphics(state.Canvas); }
                    catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not rebuild restored canvas '{state.Canvas.name}': {ex.Message}"); }
                }
                // Each step runs even if an earlier one threw.
                try { cam.cullingMask = prevCullingMask; }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not restore cullingMask: {ex.Message}"); }
                try { if (includeOverlay) Canvas.ForceUpdateCanvases(); }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] ForceUpdateCanvases failed: {ex.Message}"); }
                try { if (rt != null) RenderTexture.ReleaseTemporary(rt); }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not release the temporary RenderTexture: {ex.Message}"); }
                try { if (tex != null) UnityEngine.Object.DestroyImmediate(tex); }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not destroy the capture texture: {ex.Message}"); }
                try { if (small != null) UnityEngine.Object.DestroyImmediate(small); }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not destroy the downscaled texture: {ex.Message}"); }
                try { RenderTexture.active = prevActive; }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not restore RenderTexture.active: {ex.Message}"); }
            }
        }

        private static string WriteCapture(string directory, string stem, byte[] png)
        {
            string prefix = System.IO.Path.GetFullPath(System.IO.Path.Combine(directory, stem));
            for (int index = 0; ; index++)
            {
                string path = index == 0 ? $"{prefix}.png" : $"{prefix}_{index}.png";
                FileStream stream;
                try { stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write); }
                catch (IOException) when (File.Exists(path)) { continue; }
                using (stream) stream.Write(png, 0, png.Length);
                return path;
            }
        }

        /// <summary>Composes at most twelve captures in caller order, with four 320-pixel columns.</summary>
        public static Result ComposeContactSheet(IReadOnlyList<string> paths, string path)
        {
            var sources = new List<Texture2D>();
            Texture2D sheet = null;
            try
            {
                int cellHeight = 1;
                for (int i = 0; i < Math.Min(12, paths.Count); i++)
                {
                    var source = new Texture2D(2, 2, TextureFormat.RGBA32, false);
                    sources.Add(source);
                    if (!source.LoadImage(File.ReadAllBytes(paths[i])))
                        throw new IOException($"Could not load capture '{paths[i]}'.");
                    cellHeight = Math.Max(cellHeight, Math.Max(1, Mathf.RoundToInt(320f * source.height / source.width)));
                }
                if (sources.Count == 0) return null;
                int rows = (sources.Count + 3) / 4;
                sheet = new Texture2D(1280, rows * cellHeight, TextureFormat.RGB24, false);
                var background = new Color32[sheet.width * sheet.height];
                for (int i = 0; i < background.Length; i++) background[i] = new Color32(24, 24, 28, 255);
                sheet.SetPixels32(background);
                for (int i = 0; i < sources.Count; i++)
                {
                    var source = sources[i];
                    int height = Math.Max(1, Mathf.RoundToInt(320f * source.height / source.width));
                    int x0 = (i % 4) * 320;
                    int y0 = (rows - 1 - i / 4) * cellHeight + (cellHeight - height) / 2;
                    for (int y = 0; y < height; y++)
                        for (int x = 0; x < 320; x++)
                            sheet.SetPixel(x0 + x, y0 + y, source.GetPixelBilinear((x + 0.5f) / 320, (y + 0.5f) / height));
                }
                sheet.Apply();
                Directory.CreateDirectory(System.IO.Path.GetDirectoryName(path));
                File.WriteAllBytes(path, sheet.EncodeToJPG(85));
                CaptureFolder.AfterWrite(System.IO.Path.GetDirectoryName(path));
                return InlineImage(sheet, path, 1280);
            }
            finally
            {
                if (sheet != null) UnityEngine.Object.DestroyImmediate(sheet);
                foreach (var source in sources) UnityEngine.Object.DestroyImmediate(source);
            }
        }

        public static Result LoadInlineImage(string path, int maxSize)
        {
            var texture = new Texture2D(2, 2, TextureFormat.RGBA32, false);
            try
            {
                if (!texture.LoadImage(File.ReadAllBytes(path))) throw new IOException($"Could not load capture '{path}'.");
                return InlineImage(texture, path, maxSize);
            }
            finally { UnityEngine.Object.DestroyImmediate(texture); }
        }

        private static Result InlineImage(Texture2D texture, string path, int maxSize)
        {
            Texture2D small = null;
            try
            {
                var source = texture;
                if (texture.width > maxSize || texture.height > maxSize)
                    source = small = ScreenshotUtility.DownscaleTexture(texture, maxSize);
                return new Result { Path = path, Width = texture.width, Height = texture.height,
                    ImageWidth = source.width, ImageHeight = source.height,
                    ImageBase64 = Convert.ToBase64String(source.EncodeToJPG(85)), Mime = "image/jpeg" };
            }
            finally { if (small != null) UnityEngine.Object.DestroyImmediate(small); }
        }

        private static void RebuildGraphics(Canvas canvas)
        {
            if (s_GraphicType == null) return;
            var setAllDirty = s_GraphicType.GetMethod("SetAllDirty",
                System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Instance,
                null, Type.EmptyTypes, null);
            if (setAllDirty == null) return;
            foreach (var graphic in canvas.GetComponentsInChildren(s_GraphicType, true))
            {
                try { setAllDirty.Invoke(graphic, null); }
                catch (Exception ex) { UnityEngine.Debug.LogWarning($"[PlaytestCapture] Could not rebuild graphic: {ex.Message}"); }
            }
        }

        private static void RetargetOverlay(Camera cam, List<CanvasState> canvasStates)
        {
            var canvases = UnityFindObjectsCompat.FindAll<Canvas>();
            var sortingLayers = SortingLayer.layers;
            int hudSortingLayerID = sortingLayers[sortingLayers.Length - 1].id;
            foreach (var canvas in canvases)
            {
                if (!canvas.isRootCanvas || !canvas.isActiveAndEnabled) continue;
                if (canvas.renderMode != RenderMode.ScreenSpaceOverlay
                    && (canvas.renderMode != RenderMode.ScreenSpaceCamera || canvas.worldCamera == cam)) continue;
                var canvasCamera = canvas.worldCamera;
                int canvasDisplay = canvas.renderMode == RenderMode.ScreenSpaceCamera && canvasCamera != null
                    ? canvasCamera.targetDisplay : canvas.targetDisplay;
                if (canvasDisplay != cam.targetDisplay) continue;
                canvasStates.Add(new CanvasState
                {
                    Canvas = canvas,
                    RenderMode = canvas.renderMode,
                    WorldCamera = canvasCamera,
                    PlaneDistance = canvas.planeDistance,
                    SortingLayerID = canvas.sortingLayerID,
                    SortingOrder = canvas.sortingOrder,
                });
                canvas.renderMode = RenderMode.ScreenSpaceCamera;
                canvas.worldCamera = cam;
                canvas.planeDistance = cam.nearClipPlane + 0.05f;
                canvas.sortingLayerID = hudSortingLayerID;
                cam.cullingMask |= 1 << canvas.gameObject.layer;
            }
            var orderedStates = canvasStates.OrderBy(state => state.SortingOrder).ToList();
            for (int i = 0; i < orderedStates.Count; i++)
                orderedStates[i].Canvas.sortingOrder = Math.Max(-32768, 32767 - (orderedStates.Count - 1 - i));
            foreach (var state in canvasStates) RebuildGraphics(state.Canvas);
            Canvas.ForceUpdateCanvases();
        }
    }
}
