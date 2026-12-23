using System;
using System.IO;
using System.Reflection;
using MCPForUnity.Editor.Tools.GameObjects;
using MCPForUnity.Editor.Tools.Graphics;
using MCPForUnity.Editor.Tools.Prefabs;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using Object = UnityEngine.Object;
using static MCPForUnityTests.Editor.TestUtilities;

namespace MCPForUnityTests.Editor.Tools
{
    public class SavedChangeTests
    {
        private const string TempDirectory = "Assets/Temp/SavedChangeTests";

        [SetUp]
        public void SetUp()
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            EnsureFolder(TempDirectory);
        }

        [TearDown]
        public void TearDown()
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            AssetDatabase.DeleteAsset(TempDirectory);
            CleanupEmptyParentFolders(TempDirectory);
        }

        [TestCase("modify_contents")]
        [TestCase("create_from_gameobject")]
        public void DiskWriterRefusesDirtyPrefabStageAndStageCanStillSave(string action)
        {
            string path = TempDirectory + "/Protected.prefab";
            var original = new GameObject("Protected");
            Assert.That(PrefabUtility.SaveAsPrefabAsset(original, path), Is.Not.Null);
            Object.DestroyImmediate(original);

            var stage = PrefabStageUtility.OpenPrefab(path);
            Assert.That(stage, Is.Not.Null);
            var autoSave = typeof(PrefabStage).GetProperty("autoSave",
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            Assert.That(autoSave, Is.Not.Null);
            var previousAutoSave = autoSave.GetValue(stage);
            try
            {
                autoSave.SetValue(stage, false);
                var userWork = new GameObject("UserWork");
                userWork.transform.SetParent(stage.prefabContentsRoot.transform, false);
                EditorSceneManager.MarkSceneDirty(stage.scene);
                Assert.That(stage.scene.isDirty, Is.True);

                var before = File.ReadAllBytes(path);
                var request = new JObject { ["action"] = action, ["prefabPath"] = path };
                if (action == "modify_contents")
                    request["createChild"] = new JObject { ["name"] = "OtherWork" };
                else
                {
                    request["target"] = userWork.name;
                    request["allowOverwrite"] = true;
                }

                var reply = ToJObject(ManagePrefabs.HandleCommand(request));
                Assert.That(reply.Value<bool>("success"), Is.False, reply.ToString());
                Assert.That(reply.Value<string>("error"), Does.Contain(path)
                    .And.Contain("Save or discard").And.Contain("Prefab Mode"));
                Assert.That(File.ReadAllBytes(path), Is.EqualTo(before));
                Assert.That(stage.scene.isDirty, Is.True);

                var saved = ToJObject(ManagePrefabs.HandleCommand(new JObject { ["action"] = "save_prefab_stage" }));
                Assert.That(saved.Value<bool>("success"), Is.True, saved.ToString());
                Assert.That(stage.scene.isDirty, Is.False);
                Assert.That(AssetDatabase.LoadAssetAtPath<GameObject>(path).transform.Find("UserWork"), Is.Not.Null);
            }
            finally
            {
                var openStage = PrefabStageUtility.GetCurrentPrefabStage();
                openStage?.ClearDirtiness();
                autoSave.SetValue(openStage ?? stage, previousAutoSave);
                StageUtility.GoToMainStage();
            }
        }

        [TestCase(true)]
        [TestCase(false)]
        public void ComponentShaderPropertyPersistsOnlyForAssetMaterials(bool persistent)
        {
            var shader = Shader.Find("Standard");
            Assert.That(shader, Is.Not.Null);
            var material = new Material(shader);
            material.SetFloat("_Glossiness", 0.2f);
            string path = TempDirectory + "/Component.mat";
            var go = new GameObject("SavedChangeRenderer", typeof(MeshRenderer));
            try
            {
                byte[] before = null;
                if (persistent)
                {
                    AssetDatabase.CreateAsset(material, path);
                    AssetDatabase.SaveAssetIfDirty(material);
                    before = File.ReadAllBytes(path);
                }
                go.GetComponent<MeshRenderer>().sharedMaterial = material;
                var reply = ToJObject(ManageGameObject.HandleCommand(new JObject
                {
                    ["action"] = "modify",
                    ["target"] = go.name,
                    ["componentProperties"] = new JObject
                    {
                        ["MeshRenderer"] = new JObject { ["sharedMaterial._Glossiness"] = 0.9f }
                    }
                }));

                Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
                Assert.That(material.GetFloat("_Glossiness"), Is.EqualTo(0.9f).Within(0.001f));
                if (persistent)
                {
                    Assert.That(File.ReadAllBytes(path), Is.Not.EqualTo(before));
                    Assert.That(EditorUtility.IsDirty(material), Is.False);
                }
                else
                {
                    Assert.That(EditorUtility.IsPersistent(material), Is.False);
                    Assert.That(AssetDatabase.GetAssetPath(material), Is.Empty);
                }
            }
            finally
            {
                Object.DestroyImmediate(go);
                if (!EditorUtility.IsPersistent(material)) Object.DestroyImmediate(material);
            }
        }

        [Test]
        public void SkyboxPropertiesSaveOnlyTheSkyboxAsset()
        {
            var shader = Shader.Find("Skybox/Procedural");
            Assert.That(shader, Is.Not.Null);
            string skyPath = TempDirectory + "/Sky.mat";
            string otherPath = TempDirectory + "/Other.mat";
            var sky = new Material(shader);
            var other = new Material(shader);
            sky.SetFloat("_Exposure", 1f);
            other.SetFloat("_Exposure", 1f);
            AssetDatabase.CreateAsset(sky, skyPath);
            AssetDatabase.CreateAsset(other, otherPath);
            AssetDatabase.SaveAssetIfDirty(sky);
            AssetDatabase.SaveAssetIfDirty(other);
            var skyBefore = File.ReadAllBytes(skyPath);
            var otherBefore = File.ReadAllBytes(otherPath);

            RenderSettings.skybox = sky;
            other.SetFloat("_Exposure", 0.5f);
            EditorUtility.SetDirty(other);
            var reply = ToJObject(ManageGraphics.HandleCommand(new JObject
            {
                ["action"] = "skybox_set_properties",
                ["properties"] = new JObject { ["_Exposure"] = 2f }
            }));

            Assert.That(reply.Value<bool>("success"), Is.True, reply.ToString());
            Assert.That(sky.GetFloat("_Exposure"), Is.EqualTo(2f));
            Assert.That(File.ReadAllBytes(skyPath), Is.Not.EqualTo(skyBefore));
            Assert.That(File.ReadAllBytes(otherPath), Is.EqualTo(otherBefore));
            Assert.That(EditorUtility.IsDirty(other), Is.True);
        }

        [TestCase(true, true)]
        [TestCase(true, false)]
        [TestCase(false, false)]
        public void PartialViewportFillsCaptureAndIsRestored(bool useTarget, bool explicitSize)
        {
            const string captureRoot = "Library/SavedChangeTests";
            var directory = Path.GetFullPath(Path.Combine(captureRoot, Guid.NewGuid().ToString("N")));
            var camera = new GameObject("Split Screen Camera").AddComponent<Camera>();
            var target = useTarget ? new RenderTexture(96, 64, 24) : null;
            var viewport = new Rect(0.1f, 0.1f, 0.5f, 0.5f);
            camera.clearFlags = CameraClearFlags.SolidColor;
            camera.backgroundColor = Color.red;
            camera.cullingMask = 0;
            camera.targetTexture = target;
            var nativeSize = target != null
                ? new Vector2Int(target.width, target.height)
                : new Vector2Int(camera.pixelWidth > 0 ? camera.pixelWidth : Mathf.Max(1, Screen.width),
                    camera.pixelHeight > 0 ? camera.pixelHeight : Mathf.Max(1, Screen.height));
            Vector2Int? size = explicitSize ? new Vector2Int(120, 72) : (Vector2Int?)null;
            camera.rect = viewport;
            float originalAspect = camera.aspect;
            var image = new Texture2D(2, 2);

            try
            {
                var capture = PlaytestCapture.Capture(camera, directory, "split", 0, false, null,
                    includeOverlay: false, resolution: size);
                Assert.That(image.LoadImage(File.ReadAllBytes(capture.Path)), Is.True);
                Assert.That(new Vector2Int(image.width, image.height), Is.EqualTo(size ?? nativeSize));
                var pixel = image.GetPixel(3 * image.width / 4, 3 * image.height / 4);
                Assert.That(pixel.r, Is.GreaterThan(0.9f));
                Assert.That(pixel.g, Is.LessThan(0.1f));
                Assert.That(pixel.b, Is.LessThan(0.1f));
                Assert.That(camera.rect, Is.EqualTo(viewport));
                Assert.That(camera.targetTexture, Is.EqualTo(target));
                Assert.That(camera.aspect, Is.EqualTo(originalAspect));
            }
            finally
            {
                Object.DestroyImmediate(image);
                Object.DestroyImmediate(camera.gameObject);
                if (target != null) Object.DestroyImmediate(target);
                if (Directory.Exists(directory)) Directory.Delete(directory, true);
            }
        }
    }
}
