using System;
using System.Collections;
using System.IO;
using System.Linq;
using System.Reflection;
using MCPForUnity.Editor.Tools;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.Compilation;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.TestTools;
using Assembly = System.Reflection.Assembly;

namespace MCPForUnityTests.Editor.Tools
{
    public sealed class WorkshopTests
    {
        private string folder;

        [SetUp]
        public void SetUp()
        {
            folder = "Assets/WorkshopTest-" + Guid.NewGuid().ToString("N");
        }

        [TearDown]
        public void TearDown()
        {
            if (AssetDatabase.IsValidFolder(folder)) AssetDatabase.DeleteAsset(folder);
        }

        private string Add(string name, string destination)
        {
            var workshop = typeof(ExecuteCode).Assembly
                .GetType("MCPForUnity.Editor.Workshop");
            Assert.That(workshop, Is.Not.Null);
            return (string)workshop.GetMethod("Add", BindingFlags.Public | BindingFlags.Static)
                .Invoke(null, new object[] { name, destination });
        }

        [TestCase("SceneProgram", "Editor")]
        [TestCase("Tune", "Scripts")]
        public void CopiesTemplateAndPreservesAnExistingFile(string name, string defaultFolder)
        {
            string path = $"{folder}/{defaultFolder}/{name}.cs";
            string destination = $"{folder}/{defaultFolder}";
            string added = Add(name, destination);
            Assert.That(added, Does.Contain(path).And.Contain("refresh=true"));
            Assert.That(AssetDatabase.LoadAssetAtPath<MonoScript>(path), Is.Not.Null);
            byte[] copied = File.ReadAllBytes(path);
            Assert.That(Add(name, destination), Does.Contain("matches"));
            Assert.That(File.ReadAllBytes(path), Is.EqualTo(copied));

            File.AppendAllText(path, "\n// Hand edit.\n");
            byte[] edited = File.ReadAllBytes(path);
            Assert.That(Add(name, destination), Does.Contain("differs"));
            Assert.That(File.ReadAllBytes(path), Is.EqualTo(edited));
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramCompilesAndUpdatesTheLiveMesh()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            Assert.That(assembly.GetType("Tune", throwOnError: true).GetMethod("Refresh"), Is.Not.Null);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Generated.prefab";
                string report = Run(program, prefab, (level, panel) =>
                {
                    var mesh = new Mesh {
                        indexFormat = IndexFormat.UInt32,
                        vertices = new[] { Vector3.zero, Vector3.up, Vector3.right, Vector3.one },
                        subMeshCount = 2,
                    };
                    mesh.SetTriangles(new[] { 0, 1, 2 }, 0);
                    mesh.SetTriangles(new[] { 1, 3, 2 }, 1);
                    mesh.SetUVs(3, new[] { Vector2.zero, Vector2.up, Vector2.right, Vector2.one });
                    var delta = new[] { Vector3.forward, Vector3.zero, Vector3.zero, Vector3.zero };
                    mesh.AddBlendShapeFrame("Old", 100, delta, new Vector3[4], new Vector3[4]);
                    SetMesh(program, level, panel, mesh);
                    panel.AddComponent<BoxCollider>();
                    new GameObject("Direct Child").transform.SetParent(panel.transform, false);
                });
                Assert.That(report, Does.Contain("use Need: Panel/BoxCollider").And.Contain("use Put: Direct Child"));
                var instancePanel = scene.GetRootGameObjects()[0].transform.Find("Panel");
                Assert.That(instancePanel.GetComponent<BoxCollider>(), Is.Not.Null);
                Assert.That(instancePanel.Find("Direct Child"), Is.Not.Null);
                var asset = instancePanel.GetComponent<MeshFilter>().sharedMesh;
                var id = GlobalObjectId.GetGlobalObjectIdSlow(asset);
                Assert.That(asset.vertexCount, Is.EqualTo(4));

                var vertices = new[] { Vector3.zero, Vector3.up * 2, Vector3.right };
                Run(program, prefab, (level, panel) => SetMesh(program, level, panel, new Mesh
                {
                    vertices = vertices,
                    triangles = new[] { 0, 1, 2 },
                }));
                Assert.That(instancePanel.GetComponent<MeshFilter>().sharedMesh == asset, Is.True);
                Assert.That(GlobalObjectId.GetGlobalObjectIdSlow(asset), Is.EqualTo(id));
                Assert.That(asset.vertices, Is.EqualTo(vertices));
                Assert.That(asset.indexFormat, Is.EqualTo(IndexFormat.UInt16));
                Assert.That(asset.subMeshCount, Is.EqualTo(1));
                Assert.That(asset.blendShapeCount, Is.Zero);
                Assert.That(asset.HasVertexAttribute(VertexAttribute.TexCoord3), Is.False);
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        private IEnumerator CompileTemplates(Action<Assembly> compiled)
        {
            var package = UnityEditor.PackageManager.PackageInfo.FindForAssembly(typeof(ExecuteCode).Assembly);
            string templates = Path.Combine(package.resolvedPath, "Templates~");
            string output = Path.GetFullPath(Path.Combine("Temp", Path.GetFileName(folder) + ".dll"));
            CompilerMessage[] messages = null;
#pragma warning disable CS0618
            var builder = new AssemblyBuilder(output, new[]
            {
                Path.Combine(templates, "SceneProgram.cs"),
                Path.Combine(templates, "Tune.cs"),
            })
#pragma warning restore CS0618
            {
                flags = AssemblyBuilderFlags.EditorAssembly,
                referencesOptions = ReferencesOptions.UseEngineModules,
            };
            builder.buildFinished += (_, result) => messages = result;
            double deadline = EditorApplication.timeSinceStartup + 25;
            Assert.That(builder.Build(), Is.True, "Unity did not start compiling the templates.");
            while (messages == null && EditorApplication.timeSinceStartup < deadline) yield return null;
            Assert.That(messages, Is.Not.Null, "Unity did not finish compiling the templates.");
            Assert.That(messages.Where(message => message.type == CompilerMessageType.Error), Is.Empty,
                string.Join("\n", messages.Select(message => message.message)));

            compiled(Assembly.Load(File.ReadAllBytes(output)));
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramDistinguishesUrpLightDefaultsFromHandEdits()
        {
            var lightEditor = TypeCache.GetTypesDerivedFrom<UnityEditor.Editor>()
                .FirstOrDefault(type => type.Name == "UniversalRenderPipelineLightEditor");
            if (lightEditor == null || GraphicsSettings.currentRenderPipeline?.GetType().Name != "UniversalRenderPipelineAsset")
                Assert.Ignore("Requires an active Universal Render Pipeline asset.");

            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Lights.prefab";
                string[] names = { "Untouched Light", "Hand Edited Light", "Hand Edited Data" };
                Run(program, prefab, (level, panel) =>
                {
                    foreach (string name in names)
                    {
                        var node = (GameObject)program.GetMethod("Put").Invoke(level, new object[]
                        {
                            name, Vector3.zero, null, null, null, panel,
                        });
                        program.GetMethod("Need").MakeGenericMethod(typeof(Light)).Invoke(level, new object[] { node });
                    }
                });
                var instance = scene.GetRootGameObjects().Single().transform.Find("Panel");
                foreach (string name in names)
                {
                    var light = instance.Find(name).GetComponent<Light>();
                    var inspector = UnityEditor.Editor.CreateEditor(light, lightEditor);
                    UnityEngine.Object.DestroyImmediate(inspector);
                    var data = light.GetComponents<Component>().Single(part => part.GetType().Name == "UniversalAdditionalLightData");
                    Assert.That(PrefabUtility.IsAddedComponentOverride(data), Is.True);
                    if (name == "Hand Edited Light")
                    {
                        Undo.RecordObject(light, "Change intensity");
                        light.intensity = 7.75f;
                        PrefabUtility.RecordPrefabInstancePropertyModifications(light);
                    }
                    if (name == "Hand Edited Data")
                    {
                        using var serialized = new SerializedObject(data);
                        serialized.FindProperty("m_UsePipelineSettings").boolValue = false;
                        Assert.That(serialized.ApplyModifiedProperties(), Is.True);
                    }
                }

                var report = Run(program, prefab, (_, _) => { });
                TestContext.WriteLine(report);
                Assert.That(instance.Find("Untouched Light") == null, Is.True, report);
                Assert.That(instance.Find("Hand Edited Light").GetComponent<Light>().intensity, Is.EqualTo(7.75f));
                var kept = instance.Find("Hand Edited Data").GetComponents<Component>()
                    .Single(part => part.GetType().Name == "UniversalAdditionalLightData");
                using var keptData = new SerializedObject(kept);
                Assert.That(keptData.FindProperty("m_UsePipelineSettings").boolValue, Is.False);
                Assert.That(report, Does.Contain("Hand Edited Light: Light.intensity")
                    .And.Contain("Hand Edited Data: UniversalAdditionalLightData.")
                    .And.Not.Contain("+UniversalAdditionalLightData"));
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        private static string Run(Type program, string path, Action<object, GameObject> build)
        {
            // The copied helper belongs to the project's editor assembly, outside this test assembly.
            Action<object> callback = level =>
            {
                var panel = (GameObject)program.GetMethod("Put").Invoke(level, new object[]
                {
                    "Panel", Vector3.zero, null, null, null, null,
                });
                build(level, panel);
            };
            return (string)program.GetMethod("Run").Invoke(null, new object[] { path, callback, false, false });
        }

        private static void SetMesh(Type program, object level, GameObject panel, Mesh draft)
        {
            var need = program.GetMethod("Need");
            var filter = (MeshFilter)need.MakeGenericMethod(typeof(MeshFilter)).Invoke(level, new object[] { panel });
            need.MakeGenericMethod(typeof(MeshRenderer)).Invoke(level, new object[] { panel });
            filter.sharedMesh = (Mesh)program.GetMethod("Mesh").Invoke(level, new object[] { "Surface", draft });
        }

        [Test]
        public void UnknownNameListsTheTemplates()
        {
            Assert.That(Add("Unknown", folder), Does.Contain("SceneProgram").And.Contain("Tune"));
            Assert.That(Directory.Exists(folder), Is.False);
        }

        [Test]
        public void DestinationMustBeUnderAssets()
        {
            Assert.That(Add("Tune", "Assets/../Outside"), Does.Contain("under Assets"));
        }
    }
}
