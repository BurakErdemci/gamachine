using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using MCPForUnity.Editor.Tools;
using MCPForUnity.Editor.Tools.Playtest;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;
using UnityEngine.TestTools;
using UnityEngine.UIElements;
using Object = UnityEngine.Object;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class CaptureVisibilityTests
    {
        private readonly List<Object> _objects = new List<Object>();
        private Camera _camera;
        private string _directory;

        [SetUp]
        public void SetUp()
        {
            _directory = Path.Combine(PlaytestStepper.CaptureDir, "VisibilityTests");
            SetUpCamera();
        }

        private void SetUpCamera()
        {
            _camera = Track(new GameObject("CaptureVisibilityCamera")).AddComponent<Camera>();
            _camera.transform.position = new Vector3(0, 0, -5);
            _camera.orthographic = true;
            _camera.orthographicSize = 2;
            _camera.clearFlags = CameraClearFlags.SolidColor;
            _camera.backgroundColor = Color.black;
            _camera.targetTexture = Track(new RenderTexture(320, 180, 24));
            _camera.cullingMask = 1 << 30;
        }

        [TearDown]
        public void TearDown()
        {
            if (_camera != null) _camera.targetTexture = null;
            for (int i = _objects.Count - 1; i >= 0; i--)
            {
                if (_objects[i] != null) Object.DestroyImmediate(_objects[i]);
            }
            _objects.Clear();
        }

        [Test]
        public void ScreenPanelsDrawOverSceneInOrderAndRestoreSettings()
        {
            AddCube(Color.blue).transform.localScale = new Vector3(2, 1.6f, 1);
            var lower = AddPanel(Color.red, -1);
            var upper = AddPanel(new Color(0, 1, 0, 0.5f), 1);
            var settings = upper.panelSettings;
            settings.clearColor = true;
            settings.clearDepthStencil = false;
            settings.colorClearValue = Color.yellow;
            settings.scale = 0.9f;

            lower.enabled = false;
            upper.enabled = false;
            var before = PlaytestCapture.Capture(_camera, _directory, "ui-before", 0, false);
            lower.enabled = true;
            upper.enabled = true;
            AddColorElement(lower, Color.red);
            AddColorElement(upper, new Color(0, 1, 0, 0.5f));

            var fields = new JObject();
            var after = CaptureDiagnosis.Capture(_camera, _directory, "ui-after", 0, false, fields);
            Color32 beforePixel = ReadCenter(before.Path);
            Color32 afterPixel = ReadCenter(after.Path);
            Assert.That(beforePixel.b, Is.GreaterThan(180));
            Assert.That(beforePixel.r, Is.LessThan(20));
            Assert.That(beforePixel.g, Is.LessThan(20));
            Assert.That(afterPixel.r, Is.InRange(90, 210));
            Assert.That(afterPixel.g, Is.InRange(90, 210));
            Assert.That(afterPixel.b, Is.LessThan(20));
            Assert.That(fields.Value<int>("ui_panels"), Is.EqualTo(2), fields.ToString());
            Assert.That(fields["hud_note"], Is.Null, fields.ToString());
            Assert.That(fields["blank"], Is.Null, fields.ToString());
            Assert.That(fields["blank_reason"], Is.Null, fields.ToString());
            Assert.That(settings.targetTexture, Is.Null);
            Assert.That(settings.clearColor, Is.True);
            Assert.That(settings.clearDepthStencil, Is.False);
            Assert.That(settings.colorClearValue, Is.EqualTo(Color.yellow));
            Assert.That(settings.scale, Is.EqualTo(0.9f));
        }

        [Test]
        public void SameFrameCapturesKeepUniqueFiles()
        {
            string label = $"same-frame-{Guid.NewGuid():N}";
            var first = PlaytestCapture.Capture(_camera, _directory, label, 0, false);
            byte[] original = File.ReadAllBytes(first.Path);
            _camera.backgroundColor = Color.red;
            var second = PlaytestCapture.Capture(_camera, _directory, label, 0, false);
            var third = PlaytestCapture.Capture(_camera, _directory, label, 0, false);

            Assert.That(second.Frame, Is.EqualTo(first.Frame));
            Assert.That(third.Frame, Is.EqualTo(first.Frame));
            Assert.That(Path.GetFileName(first.Path), Is.EqualTo($"{label}_f{first.Frame}.png"));
            Assert.That(Path.GetFileName(second.Path), Is.EqualTo($"{label}_f{first.Frame}_1.png"));
            Assert.That(Path.GetFileName(third.Path), Is.EqualTo($"{label}_f{first.Frame}_2.png"));
            Assert.That(File.ReadAllBytes(first.Path), Is.EqualTo(original));
            Assert.That(ReadCenter(first.Path).r, Is.LessThan(20));
            Assert.That(ReadCenter(second.Path).r, Is.GreaterThan(180));
            Assert.That(ReadCenter(third.Path).r, Is.GreaterThan(180));
        }

        [TestCase(false)]
        [TestCase(true)]
        public void EditModeCaptureKeepsAssetsAndSceneClean(bool throwOnRepaint)
        {
            string folderName = $"CaptureVisibility-{Guid.NewGuid():N}";
            string folder = $"Assets/{folderName}";
            var previous = EditorSceneManager.GetSceneManagerSetup();
            bool hasUntitled = string.IsNullOrEmpty(SceneManager.GetActiveScene().path);
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene,
                hasUntitled ? NewSceneMode.Single : NewSceneMode.Additive);
            var originalActive = RenderTexture.active;
            try
            {
                if (hasUntitled) SetUpCamera();
                AssetDatabase.CreateFolder("Assets", folderName);
                var document = AddPanel(Color.green, 0);
                var settings = document.panelSettings;
                settings.clearColor = true;
                settings.clearDepthStencil = false;
                AssetDatabase.CreateAsset(settings, $"{folder}/Panel.asset");
                SceneManager.MoveGameObjectToScene(document.gameObject, scene);
                if (_camera.gameObject.scene != scene) SceneManager.MoveGameObjectToScene(_camera.gameObject, scene);

                var canvas = Track(new GameObject("CaptureOverlay")).AddComponent<Canvas>();
                canvas.renderMode = RenderMode.ScreenSpaceOverlay;
                SceneManager.MoveGameObjectToScene(canvas.gameObject, scene);
                Assert.That(EditorSceneManager.SaveScene(scene, $"{folder}/Capture.unity"), Is.True);
                Assert.That(EditorUtility.IsPersistent(settings), Is.True);
                Assert.That(EditorUtility.IsDirty(settings), Is.False);
                Assert.That(scene.isDirty, Is.False);

                var expectedTarget = Track(new RenderTexture(32, 32, 0));
                var canvasTarget = Track(new RenderTexture(32, 32, 0));
                RenderTexture.active = expectedTarget;
                var panel = document.rootVisualElement.panel;
                var beforeUpdate = GetBeforePanelUpdate();
                Action<IPanel> fail = _ => throw new InvalidOperationException("forced dirty-check repaint error");
                void RebindFromCanvas() => RenderTexture.active = canvasTarget;

                if (throwOnRepaint) beforeUpdate.GetAddMethod(true).Invoke(panel, new object[] { fail });
                Canvas.willRenderCanvases += RebindFromCanvas;
                try
                {
                    var capture = PlaytestCapture.Capture(_camera, _directory, "dirty-check", 0, false);
                    Assert.That(capture.UiPanels, Is.EqualTo(throwOnRepaint ? 0 : 1), capture.HudNote);
                    if (throwOnRepaint) Assert.That(capture.HudNote, Does.Contain("forced dirty-check repaint error"));
                    Assert.That(EditorUtility.IsDirty(settings), Is.False);
                    Assert.That(scene.isDirty, Is.False);
                    Assert.That(RenderTexture.active, Is.SameAs(expectedTarget));
                    Assert.That(canvas.renderMode, Is.EqualTo(RenderMode.ScreenSpaceOverlay));
                }
                finally
                {
                    Canvas.willRenderCanvases -= RebindFromCanvas;
                    if (throwOnRepaint) beforeUpdate.GetRemoveMethod(true).Invoke(panel, new object[] { fail });
                }
            }
            finally
            {
                RenderTexture.active = originalActive;
                if (hasUntitled)
                {
                    EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
                    var named = Array.FindAll(previous, item => !string.IsNullOrEmpty(item.path));
                    if (Array.Exists(named, item => item.isLoaded)) EditorSceneManager.RestoreSceneManagerSetup(named);
                }
                else
                {
                    EditorSceneManager.CloseScene(scene, true);
                }
                AssetDatabase.DeleteAsset(folder);
            }
        }

        [Test]
        public void FullScreenMeshOnlyPanelIsVisibleWithoutSceneGeometry()
        {
            _camera.cullingMask = 0;
            var settings = Track(ScriptableObject.CreateInstance<PanelSettings>());
            settings.name = "CaptureFullscreenMesh";
            var document = Track(new GameObject("CaptureMeshDocument")).AddComponent<UIDocument>();
            document.panelSettings = settings;
            AddMeshElement(document);

            document.enabled = false;
            var before = PlaytestCapture.Capture(_camera, _directory, "mesh-before", 0, false);
            document.enabled = true;
            AddMeshElement(document);

            var fields = new JObject();
            var after = CaptureDiagnosis.Capture(_camera, _directory, "mesh-after", 0, false, fields);
            Assert.That(ReadPixel(before.Path, 0.25f).r, Is.LessThan(20));
            Assert.That(ReadPixel(before.Path, 0.75f).g, Is.LessThan(20));
            Color32 left = ReadPixel(after.Path, 0.25f), right = ReadPixel(after.Path, 0.75f);
            Assert.That(left.r, Is.GreaterThan(180));
            Assert.That(left.g, Is.LessThan(20));
            Assert.That(right.g, Is.GreaterThan(180));
            Assert.That(right.r, Is.LessThan(20));
            Assert.That(fields.Value<int>("ui_panels"), Is.EqualTo(1), fields.ToString());
            Assert.That(fields["hud_note"], Is.Null, fields.ToString());
            Assert.That(fields["blank"], Is.Null, fields.ToString());
            Assert.That(fields["blank_reason"], Is.Null, fields.ToString());
        }

        [Test]
        public void CaptureMeasuresTheCostOfOneDocument()
        {
            AddCube(Color.blue);
            var document = AddPanel(Color.red, 0);
            const int samples = 11;
            var scene = new double[samples];
            var withPanel = new double[samples];
            var extra = new double[samples];
            var time = new Stopwatch();
            for (int i = -1; i < samples; i++)
            {
                document.enabled = false;
                time.Restart();
                PlaytestCapture.Capture(_camera, _directory, "timing-scene", 0, false);
                double sceneMs = time.Elapsed.TotalMilliseconds;
                document.enabled = true;
                AddColorElement(document, Color.red);
                time.Restart();
                var panelCapture = PlaytestCapture.Capture(_camera, _directory, "timing-panel", 0, false);
                double panelMs = time.Elapsed.TotalMilliseconds;
                Assert.That(panelCapture.UiPanels, Is.EqualTo(1), panelCapture.HudNote);
                if (i < 0) continue;
                scene[i] = sceneMs;
                withPanel[i] = panelMs;
                extra[i] = withPanel[i] - scene[i];
            }
            Array.Sort(scene);
            Array.Sort(withPanel);
            Array.Sort(extra);
            int middle = samples / 2;
            TestContext.Out.WriteLine($"Capture median elapsed time over {samples} pairs: no panel {scene[middle]:F2} ms, "
                + $"one panel {withPanel[middle]:F2} ms, median paired cost {extra[middle]:F2} ms");
        }

        [Test]
        public void PanelSettingsAreRestoredAfterRepaintThrows()
        {
            var document = AddPanel(Color.green, 0);
            var settings = document.panelSettings;
            settings.clearColor = true;
            settings.clearDepthStencil = false;
            settings.colorClearValue = Color.blue;
            settings.scale = 0.8f;
            var panel = document.rootVisualElement.panel;
            var beforeUpdate = GetBeforePanelUpdate();
            bool retargeted = false;
            Action<IPanel> fail = _ =>
            {
                retargeted = settings.targetTexture != null && !settings.clearColor && settings.clearDepthStencil;
                throw new InvalidOperationException("forced panel repaint error");
            };
            beforeUpdate.GetAddMethod(true).Invoke(panel, new object[] { fail });
            try
            {
                var capture = PlaytestCapture.Capture(_camera, _directory, "panel-repaint-error", 0, false);
                Assert.That(retargeted, Is.True);
                Assert.That(capture.UiPanels, Is.Zero);
                Assert.That(capture.HudNote, Does.Contain("forced panel repaint error"));
                Assert.That(settings.targetTexture, Is.Null);
                Assert.That(settings.clearColor, Is.True);
                Assert.That(settings.clearDepthStencil, Is.False);
                Assert.That(settings.colorClearValue, Is.EqualTo(Color.blue));
                Assert.That(settings.scale, Is.EqualTo(0.8f));
            }
            finally
            {
                beforeUpdate.GetRemoveMethod(true).Invoke(panel, new object[] { fail });
            }
        }

        private static EventInfo GetBeforePanelUpdate() =>
            typeof(UIDocument).Assembly.GetType("UnityEngine.UIElements.BaseVisualElementPanel")
                .GetEvent("beforeUpdate", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);

        [TestCase(3)]
        [TestCase(12)]
        public void HudNoteListsOmittedPanelNamesUpToTen(int count)
        {
            var beforeUpdate = GetBeforePanelUpdate();
            var failing = new List<IPanel>();
            Action<IPanel> fail = _ => throw new InvalidOperationException("omitted panel repaint");
            try
            {
                var detached = AddPanel(Color.green, 0);
                detached.rootVisualElement.RemoveFromHierarchy();
                Assert.That(detached.rootVisualElement.panel, Is.Null);
                for (int i = 1; i < count; i++)
                {
                    var panel = AddPanel(Color.green, i).rootVisualElement.panel;
                    beforeUpdate.GetAddMethod(true).Invoke(panel, new object[] { fail });
                    failing.Add(panel);
                }

                var capture = PlaytestCapture.Capture(_camera, _directory, "omitted-panels", 0, false);
                Assert.That(capture.UiPanels, Is.Zero);
                Assert.That(capture.HudNote, Does.Contain($"omitted {count} panel(s)"));
                Assert.That(capture.HudNote, Does.Contain("'CapturePanel0'").And.Contains("no attached runtime visual tree"));
                Assert.That(capture.HudNote, Does.Contain("omitted panel repaint"));
                if (count <= 10)
                {
                    for (int i = 1; i < count; i++)
                        Assert.That(capture.HudNote, Does.Contain($"'CapturePanel{i}'"));
                }
                else
                {
                    Assert.That(capture.HudNote, Does.Contain("and 2 more"));
                    Assert.That(capture.HudNote.Split('\'').Length - 1, Is.EqualTo(20));
                }
            }
            finally
            {
                foreach (var panel in failing)
                    beforeUpdate.GetRemoveMethod(true).Invoke(panel, new object[] { fail });
            }
        }

        [Test]
        public void FlatDetectionChecksPixelsBetweenGridSamplesAndMeasuresFullScan()
        {
            const int width = 1920, height = 1080, samples = 11;
            var flat = Track(new Texture2D(width, height, TextureFormat.RGBA32, false));
            var speck = Track(new Texture2D(width, height, TextureFormat.RGBA32, false));
            var pixels = new Color32[width * height];
            flat.SetPixels32(pixels);
            flat.SetPixel(1, 0, new Color32(2, 2, 2, 2));
            pixels[1] = new Color32(0, 0, 0, 3);
            speck.SetPixels32(pixels);
            var added = new double[samples];
            for (int i = -1; i < samples; i++)
            {
                long start = Stopwatch.GetTimestamp();
                bool isFlat = CaptureDiagnosis.IsFlat(flat);
                long afterFlat = Stopwatch.GetTimestamp();
                bool hasSpeck = !CaptureDiagnosis.IsFlat(speck);
                long afterSpeck = Stopwatch.GetTimestamp();
                Assert.That(isFlat, Is.True);
                Assert.That(hasSpeck, Is.True);
                // The speck passes the grid and exits the full scan at its first comparison.
                if (i >= 0)
                {
                    long flatTicks = afterFlat - start;
                    long speckTicks = afterSpeck - afterFlat;
                    added[i] = (flatTicks - speckTicks) * 1000.0 / Stopwatch.Frequency;
                }
            }
            Array.Sort(added);
            TestContext.Out.WriteLine($"1920 x 1080 flat detection full scan added median: {added[samples / 2]:F2} ms");
        }

        [Test]
        public void CaptureWithCullingMaskZeroExplainsFlatImage()
        {
            _camera.cullingMask = 0;
            var result = PlayCapture();
            Assert.That(result.Value<bool>("blank"), Is.True, result.ToString());
            Assert.That(result["blank_reason"].ToString(), Does.Contain("CaptureVisibilityCamera").And.Contains("culling mask 0"));
            Assert.That(result.Value<bool>("play_mode"), Is.False);
        }

        [Test]
        public void CaptureWithoutRendererInViewReportsCounts()
        {
            var cube = AddCube(Color.blue);
            cube.transform.position = new Vector3(200, 0, 0);
            var result = PlayCapture();
            Assert.That(result.Value<bool>("blank"), Is.True, result.ToString());
            Assert.That(result["blank_reason"].ToString(), Does.Contain("no enabled renderer").And.Contains("0 in frustum"));
        }

        [Test]
        public void BrokenShaderIsReportedForFlatAndNonFlatCaptures()
        {
            var cube = AddCube(Color.blue);
            const string brokenShader = @"Shader ""Hidden/McpBrokenCaptureShader"" {
                SubShader { Pass {
                HLSLPROGRAM
                #pragma vertex vert
                #pragma fragment frag
                float4 vert(float4 p : POSITION) : SV_POSITION { return p; }
                float4 frag() : SV_Target { return unknownCaptureTestSymbol; }
                ENDHLSL
                } }
            }";
            var ignore = LogAssert.ignoreFailingMessages;
            try
            {
                LogAssert.ignoreFailingMessages = true;
                var shader = Track(ShaderUtil.CreateShaderAsset(brokenShader));
                var material = Track(new Material(shader) { name = "CaptureBrokenMaterial" });
                ShaderUtil.CompilePass(material, 0, true);
                Assert.That(ShaderUtil.ShaderHasError(shader), Is.True);
                cube.GetComponent<MeshRenderer>().sharedMaterial = material;
            }
            finally
            {
                LogAssert.ignoreFailingMessages = ignore;
            }

            _camera.cullingMask = 0;
            var flat = PlayCapture();
            Assert.That(flat.Value<bool>("blank"), Is.True, flat.ToString());
            Assert.That(flat["blank_reason"].ToString(), Does.Contain("CaptureBrokenMaterial").And.Contains("line"));
            Assert.That(flat["shader_errors"].ToString(), Does.Contain("CaptureCube").And.Contains("McpBrokenCaptureShader"));

            cube.transform.position = new Vector3(200, 0, 0);
            AddCube(Color.blue);
            _camera.cullingMask = 1 << 30;
            var scene = PlayCapture();
            Assert.That(scene["blank"], Is.Null, scene.ToString());
            Assert.That(scene["shader_errors"].ToString(), Does.Contain("CaptureBrokenMaterial"));
        }

        [Test]
        public void DiagnosisOfFiveThousandRenderersFitsTimeBudget()
        {
            var cube = AddCube(Color.blue);
            var mesh = cube.GetComponent<MeshFilter>().sharedMesh;
            var material = cube.GetComponent<MeshRenderer>().sharedMaterial;
            for (int i = 1; i < 5000; i++)
            {
                var item = Track(new GameObject("CaptureBenchmarkRenderer"));
                item.layer = cube.layer;
                item.transform.position = new Vector3(i % 100, i / 100, 0);
                item.AddComponent<MeshFilter>().sharedMesh = mesh;
                item.AddComponent<MeshRenderer>().sharedMaterial = material;
            }
            _camera.cullingMask = 0;
            var image = Track(new Texture2D(320, 180, TextureFormat.RGBA32, false));
            image.SetPixels32(new Color32[image.width * image.height]);
            CaptureDiagnosis.AddSceneDiagnosis(_camera, CaptureDiagnosis.IsFlat(image), new JObject());
            var fields = new JObject();
            var time = Stopwatch.StartNew();
            CaptureDiagnosis.AddSceneDiagnosis(_camera, CaptureDiagnosis.IsFlat(image), fields);
            time.Stop();
            TestContext.Out.WriteLine($"Capture diagnosis of 5000 renderers: {time.Elapsed.TotalMilliseconds:F2} ms");
            Assert.That(fields.Value<bool>("blank"), Is.True, fields.ToString());
            Assert.That(fields["blank_reason"].ToString(), Does.Contain("5000 enabled"));
            Assert.That(fields["diagnosis_error"], Is.Null, fields.ToString());
            Assert.That(time.Elapsed.TotalMilliseconds, Is.LessThanOrEqualTo(50));
        }

        [UnityTest]
        public IEnumerator ExecuteAndReplayReturnEditModePicturesWithoutAddingThemToHistory()
        {
            var execute = ExecuteCode.HandleCommand(new JObject
            {
                ["action"] = "execute", ["code"] = "return 42;", ["capture"] = true,
                ["capture_camera"] = _camera.name, ["capture_max_size"] = 80,
            });
            while (!execute.IsCompleted) yield return null;

            var execution = JObject.FromObject(execute.Result);
            AssertCapture(execution, 80);

            var history = ExecuteCode.HandleCommand(new JObject { ["action"] = "get_history" });
            while (!history.IsCompleted) yield return null;
            var data = (JObject)JObject.FromObject(history.Result)["data"];
            Assert.That(data.ToString(), Does.Not.Contain("image_base64"));
            int index = data.Value<int>("total") - 1;

            var replay = ExecuteCode.HandleCommand(new JObject
            {
                ["action"] = "replay", ["index"] = index, ["capture"] = true,
                ["capture_camera"] = _camera.name, ["capture_max_size"] = 64,
            });
            while (!replay.IsCompleted) yield return null;
            AssertCapture(JObject.FromObject(replay.Result), 64);
        }

        private static void AssertCapture(JObject response, int width)
        {
            Assert.That(response.Value<bool>("success"), Is.True, response.ToString());
            Assert.That(response["data"].Value<int>("result"), Is.EqualTo(42));
            Assert.That(response["capture_error"], Is.Null, response.ToString());
            Assert.That(response["capture"].Value<bool>("play_mode"), Is.False);
            Assert.That(response["capture"].Value<int>("width"), Is.EqualTo(width));
            Assert.That(response["capture"].Value<bool>("blank"), Is.True);
            Assert.That(response["capture"]["blank_reason"].ToString(), Does.Contain("no enabled renderer"));
            Assert.That(Convert.FromBase64String(response["capture"].Value<string>("image_base64")).Length, Is.GreaterThan(50));
        }

        private JObject PlayCapture()
        {
            var response = JObject.FromObject(PlayCaptureTool.HandleCommand(new JObject
            {
                ["camera"] = _camera.name, ["max_size"] = 80,
            }));
            Assert.That(response.Value<bool>("success"), Is.True, response.ToString());
            return (JObject)response["data"];
        }

        private UIDocument AddPanel(Color color, float order)
        {
            var settings = Track(ScriptableObject.CreateInstance<PanelSettings>());
            settings.name = $"CapturePanel{order}";
            settings.sortingOrder = order;
            var document = Track(new GameObject($"CaptureDocument{order}")).AddComponent<UIDocument>();
            document.panelSettings = settings;
            AddColorElement(document, color);
            return document;
        }

        private static void AddColorElement(UIDocument document, Color color)
        {
            document.rootVisualElement.Clear();
            document.rootVisualElement.Add(new VisualElement
            {
                style =
                {
                    position = Position.Absolute,
                    left = Length.Percent(45),
                    right = Length.Percent(45),
                    top = Length.Percent(39),
                    bottom = Length.Percent(39),
                    backgroundColor = color,
                },
            });
        }

        private static void AddMeshElement(UIDocument document)
        {
            var element = new VisualElement();
            element.StretchToParentSize();
            element.generateVisualContent += context =>
            {
                Rect bounds = context.visualElement.contentRect;
                float middle = bounds.center.x;
                AddQuad(context, bounds.xMin, middle, bounds.yMin, bounds.yMax, Color.red);
                AddQuad(context, middle, bounds.xMax, bounds.yMin, bounds.yMax, Color.green);
            };
            document.rootVisualElement.Add(element);
        }

        private static void AddQuad(MeshGenerationContext context, float left, float right, float top, float bottom,
            Color32 tint)
        {
            var mesh = context.Allocate(4, 6);
            mesh.SetNextVertex(new Vertex { position = new Vector3(left, top, Vertex.nearZ), tint = tint });
            mesh.SetNextVertex(new Vertex { position = new Vector3(right, top, Vertex.nearZ), tint = tint });
            mesh.SetNextVertex(new Vertex { position = new Vector3(right, bottom, Vertex.nearZ), tint = tint });
            mesh.SetNextVertex(new Vertex { position = new Vector3(left, bottom, Vertex.nearZ), tint = tint });
            mesh.SetNextIndex(0);
            mesh.SetNextIndex(1);
            mesh.SetNextIndex(2);
            mesh.SetNextIndex(2);
            mesh.SetNextIndex(3);
            mesh.SetNextIndex(0);
        }

        private GameObject AddCube(Color color)
        {
            var cube = Track(GameObject.CreatePrimitive(PrimitiveType.Cube));
            cube.name = "CaptureCube";
            cube.layer = 30;
            var shader = Shader.Find("Universal Render Pipeline/Unlit") ?? Shader.Find("Unlit/Color");
            Assert.That(shader, Is.Not.Null);
            var material = Track(new Material(shader) { color = color });
            cube.GetComponent<MeshRenderer>().sharedMaterial = material;
            return cube;
        }

        private Color32 ReadCenter(string path) => ReadPixel(path, 0.5f);

        private Color32 ReadPixel(string path, float x)
        {
            var image = Track(new Texture2D(2, 2));
            Assert.That(image.LoadImage(File.ReadAllBytes(path)), Is.True);
            return image.GetPixel((int)(image.width * x), image.height / 2);
        }

        private T Track<T>(T instance) where T : Object
        {
            _objects.Add(instance);
            return instance;
        }
    }
}
