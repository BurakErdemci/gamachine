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
            material.globalIlluminationFlags = MaterialGlobalIlluminationFlags.BakedEmissive;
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
                item.AddComponent<MeshFilter>();
                item.AddComponent<MeshRenderer>();
            }
            var notes = (JArray)Diagnose()["no_effect"];
            Assert.That(notes.Count, Is.EqualTo(1));
            string note = notes[0].Value<string>();
            Assert.That(note, Does.Contain("10 affected"));
            Assert.That(note.Split(new[] { "Missing mesh " }, StringSplitOptions.None).Length - 1, Is.EqualTo(3));
            var report = new CaptureDiagnosis.NoEffectNotes();
            for (int i = 0; i < 8; i++) report.Add(i.ToString(), camera, "Camera", $"has fault {i}.");
            Assert.That(report.ToArray().Count, Is.EqualTo(6));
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
        public void LegacyTextMeshSuppliesItsOwnGeometry()
        {
            var item = Keep(new GameObject("Legacy text"));
            item.layer = 30;
            var text = item.AddComponent<TextMesh>();
            text.text = "visible";
            text.font = UnityEngine.Resources.GetBuiltinResource<Font>("LegacyRuntime.ttf");
            item.GetComponent<MeshRenderer>().sharedMaterial = text.font.material;
            Assert.That(item.GetComponent<MeshFilter>(), Is.Null);
            Assert.That(Diagnose()["no_effect"], Is.Null);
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

        [Test]
        public void EmissionSwitchedOffStaysSilent()
        {
            material.SetColor("_EmissionColor", Color.red);
            material.DisableKeyword("_EMISSION");
            material.globalIlluminationFlags |= MaterialGlobalIlluminationFlags.EmissiveIsBlack;
            Assert.That(Diagnose()["no_effect"], Is.Null);
            material.globalIlluminationFlags &= ~MaterialGlobalIlluminationFlags.EmissiveIsBlack;
            WarnsAbout(material.name, "_EMISSION");
        }

        [Test]
        public void ZeroNormalStrengthStaysSilent()
        {
            material.SetTexture("_BumpMap", Texture2D.normalTexture);
            material.DisableKeyword("_NORMALMAP");
            material.SetFloat("_BumpScale", 0);
            Assert.That(Diagnose()["no_effect"], Is.Null);
            material.SetFloat("_BumpScale", 1);
            WarnsAbout(material.name, "_NORMALMAP");
        }

        private static readonly string[] ProofMaps = { "_BumpMap", "_MetallicGlossMap", "_OcclusionMap", "_ParallaxMap" };

        [UnityTest]
        public IEnumerator TextureKeyword([ValueSource(nameof(ProofMaps))] string property)
        {
            string keyword = MCPForUnity.Editor.Helpers.MaterialOps.TextureKeyword(material.shader, property);
            if (!material.HasProperty(property)) Assert.Ignore("Shader has no requested property.");
            if (keyword == null)
                Assert.Ignore("Shader reads this texture without the tested keyword.");
            var texture = Keep(new Texture2D(16, 16, TextureFormat.RGBA32, false, true));
            var pixels = new Color[16 * 16];
            for (int i = 0; i < pixels.Length; i++)
            {
                if (property == "_BumpMap") pixels[i] = i % 16 < 8
                    ? new Color(0.98f, 0.5f, 0.6f, 1f) : new Color(0.02f, 0.5f, 0.6f, 1f);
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
            light.type = LightType.Directional;
            light.intensity = 2f;
            light.transform.rotation = Quaternion.Euler(20, 20, 0);
            var oldAmbient = RenderSettings.ambientProbe;
            var oldMode = RenderSettings.ambientMode;
            var oldColor = RenderSettings.ambientLight;
            var probe = new SphericalHarmonicsL2();
            probe.AddAmbientLight(Color.white);
            try
            {
                RenderSettings.ambientMode = AmbientMode.Flat;
                RenderSettings.ambientLight = Color.white;
                RenderSettings.ambientProbe = probe;
                camera.targetTexture = Keep(new RenderTexture(384, 240, 24));
                yield return null;
                WarnsAbout("Diagnosis material", keyword);
                string label = "keyword-" + property.TrimStart('_');
                var fault = TakeProof(label + "-fault");
                material.EnableKeyword(keyword);
                yield return null;
                Assert.That(Diagnose()["no_effect"], Is.Null);
                CompareProof(label, fault, TakeProof(label + "-fixed"));
            }
            finally
            {
                RenderSettings.ambientMode = oldMode;
                RenderSettings.ambientLight = oldColor;
                RenderSettings.ambientProbe = oldAmbient;
            }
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
            Assert.That(Diagnose()["no_effect"], Is.Null);
            setting.SetValue(light, original);
            Assert.That(Diagnose()["no_effect"], Is.Null);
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
        public void PropertyBlockMaterialIsSilent()
        {
            material.SetColor("_EmissionColor", Color.red);
            var block = new MaterialPropertyBlock();
            block.SetColor("_EmissionColor", Color.black);
            renderer.SetPropertyBlock(block);
            Assert.That(Diagnose()["no_effect"], Is.Null);
            renderer.SetPropertyBlock(null);
            WarnsAbout("Diagnosis material", "_EMISSION");
        }

        [UnityTest]
        public IEnumerator RuntimeKeywordAndScriptOwnedMeshStaySilent()
        {
            // Entering Play Mode restores its edit scene on exit, including any test objects.
            TearDown();
            yield return new EnterPlayMode();
            SetUp();
            material.SetColor("_EmissionColor", Color.red);
            var fault = Diagnose()["no_effect"];
            renderer.GetComponent<MeshFilter>().sharedMesh = null;
            var missingMesh = Diagnose()["no_effect"];
            TearDown();
            yield return new ExitPlayMode();
            Assert.That(fault, Is.Null);
            Assert.That(missingMesh, Is.Null);
        }

        [Test]
        public void ScriptOnParentCanSupplyMissingMesh()
        {
            var parent = Keep(new GameObject("Script owner"));
            parent.AddComponent<NoEffectMeshOwner>();
            renderer.transform.SetParent(parent.transform);
            renderer.GetComponent<MeshFilter>().sharedMesh = null;
            Assert.That(Diagnose()["no_effect"], Is.Null);
            renderer.transform.SetParent(null);
            WarnsAbout("Diagnosis cube", "mesh");
        }

        [Test]
        public void HiddenLodIsSilent()
        {
            var group = Keep(new GameObject("Tree LOD")).AddComponent<LODGroup>();
            var hidden = Keep(GameObject.CreatePrimitive(PrimitiveType.Cube)).GetComponent<Renderer>();
            hidden.name = "Hidden LOD";
            hidden.gameObject.layer = 30;
            renderer.transform.SetParent(group.transform);
            hidden.transform.SetParent(group.transform);
            hidden.sharedMaterial = null;
            group.SetLODs(new[] { new LOD(0.05f, new Renderer[] { renderer }), new LOD(0.001f, new[] { hidden }) });
            group.RecalculateBounds();
            Assert.That(Diagnose()["no_effect"], Is.Null);
            group.enabled = false;
            WarnsAbout("Hidden LOD", "material");
        }

        [Test]
        public void UntaggedSubshaderCanServeTheActivePipeline()
        {
            var shader = Keep(ShaderUtil.CreateShaderAsset(
                "Shader \"Hidden/CompatibleFallback\" { SubShader { Tags { \"RenderPipeline\" = \"SomeOtherPipeline\" } Pass {} } SubShader { Pass {} } }"));
            material.shader = shader;
            Assert.That(Diagnose()["no_effect"], Is.Null);
        }

        [Test]
        public void GlobalKeywordOverrideMakesLocalKeywordEffective()
        {
            const string name = "NO_EFFECT_TEST_GLOBAL";
            var shader = Keep(ShaderUtil.CreateShaderAsset(@"Shader ""Hidden/NoEffectGlobal"" { SubShader { Pass {
CGPROGRAM
#pragma vertex vert
#pragma fragment frag
#pragma multi_compile _ NO_EFFECT_TEST_GLOBAL
float4 vert(float4 vertex : POSITION) : SV_POSITION { return vertex; }
float4 frag() : SV_Target { return 1; }
ENDCG
} } }"));
            material.shader = shader;
            var keyword = shader.keywordSpace.FindKeyword(name);
            Assert.That(keyword.isOverridable, Is.True);
            var check = typeof(MCPForUnity.Editor.Helpers.MaterialOps).GetMethod("KeywordOff", BindingFlags.Static | BindingFlags.NonPublic);
            bool previous = Shader.IsKeywordEnabled(name);
            try
            {
                Shader.DisableKeyword(name);
                Assert.That(check.Invoke(null, new object[] { material, name }), Is.True);
                Shader.EnableKeyword(name);
                Assert.That(check.Invoke(null, new object[] { material, name }), Is.False);
            }
            finally
            {
                if (!previous) Shader.DisableKeyword(name);
                else Shader.EnableKeyword(name);
            }
        }

        [Test]
        public void PlayRunLastFrameRetainsNoEffect()
        {
            camera.targetTexture = Keep(new RenderTexture(96, 64, 24));
            var snap = new JObject { ["why"] = "end" };
            var picture = CaptureDiagnosis.Capture(camera, PlaytestStepper.CaptureDir, "no-effect-run", 0, false, snap);
            snap["path"] = picture.Path;
            snap["no_effect"] = new JArray("The final picture has a diagnosis.");
            var type = typeof(PlaytestRun).GetNestedType("Job", BindingFlags.NonPublic);
            var job = Activator.CreateInstance(type, true);
            var spec = type.GetField("Spec");
            spec.SetValue(job, Activator.CreateInstance(spec.FieldType, true));
            var results = (JArray)type.GetField("Results").GetValue(job);
            results.Add(new JObject { ["captures"] = new JArray(snap) });
            typeof(PlaytestRun).GetMethod("BuildImages", BindingFlags.Static | BindingFlags.NonPublic).Invoke(null, new[] { job });
            var images = (JObject)type.GetField("Images").GetValue(job);
            Assert.That(JToken.DeepEquals(images["last_frame"]?["no_effect"], snap["no_effect"]), Is.True);
        }

        [TestCase("camera-switch", "Post Processing off")]
        [TestCase("overlay", null)]
        [TestCase("stack", null)]
        [TestCase("renderer-data", "Post-process Data")]
        [TestCase("profile", "without a profile")]
        [TestCase("weight", null)]
        [TestCase("override", "no active override")]
        [TestCase("parameter", "no checked override parameter")]
        [TestCase("collider", "no enabled collider")]
        [TestCase("layer", null)]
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
            var renderType = cameraData.GetType().GetProperty("renderType");
            var previousType = renderType.GetValue(cameraData);
            IList stack = null;
            switch (fault)
            {
                case "camera-switch": Set(cameraData, "renderPostProcessing", false); break;
                case "overlay":
                    Set(cameraData, "renderPostProcessing", false);
                    renderType.SetValue(cameraData, Enum.Parse(renderType.PropertyType, "Overlay"));
                    break;
                case "renderer-data": Set(rendererData, "postProcessData", null); Invalidate(rendererData); break;
                case "profile": Set(volume, "sharedProfile", null); break;
                case "weight":
                    Set(volume, "weight", 0f);
                    Set(cameraData, "renderPostProcessing", false);
                    break;
                case "stack":
                    var overlay = Keep(new GameObject("Diagnosis overlay")).AddComponent<Camera>();
                    var overlayData = overlay.gameObject.AddComponent(cameraData.GetType());
                    renderType.SetValue(overlayData, Enum.Parse(renderType.PropertyType, "Overlay"));
                    Set(overlayData, "renderPostProcessing", true);
                    stack = (IList)Get(cameraData, "cameraStack");
                    stack.Add(overlay);
                    Set(cameraData, "renderPostProcessing", false);
                    break;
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
                    case "overlay": renderType.SetValue(cameraData, previousType); goto case "camera-switch";
                    case "camera-switch": Set(cameraData, "renderPostProcessing", true); break;
                    case "renderer-data": Set(rendererData, "postProcessData", postData); Invalidate(rendererData); break;
                    case "profile": Set(volume, "sharedProfile", profile); break;
                    case "weight": Set(volume, "weight", 1f); goto case "camera-switch";
                    case "stack": stack.Clear(); goto case "camera-switch";
                    case "override": Set(vignette, "active", true); break;
                    case "parameter": Set(intensity, "overrideState", true); break;
                    case "collider": collider.enabled = true; break;
                    case "layer": Set(cameraData, "volumeLayerMask", (LayerMask)((1 << 28) | (1 << 29))); break;
                }
                volume.enabled = false;
                volume.enabled = true;
                UnityEngine.Physics.SyncTransforms();
            }

            try
            {
                if (message == null)
                {
                    Assert.That(Diagnose()["no_effect"], Is.Null);
                    Restore();
                    Assert.That(Diagnose()["no_effect"], Is.Null);
                }
                else
                {
                    string subject = fault == "camera-switch" ? camera.name
                        : fault == "renderer-data" ? rendererData.name : "Diagnosis volume";
                    Prove("volume-" + fault, subject, message, Restore);
                }
            }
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

        [TestCase("distance")]
        [TestCase("strength")]
        [TestCase("colour")]
        public void DeliberatelyDisabledShadowsStaySilent(string setting)
        {
            SetUpShadows();
            var pipeline = GraphicsSettings.currentRenderPipeline;
            float previous = pipeline == null ? QualitySettings.shadowDistance : (float)Get(pipeline, "shadowDistance");
            void SetDistance(float distance)
            {
                if (pipeline == null) QualitySettings.shadowDistance = distance;
                else Set(pipeline, "shadowDistance", distance);
            }

            try
            {
                SetDistance(1);
                WarnsAbout(light.name, "beyond Shadow Distance");
                if (setting == "distance") SetDistance(0);
                else if (setting == "strength") light.shadowStrength = 0;
                else light.color = Color.black;
                Assert.That(Diagnose()["no_effect"], Is.Null);
            }
            finally { SetDistance(previous); }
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
                Assert.That(Diagnose()["no_effect"], Is.Null);
                Change(true);
                Assert.That(Diagnose()["no_effect"], Is.Null);
            }
            finally { Change(previous); }
        }

        [TestCase(true)]
        [TestCase(false)]
        public void DeliberatelyUnusedProbeStaysSilent(bool disableProbeUsage)
        {
            var probe = Keep(new GameObject("Unused bake")).AddComponent<ReflectionProbe>();
            probe.mode = ReflectionProbeMode.Baked;
            probe.size = Vector3.one * 12;
            WarnsAbout(probe.name, "without a cubemap");
            if (disableProbeUsage) renderer.reflectionProbeUsage = ReflectionProbeUsage.Off;
            else probe.intensity = 0;
            Assert.That(Diagnose()["no_effect"], Is.Null);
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
        public void UnlinkedUrpLightStaysSilent()
        {
            var pipeline = UrpAsset();
            var data = light.gameObject.AddComponent(PipelineType("UniversalAdditionalLightData"));
            var layerField = data.GetType().GetProperty("renderingLayers") ?? data.GetType().GetProperty("renderingLayerMask");
            if (layerField == null) Assert.Ignore("Rendering layer API unavailable.");
            object Mask(uint bits)
            {
                if (layerField.PropertyType == typeof(uint)) return bits;
                if (layerField.PropertyType == typeof(int)) return (int)bits;
                var value = Activator.CreateInstance(layerField.PropertyType);
                Set(value, "value", bits);
                return value;
            }
            layerField.SetValue(data, Mask(2));
            renderer.renderingLayerMask = 1;
            light.shadows = LightShadows.Hard;
            var unlit = Keep(GameObject.CreatePrimitive(PrimitiveType.Cube));
            unlit.layer = renderer.gameObject.layer;
            unlit.transform.position = Vector3.right * 0.1f;
            var decoy = unlit.GetComponent<Renderer>();
            decoy.renderingLayerMask = 2;
            decoy.shadowCastingMode = ShadowCastingMode.Off;
            decoy.sharedMaterial = Keep(new Material(Shader.Find("Universal Render Pipeline/Unlit")));
            bool previous = (bool)Get(pipeline, "supportsAdditionalLightShadows");
            bool previousLayers = (bool)Get(pipeline, "supportsLightLayers");
            try
            {
                Set(pipeline, "m_SupportsLightLayers", true);
                Set(pipeline, "supportsAdditionalLightShadows", false);
                Assert.That(Diagnose()["no_effect"], Is.Null);
                layerField.SetValue(data, Mask(1));
                WarnsAbout("Diagnosis light", "disables its shadow type");
            }
            finally
            {
                Set(pipeline, "m_SupportsLightLayers", previousLayers);
                Set(pipeline, "supportsAdditionalLightShadows", previous);
            }
        }

        [Test]
        public void LargeHealthySceneBudget()
        {
            const int rendererCount = 5000;
            var mesh = renderer.GetComponent<MeshFilter>().sharedMesh;
            var sceneMaterial = new Material[200];
            var renderers = new Renderer[rendererCount];
            var parent = Keep(new GameObject("Budget parent"));
            renderer.transform.SetParent(parent.transform);
            renderers[0] = renderer;
            var shadowLights = new Light[100];
            for (int i = 0; i < shadowLights.Length; i++)
            {
                var shadow = Keep(new GameObject($"Budget light {i}")).AddComponent<Light>();
                shadowLights[i] = shadow;
                shadow.type = LightType.Point;
                shadow.shadows = LightShadows.Hard;
                shadow.cullingMask = camera.cullingMask;
                shadow.range = 10f;
                shadow.transform.position = Vector3.back;
            }
            sceneMaterial[0] = material;
            for (int i = 1; i < sceneMaterial.Length; i++) sceneMaterial[i] = Keep(new Material(material));
            for (int i = 1; i < rendererCount; i++)
            {
                var item = Keep(new GameObject("Budget cube"));
                item.layer = 30;
                item.transform.SetParent(parent.transform);
                item.transform.position = new Vector3((i % 31 - 15) * 0.015f, (i % 17 - 8) * 0.015f, i % 19 * 0.02f);
                item.AddComponent<MeshFilter>().sharedMesh = mesh;
                var itemRenderer = item.AddComponent<MeshRenderer>();
                itemRenderer.sharedMaterial = sceneMaterial[i % sceneMaterial.Length];
                renderers[i] = itemRenderer;
            }

            int Inspect(out JArray notes)
            {
                var report = new CaptureDiagnosis.NoEffectNotes();
                int visits = NoEffect.Inspect(camera, renderers, report);
                notes = report.ToArray();
                return visits;
            }

            int surfaceVisits = Inspect(out var initialNotes);
            Assert.That(initialNotes, Is.Empty);
            Assert.That(surfaceVisits, Is.InRange(100, 1000), "100 lights should find relevant nearby surfaces without full rescans.");
            for (int i = 0; i < 4; i++) NoEffect.Inspect(camera, renderers, new CaptureDiagnosis.NoEffectNotes());
            var times = new double[15];
            long used = UnityEngine.Profiling.Profiler.GetMonoUsedSizeLong();
            var watch = new System.Diagnostics.Stopwatch();
            for (int i = 0; i < times.Length; i++)
            {
                watch.Restart();
                NoEffect.Inspect(camera, renderers, new CaptureDiagnosis.NoEffectNotes());
                watch.Stop();
                times[i] = watch.Elapsed.TotalMilliseconds;
            }
            long usedDelta = UnityEngine.Profiling.Profiler.GetMonoUsedSizeLong() - used;
            Array.Sort(times);
            double median = times[times.Length / 2];
            TestContext.Out.WriteLine($"5000 renderers, 200 materials: median={median:F2} ms, max={times[times.Length - 1]:F2} ms, managed heap delta across {times.Length} calls={usedDelta} bytes");
            TestContext.Out.WriteLine($"Light queries visited {surfaceVisits} surfaces.");

            foreach (var item in renderers) item.shadowCastingMode = ShadowCastingMode.Off;
            surfaceVisits = Inspect(out _);
            Assert.That(surfaceVisits, Is.InRange(100, 1000), "A view without shadow casters should not be searched for one.");

            foreach (var item in renderers) item.shadowCastingMode = ShadowCastingMode.On;
            foreach (var spot in shadowLights)
            {
                spot.type = LightType.Spot;
                spot.range = 1000f;
                spot.transform.rotation = Quaternion.Euler(0, 180, 0);
            }
            surfaceVisits = Inspect(out var awayNotes);
            Assert.That(awayNotes, Is.Empty);
            Assert.That(surfaceVisits, Is.Zero, "Cells behind every spotlight should reject without checking their surfaces.");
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
            var fault = TakeProof(label + "-fault");
            fix();
            Assert.That(Diagnose()["no_effect"], Is.Null);
            CompareProof(label, fault, TakeProof(label + "-fixed"));
        }

        private string TakeProof(string label)
        {
            string directory = Path.Combine(PlaytestStepper.CaptureDir, "NoEffectTurn3Proof");
            return CaptureDiagnosis.Capture(camera, directory, label, 0, false, new JObject()).Path;
        }

        private void CompareProof(string label, string fault, string healthy)
        {
            var before = Pixels(fault);
            var after = Pixels(healthy);
            int changed = 0;
            for (int i = 0; i < before.Length; i++)
            {
                var a = before[i];
                var b = after[i];
                if (Math.Abs(a.r - b.r) > 3 || Math.Abs(a.g - b.g) > 3 || Math.Abs(a.b - b.b) > 3) changed++;
            }
            TestContext.Out.WriteLine($"{label}: {changed}/{before.Length} pixels changed; {fault}; {healthy}");
            Assert.That(changed, Is.GreaterThan(20), $"Expected a visible change from {fault} to {healthy}");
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
    public sealed class NoEffectMeshOwner : MonoBehaviour { }
}
