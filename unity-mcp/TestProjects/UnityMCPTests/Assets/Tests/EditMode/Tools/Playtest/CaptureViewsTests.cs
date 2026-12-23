using System;
using System.IO;
using System.Linq;
using System.Reflection;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Physics;
using MCPForUnity.Editor.Tools.Playtest;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.AI;
using UnityEngine.SceneManagement;
using Object = UnityEngine.Object;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    public sealed class CaptureViewsTests
    {
        [Test]
        public void SheetDiagnosesBothPicturedCamerasAndGroupsAtTheTop()
        {
            var skybox = RenderSettings.skybox;
            var first = new GameObject("Diagnosis sheet first").AddComponent<Camera>();
            var second = new GameObject("Diagnosis sheet second").AddComponent<Camera>();
            var excluded = new GameObject("Diagnosis sheet excluded").AddComponent<Camera>();
            var texture = new RenderTexture(96, 64, 24);
            try
            {
                RenderSettings.skybox = null;
                foreach (var camera in new[] { first, second, excluded })
                {
                    camera.targetTexture = texture;
                    camera.clearFlags = CameraClearFlags.Skybox;
                }
                excluded.tag = "MainCamera";
                var reply = JObject.FromObject(CaptureViews.Capture(new JArray(
                    new JObject { ["camera"] = first.name },
                    new JObject { ["camera"] = second.name },
                    new JObject { ["camera"] = first.name }),
                    PlaytestStepper.CaptureDir, 192, false));
                Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
                var notes = (JArray)reply["data"]?["no_effect"];
                Assert.That(notes, Has.Count.EqualTo(1), reply.ToString());
                Assert.That(notes[0].Value<string>(), Does.Contain(first.name).And.Contain(second.name)
                    .And.Contain("2 affected").And.Not.Contain(excluded.name));
                foreach (var row in (JArray)reply["data"]["views"])
                {
                    Assert.That(row["error"], Is.Null, row.ToString());
                    Assert.That(row["no_effect"], Is.Null);
                }
            }
            finally
            {
                RenderSettings.skybox = skybox;
                UnityEngine.Object.DestroyImmediate(first.gameObject);
                UnityEngine.Object.DestroyImmediate(second.gameObject);
                UnityEngine.Object.DestroyImmediate(excluded.gameObject);
                UnityEngine.Object.DestroyImmediate(texture);
            }
        }

        private Camera camera;
        private Scene scene;
        private RenderTexture target;

        [SetUp]
        public void Setup()
        {
            scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            camera = new GameObject("Views Camera").AddComponent<Camera>();
            camera.tag = "MainCamera";
            camera.transform.position = new Vector3(0, 1.6f, -3);
            camera.clearFlags = CameraClearFlags.SolidColor;
            camera.backgroundColor = Color.blue;
            target = new RenderTexture(320, 180, 24);
            camera.targetTexture = target;
        }

        [TearDown]
        public void TearDown()
        {
            GameHooks.Unregister("level.spots");
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            Object.DestroyImmediate(target);
        }

        [Test]
        public void CapturesEveryFormAndKeepsMissingCamerasInTheirOwnRows()
        {
            GameHooks.State("level.spots", () => new[] { new Vector3(0, 1.6f, -3), new Vector3(4, 1.6f, -3) });
            Box("Center", new Vector3(0, 1.6f, 1), Vector3.one);
            var reply = Handle(@"{
                'maxSize': 320, 'format': 'png', 'views': [
                    {'camera': 'Missing'}, 'Views Camera',
                    {'eye': [0,1.6,-3], 'look': [0,1.6,0], 'fov': 55},
                    {'eye': [2,1.6,-3], 'yaw': 90, 'pitch': 10},
                    {'random': 2, 'seed': 1}
                ]
            }");
            var rows = (JArray)reply["views"];
            Assert.That(rows.Select(r => r.Value<int>("number")), Is.EqualTo(new[] { 1, 2, 3, 4, 5, 6 }));
            Assert.That(rows[0].Value<string>("error"), Does.Contain("Missing"));
            Assert.That(rows[1]["center"].Value<string>("name"), Is.EqualTo("Center"));
            Assert.That(rows[1]["center"].Value<float>("distance"), Is.EqualTo(3.5f).Within(0.01f));
            Assert.That(rows[3].Value<float>("yaw"), Is.EqualTo(90).Within(0.1));
            Assert.That(rows[3].Value<float>("pitch"), Is.EqualTo(10).Within(0.1));
            Assert.That(rows.Skip(1).All(row => row["error"] == null && File.Exists(row.Value<string>("path"))), Is.True, rows.ToString());
            Assert.That(rows[5]["eye"], Is.Not.EqualTo(rows[4]["eye"]));
            foreach (var row in rows.Skip(4))
            {
                Assert.That(row.Value<bool>("random"), Is.True);
                Assert.That(row["requested"], Is.Null);
                Assert.That(row["pitch"], Is.Null);
            }
            Assert.That(reply["reach"].Value<string>("source"), Is.EqualTo("hook"));
            var sheet = new Texture2D(2, 2);
            try
            {
                Assert.That(sheet.LoadImage(Convert.FromBase64String(reply.Value<string>("image_base64"))), Is.True);
                Assert.That(Mathf.Max(sheet.width, sheet.height), Is.EqualTo(320));
            }
            finally { Object.DestroyImmediate(sheet); }
        }

        [Test]
        public void NamedCaptureSizeIsIndependentOfThePreviewAndDefaultsToTheCameraSize()
        {
            var resized = Handle("{'camera':'Views Camera', 'resolution':[96,192], 'max_size':72}");
            Assert.That(resized.Value<int>("width"), Is.EqualTo(36));
            Assert.That(resized.Value<int>("height"), Is.EqualTo(72));
            AssertFullSize(resized, 96, 192);

            var native = Handle("{'camera':'Views Camera'}");
            AssertFullSize(native, 320, 180);
        }

        [Test]
        public void NamedFreeAndRandomViewsUseTheRequestedSizeAndShareItsFields()
        {
            GameHooks.State("level.spots", () => new[] { camera.transform.position });
            var reply = Handle(@"{
                'resolution': [128, 192],
                'views': ['Views Camera', {'eye':[0,1.6,-3], 'yaw':0, 'pitch':0}, {'random':1}]
            }");
            Assert.That(reply.Value<int>("full_width"), Is.EqualTo(128));
            Assert.That(reply.Value<int>("full_height"), Is.EqualTo(192));
            foreach (var row in (JArray)reply["views"])
            {
                Assert.That(row["error"], Is.Null, row.ToString());
                Assert.That(row["full_width"], Is.Null);
                Assert.That(row["full_height"], Is.Null);
                var image = ReadPng(row.Value<string>("path"));
                try { Assert.That(new Vector2Int(image.width, image.height), Is.EqualTo(new Vector2Int(128, 192))); }
                finally { Object.DestroyImmediate(image); }
            }
        }

        [Test]
        public void FreeViewWithoutATargetKeepsItsResolutionAcrossGameViewViewportSizes()
        {
            const string views = "{'views':[{'eye':[0,1.6,-3], 'yaw':0, 'pitch':0}]}";
            var withTarget = Handle(views);
            Assert.That(withTarget.Value<int>("full_width"), Is.EqualTo(target.width));
            Assert.That(withTarget.Value<int>("full_height"), Is.EqualTo(target.height));

            camera.targetTexture = null;
            // Use a smaller viewport of the actual Game view without changing the editor's Game view settings.
            camera.rect = new Rect(0, 0, 0.5f, 0.5f);
            int firstViewportWidth = camera.pixelWidth;
            var first = Handle(views);
            camera.rect = new Rect(0, 0, 0.25f, 0.25f);
            Assert.That(camera.pixelWidth, Is.Not.EqualTo(firstViewportWidth));
            var second = Handle(views);
            foreach (var reply in new[] { first, second })
            {
                Assert.That(reply.Value<int>("full_width"), Is.EqualTo(1600));
                Assert.That(reply.Value<int>("full_height"), Is.EqualTo(900));
                var row = reply["views"][0];
                Assert.That(row["error"], Is.Null, row.ToString());
                var image = ReadPng(row.Value<string>("path"));
                try
                {
                    Assert.That(new Vector2Int(image.width, image.height), Is.EqualTo(new Vector2Int(1600, 900)));
                    Assert.That(image.GetPixel(1590, 890).maxColorComponent, Is.GreaterThan(0.02f), "The view must fill its picture.");
                }
                finally { Object.DestroyImmediate(image); }
            }
        }

        [TestCase(false, false)]
        [TestCase(true, false)]
        [TestCase(false, true)]
        [TestCase(true, true)]
        public void ResizedCaptureRestoresAspectProjectionAndTarget(bool custom, bool throwWhileRendering)
        {
            if (custom)
            {
                // An explicit aspect equal to the original target's ratio must also be restored.
                camera.aspect = (float)target.width / target.height;
                var projection = camera.projectionMatrix;
                projection.m02 = 0.17f;
                camera.projectionMatrix = projection;
            }
            float oldAspect = camera.aspect;
            var oldProjection = camera.projectionMatrix;
            var seam = typeof(PlaytestCapture).Assembly.GetType("MCPForUnity.Runtime.Helpers.ProvenRender")
                .GetField("RenderFrame", BindingFlags.Static | BindingFlags.NonPublic);
            var previous = (Action<Camera, RenderTexture>)seam.GetValue(null);
            float observedAspect = 0;
            Matrix4x4 observedProjection = default;
            seam.SetValue(null, (Action<Camera, RenderTexture>)((cam, destination) =>
            {
                observedAspect = cam.aspect;
                observedProjection = cam.projectionMatrix;
                if (throwWhileRendering) throw new InvalidOperationException("Forced render failure.");
                previous(cam, destination);
            }));
            try
            {
                if (throwWhileRendering)
                {
                    var failure = PlayCaptureTool.HandleCommand(JObject.Parse("{'resolution':[96,192]}"));
                    Assert.That(failure, Is.TypeOf<ErrorResponse>());
                    Assert.That(((ErrorResponse)failure).Error, Does.Contain("Forced render failure"));
                }
                else
                {
                    AssertFullSize(Handle("{'resolution':[96,192]}"), 96, 192);
                }

                Assert.That(observedAspect, Is.EqualTo(0.5f));
                if (custom) Assert.That(observedProjection, Is.EqualTo(oldProjection));
                else Assert.That(observedProjection.m00, Is.Not.EqualTo(oldProjection.m00));
                Assert.That(camera.targetTexture, Is.SameAs(target));
                Assert.That(camera.aspect, Is.EqualTo(oldAspect));
                Assert.That(camera.projectionMatrix, Is.EqualTo(oldProjection));

                // An implicit projection must still update after restoration.
                camera.fieldOfView += 5;
                if (custom) Assert.That(camera.projectionMatrix, Is.EqualTo(oldProjection));
                else Assert.That(camera.projectionMatrix.m11, Is.Not.EqualTo(oldProjection.m11));
            }
            finally { seam.SetValue(null, previous); }
        }

        [Test]
        public void ResizedCaptureRendersAndRestoresTheOverlayCanvas()
        {
            var canvas = new GameObject("Portrait overlay", typeof(RectTransform), typeof(Canvas)).GetComponent<Canvas>();
            canvas.renderMode = RenderMode.ScreenSpaceOverlay;
            var graphic = new GameObject("Upper right swatch", typeof(RectTransform));
            var rect = (RectTransform)graphic.transform;
            rect.SetParent(canvas.transform, false);
            rect.anchorMin = rect.anchorMax = new Vector2(0.75f, 0.75f);
            rect.anchoredPosition = Vector2.zero;
            rect.sizeDelta = new Vector2(24, 24);
            graphic.AddComponent(Type.GetType("UnityEngine.UI.Image, UnityEngine.UI", throwOnError: true));

            var reply = Handle("{'resolution':[96,192], 'format':'png'}");
            Assert.That(reply.Value<int>("hud_canvases"), Is.EqualTo(1));
            Assert.That(canvas.renderMode, Is.EqualTo(RenderMode.ScreenSpaceOverlay));
            var image = ReadPng(reply.Value<string>("path"));
            try
            {
                Assert.That(image.GetPixel(72, 144).r, Is.GreaterThan(0.9f));
                Assert.That(image.GetPixel(48, 96).r, Is.LessThan(0.1f));
            }
            finally { Object.DestroyImmediate(image); }
        }

        [TestCase("[63,64]")]
        [TestCase("[64,3841]")]
        [TestCase("[true,64]")]
        [TestCase("[64.0,64]")]
        [TestCase("[64]")]
        public void RejectsInvalidResolutionInUnity(string value)
        {
            var reply = PlayCaptureTool.HandleCommand(JObject.Parse("{'resolution':" + value + "}"));
            Assert.That(reply, Is.TypeOf<ErrorResponse>());
            Assert.That(((ErrorResponse)reply).Error,
                Is.EqualTo("resolution must be [width, height] with two integers in 64..3840."));
        }

        private static void AssertFullSize(JObject reply, int width, int height)
        {
            Assert.That(reply.Value<int>("full_width"), Is.EqualTo(width));
            Assert.That(reply.Value<int>("full_height"), Is.EqualTo(height));
            var image = ReadPng(reply.Value<string>("path"));
            try { Assert.That(new Vector2Int(image.width, image.height), Is.EqualTo(new Vector2Int(width, height))); }
            finally { Object.DestroyImmediate(image); }
        }

        private static Texture2D ReadPng(string path)
        {
            var image = new Texture2D(2, 2);
            if (image.LoadImage(File.ReadAllBytes(path))) return image;
            Object.DestroyImmediate(image);
            throw new InvalidDataException($"Could not load capture at '{path}'.");
        }

        [Test]
        public void FreeEyesRenderAtTheirReportedPoseAndShareUniformDiagnosis()
        {
            var seam = typeof(PlaytestCapture).Assembly.GetType("MCPForUnity.Runtime.Helpers.ProvenRender")
                .GetField("RenderFrame", BindingFlags.Static | BindingFlags.NonPublic);
            var previous = seam.GetValue(null);
            var poses = new System.Collections.Generic.List<Pose>();
            try
            {
                seam.SetValue(null, (Action<Camera, RenderTexture>)((temporary, destination) =>
                {
                    poses.Add(new Pose(temporary.transform.position, temporary.transform.rotation));
                    var active = RenderTexture.active;
                    try
                    {
                        RenderTexture.active = destination;
                        GL.Clear(true, true, new Color32(41, 73, 119, 255));
                    }
                    finally { RenderTexture.active = active; }
                }));

                var reply = Handle(@"{
                    'views': [
                        {'eye': [0.1234,1.607,-3.678], 'yaw': 51.257, 'pitch': 10.126},
                        {'eye': [0.12,1.61,-3.68], 'yaw': 51.3, 'pitch': 10.1}
                    ]
                }");
                var rows = (JArray)reply["views"];
                Assert.That(rows.All(row => row["error"] == null), Is.True, rows.ToString());
                Assert.That(poses.Count, Is.EqualTo(2));
                Assert.That(poses[0].position, Is.EqualTo(new Vector3(0.12f, 1.61f, -3.68f)));
                Assert.That(poses[0].position, Is.EqualTo(poses[1].position));
                Assert.That(poses[0].rotation, Is.EqualTo(poses[1].rotation));
                Assert.That(rows[0]["eye"].Values<double>(), Is.EqualTo(new[] { 0.12, 1.61, -3.68 }));
                Assert.That(rows[0].Value<double>("yaw"), Is.EqualTo(51.3));
                Assert.That(rows[0].Value<double>("pitch"), Is.EqualTo(10.1));
                Assert.That(reply.Value<bool>("blank"), Is.True);
                Assert.That(rows.All(row => row["blank"] == null && row["blank_reason"] == null), Is.True);
                Assert.That(reply["blank_reason"], Is.Not.Null);
            }
            finally { seam.SetValue(null, previous); }
        }

        [Test]
        public void FreeViewsRenderAndIdentifyTheGameCamerasSkybox()
        {
            var previous = RenderSettings.skybox;
            var sky = new Material(Shader.Find("Skybox/Procedural"));
            try
            {
                RenderSettings.skybox = null;
                camera.clearFlags = CameraClearFlags.Skybox;
                var skybox = camera.gameObject.AddComponent<Skybox>();
                skybox.material = sky;
                const string request = @"{'views':['Views Camera',
                    {'eye':[0,1.6,-3],'yaw':0,'pitch':0}, {'eye':[4,1.6,-3],'yaw':30,'pitch':0}]}";

                var enabled = Handle(request);
                var namedSky = ReadPixels(enabled["views"][0]);
                var freeSky = ReadPixels(enabled["views"][1]);
                Assert.That(ChangedPixels(namedSky, freeSky), Is.LessThan(namedSky.Length / 100));
                Assert.That(enabled["no_effect"], Is.Null, enabled.ToString());

                skybox.enabled = false;
                var disabled = Handle(request);
                var namedClear = ReadPixels(disabled["views"][0]);
                var freeClear = ReadPixels(disabled["views"][1]);
                Assert.That(ChangedPixels(namedSky, namedClear), Is.GreaterThan(namedSky.Length / 2));
                Assert.That(ChangedPixels(namedClear, freeClear), Is.LessThan(namedClear.Length / 100));
                var notes = (JArray)disabled["no_effect"];
                Assert.That(notes, Has.Count.EqualTo(1), disabled.ToString());
                Assert.That(notes[0].Value<string>(),
                    Does.Contain(camera.name).And.Contain("skybox").And.Not.Contain("affected").And.Not.Contain("Capture view"));
            }
            finally
            {
                RenderSettings.skybox = previous;
                Object.DestroyImmediate(sky);
            }
        }

        [Test]
        public void FreeEyeWithoutGameCameraExplainsWhatToEnable()
        {
            camera.enabled = false;
            var reply = Handle("{'views':[{'eye':[0,2,-3],'yaw':0,'pitch':0}]}");
            Assert.That(reply["views"][0].Value<string>("error"),
                Does.Contain("No enabled game camera").And.Not.Contain("Capture view"));
        }

        private static Color32[] ReadPixels(JToken row)
        {
            Assert.That(row["error"], Is.Null, row.ToString());
            var image = new Texture2D(2, 2);
            try
            {
                Assert.That(image.LoadImage(File.ReadAllBytes(row.Value<string>("path"))), Is.True);
                return image.GetPixels32();
            }
            finally { Object.DestroyImmediate(image); }
        }

        private static int ChangedPixels(Color32[] first, Color32[] second)
        {
            Assert.That(second.Length, Is.EqualTo(first.Length));
            return first.Zip(second, (a, b) =>
                Math.Abs(a.r - b.r) > 3 || Math.Abs(a.g - b.g) > 3 || Math.Abs(a.b - b.b) > 3).Count(changed => changed);
        }

        [Test]
        public void WalkSpreadsAcrossALargeFloorWithoutCrossingAThinWall()
        {
            Box("Floor", new Vector3(0, -0.25f, 0), new Vector3(1000, 0.5f, 1000));
            Box("Boundary", new Vector3(0, 1.5f, 0), new Vector3(1002, 3, 0.05f));

            var result = ReachableSpots.Find(camera, 6, 1);

            Assert.That(result.CutShort, Is.True);
            Assert.That(result.Area, Is.GreaterThan(4096 * 0.7f * 0.7f));
            Assert.That(result.Eyes.Count, Is.EqualTo(6), result.Error);
            Assert.That(result.Eyes.All(eye => eye.z < 0), Is.True);
            Assert.That(result.Eyes.Any(eye => Vector2.Distance(new Vector2(eye.x, eye.z), new Vector2(0, -3)) > 40), Is.True);
            Assert.That(result.Blocked, Is.Empty);
        }

        [Test]
        public void WalkReplyOmitsAnEmptyBlockerList()
        {
            Box("Floor", new Vector3(0, -0.25f, 0), new Vector3(12, 0.5f, 12));
            var reply = Handle("{'views':[{'random':1}]}");
            Assert.That(reply["reach"].Value<string>("source"), Is.EqualTo("walk"));
            Assert.That(reply["views"][0]["error"], Is.Null);
            Assert.That(reply["blocked_by_unseen"], Is.Null);
        }

        [Test]
        public void RejectsMixedAndUnknownViewForms()
        {
            Assert.That(PlayCaptureTool.HandleCommand(JObject.Parse("{'camera':'Main','views':[{'random':1}]}")),
                Is.TypeOf<ErrorResponse>());
            var error = (ErrorResponse)PlayCaptureTool.HandleCommand(JObject.Parse("{'views':[{'camera':'Main','extra':true}]}"));
            Assert.That(error.Error, Does.Contain("yaw").And.Contain("look"));
        }

        [TestCase(false)]
        [TestCase(true)]
        public void FreeCameraDoesNotDirtyTheSceneOrSurviveAnException(bool throwWhileRendering)
        {
            const string path = "Assets/Turn3CaptureViewsScene.unity";
            Assert.That(EditorSceneManager.SaveScene(scene, path), Is.True);
            Assert.That(scene.isDirty, Is.False);
            int cameras = Resources.FindObjectsOfTypeAll<Camera>().Length;
            var seam = typeof(PlaytestCapture).Assembly.GetType("MCPForUnity.Runtime.Helpers.ProvenRender")
                .GetField("RenderFrame", BindingFlags.Static | BindingFlags.NonPublic);
            var previous = seam.GetValue(null);
            try
            {
                if (throwWhileRendering)
                    seam.SetValue(null, (Action<Camera, RenderTexture>)((temporary, _) =>
                    {
                        Assert.That(temporary, Is.Not.SameAs(camera));
                        Assert.That(Camera.main, Is.SameAs(camera));
                        Assert.That(temporary.enabled, Is.False);
                        throw new InvalidOperationException("test render exception");
                    }));

                var result = Handle("{'views':[{'eye':[0,2,-3],'yaw':30,'pitch':0}]}");
                var row = result["views"][0];
                if (throwWhileRendering) Assert.That(row.Value<string>("error"), Is.EqualTo("test render exception"));
                else Assert.That(row["error"], Is.Null, row.ToString());
                Assert.That(scene.isDirty, Is.False);
                Assert.That(Resources.FindObjectsOfTypeAll<Camera>().Length, Is.EqualTo(cameras));
                Assert.That(Camera.main, Is.SameAs(camera));
            }
            finally { seam.SetValue(null, previous); }
        }

        [TestCase(false)]
        [TestCase(true)]
        public void WalkStaysOnTheReachableSideAndReportsOnlyAnUndrawnWall(bool drawn)
        {
            Box("Floor", new Vector3(0, -0.25f, 0), new Vector3(12, 0.5f, 12));
            var wall = Box("Boundary", new Vector3(0, 1.5f, 0), new Vector3(16, 3, 0.2f));
            wall.GetComponent<Renderer>().enabled = drawn;
            var controller = new GameObject("Walker").AddComponent<CharacterController>();
            controller.center = Vector3.up;
            controller.transform.position = new Vector3(0, 0, -3);
            var original = controller.transform.position;

            var first = ReachableSpots.Find(camera, 5, 1);
            var second = ReachableSpots.Find(camera, 5, 1);
            Assert.That(first.Source, Is.EqualTo("walk"));
            Assert.That(first.Eyes.Count, Is.EqualTo(5), first.Error);
            Assert.That(first.Eyes.All(eye => eye.z < -0.1f), Is.True);
            Assert.That(first.Eyes, Is.EqualTo(second.Eyes));
            Assert.That(first.Yaws, Is.EqualTo(second.Yaws));
            Assert.That(controller.transform.position, Is.EqualTo(original));
            Assert.That(first.Blocked.Any(item => item.Value<string>("name") == "Boundary"), Is.EqualTo(!drawn));
        }

        [Test]
        public void WalkFavorsOpenEyesWhenAnOverhangCanHideTheView()
        {
            Box("Ground", new Vector3(0, -0.25f, 0), new Vector3(12, 0.5f, 12));
            var overhang = Box("Low Overhang", new Vector3(-3, 2.9f, 0), new Vector3(6, 0.2f, 12));
            var result = ReachableSpots.Find(camera, 6, 1);
            var bounds = overhang.GetComponent<Collider>().bounds;

            Assert.That(result.Eyes.Count, Is.EqualTo(6), result.Error);
            Assert.That(result.Eyes.All(eye => !bounds.Contains(new Vector3(eye.x, bounds.center.y, eye.z))), Is.True);
        }
        [Test]
        public void WalkAvoidsEyesSurroundedByNearbyDrawnGeometry()
        {
            Box("Ground", new Vector3(0, -0.25f, 0), new Vector3(12, 0.5f, 12));
            var before = ReachableSpots.Find(camera, 5, 1);
            Assert.That(before.Eyes.Count, Is.EqualTo(5), before.Error);
            var enclosure = Box("Drawn Enclosure", before.Eyes[0], Vector3.one * 1.4f);
            Object.DestroyImmediate(enclosure.GetComponent<Collider>());

            var after = ReachableSpots.Find(camera, 5, 1);

            Assert.That(after.Eyes.Count, Is.EqualTo(5), after.Error);
            Assert.That(after.Eyes.Contains(before.Eyes[0]), Is.False);
        }

        [TestCase(0.3f)]
        [TestCase(0.6f)]
        public void WalkClimbsStairsThatTheCharacterControllerCanClimb(float tread)
        {
            Box("Ground", new Vector3(-5, -0.5f, 0), new Vector3(10, 1, 4));
            for (int step = 1; step <= 8; step++)
                Box($"Step {step}", new Vector3(tread * (step - 0.5f), 0.1f * step, 0),
                    new Vector3(tread, 0.2f * step, 4));
            Box("Landing", new Vector3(tread * 8 + 5, 0.8f, 0), new Vector3(10, 1.6f, 4));
            var body = new GameObject("Walker").AddComponent<CharacterController>();
            body.transform.position = new Vector3(-3, 1, 0);
            body.height = 2;
            body.radius = 0.5f;
            body.skinWidth = 0.02f;
            body.stepOffset = 0.3f;
            camera.transform.position = new Vector3(-3, 1.6f, 0);
            var original = body.transform.position;

            var result = ReachableSpots.Find(camera, 8, 1);
            Assert.That(body.transform.position, Is.EqualTo(original));
            for (int step = 0; step < 400; step++)
                body.Move(new Vector3(0.03f, -0.05f, 0));
            Assert.That(body.bounds.min.y, Is.EqualTo(1.6f).Within(0.08f));
            Assert.That(result.Eyes.Max(eye => eye.y) - 1.75f, Is.EqualTo(body.bounds.min.y).Within(0.08f));
        }

        [Test]
        public void WalkRejectsARampOutsideTheControllersSlopeLimit()
        {
            Box("Ground", new Vector3(-3, -0.25f, 0), new Vector3(8, 0.5f, 6));
            Box("Ramp", new Vector3(1, 1, 0), new Vector3(2.83f, 0.1f, 6))
                .transform.rotation = Quaternion.Euler(0, 0, 45);
            Box("Landing", new Vector3(6, 1.75f, 0), new Vector3(8, 0.5f, 6));
            var body = new GameObject("Walker").AddComponent<CharacterController>();
            body.transform.position = new Vector3(-3, 1, 0);
            body.stepOffset = 0.5f;
            body.slopeLimit = 30;
            camera.transform.position = new Vector3(-3, 1.6f, 0);

            var restricted = ReachableSpots.Find(camera, 8, 1);
            Assert.That(restricted.Eyes, Is.Not.Empty);
            Assert.That(restricted.Eyes.All(eye => eye.x < 1), Is.True);
            body.slopeLimit = 55;
            var unrestricted = ReachableSpots.Find(camera, 8, 1);
            Assert.That(unrestricted.Eyes.Any(eye => eye.x > 2), Is.True);
        }

        [Test]
        public void TaggedColliderSetsTheStartAndClearanceBeforeOtherControllers()
        {
            Box("Ground", new Vector3(0, -0.25f, 0), new Vector3(16, 0.5f, 6));
            Box("Ceiling", new Vector3(4, 2.1f, 0), new Vector3(8, 0.2f, 6));
            var tagged = new GameObject("Hero").AddComponent<CapsuleCollider>();
            tagged.tag = "Player";
            tagged.height = 2.4f;
            tagged.radius = 0.4f;
            tagged.transform.position = new Vector3(-3, 1.2f, 0);
            var decoy = new GameObject("NPC").AddComponent<CharacterController>();
            decoy.transform.position = new Vector3(-2, 1, 0);
            camera.transform.position = new Vector3(-2, 1.6f, -1);

            var tall = ReachableSpots.Find(camera, 6, 3);
            Assert.That(tall.From, Is.EqualTo("Hero"));
            Assert.That(tall.Eyes.Count, Is.EqualTo(6));
            Assert.That(tall.Eyes.All(eye => eye.x < 0), Is.True);
            tagged.height = 1.8f;
            tagged.transform.position = new Vector3(-3, 0.9f, 0);
            var shortBody = ReachableSpots.Find(camera, 6, 3);
            Assert.That(shortBody.Area, Is.GreaterThan(tall.Area + 20));
        }

        [Test]
        public void DestinationFitChecksHeadroomWhereTheFloorTilts()
        {
            Box("Ground", new Vector3(-2, -0.25f, 0), new Vector3(4, 0.5f, 3));
            Box("Ramp", new Vector3(0.5f, 0.5f, 0), new Vector3(1.42f, 0.1f, 3))
                .transform.rotation = Quaternion.Euler(0, 0, 45);
            var ceiling = Box("Ceiling", new Vector3(0, 2.2f, 0), new Vector3(2, 0.2f, 3))
                .GetComponent<Collider>();
            UnityEngine.Physics.SyncTransforms();
            Assert.That(UnityEngine.Physics.Raycast(new Vector3(-0.2f, 0.25f, 0), Vector3.down, out var from), Is.True);

            const BindingFlags flags = BindingFlags.Static | BindingFlags.NonPublic;
            var walker = typeof(ReachableSpots).GetMethod("FindWalker", flags).Invoke(null, new object[] { camera });
            var advance = typeof(ReachableSpots).GetMethod("Advance", flags);
            bool Move() => (bool)advance.Invoke(null, new object[]
            {
                from, Vector3.right * 0.3f, walker, 0.35f, 0.7f, new RaycastHit[32], new Collider[32],
                Activator.CreateInstance(advance.GetParameters()[7].ParameterType), null,
            });

            Assert.That(Move(), Is.False);
            ceiling.enabled = false;
            Assert.That(Move(), Is.True);
        }

        [Test]
        public void ChoosesTheControllerNearestTheCameraView()
        {
            Box("Ground", new Vector3(0, -0.25f, 0), new Vector3(16, 0.5f, 16));
            var behind = new GameObject("Behind").AddComponent<CharacterController>();
            behind.transform.position = new Vector3(0, 1, -4);
            var ahead = new GameObject("Ahead").AddComponent<CharacterController>();
            ahead.transform.position = new Vector3(0, 1, 2);
            Assert.That(ReachableSpots.Find(camera, 1, 1).From, Is.EqualTo("Ahead"));
        }

        [Test]
        public void AHighCameraSamplesTheNavMeshFromTheFloor()
        {
            Box("Ground", new Vector3(0, -0.2f, -3), new Vector3(10, 0.2f, 10));
            camera.transform.position = new Vector3(0, 8, -3);
            var mesh = NavMeshBuilder.BuildNavMeshData(NavMesh.GetSettingsByIndex(0),
                new System.Collections.Generic.List<NavMeshBuildSource> { NavBox(new Vector3(0, -0.2f, -3)) },
                new Bounds(Vector3.zero, new Vector3(40, 8, 40)), Vector3.zero, Quaternion.identity);
            var instance = NavMesh.AddNavMeshData(mesh);
            try
            {
                var result = ReachableSpots.Find(camera, 3, 1);
                Assert.That(result.Source, Is.EqualTo("navmesh"));
                Assert.That(result.Eyes.Count, Is.EqualTo(3), result.Error);
                Assert.That(result.Eyes.All(eye => eye.y < 2), Is.True);
            }
            finally
            {
                instance.Remove();
                Object.DestroyImmediate(mesh);
            }
        }

        [TestCase(false)]
        [TestCase(true)]
        public void ALocalVisualDoesNotHideTheDrawnCompoundSibling(bool disabled)
        {
            var root = new GameObject("House");
            var sibling = Box("Drawn wall", Vector3.up, new Vector3(4, 2, 4));
            Object.DestroyImmediate(sibling.GetComponent<Collider>());
            sibling.transform.SetParent(root.transform);
            var solid = Box("Collision", Vector3.up, new Vector3(4, 2, 4));
            solid.transform.SetParent(root.transform);
            var collider = solid.GetComponent<Collider>();
            var renderer = solid.GetComponent<Renderer>();
            if (disabled) renderer.enabled = false;
            else
            {
                Object.DestroyImmediate(renderer);
                var decal = Box("Small decal", Vector3.up * 2.1f, Vector3.one * 0.2f);
                Object.DestroyImmediate(decal.GetComponent<Collider>());
                decal.transform.SetParent(solid.transform);
            }
            UnityEngine.Physics.SyncTransforms();
            var contact = collider.bounds.min + Vector3.up;
            Assert.That(UnseenColliders.HasUnseenPart(collider), Is.False);
            Assert.That(UnseenColliders.HasUnseenPart(collider, contact), Is.False);
            sibling.GetComponent<Renderer>().enabled = false;
            Assert.That(UnseenColliders.HasUnseenPart(collider), Is.True);
            Assert.That(UnseenColliders.HasUnseenPart(collider, contact), Is.True);
        }

        [Test]
        public void FreeViewsCopyUrpPostProcessing()
        {
            var urp = Type.GetType("UnityEngine.Rendering.Universal.UniversalAdditionalCameraData, Unity.RenderPipelines.Universal.Runtime");
            if (urp == null || UnityEngine.Rendering.GraphicsSettings.currentRenderPipeline == null)
                Assert.Ignore("Requires the URP fixture.");
            var source = camera.gameObject.AddComponent(urp);
            var postProcessing = urp.GetProperty("renderPostProcessing");
            postProcessing.SetValue(source, true);
            var seam = typeof(PlaytestCapture).Assembly.GetType("MCPForUnity.Runtime.Helpers.ProvenRender")
                .GetField("RenderFrame", BindingFlags.Static | BindingFlags.NonPublic);
            var previous = seam.GetValue(null);
            try
            {
                bool copiedPostProcessing = false;
                seam.SetValue(null, (Action<Camera, RenderTexture>)((temporary, _) =>
                {
                    var copy = temporary.GetComponent(urp);
                    copiedPostProcessing = copy != null && copy != source && (bool)postProcessing.GetValue(copy);
                    GL.Clear(true, true, Color.gray);
                }));
                var reply = Handle("{'views':[{'eye':[0,2,-3],'yaw':30,'pitch':0}]}");
                Assert.That(reply["views"][0]["error"], Is.Null);
                Assert.That(copiedPostProcessing, Is.True);
            }
            finally { seam.SetValue(null, previous); }
        }

        [Test]
        public void MultipleRandomGroupsShareOneFiveBlockerLimit()
        {
            var first = new ReachableSpots.Result { Source = "walk" };
            var second = new ReachableSpots.Result { Source = "walk", CutShort = true, TimeLimit = true };
            for (int i = 0; i < 5; i++)
            {
                first.Blocked.Add(new JObject { ["path"] = $"First/{i}" });
                second.Blocked.Add(new JObject { ["path"] = $"Second/{i}" });
            }
            var reply = new JObject();
            var addReach = typeof(CaptureViews).GetMethod("AddReach", BindingFlags.Static | BindingFlags.NonPublic);
            addReach.Invoke(null, new object[] { reply, first });
            addReach.Invoke(null, new object[] { reply, second });
            Assert.That(((JArray)reply["blocked_by_unseen"]).Count, Is.EqualTo(5));
            Assert.That(reply["reach"].Value<string>("cut_short_reason"), Is.EqualTo("time_limit"));
        }

        [Test]
        public void NavMeshDoesNotSampleADisconnectedIsland()
        {
            var settings = NavMesh.GetSettingsByIndex(0);
            var mesh = NavMeshBuilder.BuildNavMeshData(settings, new System.Collections.Generic.List<NavMeshBuildSource>
            {
                NavBox(new Vector3(0, -0.1f, -3)),
                NavBox(new Vector3(30, -0.1f, -3)),
            }, new Bounds(Vector3.zero, new Vector3(80, 8, 40)), Vector3.zero, Quaternion.identity);
            var instance = NavMesh.AddNavMeshData(mesh);
            try
            {
                var result = ReachableSpots.Find(camera, 3, 1);
                Assert.That(result.Source, Is.EqualTo("navmesh"));
                Assert.That(result.Eyes.Count, Is.EqualTo(3), result.Error);
                Assert.That(result.Eyes.All(eye => eye.x < 10), Is.True);
                Assert.That(result.Area, Is.GreaterThan(0));
            }
            finally
            {
                instance.Remove();
                Object.DestroyImmediate(mesh);
            }
        }

        [Test]
        public void OrthographicWithoutCollidersExplainsHowToGetRandomViews()
        {
            camera.orthographic = true;
            var result = ReachableSpots.Find(camera, 1, 1);
            Assert.That(result.Eyes, Is.Empty);
            Assert.That(result.Error, Does.Contain("3D").And.Contain("level.spots"));
        }

        [Test]
        public void ValidateReportsAnUndrawnExtensionAndIsQuietForCommonColliderConfigurations()
        {
            var usual = Box("Tight Box", Vector3.zero, Vector3.one);
            usual.GetComponent<BoxCollider>().size = Vector3.one * 1.15f;
            var longBox = Box("Long Collider", Vector3.right * 6, Vector3.one);
            longBox.GetComponent<BoxCollider>().size = new Vector3(4, 1, 1);
            var trigger = new GameObject("Trigger").AddComponent<BoxCollider>();
            trigger.isTrigger = true;

            var compound = new GameObject("Compound");
            compound.transform.position = Vector3.right * 15;
            compound.AddComponent<Rigidbody>().isKinematic = true;
            var mesh = Box("Compound mesh", compound.transform.position, Vector3.one * 3);
            mesh.transform.SetParent(compound.transform, true);
            var piece = new GameObject("Compound piece");
            piece.transform.SetParent(compound.transform, false);
            piece.AddComponent<BoxCollider>();

            var character = new GameObject("Character");
            character.transform.position = Vector3.right * 25;
            character.AddComponent<CharacterController>();
            var skin = new GameObject("Body").AddComponent<SkinnedMeshRenderer>();
            skin.transform.SetParent(character.transform, false);
            skin.sharedMesh = usual.GetComponent<MeshFilter>().sharedMesh;
            skin.localBounds = new Bounds(Vector3.zero, Vector3.one);
            var terrainData = new TerrainData();
            try
            {
                Terrain.CreateTerrainGameObject(terrainData);
                var reply = JObject.FromObject(PhysicsValidationOps.Validate(JObject.Parse("{'dimension':'3d'}")));
                var summary = reply["data"]["summary"];
                Assert.That(summary.Value<int>("unseen_collider"), Is.EqualTo(1), reply.ToString());
                Assert.That(reply["data"]["warnings"].Any(w => w.ToString().Contains("Long Collider")
                    && w.ToString().Contains("check whether this is meant")), Is.True);
            }
            finally { Object.DestroyImmediate(terrainData); }
        }

        private static JObject Handle(string json)
        {
            var result = PlayCaptureTool.HandleCommand(JObject.Parse(json));
            Assert.That(result, Is.TypeOf<SuccessResponse>(), JObject.FromObject(result).ToString());
            return JObject.FromObject(result)["data"] as JObject;
        }

        private static GameObject Box(string name, Vector3 position, Vector3 size)
        {
            var box = GameObject.CreatePrimitive(PrimitiveType.Cube);
            box.name = name;
            box.transform.position = position;
            box.transform.localScale = size;
            return box;
        }

        private static NavMeshBuildSource NavBox(Vector3 at) => new NavMeshBuildSource
        {
            shape = NavMeshBuildSourceShape.Box,
            size = new Vector3(10, 0.2f, 10),
            transform = Matrix4x4.TRS(at, Quaternion.identity, Vector3.one),
        };
    }
}
