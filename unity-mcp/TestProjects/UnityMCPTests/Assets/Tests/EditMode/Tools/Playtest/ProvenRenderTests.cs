using System;

using System.Reflection;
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
        public void UntouchedColorIsBlack(CameraClearFlags flags)
        {
            var seam = Seam("RenderFrame");
            var previous = seam.GetValue(null);
            Texture2D image = null;
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((_, __) => { }));
                camera.clearFlags = flags;
                image = ScreenshotUtility.RenderCameraToTexture(camera);
                Assert.That((Color32)image.GetPixel(24, 16), Is.EqualTo(new Color32(0, 0, 0, 0)));
            }
            finally
            {
                if (image != null) Object.DestroyImmediate(image);
                seam.SetValue(null, previous);
            }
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
