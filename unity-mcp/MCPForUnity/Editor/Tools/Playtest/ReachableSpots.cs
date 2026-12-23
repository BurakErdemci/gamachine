using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Reflection;
using MCPForUnity.Editor.Tools.Physics;
using MCPForUnity.Runtime.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.AI;
using Physics3D = UnityEngine.Physics;
using Random = System.Random;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal static class ReachableSpots
    {
        private const string Hook = "level.spots";
        private const int FineWalkCells = 5000;
        private const int CoarseWalkCells = 19000;
        private const int NavLimit = 512;
        private const double BudgetMs = 1250;
        private const float CoarseGrid = 2.5f;
        private const float Skin = 0.04f;
        private const float NearView = 1.2f;
        private const int MaxObstructedEyes = 32;
        private const int MaxBlockerContacts = 8;
        private const float BlockerContactSpacing = 1f;
        private delegate bool MeshRaycast(Ray ray, Mesh mesh, Matrix4x4 matrix, out RaycastHit hit);
        private static readonly MeshRaycast RaycastMesh = BindMeshRaycast();
        private static readonly Vector2Int[] Directions = {
            Vector2Int.right, Vector2Int.up, Vector2Int.left, Vector2Int.down,
        };

        internal sealed class Result
        {
            internal readonly List<Vector3> Eyes = new();
            internal readonly List<float> Yaws = new();
            internal readonly JArray Blocked = new();
            internal string Source;
            internal string From;
            internal float Area;
            internal bool CutShort;
            internal bool TimeLimit;
            internal string Error;

            internal JObject Reach
            {
                get
                {
                    var reach = new JObject
                    {
                        ["source"] = Source,
                        ["from"] = From,
                        ["area_m2"] = Math.Round(Area, 2),
                        ["cut_short"] = CutShort,
                    };
                    if (TimeLimit) reach["cut_short_reason"] = "time_limit";
                    return reach;
                }
            }
        }

        private sealed class Walker
        {
            internal Vector3 Origin;
            internal Collider Body;
            internal Transform PlayerRoot;
            internal string Name;
            internal float Radius = 0.35f;
            internal float Height = 1.8f;
            internal float Step = 0.35f;
            internal float Slope = 45;
            internal float EyeHeight => Height - Radius * 0.5f;
            internal int Mask = Physics3D.DefaultRaycastLayers;

            internal bool Solid(Collider other) => other != null && other != Body
                && (Body == null || !(other.transform == PlayerRoot || other.transform.IsChildOf(PlayerRoot)
                    || (Body.attachedRigidbody != null && Body.attachedRigidbody == other.attachedRigidbody)
                    || Physics3D.GetIgnoreCollision(Body, other)));
        }

        internal static Result Find(Camera camera, int count, int seed)
        {
            var random = new Random(seed);
            var result = new Result();
            if (GameHooks.Exists(Hook))
            {
                result.Source = "hook";
                result.From = Hook;
                if (GameHooks.TryGet(Hook, out var value, out var issue) && value is JArray points)
                {
                    var eyes = new List<Vector3>();
                    foreach (var point in points)
                        if (TryPoint(point, out var eye)) eyes.Add(eye);
                    Pick(eyes, count, random, 0, new Walker(), result);
                }
                if (result.Eyes.Count == 0)
                    result.Error = (issue == null ? "The level.spots hook returned no usable points." : issue)
                        + " Return a list of reachable eye positions ([x,y,z]).";
                return result;
            }

            if (!Application.isPlaying) Physics3D.SyncTransforms();
            var walker = FindWalker(camera);
            var triangulation = NavMesh.CalculateTriangulation();
            if (triangulation.indices != null && triangulation.indices.Length >= 3)
            {
                result.Source = "navmesh";
                result.From = walker?.Name;
                if (walker != null) FindNavMesh(walker, triangulation, count, random, result);
                if (result.Eyes.Count == 0)
                    result.Error = "No NavMesh position is reachable from the player or game camera. Move the start onto the baked NavMesh or provide level.spots.";
                return result;
            }

            result.Source = "walk";
            result.From = walker?.Name;
            if (camera != null && camera.orthographic && !UnityFindObjectsCompat.FindAll<Collider>().Any(c => c.enabled && !c.isTrigger))
            {
                result.Error = "Random views need a 3D scene with colliders or a level.spots hook.";
                return result;
            }
            if (walker == null)
            {
                result.Error = "No player or enabled game camera was found. Add a CharacterController, tag a player with a collider, or provide level.spots.";
                return result;
            }

            Walk(camera, walker, count, random, result);
            if (result.Eyes.Count == 0)
                result.Error = result.Area > 0
                    ? "Reachable floor was found, but nearby geometry closes off the eye-level views. Supply a level.spots hook or an explicit eye."
                    : "No walkable floor with room for the player was found below the start. Check the floor collider and player position or provide level.spots.";
            return result;
        }

        private static Walker FindWalker(Camera camera)
        {
            var walker = new Walker();
            var player = GameObject.FindGameObjectsWithTag("Player")
                .SelectMany(root => root.GetComponentsInChildren<Collider>().Select(body => (Root: root, Body: body)))
                .Where(candidate => candidate.Body.enabled && !candidate.Body.isTrigger)
                .OrderBy(candidate => DistanceToView(candidate.Body))
                .ThenBy(candidate => candidate.Body.GetInstanceIDCompat()).FirstOrDefault();
            walker.Body = player.Body;
            walker.PlayerRoot = player.Root != null ? player.Root.transform : null;
            if (walker.Body == null)
            {
                walker.Body = UnityFindObjectsCompat.FindAll<CharacterController>().Where(c => c.enabled)
                    .OrderBy(DistanceToView).ThenBy(c => c.GetInstanceIDCompat()).FirstOrDefault();
                if (walker.Body != null) walker.PlayerRoot = walker.Body.transform;
            }
            if (walker.Body != null)
            {
                var bounds = walker.Body.bounds;
                walker.Origin = bounds.center - Vector3.up * bounds.extents.y;
                walker.Radius = Mathf.Max(Skin, Mathf.Max(bounds.extents.x, bounds.extents.z));
                walker.Height = Mathf.Max(2 * walker.Radius, bounds.size.y);
                if (walker.Body is CharacterController controller)
                {
                    walker.Step = controller.stepOffset * Mathf.Abs(controller.transform.lossyScale.y);
                    walker.Slope = Mathf.Min(80, controller.slopeLimit);
                }
            }
            else if (camera != null) walker.Origin = camera.transform.position;
            else return null;

            walker.Name = player.Root != null ? player.Root.name : walker.Body != null ? walker.Body.name : camera.name;
            if (walker.Body != null)
            {
                int layer = walker.Body.gameObject.layer;
                walker.Mask = 0;
                for (int other = 0; other < 32; other++)
                    if (!Physics3D.GetIgnoreLayerCollision(layer, other)) walker.Mask |= 1 << other;
            }
            return walker;

            float DistanceToView(Collider collider)
            {
                if (camera == null) return 0;
                var position = camera.transform.position;
                var bounds = collider.bounds;
                if (bounds.Contains(position)) return 0;
                var view = camera.WorldToViewportPoint(bounds.center);
                bool inView = view.z > 0 && view.x >= 0 && view.x <= 1 && view.y >= 0 && view.y <= 1;
                float distance = (bounds.center - position).sqrMagnitude;
                return inView ? distance : distance + camera.farClipPlane * camera.farClipPlane;
            }
        }

        private static void FindNavMesh(Walker walker, NavMeshTriangulation mesh, int count, Random random, Result result)
        {
            var clock = Stopwatch.StartNew();
            var path = new NavMeshPath();
            NavMeshAgent agent = walker.Body != null ? walker.Body.GetComponentInParent<NavMeshAgent>() : null;
            int areaMask = agent != null ? agent.areaMask : NavMesh.AllAreas;
            var filter = new NavMeshQueryFilter
            {
                areaMask = areaMask,
                agentTypeID = agent != null ? agent.agentTypeID : NavMesh.GetSettingsByIndex(0).agentTypeID,
            };
            var origin = walker.Origin;
            if (walker.Body == null && Floor(origin, 0, 100, walker, new RaycastHit[32], out var floor)) origin = floor.point;
            if (!NavMesh.SamplePosition(origin, out var start, walker.Body != null ? 0.75f : 2.5f, filter)) return;

            int triangles = mesh.indices.Length / 3;
            int scanned = Math.Min(triangles, NavLimit);
            var reachable = new List<Vector3> { start.position };
            result.CutShort = triangles > scanned;
            for (int i = 0; i < scanned; i++)
            {
                if (clock.Elapsed.TotalMilliseconds >= BudgetMs)
                {
                    result.CutShort = true;
                    result.TimeLimit = true;
                    break;
                }
                int triangle = (int)((long)i * triangles / scanned);
                int j = triangle * 3;
                Vector3 a = mesh.vertices[mesh.indices[j]];
                Vector3 b = mesh.vertices[mesh.indices[j + 1]];
                Vector3 c = mesh.vertices[mesh.indices[j + 2]];
                Vector3 centroid = (a + b + c) / 3;
                if (!NavMesh.SamplePosition(centroid, out var sample, 0.25f, filter)
                    || !NavMesh.CalculatePath(start.position, sample.position, filter, path)
                    || path.status != NavMeshPathStatus.PathComplete) continue;

                float area = Vector3.Cross(b - a, c - a).magnitude * 0.5f;
                result.Area += area;
                reachable.Add(sample.position);
                // Add interior samples to give large triangles more than one possible viewpoint.
                int samples = Mathf.Clamp(Mathf.FloorToInt(area / 16), 0, 6);
                for (int k = 0; k < samples; k++)
                {
                    float u = (float)random.NextDouble(), v = (float)random.NextDouble();
                    if (u + v > 1) { u = 1 - u; v = 1 - v; }
                    var inside = a + (b - a) * u + (c - a) * v;
                    if (NavMesh.SamplePosition(inside, out var extra, 0.25f, filter)
                        && NavMesh.CalculatePath(start.position, extra.position, filter, path)
                        && path.status == NavMeshPathStatus.PathComplete) reachable.Add(extra.position);
                }
            }
            Pick(reachable, count, random, walker.EyeHeight, walker, result);
        }

        private sealed class WalkCoverage
        {
            internal readonly List<(Vector3 Point, int Steps)> Points = new();
            internal readonly List<(Vector3 Point, int Steps)> OpenPoints = new();
            internal float FarthestSquared;
            internal float Area;
            internal bool CutShort;
        }

        private static void Walk(Camera camera, Walker walker, int count, Random random, Result result)
        {
            var clock = Stopwatch.StartNew();
            var rayHits = new RaycastHit[32];
            var overlaps = new Collider[32];
            var blockers = new Dictionary<Collider, List<(Vector3 Point, Vector3 Approach)>>();
            float rise = Mathf.Max(walker.Step, 0.08f);
            float minNormal = Mathf.Cos(walker.Slope * Mathf.Deg2Rad);
            if (!Floor(walker.Origin, rise + Skin, walker.Body == null ? 6 : 0.5f, walker, rayHits, out var start)
                || start.normal.y < minNormal
                || !Fits(start, walker, overlaps, blockers)) return;

            float grid = Mathf.Clamp(walker.Radius * 2, 0.4f, 0.9f);
            var coverage = WalkGrid(grid, FineWalkCells, Mathf.Min(walker.Radius, 0.25f));
            if (coverage.CutShort && !result.TimeLimit)
            {
                // Coarser endpoints reach farther in open areas. Keep the finer
                // result when narrow or winding passages prevent the coarse walk from spreading.
                var coarse = WalkGrid(CoarseGrid, CoarseWalkCells, walker.Radius);
                if (coarse.FarthestSquared > coverage.FarthestSquared) coverage = coarse;
            }

            result.Area = coverage.Area;
            result.CutShort = coverage.CutShort || result.TimeLimit;
            var meshes = camera != null ? DrawnMeshes(camera) : null;
            var candidates = coverage.OpenPoints.Count >= count ? coverage.OpenPoints : coverage.Points;
            Pick(candidates.Select(candidate => candidate.Point).ToList(),
                count, random, walker.EyeHeight, walker, result, meshes,
                candidates.Select(candidate => candidate.Steps).ToArray());
            (Mesh Mesh, Matrix4x4 Matrix, Bounds Bounds)[] blockerMeshes = null;
            foreach (var blocker in blockers)
            {
                if (blocker.Value.Any(contact => UnseenColliders.HasUnseenPart(blocker.Key, contact.Point)
                    && !DrawnAtContact(contact.Point, contact.Approach)))
                    result.Blocked.Add(UnseenColliders.Describe(blocker.Key));
                if (result.Blocked.Count == 5) break;
            }

            bool DrawnAtContact(Vector3 contact, Vector3 approach)
            {
                if (RaycastMesh == null || approach == Vector3.zero) return false;
                const float tolerance = UnseenColliders.Tolerance;
                // Start on the walker's side and cross only the contact's tolerance band.
                var ray = new Ray(contact - approach * tolerance, approach);
                foreach (var mesh in blockerMeshes ??= DrawnMeshes())
                {
                    if (mesh.Bounds.SqrDistance(contact) > tolerance * tolerance
                        || !mesh.Bounds.IntersectRay(ray)) continue;
                    if (RaycastMesh(ray, mesh.Mesh, mesh.Matrix, out var hit) && hit.distance <= 2 * tolerance)
                        return true;
                }
                return false;
            }

            WalkCoverage WalkGrid(float spacing, int cellLimit, float maxStepLength)
            {
                var walked = new WalkCoverage();
                var seen = new HashSet<Vector2Int> { Vector2Int.zero };
                var pending = new Queue<(Vector2Int Cell, RaycastHit Floor, int Steps)>();
                int steps = Mathf.Max(2, Mathf.CeilToInt(spacing / maxStepLength));
                float stepLength = spacing / steps;
                pending.Enqueue((Vector2Int.zero, start, 0));
                while (pending.Count > 0 && walked.Points.Count < cellLimit)
                {
                    if (clock.Elapsed.TotalMilliseconds >= BudgetMs)
                    {
                        result.TimeLimit = true;
                        break;
                    }

                    var current = pending.Dequeue();
                    var point = (current.Floor.point, current.Steps);
                    walked.Points.Add(point);
                    walked.FarthestSquared = Mathf.Max(walked.FarthestSquared, current.Cell.sqrMagnitude * spacing * spacing);
                    // Low overhangs can hide the whole view. Keep covered spots as a fallback.
                    var eye = current.Floor.point + Vector3.up * walker.EyeHeight;
                    if (!Floor(eye, 2f, 0, walker, rayHits, out _)) walked.OpenPoints.Add(point);
                    foreach (var direction in Directions)
                    {
                        var next = current.Cell + direction;
                        if (seen.Contains(next)) continue;

                        var offset = new Vector3(direction.x, 0, direction.y) * stepLength;
                        var destination = current.Floor;
                        int step = 0;
                        while (step < steps && Advance(destination, offset, walker, rise, minNormal, rayHits, overlaps, blockers, out destination))
                            step++;
                        if (step != steps) continue;

                        seen.Add(next);
                        pending.Enqueue((next, destination, current.Steps + 1));
                    }
                }

                walked.CutShort = pending.Count > 0;
                walked.Area = walked.Points.Count * spacing * spacing;
                return walked;
            }
        }

        private static bool Advance(RaycastHit from, Vector3 offset, Walker walker, float rise, float minNormal,
            RaycastHit[] rayHits, Collider[] overlaps, Dictionary<Collider, List<(Vector3 Point, Vector3 Approach)>> blockers, out RaycastHit to)
        {
            var destination = from.point + offset;
            float slopeRise = offset.magnitude * Mathf.Tan(walker.Slope * Mathf.Deg2Rad);
            float search = Mathf.Max(rise, slopeRise) + Skin;
            if (!Floor(destination, search, search, walker, rayHits, out to)
                || to.normal.y < minNormal
                || (Mathf.Abs(to.point.y - from.point.y) > rise + Skin && to.normal.y > 0.999f && from.normal.y > 0.999f))
            {
                // A tall wall or the edge of a floor can both make the downward probe miss.
                Sweep(from, offset, from.point.y, walker, minNormal, rayHits, blockers);
                return false;
            }
            return Fits(to, walker, overlaps, blockers, offset.normalized)
                && Sweep(from, offset, Mathf.Max(from.point.y, to.point.y), walker, minNormal, rayHits, blockers);
        }

        private static bool Floor(Vector3 at, float above, float below, Walker walker, RaycastHit[] hits, out RaycastHit floor)
        {
            floor = default;
            int count = Physics3D.RaycastNonAlloc(at + Vector3.up * above, Vector3.down, hits,
                above + below, walker.Mask, QueryTriggerInteraction.Ignore);
            if (count == hits.Length) return false;
            float nearest = float.PositiveInfinity;
            for (int i = 0; i < count; i++)
            {
                if (!walker.Solid(hits[i].collider) || hits[i].distance >= nearest) continue;
                floor = hits[i];
                nearest = floor.distance;
            }
            return floor.collider != null;
        }

        private static void Capsule(Vector3 at, float normalY, Walker walker, out Vector3 bottom, out Vector3 top)
        {
            float incline = walker.Radius * (1 / Mathf.Max(0.2f, normalY) - 1);
            float middle = walker.Height - 2 * walker.Radius;
            // The controller can step over a riser under its leading edge. Lift the
            // lower sphere within the step allowance while keeping the head at full height.
            float lift = Mathf.Clamp(walker.Step - Skin, 0, middle);
            var footSphere = at + Vector3.up * (walker.Radius + Skin + incline);
            bottom = footSphere + Vector3.up * lift;
            top = footSphere + Vector3.up * middle;
        }

        private static bool Fits(RaycastHit floor, Walker walker, Collider[] overlaps,
            Dictionary<Collider, List<(Vector3 Point, Vector3 Approach)>> blockers, Vector3 approach = default)
        {
            Capsule(floor.point, floor.normal.y, walker, out var bottom, out var top);
            int count = Physics3D.OverlapCapsuleNonAlloc(bottom, top, walker.Radius, overlaps, walker.Mask, QueryTriggerInteraction.Ignore);
            bool fits = count != overlaps.Length;
            for (int i = 0; i < count; i++)
            {
                var collider = overlaps[i];
                if (!walker.Solid(collider)) continue;
                Remember(blockers, collider, (bottom + top) * 0.5f, approach, overlap: true);
                fits = false;
            }
            return fits;
        }

        private static bool Sweep(RaycastHit from, Vector3 offset, float height, Walker walker, float minNormal,
            RaycastHit[] hits, Dictionary<Collider, List<(Vector3 Point, Vector3 Approach)>> blockers)
        {
            var start = new Vector3(from.point.x, height, from.point.z);
            Capsule(start, from.normal.y, walker, out var bottom, out var top);
            var approach = offset.normalized;
            int count = Physics3D.CapsuleCastNonAlloc(bottom, top, walker.Radius, approach, hits, offset.magnitude,
                walker.Mask, QueryTriggerInteraction.Ignore);
            bool clear = count != hits.Length;
            for (int i = 0; i < count; i++)
            {
                var hit = hits[i];
                if (!walker.Solid(hit.collider) || hit.normal.y >= minNormal) continue;
                Remember(blockers, hit.collider, hit.point, approach);
                clear = false;
            }
            return clear;
        }

        private static void Remember(Dictionary<Collider, List<(Vector3 Point, Vector3 Approach)>> blockers,
            Collider collider, Vector3 contact, Vector3 approach, bool overlap = false)
        {
            if (!blockers.TryGetValue(collider, out var contacts))
            {
                if (blockers.Count >= 128) return;
                contacts = new List<(Vector3 Point, Vector3 Approach)>(MaxBlockerContacts);
                blockers.Add(collider, contacts);
            }
            if (contacts.Count >= MaxBlockerContacts) return;

            if (overlap)
            {
                // Overlap queries supply no surface point. Use the shape where Unity supports it.
                contact = collider is BoxCollider || collider is SphereCollider || collider is CapsuleCollider
                    || collider is MeshCollider mesh && mesh.convex
                    ? collider.ClosestPoint(contact) : collider.bounds.ClosestPoint(contact);
            }
            foreach (var sample in contacts)
                if ((sample.Point - contact).sqrMagnitude < BlockerContactSpacing * BlockerContactSpacing) return;
            contacts.Add((contact, approach));
        }

        private static void Pick(List<Vector3> points, int count, Random random, float eyeHeight, Walker walker,
            Result result, (Mesh Mesh, Matrix4x4 Matrix, Bounds Bounds)[] viewMeshes = null, int[] walkedSteps = null)
        {
            if (points.Count == 0) return;
            const float minimumSpacing = 1.4f;
            const float minimumSpacingSquared = minimumSpacing * minimumSpacing;
            var distances = new float[points.Count];
            for (int i = 0; i < distances.Length; i++) distances[i] = float.PositiveInfinity;
            int median = walkedSteps?.OrderBy(steps => steps).ElementAt(points.Count / 2) ?? 0;
            int next = NextPoint();
            int obstructed = 0;
            while (result.Eyes.Count < count && next >= 0)
            {
                Vector3 pick = points[next];
                Vector3 eye = pick + Vector3.up * eyeHeight;
                float yaw = OpenYaw(eye, random, walker, viewMeshes, out bool boxedIn);
                if (boxedIn)
                {
                    distances[next] = -1;
                    if (++obstructed >= MaxObstructedEyes)
                    {
                        result.CutShort = true;
                        break;
                    }
                }
                else
                {
                    result.Eyes.Add(eye);
                    result.Yaws.Add(yaw);
                }
                if (!boxedIn)
                    for (int i = 0; i < points.Count; i++)
                        distances[i] = Mathf.Min(distances[i], (pick - points[i]).sqrMagnitude);
                next = NextPoint();
            }

            int NextPoint()
            {
                int preferred = -1, other = -1;
                bool preferNear = result.Eyes.Count % 2 == 0;
                int start = random.Next(points.Count);
                for (int i = 0; i < points.Count; i++)
                {
                    int index = (start + i) % points.Count;
                    if (distances[index] <= minimumSpacingSquared) continue;
                    if (walkedSteps == null || (walkedSteps[index] <= median) == preferNear)
                    {
                        if (preferred < 0 || distances[index] > distances[preferred]) preferred = index;
                    }
                    else if (other < 0 || distances[index] > distances[other]) other = index;
                }
                return preferred >= 0 ? preferred : other;
            }
        }

        private static MeshRaycast BindMeshRaycast()
        {
            // There is no public editor raycast against a rendered mesh without a collider.
            var method = typeof(HandleUtility).GetMethod("IntersectRayMesh",
                BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic, null,
                new[] { typeof(Ray), typeof(Mesh), typeof(Matrix4x4), typeof(RaycastHit).MakeByRefType() }, null);
            return method == null ? null : (MeshRaycast)Delegate.CreateDelegate(typeof(MeshRaycast), method, false);
        }

        private static (Mesh Mesh, Matrix4x4 Matrix, Bounds Bounds)[] DrawnMeshes(Camera camera = null)
        {
            if (RaycastMesh == null) return null;
            return UnityFindObjectsCompat.FindAll<MeshFilter>().Where(filter =>
                (camera == null || (camera.cullingMask & (1 << filter.gameObject.layer)) != 0)
                && filter.sharedMesh != null && filter.TryGetComponent<MeshRenderer>(out var renderer)
                && UnseenColliders.IsDrawn(renderer))
                .Select(filter => (Mesh: filter.sharedMesh, Matrix: filter.transform.localToWorldMatrix,
                    Bounds: filter.GetComponent<MeshRenderer>().bounds))
                .OrderBy(mesh => mesh.Bounds.size.sqrMagnitude).ToArray();
        }

        private static float OpenYaw(Vector3 eye, Random random, Walker walker, (Mesh Mesh, Matrix4x4 Matrix, Bounds Bounds)[] viewMeshes, out bool boxedIn)
        {
            var hits = new RaycastHit[16];
            var nearMeshes = viewMeshes?.Where(mesh => mesh.Bounds.SqrDistance(eye) < NearView * NearView);
            var nearby = nearMeshes?.Take(32).ToArray();
            const int headings = 12;
            var angles = new float[headings];
            var distances = new float[headings];
            var open = new bool[headings];
            float start = (float)random.NextDouble() * 360;
            for (int i = 0; i < headings; i++)
            {
                float angle = start + i * 30 + (float)random.NextDouble() * 10;
                var direction = Quaternion.Euler(0, angle, 0) * Vector3.forward;
                int count = Physics3D.RaycastNonAlloc(eye, direction, hits, 8, walker.Mask, QueryTriggerInteraction.Ignore);
                float distance = 8;
                for (int j = 0; j < count; j++)
                    if (walker.Solid(hits[j].collider)) distance = Mathf.Min(distance, hits[j].distance);
                bool clear = true;
                if (nearby != null)
                {
                    var ray = new Ray(eye, direction);
                    foreach (var mesh in nearby)
                    {
                        if (!RaycastMesh(ray, mesh.Mesh, mesh.Matrix, out var hit) || hit.distance >= NearView) continue;
                        clear = false;
                        break;
                    }
                }
                open[i] = clear;
                angles[i] = angle;
                distances[i] = distance;
            }

            // A center ray can see through a crack while the rest of the camera faces a wall.
            int best = -1;
            for (int i = 0; i < headings; i++)
            {
                if (!open[i] || !open[(i + headings - 1) % headings] || !open[(i + 1) % headings]) continue;
                if (best < 0 || distances[i] > distances[best]) best = i;
            }
            boxedIn = best < 0;
            return boxedIn ? start : Mathf.Repeat(angles[best], 360);
        }

        internal static bool TryPoint(JToken value, out Vector3 point)
        {
            point = default;
            if (value is not JArray array || array.Count != 3
                || !TryNumber(array[0], out float x) || !TryNumber(array[1], out float y) || !TryNumber(array[2], out float z))
                return false;
            point = new Vector3(x, y, z);
            return true;
        }

        internal static bool TryNumber(JToken value, out float number)
        {
            number = 0;
            if (value?.Type != JTokenType.Integer && value?.Type != JTokenType.Float) return false;
            number = value.Value<float>();
            return !float.IsNaN(number) && !float.IsInfinity(number);
        }
    }
}
