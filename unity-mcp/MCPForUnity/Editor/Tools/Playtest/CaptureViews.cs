using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Editor.Tools.Physics;
using MCPForUnity.Runtime.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;
using Object = UnityEngine.Object;
using Physics3D = UnityEngine.Physics;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal static class CaptureViews
    {
        private const int MaxViews = 12;
        private static readonly Vector2Int DefaultFreeResolution = new Vector2Int(1600, 900);
        private const string Forms = "a camera name, {camera}, {eye, look, fov?}, {eye, yaw, pitch}, or {random, seed?}";

        private sealed class View
        {
            internal JObject Request;
            internal string Camera;
            internal Vector3 Eye;
            internal float Yaw;
            internal float Pitch;
            internal float? Fov;
            internal int Count = 1;
            internal int Seed = 1;
            internal bool Random;
        }

        internal static object Capture(JToken token, string directory, int maxSize, bool jpeg,
            Vector2Int? resolution = null)
        {
            if (!ReadViews(token, out var views, out var issue)) return new ErrorResponse(issue);

            var rows = new JArray();
            var tiles = new List<Texture2D>();
            var labels = new List<string>();
            bool composerOwnsTiles = false;
            var response = new JObject { ["views"] = rows };
            var gameCamera = PlaytestCapture.FindCamera(null, out _);
            var diagnosis = new CaptureDiagnosis.NoEffectNotes();
            var diagnosedCameras = new HashSet<Camera>();
            var renderers = UnityFindObjectsCompat.FindAll<Renderer>();
            if (!Application.isPlaying) Physics3D.SyncTransforms();
            try
            {
                foreach (var view in views)
                {
                    if (!view.Random)
                    {
                        AddView(view, gameCamera, directory, null, rows, tiles, labels, response, diagnosis,
                            diagnosedCameras, renderers, resolution);
                        continue;
                    }

                    ReachableSpots.Result spots = null;
                    string error = null;
                    try { spots = ReachableSpots.Find(gameCamera, view.Count, view.Seed); }
                    catch (Exception e) { error = e.GetBaseException().Message; }
                    if (spots != null) AddReach(response, spots);

                    for (int i = 0; i < view.Count; i++)
                    {
                        if (spots != null && i < spots.Eyes.Count)
                        {
                            view.Eye = spots.Eyes[i];
                            view.Yaw = spots.Yaws[i];
                        }
                        else
                        {
                            error ??= spots?.Error ?? "Too few separated reachable places were found. Ask for fewer random views or provide level.spots.";
                        }
                        AddView(view, gameCamera, directory, error, rows, tiles, labels, response, diagnosis,
                            diagnosedCameras, renderers, resolution);
                    }
                }

                MoveSharedDiagnosis(rows, response);
                MoveSharedResolution(rows, response);
                var notes = diagnosis.ToArray();
                if (notes.Count != 0 && response["diagnosis_error"] == null) response["no_effect"] = notes;
                int columns = tiles.Count <= 4 ? 2 : Mathf.CeilToInt(Mathf.Sqrt(tiles.Count));
                composerOwnsTiles = true;
                var sheet = ScreenshotUtility.ComposeContactSheet(tiles, labels, columns: columns, maxSize: maxSize, jpeg: jpeg);
                response["image_base64"] = sheet.base64;
                response["mime"] = jpeg ? "image/jpeg" : "image/png";
                response["width"] = sheet.width;
                response["height"] = sheet.height;
                return new SuccessResponse($"Captured {rows.Count(row => row["error"] == null)} of {rows.Count} views.", response);
            }
            catch (Exception e) { return new ErrorResponse($"Capture failed: {e.GetBaseException().Message}"); }
            finally
            {
                // The composer consumes the textures. Also cover exceptions before it is called.
                if (!composerOwnsTiles)
                    foreach (var tile in tiles)
                        if (tile != null) Object.DestroyImmediate(tile);
            }
        }

        private static void AddView(View view, Camera gameCamera, string directory, string issue,
            JArray rows, List<Texture2D> tiles, List<string> labels, JObject response,
            CaptureDiagnosis.NoEffectNotes diagnosis, HashSet<Camera> diagnosedCameras, Renderer[] renderers,
            Vector2Int? resolution)
        {
            var row = new JObject { ["number"] = rows.Count + 1 };
            if (view.Random) row["random"] = true;
            else row["requested"] = view.Request.DeepClone();
            GameObject temporary = null;
            Texture2D tile = null;
            try
            {
                if (issue != null) throw new InvalidOperationException(issue);
                bool named = view.Camera != null;
                Camera camera;
                if (named)
                {
                    camera = PlaytestCapture.FindCamera(view.Camera, out var error);
                    if (camera == null) throw new InvalidOperationException(error);
                }
                else
                {
                    var eye = RoundedEye(view.Eye);
                    double yaw = RoundedYaw(view.Yaw);
                    double pitch = RoundedPitch(view.Pitch);
                    row["eye"] = eye;
                    row["yaw"] = yaw;
                    if (!view.Random) row["pitch"] = pitch;
                    if (gameCamera == null) throw new InvalidOperationException("No enabled game camera to copy. Add or enable one to capture a free eye.");
                    temporary = EditorUtility.CreateGameObjectWithHideFlags("Capture view", HideFlags.HideAndDontSave, typeof(Camera));
                    camera = temporary.GetComponent<Camera>();
                    camera.CopyFrom(gameCamera);
                    camera.enabled = false;
                    // A split-screen game camera draws only part of its target.
                    camera.rect = new Rect(0, 0, 1, 1);
                    camera.targetTexture = gameCamera.targetTexture;
                    var target = camera.targetTexture;
                    resolution ??= target != null ? new Vector2Int(target.width, target.height) : DefaultFreeResolution;
                    // Capture the reported pose so it can be used in another free-eye request.
                    temporary.transform.SetPositionAndRotation(
                        new Vector3(eye[0].Value<float>(), eye[1].Value<float>(), eye[2].Value<float>()),
                        Quaternion.Euler((float)pitch, (float)yaw, 0));
                    camera.ResetWorldToCameraMatrix();
                    camera.ResetCullingMatrix();
                    if (view.Fov.HasValue)
                    {
                        camera.fieldOfView = view.Fov.Value;
                        camera.ResetProjectionMatrix();
                    }
                    CopyCameraComponents(gameCamera, camera);
                }

                if (named)
                {
                    var pose = camera.transform;
                    row["eye"] = RoundedEye(pose.position);
                    row["yaw"] = RoundedYaw(pose.eulerAngles.y);
                    row["pitch"] = RoundedPitch(pose.eulerAngles.x);
                }
                var capture = CaptureDiagnosis.Capture(camera, directory, $"view_{rows.Count + 1}",
                    0, false, row, named, includeNoEffect: false, resolution: resolution);
                row["path"] = capture.Path;
                row["full_width"] = capture.Width;
                row["full_height"] = capture.Height;
                var center = FindCenter(camera);
                if (center != null) row["center"] = center;

                tile = new Texture2D(2, 2, TextureFormat.RGBA32, false);
                if (!tile.LoadImage(File.ReadAllBytes(capture.Path)))
                    throw new IOException($"Could not load the picture at '{capture.Path}'.");
                if (!named || diagnosedCameras.Add(camera))
                    CaptureDiagnosis.AddNoEffect(camera, response, renderers, diagnosis, named ? camera : gameCamera);
            }
            catch (Exception e)
            {
                row["error"] = e.GetBaseException().Message;
                if (tile != null) Object.DestroyImmediate(tile);
                tile = null;
            }
            finally
            {
                if (temporary != null) Object.DestroyImmediate(temporary);
            }

            labels.Add($"{rows.Count + 1}" + (row["error"] != null ? " ERROR" : ""));
            rows.Add(row);
            tiles.Add(tile);
        }

        private static JArray RoundedEye(Vector3 eye) =>
            new JArray(Math.Round(eye.x, 2), Math.Round(eye.y, 2), Math.Round(eye.z, 2));

        private static double RoundedYaw(float yaw) => Math.Round(Mathf.Repeat(yaw, 360), 1) % 360;

        private static double RoundedPitch(float pitch) => Math.Round(Mathf.DeltaAngle(0, pitch), 1);

        private static void CopyCameraComponents(Camera source, Camera destination)
        {
            foreach (var component in source.GetComponents<Component>())
            {
                if (component == null) continue;
                var type = component.GetType();
                if (!(component is Skybox) && type.FullName != "UnityEngine.Rendering.Universal.UniversalAdditionalCameraData"
                    && type.FullName != "UnityEngine.Rendering.HighDefinition.HDAdditionalCameraData") continue;
                var copy = destination.gameObject.AddComponent(type);
                EditorUtility.CopySerialized(component, copy);
                // Independent views do not render cameras from the game's URP overlay stack.
                if (type.FullName == "UnityEngine.Rendering.Universal.UniversalAdditionalCameraData"
                    && type.GetProperty("cameraStack")?.GetValue(copy) is IList stack) stack.Clear();
            }
        }

        private static JObject FindCenter(Camera camera)
        {
            var ray = camera.ViewportPointToRay(new Vector3(0.5f, 0.5f, 0));
            var hits = Physics3D.RaycastAll(ray, camera.farClipPlane - camera.nearClipPlane,
                camera.cullingMask, QueryTriggerInteraction.Ignore);
            Array.Sort(hits, (a, b) => a.distance.CompareTo(b.distance));
            foreach (var hit in hits)
            {
                if (UnseenColliders.IsTerrain(hit.collider) && hit.collider.TryGetComponent<Terrain>(out var terrain)
                    && terrain.enabled && terrain.drawHeightmap)
                    return Center(terrain.name, camera.transform.position, hit.point);

                var renderer = hit.collider.GetComponent<Renderer>();
                if (renderer == null || !UnseenColliders.IsDrawn(renderer)) continue;
                var bounds = renderer.bounds;
                bounds.Expand(0.1f);
                if (bounds.Contains(hit.point)) return Center(renderer.name, camera.transform.position, hit.point);
            }
            return null;
        }

        private static JObject Center(string name, Vector3 eye, Vector3 hit) => new JObject
        {
            ["name"] = name,
            ["distance"] = Math.Round(Vector3.Distance(eye, hit), 2),
        };

        private static void AddReach(JObject response, ReachableSpots.Result spots)
        {
            if (response["reach"] is JObject reach)
            {
                reach["cut_short"] = reach.Value<bool>("cut_short") || spots.CutShort;
                if (spots.TimeLimit) reach["cut_short_reason"] = "time_limit";
            }
            else response["reach"] = spots.Reach;

            if (spots.Blocked.Count == 0) return;
            if (!(response["blocked_by_unseen"] is JArray blocked))
                response["blocked_by_unseen"] = blocked = new JArray();
            foreach (var blocker in spots.Blocked)
            {
                if (blocked.Count == 5) break;
                if (!blocked.Any(item => JToken.DeepEquals(item["path"], blocker["path"])))
                    blocked.Add(blocker.DeepClone());
            }
        }

        private static void MoveSharedResolution(JArray rows, JObject response)
        {
            var drawn = rows.OfType<JObject>().Where(row => row["path"] != null).ToList();
            if (drawn.Count == 0) return;
            int width = drawn[0].Value<int>("full_width");
            int height = drawn[0].Value<int>("full_height");
            if (!drawn.All(row => row.Value<int>("full_width") == width && row.Value<int>("full_height") == height))
                return;

            response["full_width"] = width;
            response["full_height"] = height;
            foreach (var row in drawn)
            {
                row.Remove("full_width");
                row.Remove("full_height");
            }
        }

        private static void MoveSharedDiagnosis(JArray rows, JObject response)
        {
            var drawn = rows.OfType<JObject>().Where(row => row["path"] != null).ToList();
            if (drawn.Count < 2) return;
            MoveSharedShaderErrors(drawn, response);
            foreach (string key in new[] { "blank", "blank_reason", "shader_error_count", "diagnosis_error", "ui_panels", "hud_note" })
            {
                var value = drawn[0][key];
                if (value == null || !drawn.All(row => JToken.DeepEquals(row[key], value))) continue;
                response[key] = value.DeepClone();
                foreach (var row in drawn) row.Remove(key);
            }
        }

        private static void MoveSharedShaderErrors(List<JObject> drawn, JObject response)
        {
            if (!(drawn[0]["shader_errors"] is JArray first)) return;
            var common = first.Where(error => drawn.All(row => row["shader_errors"] is JArray errors
                && errors.Any(other => JToken.DeepEquals(error, other)))).ToList();
            if (common.Count == 0) return;
            response["shader_errors"] = new JArray(common.Select(e => e.DeepClone()));
            foreach (var row in drawn)
            {
                foreach (string key in new[] { "shader_errors", "blank_reason" })
                {
                    if (!(row[key] is JArray entries)) continue;
                    foreach (var match in entries.Where(e => common.Any(other => JToken.DeepEquals(e, other))).ToList())
                        match.Remove();
                    if (entries.Count == 0) row.Remove(key);
                }
            }
        }

        internal static string Validate(JToken token) => ReadViews(token, out _, out var issue) ? null : issue;

        private static bool ReadViews(JToken token, out List<View> views, out string error)
        {
            views = new List<View>();
            error = $"views must contain 1 to 12 entries: {Forms}.";
            if (token is not JArray array || array.Count == 0 || array.Count > MaxViews) return false;
            int total = 0;
            foreach (var entry in array)
            {
                error = $"views[{views.Count + 1}]: expected {Forms}, with finite numbers, a distinct look point, and 1 to 12 random views.";
                var obj = entry.Type == JTokenType.String
                    ? new JObject { ["camera"] = entry.Value<string>() }
                    : entry as JObject;
                if (obj == null) return false;
                var view = new View { Request = obj };
                if (HasKeys(obj, "camera"))
                {
                    if (obj["camera"].Type != JTokenType.String || string.IsNullOrWhiteSpace(obj.Value<string>("camera")))
                        return false;
                    view.Camera = obj.Value<string>("camera").Trim();
                }
                else if (HasKeys(obj, "random") || HasKeys(obj, "random", "seed"))
                {
                    if (!TryInt(obj["random"], out view.Count) || view.Count < 1 || view.Count > MaxViews
                        || (obj["seed"] != null && !TryInt(obj["seed"], out view.Seed))) return false;
                    view.Random = true;
                }
                else if (ReachableSpots.TryPoint(obj["eye"], out view.Eye))
                {
                    if (HasKeys(obj, "eye", "look") || HasKeys(obj, "eye", "look", "fov"))
                    {
                        if (!ReachableSpots.TryPoint(obj["look"], out var look) || look.Equals(view.Eye)) return false;
                        // Scale before normalizing so even very large finite coordinates remain usable.
                        var direction = look * 0.5f - view.Eye * 0.5f;
                        float largest = Mathf.Max(Mathf.Abs(direction.x), Mathf.Abs(direction.y), Mathf.Abs(direction.z));
                        if (largest == 0) return false;
                        direction /= largest;
                        view.Yaw = Mathf.Atan2(direction.x, direction.z) * Mathf.Rad2Deg;
                        view.Pitch = -Mathf.Atan2(direction.y, new Vector2(direction.x, direction.z).magnitude) * Mathf.Rad2Deg;
                        if (obj["fov"] != null)
                        {
                            if (!ReachableSpots.TryNumber(obj["fov"], out float fov) || fov <= 0 || fov >= 180) return false;
                            view.Fov = fov;
                        }
                    }
                    else if (HasKeys(obj, "eye", "yaw", "pitch") && ReachableSpots.TryNumber(obj["yaw"], out float yaw)
                        && ReachableSpots.TryNumber(obj["pitch"], out float pitch))
                    {
                        view.Yaw = yaw % 360;
                        view.Pitch = pitch % 360;
                    }
                    else return false;
                }
                else return false;

                total += view.Count;
                if (total > MaxViews)
                {
                    error = "views must ask for at most 12 pictures after expanding random entries.";
                    return false;
                }
                views.Add(view);
            }
            error = null;
            return true;
        }

        private static bool HasKeys(JObject item, params string[] keys) => item.Count == keys.Length && keys.All(item.ContainsKey);

        private static bool TryInt(JToken value, out int number)
        {
            number = 0;
            return value?.Type == JTokenType.Integer && int.TryParse(value.ToString(), out number);
        }
    }
}
