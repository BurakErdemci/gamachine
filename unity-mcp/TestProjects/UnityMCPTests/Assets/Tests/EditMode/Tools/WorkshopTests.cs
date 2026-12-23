using System;
using System.Collections;
using System.Diagnostics;
using System.Globalization;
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
using UnityEngine.SceneManagement;
using UnityEngine.TestTools;
using Assembly = System.Reflection.Assembly;

namespace MCPForUnityTests.Editor.Tools
{
    // Unity uses the matching file name to persist the script reference in the asset.
    public sealed class WorkshopTests : ScriptableObject
    {
        public GameObject Spawn;
    }

    public sealed class WorkshopEditModeTests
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

            string renamed = $"{folder}/{defaultFolder}/Renamed{name}.cs";
            Assert.That(AssetDatabase.MoveAsset(path, renamed), Is.Empty);
            string otherDestination = $"{folder}/Other";
            Assert.That(Add(name, otherDestination), Does.Contain(renamed).And.Contain("differs"));
            Assert.That(File.Exists($"{otherDestination}/{name}.cs"), Is.False);
            Assert.That(File.ReadAllBytes(renamed), Is.EqualTo(edited));

        }

        [Test]
        public void FindsTemplateSourceBeforeAssetImport()
        {
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            string script = folder + "/LevelSettings.cs";
            File.WriteAllText(script, "// A local edit.\npublic static class /* copied */ Tune { }\n");

            string destination = folder + "/Other";
            Assert.That(Add("Tune", destination), Does.Contain(script).And.Contain("differs"));
            Assert.That(Directory.Exists(destination), Is.False);
        }

        [Test]
        public void FindsTemplateBehindAFolderLink()
        {
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            string link = folder + "/Linked";
            string destination = folder + "/Other";
            string target = Path.GetFullPath(Path.Combine("Temp", Path.GetFileName(folder)));
            Directory.CreateDirectory(target);
            string template = Path.Combine(target, "LinkedSettings.cs");
            File.WriteAllText(template, "public static class Tune { }\n");

            bool windows = Path.DirectorySeparatorChar == '\\';
            string linkPath = Path.GetFullPath(link);
            var start = windows
                ? new ProcessStartInfo("cmd.exe", $"/d /c mklink /J \"{linkPath}\" \"{target}\"")
                : new ProcessStartInfo("ln", $"-s \"{target}\" \"{linkPath}\"");
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            try
            {
                using var process = Process.Start(start);
                if (!process.WaitForExit(10000))
                {
                    process.Kill();
                    Assert.Ignore("Timed out creating a folder link.");
                }
                if (process.ExitCode != 0)
                    Assert.Ignore($"Could not create a folder link (exit {process.ExitCode}).");

                Assert.That(File.Exists(link + "/LinkedSettings.cs"), Is.True);
                Assert.That(Add("Tune", destination), Does.Contain(link + "/LinkedSettings.cs").And.Contain("differs"));
                Assert.That(Directory.Exists(destination), Is.False);
            }
            catch (System.ComponentModel.Win32Exception error)
            {
                Assert.Ignore("Could not start the folder link command: " + error.Message);
            }
            finally
            {
                if (Directory.Exists(link) && (File.GetAttributes(link) & FileAttributes.ReparsePoint) != 0)
                {
                    if (windows) Directory.Delete(link);
                    else File.Delete(link);
                }
            }
            Assert.That(File.Exists(template), Is.True);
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
                Assert.That(report, Does.Contain("BoxCollider added without Need").And.Contain("Direct Child: added without Put"));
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


        [UnityTest, Order(-1)]
        public IEnumerator TuneReloadsNumbersUnderCommaDecimalCultureWithoutFrameAllocations()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var tune = assembly.GetType("Tune", throwOnError: true);
            var refresh = (Action<bool>)tune.GetMethod("Refresh").CreateDelegate(typeof(Action<bool>));
            var get = (Func<string, float>)tune.GetMethod("F").CreateDelegate(typeof(Func<string, float>));
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            string path = Path.GetFullPath(folder + "/tune.txt");
            tune.GetField("file", BindingFlags.Static | BindingFlags.NonPublic).SetValue(null, path);
            var previousCulture = CultureInfo.CurrentCulture;
            var previousTint = Shader.GetGlobalVector("_workshop_test_tint");
            try
            {
                CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("tr-TR");
                var stamp = new DateTime(2024, 1, 1, 0, 0, 0, DateTimeKind.Utc);
                File.WriteAllText(path, "speed 2.5\n_workshop_test_tint 0.25 0.5 0.75 1\n");
                File.SetLastWriteTimeUtc(path, stamp);
                refresh(true);
                Assert.That(get("speed"), Is.EqualTo(2.5f));
                Assert.That(Shader.GetGlobalVector("_workshop_test_tint"), Is.EqualTo(new Vector4(.25f, .5f, .75f, 1)));

                File.WriteAllText(path, "speed 8.75\n_workshop_test_tint 1 1 1 1\n");
                File.SetLastWriteTimeUtc(path, stamp.AddSeconds(1));
                refresh(true);
                Assert.That(get("speed"), Is.EqualTo(8.75f));

                File.WriteAllText(path, "speed 99\n_workshop_test_tint 1,5\n");
                File.SetLastWriteTimeUtc(path, stamp.AddSeconds(2));
                LogAssert.Expect(LogType.Error, "tune.txt line 2: '1,5' is not a finite number.");
                refresh(true);
                Assert.That(get("speed"), Is.EqualTo(8.75f));
                Assert.That(Shader.GetGlobalVector("_workshop_test_tint"), Is.EqualTo(Vector4.one));

                float speed = 0;
                refresh(false);
                get("speed");
                long before = GC.GetAllocatedBytesForCurrentThread();
                for (int i = 0; i < 128; i++)
                {
                    refresh(false);
                    speed = get("speed");
                }
                long allocated = GC.GetAllocatedBytesForCurrentThread() - before;
                Assert.That(speed, Is.EqualTo(8.75f));
                Assert.That(allocated, Is.Zero, "Throttled frame reads");

                refresh(true);
                before = GC.GetAllocatedBytesForCurrentThread();
                for (int i = 0; i < 32; i++) refresh(true);
                allocated = GC.GetAllocatedBytesForCurrentThread() - before;
                Assert.That(allocated, Is.Zero, "File checks with an unchanged timestamp");
            }
            finally
            {
                CultureInfo.CurrentCulture = previousCulture;
                Shader.SetGlobalVector("_workshop_test_tint", previousTint);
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
        public IEnumerator SceneProgramIgnoresDrivenRootCanvasOverrides() =>
            WithCanvasScene((program, prefab, scene) =>
            {
                void Build(object level, GameObject panel) => NeedOverlayCanvas(program, level, panel);

                Run(program, prefab, Build);
                var instance = scene.GetRootGameObjects().Single();
                var canvas = instance.transform.Find("Panel").GetComponent<Canvas>();
                Canvas.ForceUpdateCanvases();
                Assert.That(canvas.isRootCanvas, Is.True);
                var rect = (RectTransform)canvas.transform;
                Assert.That(rect.drivenByObject, Is.EqualTo(canvas));
                RecordDrivenRectOverride(instance, rect, "m_LocalScale.x", "2");

                string report = Run(program, prefab, Build);
                Assert.That(report, Does.Not.Contain("\nPanel: "), report);
            });

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramKeepsAnUndrivenUiEditUnderARootCanvas() =>
            WithCanvasScene((program, prefab, scene) =>
            {
                Run(program, prefab, (level, panel) =>
                {
                    NeedOverlayCanvas(program, level, panel);
                    PutUiRect(program, level, "Free UI", panel);
                });
                var panel = scene.GetRootGameObjects().Single().transform.Find("Panel");
                var child = (RectTransform)panel.Find("Free UI");
                Assert.That(child.drivenByObject, Is.Null);
                var position = new Vector2(19, -31);
                child.anchoredPosition = position;
                PrefabUtility.RecordPrefabInstancePropertyModifications(child);
                var canvas = panel.GetComponent<Canvas>();
                canvas.sortingOrder = 7;
                PrefabUtility.RecordPrefabInstancePropertyModifications(canvas);

                string report = Run(program, prefab, (level, node) => NeedOverlayCanvas(program, level, node));
                Assert.That(report, Does.Contain("\nFree UI: ").And.Contain("Canvas.sortingOrder"), report);
                Assert.That(panel.Find("Free UI"), Is.EqualTo(child));
                Assert.That(child.anchoredPosition, Is.EqualTo(position));
                Assert.That(canvas.sortingOrder, Is.EqualTo(7));
            });

        private IEnumerator WithCanvasScene(Action<Type, string, Scene> check)
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                check(program, folder + "/Canvas.prefab", scene);
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        private static void NeedOverlayCanvas(Type program, object level, GameObject node)
        {
            Need<Canvas>(program, level, node).renderMode = RenderMode.ScreenSpaceOverlay;
            NeedUi(program, level, node, "CanvasScaler");
        }

        private static Type UiType(string name) => Type.GetType("UnityEngine.UI." + name + ", UnityEngine.UI", throwOnError: true);

        private static void NeedUi(Type program, object level, GameObject node, string name) =>
            program.GetMethod("Need").MakeGenericMethod(UiType(name)).Invoke(level, new object[] { node });

        private static void PutUiRect(Type program, object level, string name, GameObject parent)
        {
            var node = Put(program, level, name, parent);
            if (node.transform is not RectTransform) node.AddComponent<RectTransform>();
        }

        private static void RecordDrivenRectOverride(GameObject instance, RectTransform rect, string path, string value)
        {
            // Model persisted overrides even when edit-mode rendering does not create them.
            var source = PrefabUtility.GetCorrespondingObjectFromSource(rect);
            bool Matches(PropertyModification edit) => edit.target == source && edit.propertyPath == path;
            var edits = PrefabUtility.GetPropertyModifications(instance) ?? Array.Empty<PropertyModification>();
            PrefabUtility.SetPropertyModifications(instance, edits.Where(edit => !Matches(edit)).Append(
                new PropertyModification { target = source, propertyPath = path, value = value }).ToArray());
            Assert.That(PrefabUtility.GetPropertyModifications(instance)
                .Any(edit => Matches(edit) && !PrefabUtility.IsDefaultOverride(edit)), Is.True, path);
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

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramKeepsHandEditsAndSkipsIdenticalWritesWithCompanions()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Companions.prefab";
                void Build(object level, GameObject panel, float range)
                {
                    Need<ParticleSystem>(program, level, panel);
                    Need<HingeJoint>(program, level, panel);
                    var light = Need<Light>(program, level, panel);
                    light.intensity = 2;
                    light.range = range;
                }

                Run(program, prefab, (level, panel) => Build(level, panel, 10));

                // Exercise native companions before an override can protect the node from retirement.
                string unchanged = RunWithoutWrites(prefab, () => Run(program, prefab, (level, panel) => Build(level, panel, 10)));
                Assert.That(unchanged, Does.Contain("Changed 0").And.Contain("Removed 0"));
                var assetPanel = AssetDatabase.LoadAssetAtPath<GameObject>(prefab).transform.Find("Panel");
                Assert.That(assetPanel.GetComponent<ParticleSystemRenderer>(), Is.Not.Null);
                Assert.That(assetPanel.GetComponent<Rigidbody>(), Is.Not.Null);

                var instance = scene.GetRootGameObjects().Single().transform.Find("Panel");
                var lightOverride = instance.GetComponent<Light>();
                lightOverride.intensity = 7;
                PrefabUtility.RecordPrefabInstancePropertyModifications(lightOverride);
                Run(program, prefab, (level, panel) => Build(level, panel, 20));
                Assert.That(lightOverride.intensity, Is.EqualTo(7));
                Assert.That(lightOverride.range, Is.EqualTo(20));
                LogAssert.NoUnexpectedReceived();
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramKeepsAComponentThatAScriptAddsInReset() =>
            WithCanvasScene((program, prefab, scene) =>
            {
                var script = Type.GetType("AddsColliderInReset, Assembly-CSharp", throwOnError: true);
                void Build(object level, GameObject panel) =>
                    program.GetMethod("Need").MakeGenericMethod(script).Invoke(level, new object[] { panel });

                Run(program, prefab, Build);
                Assert.That(Run(program, prefab, Build), Does.Contain("Changed 0").And.Contain("Removed 0"));
                Assert.That(AssetDatabase.LoadAssetAtPath<GameObject>(prefab).transform.Find("Panel")
                    .GetComponent<SphereCollider>(), Is.Not.Null);

                Assert.That(Run(program, prefab, (_, _) => { }), Does.Contain("SphereCollider"));
            });

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramRefusesToOverwriteUnsavedPrefabModeChanges()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            PrefabStage stage = null;
            var autoSave = typeof(PrefabStage).GetProperty("autoSave",
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            bool? previousAutoSave = null;
            try
            {
                string prefab = folder + "/Unsaved.prefab";
                Run(program, prefab, (_, _) => { });
                byte[] before = File.ReadAllBytes(prefab);

                stage = PrefabStageUtility.OpenPrefab(prefab);
                Assert.That(stage, Is.Not.Null);
                Assert.That(autoSave, Is.Not.Null);
                previousAutoSave = (bool)autoSave.GetValue(stage);
                autoSave.SetValue(stage, false);
                var panel = stage.prefabContentsRoot.transform.Find("Panel");
                var editedPosition = new Vector3(4, 5, 6);
                panel.localPosition = editedPosition;
                Assert.That(EditorSceneManager.MarkSceneDirty(stage.scene), Is.True);
                Assert.That(stage.scene.isDirty, Is.True);

                var error = Assert.Throws<TargetInvocationException>(() =>
                    Run(program, prefab, (level, root) => Put(program, level, "New Child", root)));
                Assert.That(error.InnerException, Is.TypeOf<InvalidOperationException>());
                Assert.That(error.InnerException.Message, Does.Contain("unsaved changes in Prefab Mode"));
                Assert.That(PrefabStageUtility.GetCurrentPrefabStage(), Is.SameAs(stage));
                Assert.That(panel.localPosition, Is.EqualTo(editedPosition));
                Assert.That(stage.scene.isDirty, Is.True);
                Assert.That(File.ReadAllBytes(prefab), Is.EqualTo(before));
            }
            finally
            {
                if (stage != null)
                {
                    stage.ClearDirtiness();
                    if (previousAutoSave.HasValue) autoSave.SetValue(stage, previousAutoSave.Value);
                    StageUtility.GoToMainStage();
                }
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramAcceptsAPrefabCheckedOutWithOtherLineEndings()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Endings.prefab";
                Run(program, prefab, (level, panel) => Put(program, level, "Lamp", panel));
                string text = File.ReadAllText(prefab).Replace("\r\n", "\n");
                File.WriteAllText(prefab, text.Replace("\n", "\r\n"));
                AssetDatabase.ImportAsset(prefab);
                Assert.That(Run(program, prefab, (level, panel) => Put(program, level, "Lamp", panel)), Does.Contain("Made 0"));

                File.WriteAllText(prefab, text.Replace("m_Name: Lamp", "m_Name: Edited"));
                AssetDatabase.ImportAsset(prefab);
                var error = Assert.Throws<TargetInvocationException>(() => Run(program, prefab, (_, _) => { }));
                Assert.That(error.InnerException.Message, Does.Contain("Untracked or edited prefab"));
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramReconnectsAMaterialDeletedAndMadeAgain()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Remade.prefab", paint = folder + "/Paint.mat";
                Material Make()
                {
                    var made = new Material(Shader.Find("Hidden/InternalErrorShader"));
                    AssetDatabase.CreateAsset(made, paint);
                    return made;
                }
                var material = Make();
                void Build(object level, GameObject panel) =>
                    Need<MeshRenderer>(program, level, Put(program, level, "Wall", panel)).sharedMaterial = material;
                Run(program, prefab, Build);
                var wall = EditorSceneManager.GetActiveScene().GetRootGameObjects().Single()
                    .transform.Find("Panel/Wall").GetComponent<MeshRenderer>();
                Assert.That(Run(program, prefab, Build), Does.Not.Contain("Reconnected"));

                File.Delete(paint);
                File.Delete(paint + ".meta");
                AssetDatabase.Refresh();
                material = Make();
                Assert.That(Run(program, prefab, Build), Does.Contain("Reconnected to remade assets: Paint"));
                Assert.That(wall.sharedMaterial, Is.EqualTo(material));
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramKeepsAReferencedSunAndRefusesToRestoreWithoutIt()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Suns.prefab";
                Run(program, prefab, (_, _) => { });
                Run(program, prefab, (level, panel) =>
                {
                    var sun = Need<Light>(program, level, Put(program, level, "Sun", panel));
                    sun.type = LightType.Directional;
                });
                var sunInstance = scene.GetRootGameObjects().Single().transform.Find("Panel/Sun").GetComponent<Light>();
                RenderSettings.sun = sunInstance;
                Assert.That(EditorSceneManager.SaveScene(scene, folder + "/Suns.unity"), Is.True);
                var other = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Additive);
                EditorSceneManager.SetActiveScene(other);

                string report = Run(program, prefab, (_, _) => { });
                Assert.That(report, Does.Contain("Sun: referenced"));
                Assert.That(EditorSceneManager.GetActiveScene(), Is.EqualTo(other));
                Assert.That(sunInstance != null, Is.True);

                string before = File.ReadAllText(prefab);
                var error = Assert.Throws<TargetInvocationException>(() =>
                    program.GetMethod("Restore").Invoke(null, new object[] { prefab, 1, false }));
                Assert.That(error.InnerException, Is.TypeOf<InvalidOperationException>());
                Assert.That(error.InnerException.Message, Does.Contain("Restore would lose edits").And.Contain("Sun"));
                Assert.That(File.ReadAllText(prefab), Is.EqualTo(before));
                Assert.That(EditorSceneManager.GetActiveScene(), Is.EqualTo(other));
                EditorSceneManager.SetActiveScene(scene);
                Assert.That(RenderSettings.sun, Is.EqualTo(sunInstance));
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        [UnityTest, Order(-1)]
        public IEnumerator SceneProgramKeepsAChildReferencedFromAScriptableObjectAsset()
        {
            Assembly assembly = null;
            yield return CompileTemplates(result => assembly = result);
            var program = assembly.GetType("SceneProgram", throwOnError: true);
            AssetDatabase.CreateFolder("Assets", Path.GetFileName(folder));
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            try
            {
                string prefab = folder + "/Sources.prefab";
                string consumer = folder + "/Consumer.asset";
                Run(program, prefab, (level, panel) => Put(program, level, "Spawn", panel));
                var source = AssetDatabase.LoadAssetAtPath<GameObject>(prefab).transform.Find("Panel/Spawn").gameObject;

                var config = ScriptableObject.CreateInstance<WorkshopTests>();
                config.Spawn = source;
                AssetDatabase.CreateAsset(config, consumer);
                AssetDatabase.SaveAssetIfDirty(config);
                AssetDatabase.ImportAsset(consumer, ImportAssetOptions.ForceSynchronousImport);
                Assert.That(AssetDatabase.GetDependencies(consumer), Does.Contain(prefab));

                string report = Run(program, prefab, (_, _) => { });
                Assert.That(report, Does.Contain(consumer));
                var retained = AssetDatabase.LoadAssetAtPath<GameObject>(prefab).transform.Find("Panel/Spawn");
                Assert.That(retained, Is.Not.Null);
                var imported = AssetDatabase.LoadAssetAtPath<WorkshopTests>(consumer);
                Assert.That(imported.Spawn, Is.EqualTo(retained.gameObject));
            }
            finally
            {
                EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            }
        }

        private static string RunWithoutWrites(string prefab, Func<string> run)
        {
            string[] paths = { prefab, prefab + ".meta", $"Library/SceneProgram/{AssetDatabase.AssetPathToGUID(prefab)}.zip" };
            var bytes = paths.Select(path => File.Exists(path) ? File.ReadAllBytes(path) : null).ToArray();
            var stamps = paths.Select(File.GetLastWriteTimeUtc).ToArray();
            string report = run();
            Assert.That(paths.Select(path => File.Exists(path) ? File.ReadAllBytes(path) : null), Is.EqualTo(bytes));
            Assert.That(paths.Select(File.GetLastWriteTimeUtc), Is.EqualTo(stamps));
            return report;
        }

        private static T Need<T>(Type program, object level, GameObject node) where T : Component =>
            (T)program.GetMethod("Need").MakeGenericMethod(typeof(T)).Invoke(level, new object[] { node });

        private static GameObject Put(Type program, object level, string name, GameObject parent) =>
            (GameObject)program.GetMethod("Put").Invoke(level, new object[] { name, Vector3.zero, null, null, null, parent });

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
