using MCPForUnity.Runtime.Playtest;
using NUnit.Framework;
using UnityEngine;

namespace MCPForUnityTests.EditMode.Tools.Playtest
{
    public class MotionFaultsTests
    {
        private const float Size = 1.8f;
        private static MotionFaults.Sample Pose(int frame, float dt, Vector3 p) =>
            new MotionFaults.Sample { Frame = frame, Time = frame * dt, Dt = dt, Position = p,
                Rotation = Quaternion.identity, Visible = true, Floor = float.NegativeInfinity };

        [TestCase(30)]
        [TestCase(120)]
        public void CameraFindsAnIsolatedStepAndKeepsTheBlocker(int hz)
        {
            var track = new MotionFaults.Track();
            var wall = new GameObject("Wall");
            try
            {
                MotionFaults.Hit found = default;
                for (int i = 0; i < hz; i++)
                {
                    var pose = Pose(i, 1f / hz, Vector3.forward * (i < hz / 2 ? 0 : 1));
                    if (i == hz / 2 - 1) pose.Blocker = wall.transform;
                    var hit = MotionFaults.Camera(ref track, pose, Size);
                    if (hit.Kind != MotionFaults.Kind.None) found = hit;
                }
                Assert.That(found.Kind, Is.EqualTo(MotionFaults.Kind.CameraJump));
                Assert.That(found.Frame, Is.EqualTo(hz / 2));
                Assert.That(found.Cause, Is.EqualTo(wall.transform));
            }
            finally { Object.DestroyImmediate(wall); }
        }

        [TestCase("cut")]
        [TestCase("turn")]
        [TestCase("shake")]
        [TestCase("pulse")]
        public void CameraIgnoresCutsSmoothTurnsAndReturningShake(string example)
        {
            var track = new MotionFaults.Track();
            for (int i = 0; i < 90; i++)
            {
                float z = example == "cut" && i >= 40 ? 10 : example == "shake" && i % 2 == 0
                    || example == "pulse" && i >= 40 && i <= 46 ? 0.8f : 0;
                var pose = Pose(i, 1f / 60, Vector3.forward * z);
                if (example == "cut") pose.Cut = i == 40;
                if (example == "turn") pose.Rotation = Quaternion.Euler(0, i * 8, 0);
                Assert.That(MotionFaults.Camera(ref track, pose, Size).Kind, Is.EqualTo(MotionFaults.Kind.None));
            }
        }

        [TestCase("pop", "Pop")]
        [TestCase("spawn", "None")]
        [TestCase("respawn", "None")]
        [TestCase("fell", "Fell")]
        [TestCase("nan", "Fell")]
        [TestCase("shake", "Shaking")]
        [TestCase("steady", "None")]
        public void BodyFaultsRequireContinuousEvidence(string example, string expected)
        {
            var track = new MotionFaults.Track();
            MotionFaults.Hit found = default;
            for (int i = 0; i < 100; i++)
            {
                if (example == "spawn" && i < 50 || example == "respawn" && i == 49) continue;
                var p = Vector3.right * (i >= 50 && (example == "pop" || example == "spawn" || example == "respawn") ? 8 : 0);
                if (example == "fell" && i >= 50) p.y = -(i - 50) * 0.18f;
                if (example == "nan" && i >= 50) p.y = float.NaN;
                if (example == "shake") p.x = i % 2 == 0 ? 0.08f : -0.08f;
                if (example == "steady") p.x = i * 0.04f;
                var pose = Pose(i, 1f / 60, p);
                if (example == "fell")
                {
                    pose.Floor = 0;
                    pose.Visible = p.y > -2;
                }
                var hit = MotionFaults.Body(ref track, pose, Size, true, false);
                if (hit.Kind != MotionFaults.Kind.None) found = hit;
            }
            Assert.That(found.Kind, Is.EqualTo(System.Enum.Parse<MotionFaults.Kind>(expected)));
        }

        [TestCase("frozen", 60, 1f, true)]
        [TestCase("frozen", 120, 0.3f, true)]
        [TestCase("frozen", 30, 1f, true)]
        [TestCase("platform", 60, 1f, false)]
        [TestCase("vehicle", 60, 1f, false)]
        [TestCase("standing", 60, 1f, false)]
        [TestCase("animated", 60, 1f, false)]
        public void FrozenSlideRequiresBonesAndGroundRelativeTravel(string example, int hz, float scale, bool expected)
        {
            var track = new MotionFaults.Track();
            float dt = scale / hz;
            bool found = false;
            for (int i = 0; i < 2 / dt; i++)
            {
                var pose = Pose(i, dt, Vector3.right * (example == "standing" ? 0 : i * dt));
                pose.BoneMotion = example == "animated" ? 0.02f : 0;
                pose.TranslationFromSupport = example == "platform" ? Vector3.right * dt : Vector3.zero;
                found |= MotionFaults.Frozen(ref track, pose, Size, example != "vehicle").Kind == MotionFaults.Kind.FrozenSlide;
            }
            Assert.That(found, Is.EqualTo(expected));
        }

        [TestCase(1f)]
        [TestCase(2.4f)]
        [TestCase(0f)]
        public void FootSlideNeedsRepeatedLowFootSlips(float slipSpeed)
        {
            var track = new MotionFaults.Track();
            bool found = false;
            for (int i = 0; i < 300; i++)
            {
                var pose = Pose(i, 1f / 60, Vector3.right * (i / 60f));
                float cycle = Mathf.Repeat(i / 30f, 1);
                int stance = i / 30;
                pose.Left = new Vector3(slipSpeed > 0 ? i * slipSpeed / 60f : stance / 2 * 1f, cycle < 0.55f ? 0 : 0.24f, -0.1f);
                pose.Right = new Vector3(slipSpeed > 0 ? i * slipSpeed / 60f : (stance + 1) / 2 * 1f, cycle >= 0.55f ? 0 : 0.24f, 0.1f);
                found |= MotionFaults.Feet(ref track, pose, Size, true).Kind == MotionFaults.Kind.FootSlide;
            }
            Assert.That(found, Is.EqualTo(slipSpeed > 0));
        }

        [Test]
        public void RecorderUsesNamedCameraAndPlayerBeforeControllerAndFollowsBothPhysicsSystems()
        {
            var root = new GameObject("Motion discovery test");
            try
            {
                var eye = new GameObject("Motion test camera", typeof(Camera));
                eye.transform.SetParent(root.transform);
                var player = new GameObject("Player decoy");
                player.tag = "Player";
                player.transform.SetParent(root.transform);
                var controller = new GameObject("Motion actor", typeof(CharacterController));
                controller.transform.SetParent(root.transform);
                var body = new GameObject("Motion 3D", typeof(Rigidbody));
                body.transform.SetParent(root.transform);
                var body2D = new GameObject("Motion 2D", typeof(Rigidbody2D));
                body2D.transform.SetParent(root.transform);
                var meshless = new GameObject("Motion Animator", typeof(Animator));
                meshless.transform.SetParent(root.transform);

                var recorder = new MotionRecorder(eye.name);
                recorder.Sample(1, 1f / 60, false);
                var report = recorder.Report();
                Assert.That((string)report["camera"], Is.EqualTo(eye.name));
                Assert.That((string)report["actor"], Is.EqualTo("/Motion discovery test/Player decoy"));
                Assert.That((int)report["bodies"], Is.GreaterThanOrEqualTo(2));
                Assert.That((int)report["figures"], Is.GreaterThanOrEqualTo(1));
                Assert.That((int)report["frames"], Is.EqualTo(1));
                Assert.That(root.transform.childCount, Is.EqualTo(6));
                Assert.That(PlaytestDriver.ObserverCount, Is.Zero);
            }
            finally { Object.DestroyImmediate(root); }
        }

        [TestCase(false)]
        [TestCase(true)]
        public void RecorderRequestsPictureForAnIsolatedJumpButIgnoresCameraTakeover(bool cameraSwitch)
        {
            var eye = new GameObject("Motion test camera", typeof(Camera));
            var nextEye = new GameObject(eye.name, typeof(Camera));
            var crate = GameObject.CreatePrimitive(PrimitiveType.Cube);
            try
            {
                nextEye.SetActive(false);
                crate.name = "Motion test crate";
                crate.AddComponent<Rigidbody>();
                crate.transform.position = Vector3.forward * 15;
                var recorder = new MotionRecorder(eye.name);
                for (int i = 1; i <= 90; i++)
                {
                    if (i == 60)
                    {
                        crate.transform.position += Vector3.right * 4;
                        crate.name = "Renamed test crate";
                        if (cameraSwitch)
                        {
                            eye.SetActive(false);
                            nextEye.SetActive(true);
                        }
                    }
                    recorder.Sample(i, 1f / 60, false);
                }

                var faults = recorder.Faults();
                Assert.That(faults.Count, Is.EqualTo(cameraSwitch ? 0 : 1), faults.ToString());
                Assert.That(recorder.HasPendingCapture, Is.EqualTo(!cameraSwitch));
                if (cameraSwitch) return;
                Assert.That((string)faults[0]["kind"], Is.EqualTo("pop"));
                Assert.That((string)faults[0]["object"], Is.EqualTo("/Renamed test crate"));
                Assert.That(recorder.PendingNumber, Is.EqualTo((int)faults[0]["number"]));
                recorder.Captured("fault.png");
                Assert.That((string)recorder.Faults()[0]["path"], Is.EqualTo("fault.png"));
            }
            finally
            {
                Object.DestroyImmediate(crate);
                Object.DestroyImmediate(nextEye);
                Object.DestroyImmediate(eye);
            }
        }

        [TestCase(false)]
        [TestCase(true)]
        public void RecorderFindsAFallBelowAColliderOnlyWorld(bool solid)
        {
            var eye = new GameObject("Motion test camera", typeof(Camera));
            var actor = GameObject.CreatePrimitive(PrimitiveType.Cube);
            var floor = GameObject.CreatePrimitive(PrimitiveType.Cube);
            try
            {
                actor.tag = "Player";
                actor.transform.position = Vector3.forward * 15;
                floor.transform.position = Vector3.down;
                Object.DestroyImmediate(floor.GetComponent<MeshRenderer>());
                floor.GetComponent<Collider>().isTrigger = !solid;
                Physics.SyncTransforms();
                var recorder = new MotionRecorder(eye.name);
                for (int i = 1; i <= 120; i++)
                {
                    if (i > 60) actor.transform.position += Vector3.down * 0.2f;
                    recorder.Sample(i, 1f / 60, false);
                }
                var faults = recorder.Faults();
                Assert.That(faults.Count, Is.EqualTo(solid ? 1 : 0), faults.ToString());
                if (solid) Assert.That((string)faults[0]["kind"], Is.EqualTo("fell"));
            }
            finally
            {
                Object.DestroyImmediate(actor);
                Object.DestroyImmediate(floor);
                Object.DestroyImmediate(eye);
            }
        }

        [TestCase(1)]
        [TestCase(3)]
        public void RecorderReportsSingleRelocationsAndIgnoresAGroupMovedTogether(int count)
        {
            var eye = new GameObject("Motion test camera", typeof(Camera));
            var crates = new GameObject[count];
            try
            {
                for (int i = 0; i < count; i++)
                {
                    crates[i] = GameObject.CreatePrimitive(PrimitiveType.Cube);
                    crates[i].name = $"Pool body {i}";
                    crates[i].AddComponent<Rigidbody>();
                    crates[i].transform.position = new Vector3(0, i * 2.0f, 15);
                }
                var recorder = new MotionRecorder(eye.name);
                for (int i = 1; i <= 140; i++)
                {
                    if (i == 60 || i == 120)
                        foreach (var crate in crates)
                            crate.transform.position += Vector3.right * (i == 60 ? 4 : -4);
                    recorder.Sample(i, 1f / 60, false);
                }
                var faults = recorder.Faults();
                Assert.That(faults.Count, Is.EqualTo(count == 1 ? 1 : 0), faults.ToString());
                if (count == 1) Assert.That(faults[0]["count"], Is.Null, "Returning to the spawn position is explained.");
            }
            finally
            {
                foreach (var crate in crates)
                    if (crate != null) Object.DestroyImmediate(crate);
                Object.DestroyImmediate(eye);
            }
        }

        [TestCase(false)]
        [TestCase(true)]
        public void RecorderDistinguishesAFrozenFigureFromAPassenger(bool rides)
        {
            var eye = new GameObject("Motion test camera", typeof(Camera));
            var platform = new GameObject("Platform");
            var figure = GameObject.CreatePrimitive(PrimitiveType.Cube);
            try
            {
                figure.transform.SetParent(platform.transform);
                figure.AddComponent<Animator>();
                new GameObject("LeftFoot").transform.SetParent(figure.transform);
                new GameObject("RightFoot").transform.SetParent(figure.transform);
                var recorder = new MotionRecorder(eye.name);
                for (int i = 1; i <= 120; i++)
                {
                    if (rides) platform.transform.position = Vector3.right * (i / 60f);
                    figure.transform.position = Vector3.forward * 12 + Vector3.right * (i / 60f);
                    recorder.Sample(i, 1f / 60, false);
                }
                var faults = recorder.Faults();
                Assert.That(faults.Count, Is.EqualTo(rides ? 0 : 1));
                if (!rides) Assert.That((string)faults[0]["kind"], Is.EqualTo("frozen_slide"));
            }
            finally
            {
                Object.DestroyImmediate(platform);
                Object.DestroyImmediate(eye);
            }
        }

        [TestCase(true, false, true)]
        [TestCase(false, false, false)]
        [TestCase(true, true, false)]
        public void StuckNeedsThreeSecondsOfDrive(bool driven, bool moves, bool expected)
        {
            var track = new MotionFaults.Track();
            bool found = false;
            for (int i = 0; i < 250; i++)
            {
                var pose = Pose(i, 1f / 60, Vector3.right * (moves ? i / 60f : 0));
                pose.Driven = driven;
                found |= MotionFaults.Stuck(ref track, pose).Kind == MotionFaults.Kind.Stuck;
            }
            Assert.That(found, Is.EqualTo(expected));
        }
    }
}
