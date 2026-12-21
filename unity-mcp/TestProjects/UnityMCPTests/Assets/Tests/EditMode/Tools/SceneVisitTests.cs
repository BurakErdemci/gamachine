using System;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools;
using MCPForUnity.Editor.Tools.SceneVisits;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnityTests.Editor.Tools
{
    public class SceneVisitFixture
    {
        private SceneSetup[] previous;
        protected string Folder;
        protected string UserScene;

        [OneTimeSetUp]
        public void InitializeRegistry() => CommandRegistry.Initialize();

        [SetUp]
        public void SetUp()
        {
            previous = EditorSceneManager.GetSceneManagerSetup();
            string folderName = "SceneVisitTests-" + Guid.NewGuid().ToString("N");
            AssetDatabase.CreateFolder("Assets", folderName);
            Folder = "Assets/" + folderName;
            UserScene = SaveNewScene("User", "UserObject");
        }

        [TearDown]
        public void TearDown()
        {
            Selection.objects = Array.Empty<UnityEngine.Object>();
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            if (previous.Any(scene => scene.isLoaded && !string.IsNullOrEmpty(scene.path)))
                EditorSceneManager.RestoreSceneManagerSetup(previous);
            AssetDatabase.DeleteAsset(Folder);
        }

        protected string MakeScene(string name, params string[] objects)
        {
            string path = SaveNewScene(name, objects);
            Open(UserScene);
            return path;
        }

        private string SaveNewScene(string name, params string[] objects)
        {
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            foreach (string objectName in objects)
                new GameObject(objectName);

            string path = $"{Folder}/{name}.unity";
            Assert.IsTrue(EditorSceneManager.SaveScene(scene, path));
            return path;
        }

        protected static Scene Open(string path) => EditorSceneManager.OpenScene(path, OpenSceneMode.Single);

        protected static JObject Request(string action, string target) => new JObject
        {
            ["action"] = action,
            ["target"] = target,
            ["requestId"] = Guid.NewGuid().ToString("N")
        };

        protected static JObject EditRequest(string target, params JObject[] steps)
        {
            var request = Request("edit", target);
            request["capture"] = false;
            request["steps"] = new JArray(steps);
            return request;
        }

        protected static JObject Call(JObject request) =>
            (JObject)CommandRegistry.InvokeCommandAsync("scene_visit", request).GetAwaiter().GetResult();

        protected static JObject Step(string tool, string action, params (string Key, object Value)[] arguments)
        {
            var data = new JObject { ["action"] = action };
            foreach (var (key, value) in arguments)
                data[key] = JToken.FromObject(value);
            return new JObject { ["tool"] = tool, ["params"] = data };
        }

        protected static JObject Create(string name) => Step("manage_gameobject", "create", ("name", name));

        protected static JObject Move(string name, float x) => Step("manage_gameobject", "modify",
            ("target", name), ("position", new JArray(x, 0, 0)));

        protected static void Succeeds(JObject reply) => Assert.IsTrue((bool)reply["success"], reply.ToString());

        protected static void Refused(JObject reply, string kind)
        {
            Assert.IsFalse((bool)reply["success"], reply.ToString());
            Assert.AreEqual(kind, (string)reply["data"]["kind"], reply.ToString());
        }
    }

    public class SceneVisitTests : SceneVisitFixture
    {
        [Test]
        public void CreatesConfiguresAndParentsThroughReferences()
        {
            string target = MakeScene("Target");
            var reply = Call(EditRequest(target, Create("Parent"), Create("Child"),
                Step("manage_gameobject", "modify", ("target", "$[1].data.instanceID"),
                    ("parent", "$[0].data.instanceID"), ("position", new JArray(1, 2, 3)))));
            Succeeds(reply);
            Assert.AreEqual(3, reply["data"]["steps"].Count());
            Assert.AreEqual(1, (int)reply["data"]["hierarchy"]["roots"]);
            Assert.AreEqual(2, (int)reply["data"]["hierarchy"]["objects"]);
            var root = Open(target).GetRootGameObjects().Single();
            Assert.AreEqual("Parent", root.name);
            Assert.AreEqual("Child", root.transform.GetChild(0).name);
            Assert.AreEqual(new Vector3(1, 2, 3), root.transform.GetChild(0).localPosition);
        }

        [Test]
        public void RestoresTwoScenesActiveSceneAndSelection()
        {
            string second = MakeScene("Second", "SecondObject");
            string target = MakeScene("Target");
            var other = EditorSceneManager.OpenScene(second, OpenSceneMode.Additive);
            SceneManager.SetActiveScene(other);
            Selection.activeObject = other.GetRootGameObjects().Single();
            var selection = GlobalObjectId.GetGlobalObjectIdSlow(Selection.activeObject);
            var original = EditorSceneManager.GetSceneManagerSetup();

            Succeeds(Call(EditRequest(target, Create("TargetObject"))));

            var restored = EditorSceneManager.GetSceneManagerSetup();
            Assert.AreEqual(original.Select(scene => (scene.path, scene.isLoaded, scene.isActive)),
                restored.Select(scene => (scene.path, scene.isLoaded, scene.isActive)));
            Assert.AreEqual(second, SceneManager.GetActiveScene().path);
            Assert.AreEqual(selection, GlobalObjectId.GetGlobalObjectIdSlow(Selection.activeObject));
        }

        [Test]
        public void RestoresEmptyUntitledScene()
        {
            string target = MakeScene("Target");
            var blank = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            Assert.IsFalse(blank.isDirty);

            Succeeds(Call(EditRequest(target, Create("SavedObject"))));

            Assert.AreEqual(1, SceneManager.sceneCount);
            var restored = SceneManager.GetActiveScene();
            Assert.That(restored.path, Is.Empty);
            Assert.AreEqual(0, restored.rootCount);
            Assert.IsFalse(restored.isDirty);
            Assert.AreEqual("SavedObject", Open(target).GetRootGameObjects().Single().name);
        }

        [Test]
        public void RendererPropertyBlockIsLostOnReopen()
        {
            string target = MakeScene("Target");
            var scene = Open(target);
            var cube = GameObject.CreatePrimitive(PrimitiveType.Cube);
            cube.name = "Cube";
            var renderer = cube.GetComponent<Renderer>();
            var color = Color.magenta;
            var step = Step("manage_material", "set_renderer_color", ("target", cube.name),
                ("mode", "property_block"), ("color", new JArray(color.r, color.g, color.b, color.a)));
            object response = CommandRegistry.InvokeCommandAsync("manage_material", (JObject)step["params"])
                .GetAwaiter().GetResult();
            Assert.That(response, Is.TypeOf<SuccessResponse>());

            var block = new MaterialPropertyBlock();
            renderer.GetPropertyBlock(block, 0);
            string property = renderer.sharedMaterial.HasProperty("_BaseColor") ? "_BaseColor" : "_Color";
            Assert.AreEqual(color, block.GetColor(property));
            Assert.IsTrue(EditorSceneManager.SaveScene(scene));

            Open(UserScene);
            var reopened = Open(target).GetRootGameObjects().Single().GetComponent<Renderer>();
            reopened.GetPropertyBlock(block, 0);
            Assert.IsTrue(block.isEmpty);

            Open(UserScene);
            Refused(Call(EditRequest(target, step)), "bad_step");
            ((JObject)step["params"]).Remove("mode");
            Refused(Call(EditRequest(target, step)), "bad_step");
        }

        [Test]
        public void RendererInstanceColorSurvivesAVisit()
        {
            string target = MakeScene("Target");
            var color = Color.magenta;
            const string materialLog = "Instantiating material due to calling renderer.material during edit mode.";
            UnityEngine.TestTools.LogAssert.Expect(LogType.Error,
                new System.Text.RegularExpressions.Regex("^" + System.Text.RegularExpressions.Regex.Escape(materialLog)));

            var reply = Call(EditRequest(target,
                Step("manage_gameobject", "create", ("name", "Cube"), ("primitiveType", "Cube")),
                Step("manage_material", "set_renderer_color", ("target", "Cube"),
                    ("mode", "instance"), ("color", new JArray(color.r, color.g, color.b, color.a)))));
            Succeeds(reply);

            Assert.That(reply["data"]["console"].Any(entry =>
                (string)entry["type"] == "Error" && ((string)entry["message"]).StartsWith(materialLog, StringComparison.Ordinal)));
            var material = Open(target).GetRootGameObjects().Single().GetComponent<Renderer>().sharedMaterial;
            string property = material.HasProperty("_BaseColor") ? "_BaseColor" : "_Color";
            Assert.AreEqual(color, material.GetColor(property));
        }

        [Test]
        public void ReopensTargetWhenItWasAlreadyInTheUsersSetup()
        {
            string target = MakeScene("Target", "Original");
            EditorSceneManager.OpenScene(target, OpenSceneMode.Additive);
            Succeeds(Call(EditRequest(target, Create("NewObject"))));
            Assert.AreEqual(UserScene, SceneManager.GetActiveScene().path);
            Assert.AreEqual(new[] { "Original", "NewObject" },
                SceneManager.GetSceneByPath(target).GetRootGameObjects().Select(obj => obj.name));
        }

        [Test]
        public void ThirdStepFailureLeavesIdenticalSceneBytes()
        {
            string target = MakeScene("Target", "Original");
            byte[] before = File.ReadAllBytes(target);
            var reply = Call(EditRequest(target, Create("First"), Create("Second"), Move("Missing", 3), Create("Skipped")));
            Refused(reply, "step_failed");
            Assert.AreEqual(3, reply["data"]["steps"].Count());
            Assert.IsFalse((bool)reply["data"]["steps"][2]["callSucceeded"]);
            Assert.AreEqual(UserScene, SceneManager.GetActiveScene().path);
            CollectionAssert.AreEqual(before, File.ReadAllBytes(target));
        }

        [Test]
        public void DirtyUserSceneRefusesWithoutAChange()
        {
            string target = MakeScene("Target");
            byte[] original = File.ReadAllBytes(target);
            var unsaved = new GameObject("Unsaved");
            EditorSceneManager.MarkSceneDirty(unsaved.scene);

            var reply = Call(EditRequest(target, Create("NeverCreated")));

            Refused(reply, "user_unsaved");
            CollectionAssert.Contains((JArray)reply["data"]["scenes"], new JValue(UserScene));
            Assert.AreSame(unsaved, GameObject.Find("Unsaved"));
            CollectionAssert.AreEqual(original, File.ReadAllBytes(target));
        }

        [TestCase("execute_code", "execute")]
        [TestCase("manage_scene", "save")]
        [TestCase("manage_gameobject", "unknown_action")]
        public void RefusesUnlistedStepsBeforeTargetOpens(string tool, string action)
        {
            string target = MakeScene("Target");
            int opens = 0;
            void OnOpen(Scene scene, OpenSceneMode mode)
            {
                if (scene.path == target)
                    opens++;
            }

            EditorSceneManager.sceneOpened += OnOpen;
            try
            {
                var reply = Call(EditRequest(target, Create("NeverCreated"), Step(tool, action)));
                Refused(reply, "bad_step");
                Assert.AreEqual(1, (int)reply["data"]["index"]);
                Assert.AreEqual(0, opens);
            }
            finally
            {
                EditorSceneManager.sceneOpened -= OnOpen;
            }
        }

        [Test]
        public void PrefabSaveParameterIsRefusedAndPrefabBytesSurvive()
        {
            string target = MakeScene("Target");
            string prefab = Folder + "/Outside.prefab";
            var template = new GameObject("Template");
            PrefabUtility.SaveAsPrefabAsset(template, prefab);
            UnityEngine.Object.DestroyImmediate(template);
            EditorSceneManager.SaveScene(SceneManager.GetActiveScene());
            byte[] original = File.ReadAllBytes(prefab);

            var reply = Call(EditRequest(target,
                Step("manage_gameobject", "create", ("name", "Replacement"), ("save_as_prefab", true), ("prefab_path", prefab))));

            Refused(reply, "bad_step");
            CollectionAssert.AreEqual(original, File.ReadAllBytes(prefab));
        }

        [Test]
        public void SaveGuardBlocksAnotherAssetAndFailsTheVisit()
        {
            string target = MakeScene("Target");
            string asset = Folder + "/Outside.anim";
            var clip = new AnimationClip();
            AssetDatabase.CreateAsset(clip, asset);
            AssetDatabase.SaveAssets();
            byte[] outside = File.ReadAllBytes(asset);
            byte[] before = File.ReadAllBytes(target);
            int requests = 0;

            void RequestOutsideSave(Scene scene, OpenSceneMode mode)
            {
                if (scene.path != target || requests != 0)
                    return;

                requests++;
                clip.frameRate = 24;
                EditorUtility.SetDirty(clip);
                AssetDatabase.SaveAssets();
            }

            EditorSceneManager.sceneOpened += RequestOutsideSave;
            try
            {
                var reply = Call(EditRequest(target, Create("DoNotSave")));
                Refused(reply, "outside_target");
                CollectionAssert.Contains((JArray)reply["data"]["paths"], new JValue(asset));
                Assert.AreEqual(1, requests);
                CollectionAssert.AreEqual(outside, File.ReadAllBytes(asset));
                CollectionAssert.AreEqual(before, File.ReadAllBytes(target));
            }
            finally
            {
                EditorSceneManager.sceneOpened -= RequestOutsideSave;
            }

            clip.frameRate = 48;
            EditorUtility.SetDirty(clip);
            AssetDatabase.SaveAssets();
            CollectionAssert.AreNotEqual(outside, File.ReadAllBytes(asset));
        }

        [Test]
        public void ReplaysCanonicalRequestAndRefusesChangedContent()
        {
            string target = MakeScene("Target");
            var request = EditRequest(target, Create("OnlyOnce"));
            var status = Request("status", target);
            status["requestId"] = request["requestId"];
            Assert.AreEqual("unknown", (string)Call(status)["data"]["status"]);

            Succeeds(Call(request));
            var reordered = new JObject(request.Properties().Reverse());
            var replay = Call(reordered);
            Succeeds(replay);
            Assert.IsTrue((bool)replay["data"]["replayed"]);
            var statusReply = Call(status);
            var finished = statusReply["data"];
            Assert.AreEqual("finished", (string)finished["status"]);
            Assert.IsTrue((bool)finished["reply"]["data"]["saved"]);
            TestContext.WriteLine($"Finished status JSON: {statusReply.ToString(Newtonsoft.Json.Formatting.None)}");

            request["steps"][0]["params"]["name"] = "NeverCreated";
            Refused(Call(request), "id_reused");
            Assert.AreEqual("OnlyOnce", Open(target).GetRootGameObjects().Single().name);
        }

        [Test]
        public void ExceptionResolvingAStepRestoresTheUserSceneAndAllowsAnotherVisit()
        {
            string target = MakeScene("Target");
            Selection.objects = Array.Empty<UnityEngine.Object>();
            byte[] before = File.ReadAllBytes(target);
            var reply = Call(EditRequest(target, Create("DoNotSave"), Move("$[999999999999999999999].data", 1)));
            Refused(reply, "exception");
            Assert.IsTrue((bool)reply["data"]["restored"]);
            Assert.AreEqual(UserScene, SceneManager.GetActiveScene().path);
            Assert.That(Selection.objects, Is.Empty);
            Assert.IsFalse(SceneVisitJournal.Pending);
            CollectionAssert.AreEqual(before, File.ReadAllBytes(target));

            Succeeds(Call(EditRequest(target, Create("SavedAfterException"))));
            Assert.AreEqual(UserScene, SceneManager.GetActiveScene().path);
            Assert.IsFalse(SceneVisitJournal.Pending);
            Assert.AreEqual("SavedAfterException", Open(target).GetRootGameObjects().Single().name);
        }

        [Test]
        public void RestoresLeftoverJournalAndRollsBackUnrecordedSave()
        {
            string target = MakeScene("Target");
            Selection.activeObject = SceneManager.GetActiveScene().GetRootGameObjects().Single();
            var request = EditRequest(target);
            string id = (string)request["requestId"];
            byte[] before = File.ReadAllBytes(target);
            SceneVisitJournal.Capture(id, SceneVisitStore.HashRequest(request), target, before);
            var scene = Open(target);
            new GameObject("InterruptedObject");
            Assert.IsTrue(EditorSceneManager.SaveScene(scene));
            CollectionAssert.AreNotEqual(before, File.ReadAllBytes(target));

            Assert.IsTrue(SceneVisitJournal.TryRecover());
            Assert.IsFalse(SceneVisitJournal.Pending);
            Assert.AreEqual(UserScene, SceneManager.GetActiveScene().path);
            Assert.AreEqual("UserObject", Selection.activeObject.name);
            CollectionAssert.AreEqual(before, File.ReadAllBytes(target));
            var status = Request("status", target);
            status["requestId"] = id;
            Refused((JObject)Call(status)["data"]["reply"], "interrupted");
        }

        [Test]
        public void CapturesInlinePngWithoutPersistingCamera()
        {
            string target = MakeScene("Target");
            var request = EditRequest(target, Step("manage_gameobject", "create", ("name", "Cube"), ("primitive_type", "Cube")));
            request.Remove("capture");
            request["maxResolution"] = 96;
            var reply = Call(request);
            Succeeds(reply);
            var png = Convert.FromBase64String((string)reply["data"]["imageBase64"]);
            CollectionAssert.AreEqual(new byte[] { 137, 80, 78, 71, 13, 10, 26, 10 }, png.Take(8));
            Assert.That((int)reply["data"]["imageWidth"], Is.InRange(1, 96));
            Assert.That((int)reply["data"]["imageHeight"], Is.InRange(1, 96));
            Assert.IsNull(Call(request)["data"]["imageBase64"]);
            Assert.IsFalse(Open(target).GetRootGameObjects().Any(obj => obj.GetComponentInChildren<Camera>(true)));
        }

        [Test]
        public void ThreeSequentialVisitsStayIsolatedAndReportMedian()
        {
            string[] targets = Enumerable.Range(0, 3).Select(index => MakeScene("Scene" + index)).ToArray();
            var times = new double[targets.Length];
            for (int i = 0; i < targets.Length; i++)
            {
                var reply = Call(EditRequest(targets[i], Create("Object" + i)));
                Succeeds(reply);
                times[i] = (double)reply["data"]["durationMs"];
                Assert.Less(times[i], 2000);
                Assert.AreEqual(UserScene, SceneManager.GetActiveScene().path);
            }

            for (int i = 0; i < targets.Length; i++)
                Assert.AreEqual("Object" + i, Open(targets[i]).GetRootGameObjects().Single().name);

            Array.Sort(times);
            TestContext.WriteLine($"Small scene visit median: {times[1]:F1} ms");
        }
    }
}
