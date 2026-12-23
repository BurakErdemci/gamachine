using System.Collections.Generic;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Runtime.Playtest;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace MCPForUnity.Editor.Tools.Physics
{
    internal static class UnseenColliders
    {
        internal const float Tolerance = 0.5f;

        internal static bool IsDrawn(Renderer renderer)
        {
            if (!renderer.enabled || renderer.forceRenderingOff || !renderer.gameObject.activeInHierarchy) return false;
            if (renderer is SkinnedMeshRenderer skin) return skin.sharedMesh != null;
            if (renderer is MeshRenderer)
            {
                var filter = renderer.GetComponent<MeshFilter>();
                return filter != null && filter.sharedMesh != null;
            }
            return renderer is SpriteRenderer sprite ? sprite.sprite != null : !(renderer is ParticleSystemRenderer);
        }

        internal static bool IsTerrain(Collider collider) =>
            collider.GetType().FullName == "UnityEngine.TerrainCollider";

        internal static bool HasUnseenPart(Collider collider, Vector3? contact = null)
        {
            if (collider == null || !collider.enabled || collider.isTrigger || !collider.gameObject.activeInHierarchy
                || IsTerrain(collider)) return false;
            var bounds = collider.bounds;
            var size = bounds.size;
            float extent = Mathf.Max(size.x, size.y, size.z);
            if (extent <= (contact.HasValue ? 0 : Tolerance)) return false;

            var root = collider.attachedRigidbody != null ? collider.attachedRigidbody.transform : collider.transform;
            var renderers = new List<Renderer>();
            root.GetComponentsInChildren(false, renderers);
            if (Covered()) return false;

            // A local decal or disabled visual must not hide the mesh of a static compound sibling.
            if (root.parent != null)
            {
                root.parent.GetComponentsInChildren(false, renderers);
                if (Covered()) return false;
            }
            return true;

            bool Covered()
            {
                bool found = false;
                Bounds drawn = default;
                var nearby = bounds;
                nearby.Expand(2 * Tolerance);
                foreach (var renderer in renderers)
                {
                    if (!IsDrawn(renderer) || !nearby.Intersects(renderer.bounds)) continue;
                    if (renderer is SkinnedMeshRenderer && (collider is CharacterController || collider is CapsuleCollider))
                        return true;
                    if (contact.HasValue && renderer.bounds.SqrDistance(contact.Value) <= Tolerance * Tolerance)
                        return true;
                    if (found) drawn.Encapsulate(renderer.bounds);
                    else drawn = renderer.bounds;
                    found = true;
                }

                if (!found || contact.HasValue) return false;
                drawn.Expand(2 * Tolerance);
                return drawn.Contains(bounds.min) && drawn.Contains(bounds.max);
            }
        }

        internal static JObject Describe(Collider collider)
        {
            return new JObject
            {
                ["name"] = collider.name,
                ["path"] = GameObjectLookup.GetGameObjectPath(collider.gameObject),
                ["position"] = PlaytestJson.ToJson(collider.bounds.center),
                ["size"] = PlaytestJson.ToJson(collider.bounds.size),
            };
        }
    }
}
