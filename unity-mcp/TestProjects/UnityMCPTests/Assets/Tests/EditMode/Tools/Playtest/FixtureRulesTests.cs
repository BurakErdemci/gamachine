using System;
using System.Collections.Generic;
using MCPForUnity.Editor.Tools.Playtest;
using MCPForUnity.Runtime.Playtest;
using NUnit.Framework;
using UnityEngine;

namespace MCPForUnityTests.Editor.Tools.Playtest
{
    public class FixtureRulesTests
    {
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

        [Test]
        public void LocalReferencesAndSceneQueriesCanShare()
        {
            Assert.IsNull(FixtureRules.CheckScripts(new HashSet<Type> { typeof(Landing), typeof(Query) }));
        }

        [TestCase(typeof(GlobalQuery), "Physics.Raycast")]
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
