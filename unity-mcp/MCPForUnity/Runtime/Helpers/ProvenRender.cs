using System;
using System.Diagnostics;
using System.Threading;
using UnityEngine;
using UnityEngine.Rendering;
using Object = UnityEngine.Object;

namespace MCPForUnity.Runtime.Helpers
{
    internal static class ProvenRender
    {
        private const int MaxAttempts = 3;
        private static uint markerIndex;
        private const string UndrawnReason =
            "The camera does not clear and nothing was drawn; either it sees nothing or the card dropped the frame.";

        // Tests can simulate both a dropped render and a stalled CPU read without relying on GPU load.
        internal static Action<Camera, RenderTexture> RenderFrame = Render;
        internal static Action<Texture2D, Rect> ReadPixels = (image, region) => image.ReadPixels(region, 0, 0, false);

        // The caller owns the returned RGBA texture and the render target.
        internal static Texture2D Capture(Camera camera, RenderTexture target, Func<bool> composite = null)
            => CaptureWithDiagnosis(camera, target, out _, composite);

        internal static Texture2D CaptureWithDiagnosis(Camera camera, RenderTexture target,
            out string blankReason, Func<bool> composite = null)
        {
            blankReason = null;
            var previousTarget = camera.targetTexture;
            var previousActive = RenderTexture.active;
            var deadline = Stopwatch.StartNew();
            Texture2D image = null;
            bool success = false;
            int attempts = 0;
#if UNITY_EDITOR
            bool previousAsync = UnityEditor.ShaderUtil.allowAsyncCompilation;
#endif
            try
            {
#if UNITY_EDITOR
                UnityEditor.ShaderUtil.allowAsyncCompilation = false;
#endif
                image = new Texture2D(target.width, target.height, TextureFormat.RGBA32, false);
                var pixel = new Rect(0, 0, 1, 1);
                var frame = new Rect(0, 0, target.width, target.height);
                bool preservesColor = camera.clearFlags == CameraClearFlags.Depth || camera.clearFlags == CameraClearFlags.Nothing;
                bool needsBlack = preservesColor || camera.rect != new Rect(0, 0, 1, 1);
                var black = preservesColor ? Color.clear : Color.black;
                uint blackPixel = preservesColor ? 0u : 0xFF000000u;
                int undrawnReads = 0;
                while (attempts < MaxAttempts && (attempts == 0 || deadline.ElapsedMilliseconds < 1950))
                {
                    attempts++;
                    uint sequence = ++markerIndex;
                    int bits = 1 + (int)(sequence % 6);
                    var marker = new Color32((byte)((bits & 1) * 255), (byte)(((bits >> 1) & 1) * 255),
                        (byte)(((bits >> 2) & 1) * 255), 255);
                    uint expected = (uint)(marker.r | marker.g << 8 | marker.b << 16 | marker.a << 24);

                    RenderTexture.active = target;
                    GL.Clear(true, true, marker);
                    var probe = image.GetRawTextureData<uint>();
                    probe[0] = 0;
                    ReadPixels(image, pixel);
                    if (image.GetRawTextureData<uint>()[0] == expected)
                    {
                        RenderFrame(camera, target);
                        RenderTexture.active = target;
                        if (ReadFrame(image, frame, sequence))
                        {
                            if (!HasDrawing(image, expected)) undrawnReads++;
                            else
                            {
                                // A partial viewport or a camera that preserves color can leave the
                                // probe visible. Re-render over black without rewriting scene pixels.
                                bool blackIsValid = needsBlack && !HasOtherColor(image, expected, blackPixel);
                                if ((!needsBlack || ReadOverBlack(blackIsValid)) && ReadComposite())
                                {
                                    image.Apply(false);
                                    success = true;
                                    return image;
                                }
                            }
                        }
                    }

                    if (attempts < MaxAttempts && deadline.ElapsedMilliseconds < 1950) Thread.Sleep(25);
                }

                if (preservesColor && undrawnReads == MaxAttempts)
                {
                    blankReason = UndrawnReason;
                    // The last full read was live and saw only the probe. Every output pixel is known.
                    var pixels = image.GetRawTextureData<uint>();
                    for (int i = 0; i < pixels.Length; i++) pixels[i] = 0;
                    image.Apply(false);
                    success = true;
                    return image;
                }

                throw new InvalidOperationException($"No picture: the graphics card did not draw the frame ({attempts} attempts). Something else is probably using it; try again.");

                bool ReadOverBlack(bool blackIsValid)
                {
                    GL.Clear(true, true, black);
                    RenderFrame(camera, target);
                    RenderTexture.active = target;
                    return ReadFrame(image, frame, markerIndex)
                        && (blackIsValid || HasDrawing(image, blackPixel));
                }

                bool ReadComposite()
                {
                    if (composite == null || !composite()) return true;
                    RenderTexture.active = target;
                    return ReadFrame(image, frame, markerIndex);
                }
            }
            finally
            {
#if UNITY_EDITOR
                UnityEditor.ShaderUtil.allowAsyncCompilation = previousAsync;
#endif
                camera.targetTexture = previousTarget;
                RenderTexture.active = previousActive;
                if (!success && image != null) Object.DestroyImmediate(image);
            }
        }

        private static bool ReadFrame(Texture2D image, Rect frame, uint sequence)
        {
            // Detect a full read that did nothing even if the preceding one-pixel read worked.
            var pixels = image.GetRawTextureData<uint>();
            int last = pixels.Length - 1;
            uint firstPoison = 0xBC534D25u ^ sequence;
            uint lastPoison = 0x85AE935Bu ^ sequence;
            pixels[last] = lastPoison;
            pixels[0] = firstPoison;
            ReadPixels(image, frame);
            pixels = image.GetRawTextureData<uint>();
            return pixels[0] != firstPoison && (last == 0 || pixels[last] != lastPoison);
        }

        private static bool HasDrawing(Texture2D image, uint marker) => HasOtherColor(image, marker, marker);

        private static bool HasOtherColor(Texture2D image, uint first, uint second)
        {
            var pixels = image.GetRawTextureData<uint>();
            for (int i = 0; i < pixels.Length; i++)
                if (pixels[i] != first && pixels[i] != second) return true;
            return false;
        }

        private static void Render(Camera camera, RenderTexture target)
        {
#if UNITY_2023_1_OR_NEWER
            var request = new RenderPipeline.StandardRequest { destination = target };
            if (RenderPipeline.SupportsRenderRequest(camera, request))
            {
                RenderPipeline.SubmitRenderRequest(camera, request);
                return;
            }
#endif
            camera.targetTexture = target;
            camera.Render();
        }
    }
}
