using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Tools.Playtest;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    public sealed class ReachableSeenBlockerTests
    {
        private Camera camera;
        private Transform solids;
        private Transform visuals;
        private BoxCollider floor;
        private readonly List<Mesh> meshes = new();

        [SetUp]
        public void Setup()
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            solids = new GameObject("Solids").transform;
            visuals = new GameObject("Visuals").transform;
            camera = new GameObject("Camera").AddComponent<Camera>();
            camera.transform.position = new Vector3(0, 1.6f, -3);
            floor = Box("Floor", new Vector3(0, -0.25f, 0), new Vector3(8, 0.5f, 10));
        }

        [TearDown]
        public void TearDown()
        {
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            foreach (var mesh in meshes) Object.DestroyImmediate(mesh);
            meshes.Clear();
        }

        [Test]
        public void MergedMeshUnderAnotherParentCoversAWall()
        {
            var wall = Wall();
            Draw(Matrix4x4.Translate(Vector3.forward * 0.15f) * BoxTransform(wall),
                Matrix4x4.TRS(new Vector3(7, 1.5f, 0), Quaternion.identity, Vector3.one));

            Assert.That(Reports(wall), Is.False);
        }

        [Test]
        public void WallWithoutDrawingIsReported()
        {
            Assert.That(Reports(Wall()), Is.True);
        }

        [TestCase(0f)]
        [TestCase(4f)]
        public void ADrawnPostDoesNotHideTheRestOfAWideWall(float postX)
        {
            floor.size = new Vector3(12, 0.5f, 10);
            var wall = Wall();
            wall.size = new Vector3(12, 3, 0.2f);
            Draw(RoomPart(new Vector3(postX, 1.5f, -0.2f), new Vector3(0.5f, 3, 0.2f)));

            Assert.That(Reports(wall), Is.True);
        }

        [Test]
        public void WallDrawnByAMeshWithDefaultImportSettingsIsNotReported()
        {
            var wall = Wall();
            string folderName = $"ReachableSeenBlocker-{System.Guid.NewGuid():N}";
            string folder = $"Assets/{folderName}";
            string path = $"{folder}/Wall.obj";
            AssetDatabase.CreateFolder("Assets", folderName);
            try
            {
                File.WriteAllText(path,
                    "o Wall\n" +
                    "v -5 -1.5 -0.1\nv 5 -1.5 -0.1\nv 5 1.5 -0.1\nv -5 1.5 -0.1\n" +
                    "v -5 -1.5 0.1\nv 5 -1.5 0.1\nv 5 1.5 0.1\nv -5 1.5 0.1\n" +
                    "f 1 3 2\nf 1 4 3\nf 5 6 7\nf 5 7 8\n");
                AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceSynchronousImport);
                var mesh = AssetDatabase.LoadAllAssetsAtPath(path).OfType<Mesh>().Single();
                Assert.That(mesh.isReadable, Is.False);

                var art = new GameObject("Imported wall", typeof(MeshFilter), typeof(MeshRenderer));
                art.transform.SetParent(visuals);
                art.transform.position = wall.transform.position;
                art.GetComponent<MeshFilter>().sharedMesh = mesh;

                Assert.That(Reports(wall), Is.False);
            }
            finally
            {
                AssetDatabase.DeleteAsset(folder);
            }
        }

        [Test]
        public void HollowRoomBoundsDoNotCoverAnInvisibleWall()
        {
            var wall = Wall();
            var room = Draw(
                RoomPart(new Vector3(-6, 2, 0), new Vector3(0.2f, 6, 12)),
                RoomPart(new Vector3(6, 2, 0), new Vector3(0.2f, 6, 12)),
                RoomPart(new Vector3(0, 2, -6), new Vector3(12, 6, 0.2f)),
                RoomPart(new Vector3(0, 2, 6), new Vector3(12, 6, 0.2f)),
                RoomPart(new Vector3(0, -1, 0), new Vector3(12, 0.2f, 12)),
                RoomPart(new Vector3(0, 5, 0), new Vector3(12, 0.2f, 12)));

            UnityEngine.Physics.SyncTransforms();
            Assert.That(room.bounds.Contains(wall.bounds.min) && room.bounds.Contains(wall.bounds.max), Is.True);
            Assert.That(Reports(wall), Is.True);
        }

        [Test]
        public void DrawnRampCoversARotatedBox()
        {
            var ramp = Box("Ramp", new Vector3(0, 1.7f, 0), new Vector3(10, 0.5f, 2.4f));
            ramp.transform.rotation = Quaternion.Euler(-55, 0, 0);
            Assert.That(Reports(ramp), Is.True);

            Draw(BoxTransform(ramp));

            Assert.That(Reports(ramp), Is.False);
        }

        private BoxCollider Wall() => Box("Wall", new Vector3(0, 1.5f, 0), new Vector3(10, 3, 0.2f));

        private BoxCollider Box(string name, Vector3 center, Vector3 size)
        {
            var collider = new GameObject(name).AddComponent<BoxCollider>();
            collider.transform.SetParent(solids);
            collider.transform.position = center;
            collider.size = size;
            return collider;
        }

        private bool Reports(BoxCollider box)
        {
            var result = ReachableSpots.Find(camera, 1, 1);
            Assert.That(result.Source, Is.EqualTo("walk"));
            Assert.That(result.Eyes, Is.Not.Empty, result.Error);
            return result.Blocked.Any(entry => entry.Value<string>("name") == box.name);
        }

        private static Matrix4x4 BoxTransform(BoxCollider box) =>
            box.transform.localToWorldMatrix * Matrix4x4.Scale(box.size);

        private static Matrix4x4 RoomPart(Vector3 center, Vector3 size) =>
            Matrix4x4.TRS(center, Quaternion.identity, size);

        private MeshRenderer Draw(params Matrix4x4[] parts)
        {
            Vector3[] corners = {
                new(-0.5f, -0.5f, -0.5f), new(0.5f, -0.5f, -0.5f),
                new(0.5f, 0.5f, -0.5f), new(-0.5f, 0.5f, -0.5f),
                new(-0.5f, -0.5f, 0.5f), new(0.5f, -0.5f, 0.5f),
                new(0.5f, 0.5f, 0.5f), new(-0.5f, 0.5f, 0.5f),
            };
            int[] faces = {
                0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7,
                0, 4, 7, 0, 7, 3, 1, 2, 6, 1, 6, 5,
                0, 1, 5, 0, 5, 4, 3, 7, 6, 3, 6, 2,
            };
            var vertices = new List<Vector3>();
            var triangles = new List<int>();
            foreach (var part in parts)
            {
                int first = vertices.Count;
                foreach (var corner in corners) vertices.Add(part.MultiplyPoint3x4(corner));
                foreach (int index in faces) triangles.Add(first + index);
            }

            var mesh = new Mesh();
            meshes.Add(mesh);
            mesh.SetVertices(vertices);
            mesh.SetTriangles(triangles, 0);
            mesh.RecalculateNormals();
            var visual = GameObject.CreatePrimitive(PrimitiveType.Cube);
            visual.name = "Drawn mesh";
            visual.transform.SetParent(visuals);
            Object.DestroyImmediate(visual.GetComponent<BoxCollider>());
            visual.GetComponent<MeshFilter>().sharedMesh = mesh;
            return visual.GetComponent<MeshRenderer>();
        }
    }
}
