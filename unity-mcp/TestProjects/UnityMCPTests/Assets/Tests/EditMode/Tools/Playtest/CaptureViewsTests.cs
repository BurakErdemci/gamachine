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
                    {'camera': 'Missing'}, {'camera': 'Views Camera'},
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
