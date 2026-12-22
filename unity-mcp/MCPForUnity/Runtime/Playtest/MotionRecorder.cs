using System;
using System.Collections.Generic;
using System.Globalization;
using MCPForUnity.Runtime.Helpers;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace MCPForUnity.Runtime.Playtest
{
    internal sealed class MotionRecorder
    {
        private const int MaxFigures = 64;
        private const int MaxBodies = 200;
        private const int MaxBones = 96;
        private const int MaxFaults = 10;
        private const int MaxCaptures = 3;
        private const double FloorRescanSeconds = 8; // Static world bounds change less often than followed objects.
        private const double RescanSeconds = 2; // Bound discovery cost while still finding objects spawned mid-run.
        private const float CutTurn = 48f; // A view replacement has little shared screen coverage at this angle.
        private const float CutActorDistance = 1.3f; // A subject teleport can legitimately move its follow camera.
        private const float MinScale = 0.25f; // Small props need a minimum visible amplitude in world space.

        private sealed class Subject
        {
            public Transform Root, Left, Right, Support;
            public GameObject Object;
            public Vector3 CenterOffset;
            public int Layer;
            public Camera Camera;
            public Renderer Renderer;
            public CharacterController Controller;
            public Component Component;
            public Transform[] Bones;
            public Quaternion[] BoneRotations;
            public Vector3[] BonePositions;
            public Vector3 SupportLocal;
            public bool SupportValid, BonesPrimed, Figure, Body;
            public float Size;
            public ulong Id;
            public string Path;
            public MotionFaults.Track RootTrack, FrozenTrack, FootTrack, StuckTrack;
        }

        private struct Candidate
        {
            public Component Component;
            public float Distance;
        }

        private struct Fault
        {
            public MotionFaults.Hit Hit;
            public ulong Id;
            public int Number, Count;
            public string Path, Cause, Capture;
            public bool PendingCapture;
        }

        private readonly string cameraName;
        private readonly Plane[] planes = new Plane[6];
        private readonly RaycastHit[] rays = new RaycastHit[12];
        private readonly Collider[] contacts = new Collider[12];
        private readonly List<Candidate> figures = new List<Candidate>(MaxFigures);
        private readonly List<Candidate> bodies = new List<Candidate>(MaxBodies);
        private readonly List<Subject> followed = new List<Subject>(MaxFigures + MaxBodies);
        private readonly Dictionary<ulong, Subject> old = new Dictionary<ulong, Subject>(MaxFigures + MaxBodies);
        private readonly HashSet<ulong> selected = new HashSet<ulong>();
        private readonly Fault[] faults = new Fault[MaxFaults];
        private Camera[] cameras = new Camera[8];
        private Subject eye, actor;
        private int faultCount, nextFault, captureCount, pendingIndex = -1;
        private int frame, figureCount, bodyCount;
        private Scene activeScene;
        private string lastActor, lastCamera;
        private double nextScan, nextFloorScan, seconds;
        private float worldFloor = float.NegativeInfinity;
        private float fieldOfView;
        private bool sceneKnown;

        internal MotionRecorder(string cameraName) => this.cameraName = cameraName;

        internal int Frames { get; private set; }
        internal Camera Camera => eye?.Camera;
        internal bool HasPendingCapture => pendingIndex >= 0;
        internal int PendingNumber => HasPendingCapture ? faults[pendingIndex].Number : 0;

        internal void Sample(int currentFrame, float dt, bool driven)
        {
            frame = currentFrame;
            seconds += dt;
            Camera camera = FindCamera();
            bool changedCamera = eye == null || eye.Camera != camera;
            bool changedScene = !sceneKnown || activeScene != SceneManager.GetActiveScene();
            bool cut = changedCamera || changedScene;
            if (changedCamera || changedScene)
            {
                eye = camera == null ? null : NewSubject(camera);
                lastCamera = camera != null ? camera.name : lastCamera;
                nextScan = 0;
            }
            if (camera == null) return;

            Frames++;
            GeometryUtility.CalculateFrustumPlanes(camera, planes);
            if (seconds >= nextScan || changedScene)
            {
                var previousActor = actor;
                Scan(camera, changedScene);
                cut |= previousActor != null && previousActor != actor;
                nextScan = seconds + RescanSeconds;
            }
            if (actor != null && !Active(actor)) { actor = null; lastActor = null; cut = true; }

            if (eye.RootTrack.Started)
            {
                cut |= Mathf.Abs(fieldOfView - camera.fieldOfView) > 10;
                float turn = Quaternion.Angle(camera.transform.rotation, eye.RootTrack.Previous.Rotation);
                cut |= turn > CutTurn;
                if (actor != null && actor.RootTrack.Started)
                {
                    Vector3 actorStep = actor.Root.position - actor.RootTrack.Previous.Position;
                    Vector3 eyeStep = camera.transform.position - eye.RootTrack.Previous.Position;
                    float size = actor.Size;
                    bool subjectJump = actorStep.sqrMagnitude > size * size * CutActorDistance * CutActorDistance
                        && actorStep.magnitude > actor.RootTrack.NormalSpeed * dt * MotionFaults.Limits.BodyRatio;
                    cut |= subjectJump && eyeStep.magnitude > size * MotionFaults.Limits.CameraStepInSizes;
                }
                // A large translation into a different region of the scene is more likely an edit than camera jitter.
                float cutDistance = (actor?.Size ?? 1.8f) * 4;
                cut |= (camera.transform.position - eye.RootTrack.Previous.Position).sqrMagnitude > cutDistance * cutDistance;
            }
            fieldOfView = camera.fieldOfView;

            var view = Pose(eye.Root.position, dt, cut, true);
            view.Rotation = eye.Root.rotation;
            if (actor != null) view.Blocker = Occluder(view.Position);
            Add(eye, MotionFaults.Camera(ref eye.RootTrack, view, actor?.Size ?? 1.8f));

            int mask = camera.cullingMask;
            if (actor != null) Observe(actor, mask, dt, cut, driven);
            for (int i = 0; i < followed.Count; i++)
                Observe(followed[i], mask, dt, cut, false);
        }

        private Camera FindCamera()
        {
            if (cameraName == null)
            {
                Camera main = Camera.main;
                if (main != null && main.isActiveAndEnabled) return main;
            }
            int n = Camera.allCamerasCount;
            if (n > cameras.Length) Array.Resize(ref cameras, Mathf.NextPowerOfTwo(n));
            n = Camera.GetAllCameras(cameras);
            for (int i = 0; i < n; i++)
            {
                Camera camera = cameras[i];
                if (camera.cameraType == CameraType.Game && (cameraName == null || camera.name == cameraName))
                    return camera;
            }
            return null;
        }

        private static ulong Identity(GameObject obj)
        {
#if UNITY_6000_5_OR_NEWER
            return EntityId.ToULong(obj.GetEntityId());
#else
            return unchecked((uint)obj.GetInstanceIDCompat());
#endif
        }

        private void Scan(Camera camera, bool newScene)
        {
            activeScene = SceneManager.GetActiveScene();
            sceneKnown = true;
            old.Clear();
            if (!newScene)
            {
                foreach (var subject in followed) old[subject.Id] = subject;
                if (actor != null) old[actor.Id] = actor;
            }
            followed.Clear();
            selected.Clear();
            figures.Clear();
            bodies.Clear();
            figureCount = bodyCount = 0;

            Vector3 center = camera.transform.position;
            foreach (var animator in UnityFindObjectsCompat.FindAll<Animator>())
                if (animator.isActiveAndEnabled) AddCandidate(figures, animator, center);
            foreach (var skin in UnityFindObjectsCompat.FindAll<SkinnedMeshRenderer>())
            {
                if (!skin.enabled) continue;
                Animator owner = skin.GetComponentInParent<Animator>();
                if (owner == null || !owner.isActiveAndEnabled) AddCandidate(figures, skin, center);
            }
            foreach (var body in UnityFindObjectsCompat.FindAll<Rigidbody>()) AddCandidate(bodies, body, center);
            foreach (var body in UnityFindObjectsCompat.FindAll<Rigidbody2D>())
                if (body.simulated && body.bodyType != RigidbodyType2D.Static) AddCandidate(bodies, body, center);
            figures.Sort(CompareCandidate);
            bodies.Sort(CompareCandidate);

            Transform actorRoot = FindActor(center);
            if (actorRoot != null)
            {
                actor = Retain(actorRoot);
                if (actor.Controller == null) actor.Controller = actorRoot.GetComponent<CharacterController>();
                if (actor.Controller != null)
                    actor.Size = Mathf.Max(MinScale, actor.Controller.height * Mathf.Abs(actorRoot.lossyScale.y));
                lastActor = actor.Path;
            }
            else
            {
                actor = null;
                lastActor = null;
            }
            foreach (var candidate in figures)
            {
                if (figureCount >= MaxFigures) break;
                var subject = Retain(candidate.Component);
                if (!subject.Figure || subject.Component != candidate.Component)
                    SetBones(subject, candidate.Component);
                if (subject.Bones == null && !(candidate.Component is Animator)) continue;
                if (!selected.Add(subject.Id)) continue;
                subject.Figure = true;
                figureCount++;
                if (subject != actor) followed.Add(subject);
            }
            selected.Clear();
            foreach (var candidate in bodies)
            {
                if (bodyCount >= MaxBodies) break;
                var subject = Retain(candidate.Component);
                if (!selected.Add(subject.Id)) continue;
                bodyCount++;
                subject.Body = true;
                if (subject != actor && !followed.Contains(subject)) followed.Add(subject);
            }

            old.Clear();
            if (newScene || seconds >= nextFloorScan)
            {
                ScanFloor(camera.cullingMask, actorRoot);
                nextFloorScan = seconds + FloorRescanSeconds;
            }
        }

        private void ScanFloor(int mask, Transform actorRoot)
        {
            float floor = float.PositiveInfinity;
            foreach (var renderer in UnityFindObjectsCompat.FindAll<MeshRenderer>())
            {
                if (!renderer.enabled || renderer.forceRenderingOff || (mask & (1 << renderer.gameObject.layer)) == 0
                    || renderer.GetComponentInParent<Rigidbody>() != null
                    || renderer.GetComponentInParent<Rigidbody2D>() != null
                    || actorRoot != null && renderer.transform.IsChildOf(actorRoot))
                    continue;
                Bounds bounds = renderer.bounds;
                if (MotionFaults.Finite(bounds.min)) floor = Mathf.Min(floor, bounds.min.y);
            }
            foreach (var terrain in Terrain.activeTerrains)
                if (terrain.enabled && (mask & (1 << terrain.gameObject.layer)) != 0)
                    floor = Mathf.Min(floor, terrain.transform.position.y);
            worldFloor = float.IsPositiveInfinity(floor) ? float.NegativeInfinity : floor;
        }

        private static void AddCandidate(List<Candidate> candidates, Component component, Vector3 center) =>
            candidates.Add(new Candidate { Component = component, Distance = (component.transform.position - center).sqrMagnitude });

        private static int CompareCandidate(Candidate a, Candidate b) => a.Distance.CompareTo(b.Distance);

        private Transform FindActor(Vector3 center)
        {
            Transform nearest = null;
            float distance = float.PositiveInfinity;
            foreach (var controller in UnityFindObjectsCompat.FindAll<CharacterController>())
            {
                if (!controller.enabled) continue;
                float d = (controller.transform.position - center).sqrMagnitude;
                if (d >= distance) continue;
                nearest = controller.transform;
                distance = d;
            }
            if (nearest != null) return nearest;
            foreach (var player in GameObject.FindGameObjectsWithTag("Player"))
            {
                float d = (player.transform.position - center).sqrMagnitude;
                if (d >= distance) continue;
                nearest = player.transform;
                distance = d;
            }
            if (nearest != null) return nearest;
            if (GameHooks.KindOf("actor") != GameHooks.KindState || !GameHooks.TryGet("actor", out var token, out _))
                return null;
            string name = token.Type == JTokenType.String ? token.Value<string>() : (token as JObject)?["name"]?.Value<string>();
            return string.IsNullOrWhiteSpace(name) ? null : GameObject.Find(name)?.transform;
        }

        private Subject Retain(Component component)
        {
            ulong id = Identity(component.gameObject);
            if (old.TryGetValue(id, out var subject) && subject.Root == component.transform) return subject;
            if (actor != null && actor.Id == id && actor.Root == component.transform) return actor;
            // A root can appear in both candidate lists on the first scan.
            foreach (var known in followed)
                if (known.Id == id && known.Root == component.transform) return known;
            return NewSubject(component);
        }

        private static Subject NewSubject(Component component)
        {
            Transform root = component.transform;
            var renderer = root.GetComponentInChildren<Renderer>();
            var skin = component as SkinnedMeshRenderer;
            if (skin != null) renderer = skin;
            float size = renderer != null ? renderer.bounds.size.magnitude : root.lossyScale.magnitude;
            if (component is Rigidbody || component is Rigidbody2D)
            {
                var collider = root.GetComponentInChildren<Collider>();
                var collider2D = root.GetComponentInChildren<Collider2D>();
                if (renderer == null && collider != null) size = collider.bounds.size.magnitude;
                if (renderer == null && collider2D != null) size = collider2D.bounds.size.magnitude;
            }
            return new Subject { Root = root, Object = root.gameObject, Camera = component as Camera, Renderer = renderer,
                Id = Identity(root.gameObject), Path = ObjectPath(root), Size = Mathf.Max(MinScale, size),
                Layer = renderer != null ? renderer.gameObject.layer : root.gameObject.layer,
                CenterOffset = renderer != null ? renderer.bounds.center - root.position : Vector3.zero };
        }

        private static void SetBones(Subject subject, Component component)
        {
            var animator = component as Animator;
            var skin = component as SkinnedMeshRenderer;
            if (skin == null) skin = subject.Root.GetComponentInChildren<SkinnedMeshRenderer>();
            Transform[] bones = skin != null ? skin.bones : subject.Root.GetComponentsInChildren<Transform>();
            subject.Component = component;
            subject.BonesPrimed = false;
            subject.Bones = null;
            subject.Left = subject.Right = null;
            if (bones == null || bones.Length < 2 || bones.Length > MaxBones) return;
            if (animator == null && skin != null) animator = skin.GetComponentInParent<Animator>();
            bool humanoid = animator != null && animator.avatar != null && animator.avatar.isValid && animator.isHuman;
            if (humanoid)
            {
                subject.Left = animator.GetBoneTransform(HumanBodyBones.LeftFoot);
                subject.Right = animator.GetBoneTransform(HumanBodyBones.RightFoot);
            }
            foreach (var bone in bones)
            {
                if (bone == null || bone == subject.Root) continue;
                string name = bone.name.ToLowerInvariant();
                if (!name.Contains("foot")) continue;
                if (subject.Left == null && (name.Contains("left") || name.StartsWith("l_") || name.EndsWith("_l") || name.EndsWith(".l") || name.EndsWith(" l") || name == "footl"))
                    subject.Left = bone;
                if (subject.Right == null && (name.Contains("right") || name.StartsWith("r_") || name.EndsWith("_r") || name.EndsWith(".r") || name.EndsWith(" r") || name == "footr"))
                    subject.Right = bone;
            }
            if (skin == null && !humanoid && (subject.Left == null || subject.Right == null)) return;
            subject.Bones = bones;
            subject.BonePositions = new Vector3[bones.Length];
            subject.BoneRotations = new Quaternion[bones.Length];
            if (skin != null)
            {
                subject.Renderer = skin;
                subject.Layer = skin.gameObject.layer;
                subject.CenterOffset = skin.bounds.center - subject.Root.position;
            }
        }

        private static bool Active(Subject subject) =>
            subject.Root != null && subject.Object.activeInHierarchy
            && (subject.Component == null || !(subject.Component is Behaviour behaviour) || behaviour.isActiveAndEnabled);

        private MotionFaults.Sample Pose(Vector3 position, float dt, bool cut, bool visible) =>
            new MotionFaults.Sample { Frame = frame, Time = seconds, Dt = dt, Cut = cut, Visible = visible,
                Position = position, Floor = worldFloor };

        private bool InView(Subject subject, int mask, Vector3 position)
        {
            var renderer = subject.Renderer;
            if (renderer == null || (mask & (1 << subject.Layer)) == 0) return false;

            if (subject.Figure)
                return renderer.enabled && !renderer.forceRenderingOff && GeometryUtility.TestPlanesAABB(planes, renderer.bounds);

            // The bounding sphere is a cheap broad phase for rigid bodies. Check the renderer's
            // exact bounds and visibility only if a visible-object rule is about to report.
            Vector3 center = position + subject.CenterOffset;
            float radius = subject.Size;
            foreach (Plane plane in planes)
                if (plane.GetDistanceToPoint(center) < -radius) return false;
            return renderer.enabled;
        }

        private void Observe(Subject subject, int mask, float dt, bool cut, bool driven)
        {
            if (!Active(subject))
            {
                subject.RootTrack = subject.FrozenTrack = subject.FootTrack = subject.StuckTrack = default;
                subject.BonesPrimed = subject.SupportValid = false;
                return;
            }
            Vector3 position = subject.Root.position;
            ref var rootTrack = ref subject.RootTrack;
            if (!cut && !subject.Figure && subject != actor && rootTrack.Started
                && rootTrack.Previous.Frame + 1 == frame && rootTrack.Pending.Kind == MotionFaults.Kind.None
                && ((frame + (int)(subject.Id & 7)) & 7) != 0 && dt > 0
                && position.Equals(rootTrack.Previous.Position))
            {
                // A stationary prop cannot pop, shake or fall. Recheck static visibility on a
                // staggered sweep, or immediately when the prop or camera cut moves it in view.
                MotionFaults.RefreshStationary(ref rootTrack, frame, seconds, dt,
                    Mathf.Min(1, dt / MotionFaults.Limits.BaselineSeconds));
                return;
            }
            bool visible = InView(subject, mask, position);
            var pose = Pose(position, dt, cut, visible);
            pose.Driven = driven;
            if (subject.Figure && visible)
            {
                pose.TranslationFromSupport = SupportMotion(subject, pose.Position);
                pose.BoneMotion = BoneMotion(subject);
                if (subject.Left != null) pose.Left = subject.Left.position;
                if (subject.Right != null) pose.Right = subject.Right.position;
            }
            else subject.BonesPrimed = subject.SupportValid = false;

            var rootHit = MotionFaults.Body(ref subject.RootTrack, pose, subject.Size, subject.Figure || subject.Body, subject == actor);
            if (rootHit.Kind == MotionFaults.Kind.Fell) Add(subject, rootHit);
            else AddVisible(subject, rootHit, mask);
            if (subject.Figure)
            {
                AddVisible(subject, MotionFaults.Frozen(ref subject.FrozenTrack, pose, subject.Size, subject.BonesPrimed), mask);
                AddVisible(subject, MotionFaults.Feet(ref subject.FootTrack, pose, subject.Size, subject.Left != null && subject.Right != null), mask);
            }
            if (subject != actor) return;
            var stuck = MotionFaults.Stuck(ref subject.StuckTrack, pose);
            if (stuck.Kind != MotionFaults.Kind.None) stuck.Cause = Contact(subject);
            Add(subject, stuck);
        }

        private Vector3 SupportMotion(Subject subject, Vector3 position)
        {
            Transform support = subject.Support;
            Vector3 delta = support != null && subject.SupportValid
                ? support.TransformPoint(subject.SupportLocal) - subject.FrozenTrack.Previous.Position : Vector3.zero;

            // Stagger support probes so standing on a platform stays cheap with many figures.
            if (!subject.SupportValid || ((frame + (int)(subject.Id & 255)) & 15) == 0)
            {
                support = subject.Root.parent;
                Vector3 start = position + Vector3.up * subject.Size * 0.35f;
                int count = Physics.RaycastNonAlloc(start, Vector3.down, rays, subject.Size * 0.85f,
                    Physics.DefaultRaycastLayers, QueryTriggerInteraction.Ignore);
                float nearest = float.PositiveInfinity;
                for (int i = 0; i < count; i++)
                {
                    Transform root = rays[i].collider.transform;
                    if (root.IsChildOf(subject.Root) || rays[i].distance >= nearest) continue;
                    support = root;
                    nearest = rays[i].distance;
                }
                subject.Support = support;
            }
            if (support != null) subject.SupportLocal = support.InverseTransformPoint(position);
            subject.SupportValid = true;
            return delta;
        }

        private static float BoneMotion(Subject subject)
        {
            if (subject.Bones == null) return float.PositiveInfinity;
            float max = subject.BonesPrimed ? 0 : float.PositiveInfinity;
            for (int i = 0; i < subject.Bones.Length; i++)
            {
                var bone = subject.Bones[i];
                if (bone == null || bone == subject.Root) continue;
#if UNITY_2022_3_OR_NEWER
                bone.GetLocalPositionAndRotation(out Vector3 p, out Quaternion q);
#else
                Vector3 p = bone.localPosition;
                Quaternion q = bone.localRotation;
#endif
                float distanceSquared = (p - subject.BonePositions[i]).sqrMagnitude;
                // A bone rotating in place still animates its skin and descendants.
                float turnSquared = Mathf.Max(0, 1f - Mathf.Abs(Quaternion.Dot(q, subject.BoneRotations[i])));
                max = Mathf.Max(max, distanceSquared + turnSquared * subject.Size * subject.Size);
                subject.BonePositions[i] = p;
                subject.BoneRotations[i] = q;
            }
            subject.BonesPrimed = true;
            return Mathf.Sqrt(max);
        }

        private Transform Occluder(Vector3 cameraPosition)
        {
            Vector3 start = actor.Root.position + Vector3.up * actor.Size * 0.45f;
            Vector3 delta = cameraPosition - start;
            float distance = delta.magnitude;
            if (distance < 0.05f || !MotionFaults.Finite(delta)) return null;
            int count = Physics.RaycastNonAlloc(start, delta / distance, rays, distance + 0.03f,
                Physics.DefaultRaycastLayers, QueryTriggerInteraction.Ignore);
            Transform found = null;
            for (int i = 0; i < count; i++)
            {
                Transform root = rays[i].collider.transform;
                if (root.IsChildOf(actor.Root) || root.IsChildOf(eye.Root) || rays[i].distance > distance) continue;
                distance = rays[i].distance;
                found = root;
            }
            if (found == null && Mathf.Abs(delta.z) < 0.05f)
            {
                RaycastHit2D hit = Physics2D.Raycast(start, delta, distance);
                if (hit.collider != null && !hit.collider.isTrigger && !hit.transform.IsChildOf(actor.Root))
                    found = hit.transform;
            }
            return found;
        }

        private Transform Contact(Subject subject)
        {
            Vector3 center = subject.Root.position + Vector3.up * subject.Size * 0.45f;
            int count = Physics.OverlapSphereNonAlloc(center, subject.Size * 0.42f, contacts,
                Physics.DefaultRaycastLayers, QueryTriggerInteraction.Ignore);
            for (int i = 0; i < count; i++)
            {
                Transform root = contacts[i].transform;
                if (root.IsChildOf(subject.Root)) continue;
                if (contacts[i].bounds.max.y < center.y - subject.Size * 0.2f) continue;
                return root;
            }
            return null;
        }

        private void AddVisible(Subject subject, MotionFaults.Hit hit, int mask)
        {
            if (hit.Kind == MotionFaults.Kind.None) return;
            var renderer = subject.Renderer;
            if (renderer == null || !renderer.enabled || renderer.forceRenderingOff
                || (mask & (1 << renderer.gameObject.layer)) == 0 || !GeometryUtility.TestPlanesAABB(planes, renderer.bounds))
                return;

            Vector3 origin = eye.Root.position;
            Vector3 delta = renderer.bounds.center - origin;
            float distance = delta.magnitude;
            if (distance > 0.05f)
            {
                int count = Physics.RaycastNonAlloc(origin, delta / distance, rays, distance,
                    Physics.DefaultRaycastLayers, QueryTriggerInteraction.Ignore);
                for (int i = 0; i < count; i++)
                {
                    Transform blocker = rays[i].collider.transform;
                    if (blocker.IsChildOf(subject.Root) || subject.Root.IsChildOf(blocker)) continue;
                    // A positive occlusion check needs a drawing collider. An invisible collision
                    // volume can stop motion without hiding the object in the picture.
                    var surface = blocker.GetComponentInParent<Renderer>();
                    if (surface != null && surface.enabled && !surface.forceRenderingOff
                        && (mask & (1 << surface.gameObject.layer)) != 0) return;
                }
            }
            Add(subject, hit);
        }

        private void Add(Subject subject, MotionFaults.Hit hit)
        {
            if (hit.Kind == MotionFaults.Kind.None) return;
            int weakest = -1;
            int stronger = 0;
            for (int i = 0; i < faultCount; i++)
            {
                ref Fault known = ref faults[i];
                if (known.Id == subject.Id && known.Hit.Kind == hit.Kind)
                {
                    known.Count++;
                    if (hit.Severity > known.Hit.Severity && known.Capture == null && !known.PendingCapture)
                    {
                        known.Hit = hit;
                        known.Cause = hit.Cause != null ? ObjectPath(hit.Cause) : null;
                    }
                    return;
                }
                if (known.Hit.Severity >= hit.Severity) stronger++;
                if (!known.PendingCapture && known.Capture == null
                    && (weakest < 0 || known.Hit.Severity < faults[weakest].Hit.Severity))
                    weakest = i;
            }

            int index;
            if (faultCount < MaxFaults) index = faultCount++;
            else if (weakest >= 0 && hit.Severity > faults[weakest].Hit.Severity) index = weakest;
            else return;

            bool request = pendingIndex < 0 && captureCount < MaxCaptures && stronger < MaxCaptures;
            faults[index] = new Fault { Hit = hit, Id = subject.Id, Number = ++nextFault, Count = 1,
                Path = subject.Path, Cause = hit.Cause != null ? ObjectPath(hit.Cause) : null, PendingCapture = request };
            if (request) pendingIndex = index;
        }

        internal void Captured(string path)
        {
            if (pendingIndex < 0) return;
            faults[pendingIndex].Capture = path;
            faults[pendingIndex].PendingCapture = false;
            pendingIndex = -1;
            captureCount++;
        }

        internal JObject Report() => new JObject { ["camera"] = lastCamera, ["actor"] = lastActor, ["figures"] = figureCount,
            ["bodies"] = bodyCount, ["frames"] = Frames };

        internal JArray Faults()
        {
            var ordered = new List<Fault>(faultCount);
            for (int i = 0; i < faultCount; i++) ordered.Add(faults[i]);
            ordered.Sort((a, b) => b.Hit.Severity.CompareTo(a.Hit.Severity));
            var result = new JArray();
            foreach (var fault in ordered)
            {
                var hit = fault.Hit;
                var row = new JObject { ["number"] = fault.Number, ["kind"] = KindName(hit.Kind), ["object"] = fault.Path,
                    ["frame"] = hit.Frame, ["t"] = Math.Round(hit.Time, 3), ["message"] = Message(fault), ["severity"] = Math.Round(hit.Severity, 2) };
                if (fault.Count > 1) row["count"] = fault.Count;
                if (fault.Capture != null) row["path"] = fault.Capture;
                result.Add(row);
            }
            return result;
        }

        private static string ObjectPath(Transform root)
        {
            string path = root.name;
            for (Transform parent = root.parent; parent != null; parent = parent.parent)
                path = parent.name + "/" + path;
            return "/" + path;
        }

        private static string KindName(MotionFaults.Kind kind) => kind switch
        {
            MotionFaults.Kind.CameraJump => "camera_jump",
            MotionFaults.Kind.FrozenSlide => "frozen_slide",
            MotionFaults.Kind.FootSlide => "foot_slide",
            _ => kind.ToString().ToLowerInvariant()
        };

        private static string Message(in Fault fault)
        {
            var h = fault.Hit;
            string cause = fault.Cause;
            FormattableString summary = h.Kind switch
            {
                MotionFaults.Kind.CameraJump when cause != null => $"The camera stepped {h.A:0.00} m and turned {h.B:0.0} degrees near an obstruction at {cause}.",
                MotionFaults.Kind.CameraJump => $"The camera stepped {h.A:0.00} m and turned {h.B:0.0} degrees in one frame.",
                MotionFaults.Kind.Pop => $"The root moved {h.A:0.00} m in one frame, above its {h.B:0.00} m motion threshold.",
                MotionFaults.Kind.FrozenSlide => $"The figure moved at {h.A:0.00} m/s for {h.B:0.0} s with its bones still.",
                MotionFaults.Kind.FootSlide => $"A low foot slid for {h.A:P0} of the measured walking time at {h.B:0.00} m/s.",
                MotionFaults.Kind.Stuck when cause != null => $"The driven actor stayed within {h.B:0.00} m for {h.A:0.0} s while touching {cause}.",
                MotionFaults.Kind.Stuck => $"The driven actor stayed within {h.B:0.00} m for {h.A:0.0} s.",
                MotionFaults.Kind.Fell when float.IsNaN(h.A) => $"The position became non-finite at frame {h.Frame}.",
                MotionFaults.Kind.Fell => $"The object fell {h.A:0.00} m below the lowest drawn world bounds.",
                _ => $"The object reversed direction {h.B:0} times in consecutive frames with steps of {h.A:0.00} m."
            };
            return summary.ToString(CultureInfo.InvariantCulture);
        }
    }
}
