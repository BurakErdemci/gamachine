using System;

using System.Reflection;
using System.Threading;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json.Linq;
using MCPForUnity.Runtime.Helpers;
using MCPForUnity.Runtime.Playtest;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;
using Object = UnityEngine.Object;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    public class ProvenRenderTests
    {
        private Camera camera;
        private RenderTexture target;

        [SetUp]
        public void SetUp()
        {
            camera = new GameObject("ProvenRenderTestCamera").AddComponent<Camera>();
            camera.enabled = false;
            camera.cullingMask = 0;
            camera.clearFlags = CameraClearFlags.SolidColor;
            camera.backgroundColor = Color.red;
            target = new RenderTexture(48, 32, 24);
            camera.targetTexture = target;
        }

        [TearDown]
        public void TearDown()
        {
            Object.DestroyImmediate(camera.gameObject);
            Object.DestroyImmediate(target);
        }

        private static FieldInfo Seam(string name)
        {
            var type = typeof(PlaytestCapture).Assembly.GetType("MCPForUnity.Runtime.Helpers.ProvenRender");
            Assert.That(type, Is.Not.Null, "The four capture paths need one freshness check.");
            var field = type.GetField(name, BindingFlags.NonPublic | BindingFlags.Static);
            Assert.That(field, Is.Not.Null);
            return field;
        }

        [Test]
        public void ARenderThatDrawsNothingFailsAllCameraPathsAndRestoresState()
        {
            var seam = Seam("RenderFrame");
            var previous = seam.GetValue(null);
            bool oldAsync = ShaderUtil.allowAsyncCompilation;
            var oldActive = RenderTexture.active;
            int attempts = 0;
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) =>
                {
                    attempts++;
                    Assert.That(ShaderUtil.allowAsyncCompilation, Is.False);
                }));
                string folder = "Library/GamachineCaptures/ProvenRenderTests";
                Action[] captures = {
                    () => ScreenshotUtility.RenderCameraToTexture(camera),
                    () => ScreenshotUtility.RenderCameraToBase64(camera),
                    () => ScreenshotUtility.CaptureFromCameraToProjectFolder(camera, folderOverride: folder),
                    () => PlaytestCapture.Capture(camera, folder, "drop", 0, false),
                };
                foreach (var capture in captures)
                {
                    attempts = 0;
                    Assert.That(Assert.Throws<InvalidOperationException>(() => capture()).Message, Does.StartWith("No picture"));
                    Assert.That(attempts, Is.EqualTo(3));
                    Assert.That(camera.targetTexture, Is.SameAs(target));
                    Assert.That(RenderTexture.active, Is.EqualTo(oldActive));
                    Assert.That(ShaderUtil.allowAsyncCompilation, Is.EqualTo(oldAsync));
                }
            }
            finally { seam.SetValue(null, previous); }
        }

        [Test]
        public void ADeadReadBackFailsBeforeRendering()
        {
            var reader = Seam("ReadPixels");
            var renderer = Seam("RenderFrame");
            var oldRead = reader.GetValue(null);
            var oldRender = renderer.GetValue(null);
            try
            {
                reader.SetValue(null, (Action<Texture2D, Rect>)((_, __) => { }));
                renderer.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => Assert.Fail("Readback was never proven.")));
                Assert.Throws<InvalidOperationException>(() => ScreenshotUtility.RenderCameraToTexture(camera));
            }
            finally
            {
                renderer.SetValue(null, oldRender);
                reader.SetValue(null, oldRead);
            }
        }

        [Test]
        public void ADeadFullReadBackFailsEvenAfterAWorkingProbe()
        {
            var reader = Seam("ReadPixels");
            var oldRead = reader.GetValue(null);
            try
            {
                reader.SetValue(null, (Action<Texture2D, Rect>)((image, region) =>
                {
                    if (region.width == 1 && region.height == 1) image.ReadPixels(region, 0, 0, false);
                }));
                Assert.That(Assert.Throws<InvalidOperationException>(() => ScreenshotUtility.RenderCameraToTexture(camera)).Message,
                    Does.StartWith("No picture"));
            }
            finally { reader.SetValue(null, oldRead); }
        }

        [TestCase(CameraClearFlags.Nothing)]
        [TestCase(CameraClearFlags.Depth)]
        public void UntouchedColorIsTransparentAndExplicitlyUnproven(CameraClearFlags flags)
        {
            var seam = Seam("RenderFrame");
            var previous = seam.GetValue(null);
            Texture2D image = null;
            try
            {
                int attempts = 0;
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => attempts++));
                camera.clearFlags = flags;
                var fields = new JObject();
                var capture = CaptureDiagnosis.Capture(camera, MCPForUnity.Editor.Tools.Playtest.PlaytestStepper.CaptureDir,
                    "undrawn", 48, false, fields, includeOverlay: false);
                image = new Texture2D(2, 2);
                Assert.That(image.LoadImage(Convert.FromBase64String(capture.ImageBase64)), Is.True);
                Assert.That((Color32)image.GetPixel(24, 16), Is.EqualTo(new Color32(0, 0, 0, 0)));
                Assert.That(attempts, Is.EqualTo(3));
                Assert.That(fields.Value<bool>("blank"), Is.True);
                Assert.That(fields["blank_reason"][0].Value<string>(), Is.EqualTo(
                    "The camera does not clear and nothing was drawn; either it sees nothing or the card dropped the frame."));
            }
            finally
            {
                if (image != null) Object.DestroyImmediate(image);
                seam.SetValue(null, previous);
            }
        }

        [TestCase(CameraClearFlags.Nothing)]
        [TestCase(CameraClearFlags.Depth)]
        [TestCase(CameraClearFlags.SolidColor)]
        public void PartialDrawingIsProvenAndRedrawnOverBlack(CameraClearFlags flags)
        {
            var seam = Seam("RenderFrame");
            var previous = seam.GetValue(null);
            Texture2D image = null;
            try
            {
                int renders = 0;
                camera.rect = new Rect(0, 0, 0.5f, 1);
                camera.clearFlags = flags;
                string reason;
                var pixel = new Texture2D(1, 1, target.graphicsFormat, UnityEngine.Experimental.Rendering.TextureCreationFlags.None);
                try
                {
                    pixel.SetPixel(0, 0, Color.gray);
                    pixel.Apply();
                    seam.SetValue(null, (Action<Camera, RenderTexture>)((_, destination) =>
                    {
                        renders++;
                        Graphics.CopyTexture(pixel, 0, 0, 0, 0, 1, 1, destination, 0, 0, 0, 0);
                    }));
                    image = ScreenshotUtility.RenderCameraToTexture(camera, out reason);
                }
                finally { Object.DestroyImmediate(pixel); }
                Assert.That(reason, Is.Null);
                Assert.That(renders, Is.EqualTo(2));
                Assert.That(image.GetPixel(0, 0).r, Is.EqualTo(0.5f).Within(0.02f));
                int alpha = flags == CameraClearFlags.SolidColor ? 255 : 0;
                Assert.That((Color32)image.GetPixel(image.width - 1, image.height - 1),
                    Is.EqualTo(new Color32(0, 0, 0, (byte)alpha)));
            }
            finally
            {
                if (image != null) Object.DestroyImmediate(image);
                seam.SetValue(null, previous);
            }
        }

        [Test]
        public void CompositePixelsAreReadAfterDrawingUi()
        {
            var seam = Seam("RenderFrame");
            var previous = seam.GetValue(null);
            Texture2D image = null;
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => GL.Clear(true, true, Color.gray)));
                var helper = seam.DeclaringType.GetMethod("Capture", BindingFlags.NonPublic | BindingFlags.Static);
                Func<bool> composite = () =>
                {
                    GL.Clear(true, true, Color.white);
                    return true;
                };
                image = (Texture2D)helper.Invoke(null, new object[] { camera, target, composite });
                Assert.That(image.GetPixel(2, 2), Is.EqualTo(Color.white));
            }
            finally
            {
                if (image != null) Object.DestroyImmediate(image);
                seam.SetValue(null, previous);
            }
        }

        [Test]
        public void ASlowFailureDoesNotStartAnotherRenderAttempt()
        {
            var seam = Seam("RenderFrame");
            var previous = seam.GetValue(null);
            int renders = 0;
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) =>
                {
                    if (++renders == 1) Thread.Sleep(2000);
                }));
                Assert.Throws<InvalidOperationException>(() => ScreenshotUtility.RenderCameraToTexture(camera));
                Assert.That(renders, Is.EqualTo(1));
            }
            finally { seam.SetValue(null, previous); }
        }

        [Test]
        public void FlatColorIsAValidPicture()
        {
            var image = ScreenshotUtility.RenderCameraToTexture(camera);
            try
            {
                var color = image.GetPixel(24, 16);
                Assert.That(color.r, Is.GreaterThan(0.75f));
                Assert.That(color.g, Is.LessThan(0.1f));
                Assert.That(image.GetPixel(1, 1), Is.EqualTo(color));
            }
            finally { Object.DestroyImmediate(image); }
        }
    }
}
