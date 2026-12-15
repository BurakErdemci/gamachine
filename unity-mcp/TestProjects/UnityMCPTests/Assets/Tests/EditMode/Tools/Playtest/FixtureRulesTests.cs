using System;
using System.Collections.Generic;
using MCPForUnity.Editor.Tools.Playtest;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class FixtureRulesTests
    {
        [Test]
        public void MixedBatchKeepsDuplicateIndicesAcrossReloadAndRetriesOnlySharedFailures()
        {
            var job = new FixtureRunner.Job
            {
                paths = new[] { "A", "B", "A", "missing" },
                reasons = new[] { null, "Static", null, null },
                results = new JObject[] { null, null, null, new JObject { ["passed"] = false } }
            };
            job.Schedule();
            Assert.AreEqual(2, job.queue.Count);
            CollectionAssert.AreEqual(new[] { 0, 2 }, job.queue[0]);
            CollectionAssert.AreEqual(new[] { 1 }, job.queue[1]);
            job.current = job.queue[0];
            job.queue.RemoveAt(0);

            var restored = JsonConvert.DeserializeObject<FixtureRunner.Job>(JsonConvert.SerializeObject(job));
            Assert.IsFalse(restored.RetryAlone(null));
            Assert.IsTrue(restored.RetryAlone("timeout"));
            Assert.AreEqual(3, restored.queue.Count);
            CollectionAssert.AreEqual(new[] { 0 }, restored.queue[1]);
            CollectionAssert.AreEqual(new[] { 2 }, restored.queue[2]);
            CollectionAssert.AreEqual(new[] { "timeout", "Static", "timeout", null }, restored.reasons);
            Assert.IsFalse(restored.results[3].Value<bool>("passed"));
            restored.current = restored.queue[1];
            Assert.IsFalse(restored.RetryAlone("timeout"));
        }

        private sealed class Landing : PlaytestCase
        {
            public Transform body = null;
            protected override void Step()
            {
                if (Steps == 100) Finish(Mathf.Abs(body.localPosition.y - 0.5f) < 0.06f, "height");
            }
        }

        private sealed class Query : PlaytestCase
        {
            protected override void Step()
            {
                var world = gameObject.scene.GetPhysicsScene();
                Finish(world.Raycast(transform.position, Vector3.down, 2f));
            }
        }

        private sealed class LocalHelpers : PlaytestCase
        {
            private int OnThreshold() => 3;
            private bool OnTarget(int ticks) => ticks >= OnThreshold();
            protected override void Step() => Finish(OnTarget(Steps));
        }

        private sealed class GlobalHelper : PlaytestCase
        {
            private float OnThreshold() => Time.timeScale;
            protected override void Step() => Finish(OnThreshold() > 0);
        }

        private sealed class FrameCounter : PlaytestCase
        {
            private int frames;
            private void Update() => frames++;
            protected override void Step()
            {
                if (Steps == 2) Finish(frames == 1);
            }
        }

        private sealed class FrameChild : MonoBehaviour
        {
            public int frames;
            private void LateUpdate() => frames++;
        }

        private sealed class GuiChild : MonoBehaviour
        {
            public int draws;
            private void OnGUI() => draws++;
        }

        private sealed class GlobalQuery : PlaytestCase
        {
            protected override void Step() => Finish(Physics.Raycast(transform.position, Vector3.down));
        }

        private sealed class GlobalTime : MonoBehaviour
        {
            private void Start() => Time.timeScale = 0;
        }

        private sealed class Shared : MonoBehaviour
        {
            private static int score;
            private void Awake() => score++;
        }

        private sealed class Lookup : MonoBehaviour
        {
            private void Start() => GameObject.Find("player");
        }

        private sealed class External : MonoBehaviour
        {
            private void Start() => ExternalCall();
        }

        private static void ExternalCall() => Time.timeScale = 0;

        private readonly List<string> prefabPaths = new List<string>();

        [TearDown]
        public void DeleteSavedPrefabs()
        {
            for (int i = prefabPaths.Count - 1; i >= 0; i--)
                AssetDatabase.DeleteAsset(prefabPaths[i]);
            prefabPaths.Clear();
        }

        private GameObject SavePrefab()
        {
            string path = AssetDatabase.GenerateUniqueAssetPath("Assets/FixtureRulesTest.prefab");
            prefabPaths.Add(path);
            var root = new GameObject("Fixture");
            try
            {
                new GameObject("Body").transform.SetParent(root.transform);
                PrefabUtility.SaveAsPrefabAsset(root, path, out bool saved);
                Assert.IsTrue(saved);
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(root);
            }
            return AssetDatabase.LoadAssetAtPath<GameObject>(path);
        }

        private static void AddLanding(GameObject prefab, Transform body)
        {
            // Nested test scripts cannot survive reimport, so attach directly to the saved asset.
            var landing = prefab.AddComponent<Landing>();
            landing.body = body;
            Assert.IsTrue(EditorUtility.IsPersistent(landing));
            using var serialized = new SerializedObject(landing);
            Assert.IsNotNull(serialized.FindProperty("m_PrefabAsset").objectReferenceValue);
        }

        [Test]
        public void SavedPrefabWithInternalReferencesCanShare()
        {
            var prefab = SavePrefab();
            AddLanding(prefab, prefab.transform.GetChild(0));
            Assert.IsNull(FixtureRules.SoloReason(prefab));
        }

        [Test]
        public void SavedPrefabReferencingAnotherPrefabsComponentRunsSolo()
        {
            var other = SavePrefab();
            var prefab = SavePrefab();
            AddLanding(prefab, other.transform);
            Assert.AreEqual("Shared reference: body", FixtureRules.SoloReason(prefab));
        }

        [Test]
        public void LocalReferencesAndSceneQueriesCanShare()
        {
            Assert.IsNull(FixtureRules.CheckScripts(new HashSet<Type> { typeof(Landing), typeof(Query) }));
        }

        [Test]
        public void ValueHelpersWithMessageLikeNamesCanShare()
        {
            Assert.IsNull(FixtureRules.CheckScripts(new HashSet<Type> { typeof(LocalHelpers) }));
        }

        [TestCase(typeof(GlobalHelper), "Time.get_timeScale")]
        [TestCase(typeof(GlobalQuery), "Physics.Raycast")]
        [TestCase(typeof(FrameCounter), "Update")]
        [TestCase(typeof(FrameChild), "LateUpdate")]
        [TestCase(typeof(GuiChild), "OnGUI")]
        [TestCase(typeof(GlobalTime), "Time.set_timeScale")]
        [TestCase(typeof(Shared), "Static state")]
        [TestCase(typeof(Lookup), "GameObject.Find")]
        [TestCase(typeof(External), "ExternalCall")]
        public void OneUnverifiedBehaviourMakesTheWholeFixtureSolo(Type type, string reason)
        {
            StringAssert.Contains(reason, FixtureRules.CheckScripts(new HashSet<Type> { typeof(Landing), type }));
        }
    }
}
