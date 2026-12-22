using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.TestTools;
using Object = UnityEngine.Object;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class NoEffectTests
    {
        private readonly List<Object> owned = new List<Object>();
        private Camera camera;
        private MeshRenderer renderer;
        private Material material;
        private Light light;

        [SetUp]
        public void SetUp()
        {
            camera = Keep(new GameObject("Diagnosis camera")).AddComponent<Camera>();
            camera.transform.position = Vector3.back * 5;
            camera.clearFlags = CameraClearFlags.SolidColor;
            camera.cullingMask = 1 << 30;
            camera.backgroundColor = new Color(0.25f, 0.35f, 0.45f);
            var cube = Keep(GameObject.CreatePrimitive(PrimitiveType.Cube));
            cube.name = "Diagnosis cube";
            cube.layer = 30;
            renderer = cube.GetComponent<MeshRenderer>();
            material = Keep(new Material(Shader.Find(GraphicsSettings.currentRenderPipeline == null
                ? "Standard" : "Universal Render Pipeline/Lit")));
            material.name = "Diagnosis material";
            material.color = new Color(0.22f, 0.22f, 0.22f);
            renderer.sharedMaterial = material;
            light = Keep(new GameObject("Diagnosis light")).AddComponent<Light>();
            light.type = LightType.Point;
            light.range = 10;
            light.intensity = 0.4f;
            light.transform.position = Vector3.back * 2;
            light.cullingMask = camera.cullingMask;
        }

        [TearDown]
        public void TearDown()
        {
            foreach (var item in owned)
                if (item != null) Object.DestroyImmediate(item);
            owned.Clear();
        }

        [Test]
        public void HealthySceneOmitsField()
        {
            Assert.That(Diagnose()["no_effect"], Is.Null);
        }

        [Test]
        public void DiagnosisCapsNotes()
        {
            for (int i = 0; i < 10; i++)
            {
                var item = Keep(new GameObject($"Missing mesh {i}"));
                item.layer = 30;
                item.AddComponent<MeshRenderer>();
            }
            Assert.That(((JArray)Diagnose()["no_effect"]).Count, Is.EqualTo(8));
        }

        [Test]
        public void MeshMissingOnlyAtACameraThatCouldDrawIt()
        {
            var filter = renderer.GetComponent<MeshFilter>();
            var mesh = filter.sharedMesh;
            filter.sharedMesh = null;
            WarnsAbout("Diagnosis cube", "mesh");
            camera.cullingMask = 0;
            Assert.That(Diagnose()["no_effect"], Is.Null);
            camera.cullingMask = 1 << 30;
            Prove("mesh", "Diagnosis cube", "mesh", () => filter.sharedMesh = mesh);
        }

        [Test]
        public void MissingMaterialSlot()
        {
            renderer.sharedMaterial = null;
            Prove("material-slot", "Diagnosis cube", "material", () => renderer.sharedMaterial = material);
        }

        [Test]
        public void ErrorShader()
        {
            var shader = material.shader;
            material.shader = Shader.Find("Hidden/InternalErrorShader");
            Prove("error-shader", "Diagnosis material", "shader", () => material.shader = shader);
        }

        [Test]
        public void WrongPipelineShader()
        {
            var shader = material.shader;
            var incompatible = GraphicsSettings.currentRenderPipeline == null
                ? Shader.Find("Hidden/NoEffectUrpOnly") ?? Shader.Find("Universal Render Pipeline/Lit") : Shader.Find("Standard");
            if (incompatible == null) Assert.Ignore("Requires a shader for a different pipeline.");
            material.shader = incompatible;
            Prove("wrong-pipeline", "Diagnosis material", "pipeline", () => material.shader = shader);
        }

        [Test]
        public void EmissionKeyword()
        {
            material.SetColor("_EmissionColor", Color.red * 3);
            Prove("emission", "Diagnosis material", "_EMISSION", () => material.EnableKeyword("_EMISSION"));
        }

        [TestCase("_BumpMap", "_NORMALMAP")]
        [TestCase("_MetallicGlossMap", "_METALLICGLOSSMAP")]
        [TestCase("_OcclusionMap", "_OCCLUSIONMAP")]
        [TestCase("_ParallaxMap", "_PARALLAXMAP")]
        public void TextureKeyword(string property, string keyword)
        {
            if (!material.HasProperty(property)) Assert.Ignore("Shader has no requested property.");
            if (property == "_MetallicGlossMap" && GraphicsSettings.currentRenderPipeline != null)
                keyword = "_METALLICSPECGLOSSMAP";
            if (!material.shader.keywordSpace.FindKeyword(keyword).isValid)
                Assert.Ignore("Shader reads this texture without the tested keyword.");
            var texture = Keep(new Texture2D(16, 16, TextureFormat.RGBA32, false, true));
            var pixels = new Color[16 * 16];
            for (int i = 0; i < pixels.Length; i++)
            {
                if (property == "_BumpMap") pixels[i] = new Color(0.9f, 0.2f, 1f, 1f);
                else pixels[i] = Color.black;
            }
            texture.SetPixels(pixels);
            texture.Apply();
            material.SetTexture(property, texture);
            if (property == "_ParallaxMap")
            {
                camera.transform.position = new Vector3(1.7f, 0, -4);
                camera.transform.LookAt(Vector3.zero);
                var pattern = Keep(new Texture2D(16, 16));
                for (int i = 0; i < pixels.Length; i++) pixels[i] = i % 4 < 2 ? Color.white : Color.black;
                pattern.SetPixels(pixels);
                pattern.Apply();
                material.SetTexture(GraphicsSettings.currentRenderPipeline == null ? "_MainTex" : "_BaseMap", pattern);
                material.SetFloat("_Parallax", 0.08f);
            }
            if (property == "_MetallicGlossMap") material.SetFloat("_Metallic", 0.9f);
            Prove("keyword-" + property.TrimStart('_'), "Diagnosis material", keyword, () => material.EnableKeyword(keyword));
        }

        [Test]
        public void OpaqueAlpha()
        {
            material.color = new Color(1, 1, 1, 0.4f);
            Prove("alpha", "Diagnosis material", "alpha", () =>
            {
                bool builtIn = GraphicsSettings.currentRenderPipeline == null;
                material.SetFloat(builtIn ? "_Mode" : "_Surface", builtIn ? 2 : 1);
                material.SetFloat("_SrcBlend", (float)BlendMode.SrcAlpha);
                material.SetFloat("_DstBlend", (float)BlendMode.OneMinusSrcAlpha);
                material.SetFloat("_ZWrite", 0);
                material.renderQueue = (int)RenderQueue.Transparent;
                material.SetOverrideTag("RenderType", "Transparent");
                material.EnableKeyword(builtIn ? "_ALPHABLEND_ON" : "_SURFACE_TYPE_TRANSPARENT");
            });
        }

        [TestCase("intensity")]
        [TestCase("range")]
        public void ZeroLightSetting(string property)
        {
            var setting = typeof(Light).GetProperty(property);
            var original = setting.GetValue(light);
            setting.SetValue(light, 0f);
            Prove("zero-" + property, "Diagnosis light", property, () => setting.SetValue(light, original));
        }

        [Test]
        public void BakedLightWithoutBake()
        {
            light.lightmapBakeType = LightmapBakeType.Baked;
            Assert.That(Diagnose()["no_effect"], Is.Null, "Unity can preview an unbaked point light as realtime.");
            light.type = LightType.Rectangle;
            Prove("baked-light", "Diagnosis light", "baked data", () =>
            {
                light.type = LightType.Point;
                light.lightmapBakeType = LightmapBakeType.Realtime;
            });
        }

        [Test]
        public void MissingSkybox()
        {
            var skybox = RenderSettings.skybox;
            try
            {
                RenderSettings.skybox = null;
                camera.clearFlags = CameraClearFlags.Skybox;
                Prove("skybox", "Diagnosis camera", "skybox", () =>
                    RenderSettings.skybox = Keep(new Material(Shader.Find("Skybox/Procedural"))));
            }
            finally { RenderSettings.skybox = skybox; }
        }

        [Test]
        public void SheetReportsOnlyOneDiagnosis()
        {
            material.SetColor("_EmissionColor", Color.red * 3);
            camera.targetTexture = Keep(new RenderTexture(96, 64, 24));
            var view = new JObject { ["camera"] = camera.name };
            var reply = JObject.FromObject(CaptureViews.Capture(
                new JArray(view, view.DeepClone()), PlaytestStepper.CaptureDir, 96, false));
            Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
            Assert.That(reply["data"]?["no_effect"], Is.TypeOf<JArray>(), reply.ToString());
            Assert.That(reply["data"]["no_effect"].ToString(), Does.Contain("_EMISSION"), reply.ToString());
            foreach (var row in (JArray)reply["data"]["views"])
                Assert.That(row["no_effect"], Is.Null);
        }

        [TestCase("camera-switch", "Post Processing off")]
        [TestCase("renderer-data", "Post-process Data")]
        [TestCase("profile", "without a profile")]
        [TestCase("weight", "weight 0")]
        [TestCase("override", "no active override")]
        [TestCase("parameter", "no checked override parameter")]
        [TestCase("collider", "no enabled collider")]
        [TestCase("layer", "does not read")]
        public void UrpVolumeSettings(string fault, string message)
        {
            var pipeline = UrpAsset();
            var rendererData = RendererData(pipeline);
            var cameraData = camera.gameObject.AddComponent(PipelineType("UniversalAdditionalCameraData"));
            Set(cameraData, "renderPostProcessing", true);
            Set(cameraData, "volumeLayerMask", (LayerMask)(1 << 29));
            var volumeObject = Keep(new GameObject("Diagnosis volume"));
            volumeObject.layer = 29;
            volumeObject.transform.position = camera.transform.position;
            var volume = (Behaviour)volumeObject.AddComponent(Type.GetType("UnityEngine.Rendering.Volume, Unity.RenderPipelines.Core.Runtime"));
            var profile = Keep(ScriptableObject.CreateInstance(Type.GetType(
                "UnityEngine.Rendering.VolumeProfile, Unity.RenderPipelines.Core.Runtime")));
            profile.name = "Diagnosis profile";
            Set(volume, "sharedProfile", profile);
            var vignette = (ScriptableObject)profile.GetType().GetMethod("Add", new[] { typeof(Type), typeof(bool) })
                .Invoke(profile, new object[] { PipelineType("Vignette"), false });
            Keep(vignette);
            var intensity = Get(vignette, "intensity");
            Set(intensity, "overrideState", true);
            Set(intensity, "value", 0.8f);

            var collider = volumeObject.AddComponent<BoxCollider>();
            collider.size = Vector3.one * 8;
            collider.isTrigger = true;
            UnityEngine.Physics.SyncTransforms();
            volume.GetType().GetMethod("RefreshColliders")?.Invoke(volume, null);

            object postData = Get(rendererData, "postProcessData");
            Assert.That(postData, Is.Not.Null, "The healthy URP fixture needs Post-process Data.");
            switch (fault)
            {
                case "camera-switch": Set(cameraData, "renderPostProcessing", false); break;
                case "renderer-data": Set(rendererData, "postProcessData", null); Invalidate(rendererData); break;
                case "profile": Set(volume, "sharedProfile", null); break;
                case "weight": Set(volume, "weight", 0f); break;
                case "override": Set(vignette, "active", false); break;
                case "parameter": Set(intensity, "overrideState", false); break;
                case "collider": Set(volume, "isGlobal", false); collider.enabled = false; break;
                case "layer": Set(cameraData, "volumeLayerMask", (LayerMask)(1 << 28)); break;
            }

            // Update the registration immediately for the layer change in this synchronous test.
            volume.enabled = false;
            volume.enabled = true;
            void Restore()
            {
                switch (fault)
                {
                    case "camera-switch": Set(cameraData, "renderPostProcessing", true); break;
                    case "renderer-data": Set(rendererData, "postProcessData", postData); Invalidate(rendererData); break;
                    case "profile": Set(volume, "sharedProfile", profile); break;
                    case "weight": Set(volume, "weight", 1f); break;
                    case "override": Set(vignette, "active", true); break;
                    case "parameter": Set(intensity, "overrideState", true); break;
                    case "collider": collider.enabled = true; break;
                    case "layer": Set(cameraData, "volumeLayerMask", (LayerMask)((1 << 28) | (1 << 29))); break;
                }
                volume.enabled = false;
                volume.enabled = true;
                UnityEngine.Physics.SyncTransforms();
            }

            try { Prove("volume-" + fault, "Diagnosis volume", message, Restore); }
            finally { Restore(); }
        }

        [Test]
        public void InvalidBounds()
        {
            // The engine asserts on the deliberately invalid AABB during culling.
            var previous = LogAssert.ignoreFailingMessages;
            LogAssert.ignoreFailingMessages = true;
            try
            {
                renderer.bounds = new Bounds(new Vector3(float.PositiveInfinity, 0, 0), Vector3.one);
                Prove("bounds", "Diagnosis cube", "bounds", renderer.ResetBounds);
            }
            finally
            {
                renderer.ResetBounds();
                LogAssert.ignoreFailingMessages = previous;
            }
        }

        [Test]
        public void ShadowCastersBeyondDistance()
        {
            SetUpShadows();
            var pipeline = GraphicsSettings.currentRenderPipeline;
            float previous = QualitySettings.shadowDistance;
            object assetDistance = pipeline == null ? null : Get(pipeline, "shadowDistance");
            void Change(float distance)
            {
                if (pipeline == null) QualitySettings.shadowDistance = distance;
                else Set(pipeline, "shadowDistance", distance);
            }
            try
            {
                Change(1);
                Prove("shadow-distance", "Diagnosis light", "beyond Shadow Distance", () => Change(30));
            }
            finally { Change(assetDistance is float original ? original : previous); }
        }

        [Test]
        public void BuiltInQualityDisablesShadows()
        {
            if (GraphicsSettings.currentRenderPipeline != null) Assert.Ignore("Requires the Built-in fixture.");
            SetUpShadows();
            var previous = QualitySettings.shadows;
            try
            {
                QualitySettings.shadows = ShadowQuality.Disable;
                Prove("quality-shadows", "Diagnosis light", "shadows disabled",
                    () => QualitySettings.shadows = ShadowQuality.All);
            }
            finally { QualitySettings.shadows = previous; }
        }

        [TestCase(true)]
        [TestCase(false)]
        public void PipelineDisablesShadowType(bool directional)
        {
            var pipeline = UrpAsset();
            SetUpShadows();
            string field = directional ? "supportsMainLightShadows" : "supportsAdditionalLightShadows";
            bool previous = (bool)Get(pipeline, field);
            var previousSun = RenderSettings.sun;
            if (directional) RenderSettings.sun = light;
            else
            {
                light.type = LightType.Spot;
                light.transform.position = new Vector3(0, 3, -1);
                light.transform.LookAt(Vector3.zero);
                light.range = 15;
                light.spotAngle = 90;
                light.intensity = 8;
            }
            try
            {
                Set(pipeline, field, false);
                Prove(directional ? "main-shadow" : "additional-shadow", "Diagnosis light",
                    "disables its shadow type", () => Set(pipeline, field, true));
            }
            finally
            {
                RenderSettings.sun = previousSun;
                Set(pipeline, field, previous);
            }
        }

        [Test]
        public void DisabledRendererFeature()
        {
            var data = RendererData(UrpAsset());
            SetUpShadows();
            var features = (IList)Get(data, "rendererFeatures");
            Object feature = null;
            foreach (var item in features)
                if (item is Object candidate && candidate.name == "ScreenSpaceAmbientOcclusion") feature = candidate;
            if (feature == null) Assert.Ignore("The proof uses the scratch URP renderer's ambient occlusion feature.");
            var setActive = feature.GetType().GetMethod("SetActive");
            bool previous = (bool)Get(feature, "isActive");
            void Change(bool active) => setActive.Invoke(feature, new object[] { active });
            try
            {
                Change(false);
                Prove("feature", feature.name, "switched off", () => Change(true));
            }
            finally { Change(previous); }
        }

        [UnityTest, Order(100)]
        public IEnumerator MissingProbeBake()
        {
            var probe = Keep(new GameObject("Diagnosis probe")).AddComponent<ReflectionProbe>();
            probe.mode = ReflectionProbeMode.Baked;
            probe.size = Vector3.one * 12;
            probe.intensity = 2;
            material.color = Color.gray;
            material.SetFloat("_Metallic", 1);
            material.SetFloat(GraphicsSettings.currentRenderPipeline == null ? "_Glossiness" : "_Smoothness", 0.8f);
            probe.resolution = 32;
            var skybox = RenderSettings.skybox;
            string path = $"Assets/NoEffectProbe-{Guid.NewGuid():N}.exr";
            try
            {
                var sky = Keep(new Material(Shader.Find("Skybox/Procedural")));
                sky.SetColor("_SkyTint", Color.magenta);
                sky.SetColor("_GroundColor", Color.red);
                sky.SetFloat("_Exposure", 2f);
                RenderSettings.skybox = sky;
                Prove("probe", "Diagnosis probe", "without a cubemap", () =>
                {
                    Assert.That(Lightmapping.BakeReflectionProbe(probe, path), Is.True);
                    probe.bakedTexture = AssetDatabase.LoadAssetAtPath<Texture>(path);
                    Assert.That(probe.bakedTexture, Is.Not.Null);
                });
            }
            finally
            {
                RenderSettings.skybox = skybox;
                if (AssetDatabase.LoadMainAssetAtPath(path) != null) AssetDatabase.DeleteAsset(path);
            }
            // Allow the editor to finish the probe bake's render-graph work before the next capture.
            yield return null;
        }

        [Test]
        public void LargeHealthySceneBudget()
        {
            const int rendererCount = 5000;
            var mesh = renderer.GetComponent<MeshFilter>().sharedMesh;
            var sceneMaterial = new Material[200];
            var renderers = new Renderer[rendererCount];
            renderers[0] = renderer;
            sceneMaterial[0] = material;
            for (int i = 1; i < sceneMaterial.Length; i++) sceneMaterial[i] = Keep(new Material(material));
            for (int i = 1; i < rendererCount; i++)
            {
                var item = Keep(new GameObject("Budget cube"));
                item.layer = 30;
                item.transform.position = new Vector3((i % 31 - 15) * 0.015f, (i % 17 - 8) * 0.015f, i % 19 * 0.02f);
                item.AddComponent<MeshFilter>().sharedMesh = mesh;
                var itemRenderer = item.AddComponent<MeshRenderer>();
                itemRenderer.sharedMaterial = sceneMaterial[i % sceneMaterial.Length];
                renderers[i] = itemRenderer;
            }

            for (int i = 0; i < 5; i++) Assert.That(NoEffect.Inspect(camera, renderers), Is.Empty);
            var times = new double[15];
            long used = UnityEngine.Profiling.Profiler.GetMonoUsedSizeLong();
            var watch = new System.Diagnostics.Stopwatch();
            for (int i = 0; i < times.Length; i++)
            {
                watch.Restart();
                NoEffect.Inspect(camera, renderers);
                watch.Stop();
                times[i] = watch.Elapsed.TotalMilliseconds;
            }
            long usedDelta = UnityEngine.Profiling.Profiler.GetMonoUsedSizeLong() - used;
            Array.Sort(times);
            double median = times[times.Length / 2];
            TestContext.Out.WriteLine($"5000 renderers, 200 materials: median={median:F2} ms, max={times[times.Length - 1]:F2} ms, managed heap delta across {times.Length} calls={usedDelta} bytes");
            Assert.That(median, Is.LessThan(10.0));
        }

        private RenderPipelineAsset UrpAsset()
        {
            var asset = GraphicsSettings.currentRenderPipeline;
            if (asset == null || !asset.GetType().Name.Contains("Universal")) Assert.Ignore("Requires the URP fixture.");
            return asset;
        }

        private static Type PipelineType(string name) =>
            Type.GetType($"UnityEngine.Rendering.Universal.{name}, Unity.RenderPipelines.Universal.Runtime");

        private static Object RendererData(RenderPipelineAsset asset) =>
            (Object)((IList)Get(asset, "m_RendererDataList"))[(int)Get(asset, "m_DefaultRendererIndex")];

        private static void Invalidate(Object data) => data.GetType().GetMethod("SetDirty")?.Invoke(data, null);

        private static object Get(object item, string member)
        {
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
            var type = item.GetType();
            return type.GetProperty(member, flags)?.GetValue(item) ?? type.GetField(member, flags)?.GetValue(item);
        }

        private static void Set(object item, string member, object value)
        {
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
            var type = item.GetType();
            var property = type.GetProperty(member, flags);
            if (property != null) property.SetValue(item, value);
            else type.GetField(member, flags).SetValue(item, value);
        }

        private void SetUpShadows()
        {
            var ground = Keep(GameObject.CreatePrimitive(PrimitiveType.Plane));
            ground.name = "Diagnosis ground";
            ground.layer = 30;
            ground.transform.position = new Vector3(0, -0.5f, 0);
            ground.transform.localScale = Vector3.one * 0.6f;
            var groundMaterial = Keep(new Material(material));
            groundMaterial.color = new Color(0.55f, 0.55f, 0.55f);
            ground.GetComponent<MeshRenderer>().sharedMaterial = groundMaterial;
            camera.transform.position = new Vector3(0, 5, -5);
            camera.transform.LookAt(Vector3.zero);
            light.type = LightType.Directional;
            light.intensity = 1f;
            light.shadows = LightShadows.Hard;
            light.transform.rotation = Quaternion.Euler(35, 75, 0);
        }

        private void Prove(string label, string name, string setting, Action fix)
        {
            WarnsAbout(name, setting);
            camera.targetTexture = Keep(new RenderTexture(384, 240, 24));
            string directory = Path.Combine(PlaytestStepper.CaptureDir, "NoEffectProof");
            var fault = CaptureDiagnosis.Capture(camera, directory, label + "-fault", 0, false, new JObject());
            fix();
            Assert.That(Diagnose()["no_effect"], Is.Null);
            var healthy = CaptureDiagnosis.Capture(camera, directory, label + "-fixed", 0, false, new JObject());
            var before = Pixels(fault.Path);
            var after = Pixels(healthy.Path);
            int changed = 0;
            for (int i = 0; i < before.Length; i++)
            {
                var a = before[i];
                var b = after[i];
                if (Math.Abs(a.r - b.r) > 3 || Math.Abs(a.g - b.g) > 3 || Math.Abs(a.b - b.b) > 3) changed++;
            }
            TestContext.Out.WriteLine($"{label}: {changed}/{before.Length} pixels changed; {fault.Path}; {healthy.Path}");
            Assert.That(changed, Is.GreaterThan(20), $"Expected a visible change from {fault.Path} to {healthy.Path}");
        }

        private Color32[] Pixels(string path)
        {
            var image = Keep(new Texture2D(2, 2));
            Assert.That(image.LoadImage(File.ReadAllBytes(path)), Is.True);
            return image.GetPixels32();
        }

        private JObject Diagnose()
        {
            var fields = new JObject();
            CaptureDiagnosis.AddSceneDiagnosis(camera, false, fields);
            Assert.That(fields["diagnosis_error"], Is.Null, fields.ToString());
            return fields;
        }

        private void WarnsAbout(string name, string setting)
        {
            var fields = Diagnose();
            Assert.That(fields["no_effect"], Is.TypeOf<JArray>(), fields.ToString());
            Assert.That(fields["no_effect"].ToString(), Does.Contain(name).And.Contain(setting));
        }

        private T Keep<T>(T item) where T : Object
        {
            owned.Add(item);
            return item;
        }
    }
}
