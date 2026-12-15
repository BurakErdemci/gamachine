using System;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnity.Runtime.Playtest
{
    /// <summary>One fixed-step test on the root of a self-contained prefab.</summary>
    [DefaultExecutionOrder(10000)]
    public abstract class PlaytestCase : MonoBehaviour
    {
        public int Steps { get; private set; }
        public bool Done { get; private set; }
        public bool Passed { get; private set; }
        public string Message { get; private set; }

        protected abstract void Step();

        protected void Finish(bool passed, string message = "")
        {
            if (Done) return;
            Done = true;
            Passed = passed;
            Message = message ?? "";
        }

        // The editor arms only its own instance. Ordinary prefab use is inert.
        private bool armed, local;
        public void BeginCase(bool localPhysics)
        {
            armed = true;
            local = localPhysics;
        }

        private void FixedUpdate()
        {
            if (!armed || Done) return;
            try
            {
                Steps++;
                Step();
                if (local && !Done)
                {
                    var scene = gameObject.scene;
                    scene.GetPhysicsScene().Simulate(Time.fixedDeltaTime);
                    scene.GetPhysicsScene2D().Simulate(Time.fixedDeltaTime);
                }
            }
            catch (Exception ex)
            {
                Passed = false;
                Done = true;
                Message = ex.GetType().Name + ": " + ex.Message;
            }
        }
    }
}
