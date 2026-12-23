using System;
using System.Collections.Generic;
using System.Reflection;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Runtime.Helpers;
using Newtonsoft.Json.Linq;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Pool;
using Object = UnityEngine.Object;
using Notes = MCPForUnity.Editor.Tools.Playtest.CaptureDiagnosis.NoEffectNotes;
using static MCPForUnity.Editor.Tools.Playtest.CaptureDiagnosis;
using PipelineKind = MCPForUnity.Editor.Helpers.RenderPipelineUtility.PipelineKind;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal sealed class NoEffect
    {
        private static readonly ShaderTagId PipelineTag = new ShaderTagId("RenderPipeline");
        private readonly Camera camera;
        private readonly RenderPipelineAsset pipelineAsset;
        private readonly PipelineKind pipeline;
        private readonly Plane[] planes;
        private readonly Vector3[] planeExtents;
        private readonly int cameraMask;
        private readonly Vector3 cameraPosition;
        private readonly Vector3 cameraForward;
        private readonly Notes notes;
        private readonly bool playing = Application.isPlaying;
        private readonly HashSet<Renderer> hiddenLods = new HashSet<Renderer>();
        private readonly Dictionary<Transform, bool> scriptedParents = new Dictionary<Transform, bool>();
        private readonly List<Material> materials = new List<Material>();
        private readonly List<(string Cause, string Detail)> materialIssues = new List<(string, string)>();
        private readonly Dictionary<Shader, ShaderKind> shaders;
        private readonly Dictionary<Material, MaterialFacts> checkedMaterials;
        private readonly List<Surface> surfaces;
        private readonly Dictionary<Vector3Int, SurfaceCell> cells = new Dictionary<Vector3Int, SurfaceCell>();
        private int surfaceVisits;
        private readonly bool useRenderingLayers;
        private Light[] lights;
        private ReflectionProbe[] probes;
        private bool checkLightSurfaces;
        private bool checkProbeSurfaces;

        private enum ShaderKind { Other, Lit, Error, WrongPipeline }

        private struct MaterialFacts
        {
            internal ShaderKind Kind;
            internal bool Diagnosed;
            internal bool Reflects;
        }

        private struct Surface
        {
            internal Bounds Bounds;
            internal int Layer;
            internal uint RenderingLayers;
            internal bool Lit;
            internal bool CastsShadows;
            internal bool Reflects;
            internal Vector3 ProbePosition;
            internal float NearDepth;
            internal int Next;
        }

        private struct SurfaceCell
        {
            internal Bounds Bounds;
            internal int Layers, First;
            internal uint RenderingLayers;
            internal bool Lit, CastsShadows;
            internal float NearestCaster;
        }

        private NoEffect(Camera camera, Notes notes, List<Surface> surfaces, Dictionary<Shader, ShaderKind> shaders,
            Dictionary<Material, MaterialFacts> checkedMaterials)
        {
            this.camera = camera;
            this.notes = notes;
            this.surfaces = surfaces;
            this.shaders = shaders;
            this.checkedMaterials = checkedMaterials;
            pipelineAsset = GraphicsSettings.currentRenderPipeline;
            pipeline = RenderPipelineUtility.GetActivePipeline();
            planes = GeometryUtility.CalculateFrustumPlanes(camera);
            planeExtents = new Vector3[planes.Length];
            for (int i = 0; i < planes.Length; i++)
            {
                Vector3 n = planes[i].normal;
                planeExtents[i] = new Vector3(Mathf.Abs(n.x), Mathf.Abs(n.y), Mathf.Abs(n.z));
            }
            cameraMask = camera.cullingMask;
            cameraPosition = camera.transform.position;
            cameraForward = camera.transform.forward;
            useRenderingLayers = pipeline == PipelineKind.Universal && Member(pipelineAsset, "supportsLightLayers") is true;
        }

        internal static JArray Inspect(Camera camera, Renderer[] renderers, out int surfaceVisits)
        {
            var report = new Notes();
            surfaceVisits = Inspect(camera, renderers, report);
            return report.ToArray();
        }

        internal static JArray Inspect(Camera camera, Renderer[] renderers) => Inspect(camera, renderers, out _);

        internal static int Inspect(Camera camera, Renderer[] renderers, Notes report)
        {
            using (ListPool<Surface>.Get(out var surfaces))
            using (DictionaryPool<Shader, ShaderKind>.Get(out var shaders))
            using (DictionaryPool<Material, MaterialFacts>.Get(out var checkedMaterials))
            {
                var check = new NoEffect(camera, report, surfaces, shaders, checkedMaterials);
                if (check.pipeline != PipelineKind.BuiltIn && check.pipeline != PipelineKind.Universal) return 0;
                CheckCameraSettings(camera, check.pipelineAsset, check.pipeline == PipelineKind.Universal, report);
                check.FindSurfaceChecks();
                check.FindHiddenLods();
                foreach (var renderer in renderers) check.CheckRenderer(renderer);
                if (check.checkLightSurfaces && surfaces.Count != 0) check.CheckLights();
                if (check.checkProbeSurfaces && surfaces.Count != 0) check.CheckReflectionProbes();
                return check.surfaceVisits;
            }
        }

        private bool Sees(Vector3 point) => Finite(point) && IntersectsFrustum(new Bounds(point, Vector3.zero));

        private bool IntersectsFrustum(Bounds bounds)
        {
            Vector3 center = bounds.center;
            Vector3 extents = bounds.extents;
            for (int i = 0; i < planes.Length; i++)
            {
                // Project the box's half-size onto the plane normal to test its nearest inside edge.
                if (planes[i].GetDistanceToPoint(center) + Vector3.Dot(planeExtents[i], extents) < 0f)
                    return false;
            }
            return true;
        }

        private static bool Finite(Vector3 value) =>
            Finite(value.x) && Finite(value.y) && Finite(value.z);

        private static bool Finite(float value) => !float.IsNaN(value) && !float.IsInfinity(value);

        private void FindSurfaceChecks()
        {
            lights = UnityFindObjectsCompat.FindAll<Light>();
            foreach (var light in lights)
            {
                if (!light.isActiveAndEnabled) continue;
                if (light.shadows != LightShadows.None || IsBakedArea(light))
                {
                    checkLightSurfaces = true;
                    break;
                }
            }

            probes = UnityFindObjectsCompat.FindAll<ReflectionProbe>();
            foreach (var probe in probes)
            {
                if (MissingProbeBake(probe))
                {
                    checkProbeSurfaces = true;
                    break;
                }
            }
        }

        private void CheckRenderer(Renderer renderer)
        {
            if (!renderer.enabled || renderer.forceRenderingOff || hiddenLods.Contains(renderer)) return;
            var gameObject = renderer.gameObject;
            if (!gameObject.activeInHierarchy) return;
            var shadowMode = renderer.shadowCastingMode;
            int layer = 1 << gameObject.layer;
            if ((cameraMask & layer) == 0) return;

            Mesh mesh = null;
            bool needsMesh = renderer is MeshRenderer || renderer is SkinnedMeshRenderer;
            if (renderer is SkinnedMeshRenderer skinned) mesh = skinned.sharedMesh;
            else if (renderer is MeshRenderer && renderer.TryGetComponent<MeshFilter>(out var filter)) mesh = filter.sharedMesh;

            if (needsMesh && mesh == null)
            {
                if (shadowMode != ShadowCastingMode.ShadowsOnly && !playing && !MayFillMesh(renderer.transform)
                    && Sees(renderer.transform.position))
                    notes.Add("mesh", renderer, "Renderer", "has no mesh to draw, so assign a mesh.");
                return;
            }

            var bounds = renderer.bounds;
            if (!Finite(bounds.min) || !Finite(bounds.max))
            {
                if (shadowMode != ShadowCastingMode.ShadowsOnly && Sees(renderer.transform.position))
                    notes.Add("bounds", renderer, "Renderer", "has NaN or infinite bounds, so fix its mesh bounds or transform.");
                return;
            }
            if (!IntersectsFrustum(bounds)) return;
            int subMeshes = mesh != null ? mesh.subMeshCount : 0;
            if (mesh != null && subMeshes == 0) return;
            if (shadowMode == ShadowCastingMode.ShadowsOnly)
            {
                if (checkLightSurfaces)
                    AddSurface(new Surface { Bounds = bounds, Layer = layer,
                        RenderingLayers = useRenderingLayers ? renderer.renderingLayerMask : 0, CastsShadows = true });
                return;
            }
            renderer.GetSharedMaterials(materials);
            // Slots beyond the submesh count redraw the last submesh. Without enough slots,
            // a null entry or an unassigned submesh has no usable material of its own.
            int slots = Math.Max(1, Math.Max(subMeshes, materials.Count));
            bool usableMaterial = false;
            bool lit = false;
            bool reflects = false;
            bool? propertyBlock = null;
            for (int slot = 0; slot < slots; slot++)
            {
                var material = slot < materials.Count ? materials[slot] : null;
                if (material == null)
                {
                    if (needsMesh)
                        notes.Add("slot", renderer, "Renderer", "has an empty material slot, so assign its missing material.");
                    continue;
                }

                if (!checkedMaterials.TryGetValue(material, out var facts))
                {
                    var shader = material.shader;
                    facts = new MaterialFacts { Kind = Classify(shader) };
                    checkedMaterials.Add(material, facts);
                }

                if (facts.Kind == ShaderKind.Error || facts.Kind == ShaderKind.WrongPipeline)
                {
                    if (!facts.Diagnosed)
                    {
                        facts.Diagnosed = true;
                        checkedMaterials[material] = facts;
                        if (facts.Kind == ShaderKind.Error)
                            notes.Add("errorShader", material, "Material", "uses an error shader, so assign a working shader.");
                        else
                            notes.Add("pipeline", material, "Material", "uses a shader for another render pipeline, so select a compatible shader.");
                    }
                    continue;
                }

                usableMaterial = true;
                if (facts.Kind != ShaderKind.Lit) continue;
                lit = true;
                // Only query blocks for materials whose overrides could affect a finding.
                if (!facts.Diagnosed || facts.Reflects)
                {
                    propertyBlock ??= renderer.HasPropertyBlock();
                    if (propertyBlock.Value) continue;
                }
                if (!facts.Diagnosed)
                {
                    if (!playing)
                    {
                        MaterialOps.FindInactiveLitProperties(material, materialIssues);
                        foreach (var issue in materialIssues)
                            notes.Add(issue.Cause, material, "Material", issue.Detail);
                    }
                    facts.Reflects = checkProbeSurfaces && Reflects(material);
                    facts.Diagnosed = true;
                    checkedMaterials[material] = facts;
                }
                reflects |= facts.Reflects;
            }

            if (usableMaterial && (checkLightSurfaces || reflects))
            {
                reflects &= renderer.reflectionProbeUsage != ReflectionProbeUsage.Off;
                var anchor = reflects ? renderer.probeAnchor : null;
                AddSurface(new Surface
                {
                    Bounds = bounds, Layer = layer, Lit = lit,
                    RenderingLayers = useRenderingLayers ? renderer.renderingLayerMask : 0,
                    CastsShadows = shadowMode != ShadowCastingMode.Off, Reflects = reflects,
                    ProbePosition = anchor != null ? anchor.position : bounds.center,
                });
            }
        }

        private bool MayFillMesh(Transform item)
        {
            var parent = item.parent;
            if (parent != null)
            {
                if (!scriptedParents.TryGetValue(parent, out bool scripted))
                    scriptedParents.Add(parent, scripted = MayFillMesh(parent));
                if (scripted) return true;
            }
            return item.GetComponent<MonoBehaviour>() != null;
        }

        private void FindHiddenLods()
        {
            foreach (var group in UnityFindObjectsCompat.FindAll<LODGroup>())
            {
                if (!group.enabled) continue;
                var transform = group.transform;
                var scale = transform.lossyScale;
                float diameter = group.size * Mathf.Max(Mathf.Abs(scale.x), Mathf.Abs(scale.y), Mathf.Abs(scale.z));
                float height = camera.orthographic ? diameter / (2f * camera.orthographicSize)
                    : diameter / (2f * Vector3.Distance(cameraPosition, transform.TransformPoint(group.localReferencePoint))
                        * Mathf.Tan(camera.fieldOfView * Mathf.Deg2Rad * 0.5f));
                height *= QualitySettings.lodBias;
                var lods = group.GetLODs();
                int visible = Math.Min(QualitySettings.maximumLODLevel, lods.Length);
                while (visible < lods.Length && height < lods[visible].screenRelativeTransitionHeight) visible++;
                for (int i = 0; i < lods.Length; i++)
                    if (i != visible || group.fadeMode != LODFadeMode.None)
                        foreach (var renderer in lods[i].renderers) hiddenLods.Add(renderer);
                if (visible < lods.Length && group.fadeMode == LODFadeMode.None)
                    foreach (var renderer in lods[visible].renderers) hiddenLods.Remove(renderer);
            }
        }

        private ShaderKind Classify(Shader shader)
        {
            if (shader == null) return ShaderKind.Error;
            if (shaders.TryGetValue(shader, out var kind)) return kind;
            bool standard = MaterialOps.IsStandard(shader);
            bool urpLit = MaterialOps.IsUrpLit(shader);
            if (shader.name == "Hidden/InternalErrorShader")
                kind = ShaderKind.Error;
            else if (WrongPipeline(shader, standard))
                kind = ShaderKind.WrongPipeline;
            else if ((pipeline == PipelineKind.BuiltIn && standard) || (pipeline == PipelineKind.Universal && urpLit))
                kind = ShaderKind.Lit;
            else
                kind = ShaderKind.Other;
            shaders.Add(shader, kind);
            return kind;
        }

        private bool WrongPipeline(Shader shader, bool standard)
        {
            if (standard) return pipeline != PipelineKind.BuiltIn;
            string expected = pipeline == PipelineKind.Universal ? "UniversalPipeline" : "";
            if (shader.subshaderCount == 0) return false;
            for (int i = 0; i < shader.subshaderCount; i++)
            {
                var tag = shader.FindSubshaderTagValue(i, PipelineTag);
                // An untagged pass can be compatible with more than one pipeline.
                if (tag == ShaderTagId.none || tag.name == expected) return false;
            }
            return true;
        }

        private bool Reflects(Material material)
        {
            string property = pipeline == PipelineKind.Universal ? "_EnvironmentReflections" : "_GlossyReflections";
            return material.HasFloat(property) && material.GetFloat(property) > 0f
                && !material.IsKeywordEnabled(pipeline == PipelineKind.Universal
                    ? "_ENVIRONMENTREFLECTIONS_OFF" : "_GLOSSYREFLECTIONS_OFF");
        }

        private void AddSurface(Surface surface)
        {
            if (!useRenderingLayers) surface.RenderingLayers = uint.MaxValue;
            Vector3 center = surface.Bounds.center;
            surface.NearDepth = cameraForward.x * (center.x - cameraPosition.x)
                + cameraForward.y * (center.y - cameraPosition.y)
                + cameraForward.z * (center.z - cameraPosition.z)
                - Vector3.Dot(surface.Bounds.extents, new Vector3(Mathf.Abs(cameraForward.x),
                    Mathf.Abs(cameraForward.y), Mathf.Abs(cameraForward.z)));
            if (checkLightSurfaces)
            {
                var key = Vector3Int.FloorToInt(center / 16f);
                if (!cells.TryGetValue(key, out var cell))
                    cell = new SurfaceCell { Bounds = surface.Bounds, First = -1, NearestCaster = float.PositiveInfinity };
                else
                    cell.Bounds.Encapsulate(surface.Bounds);
                surface.Next = cell.First;
                cell.First = surfaces.Count;
                cell.Layers |= surface.Layer;
                cell.RenderingLayers |= surface.RenderingLayers;
                cell.Lit |= surface.Lit;
                cell.CastsShadows |= surface.CastsShadows;
                if (surface.CastsShadows) cell.NearestCaster = Mathf.Min(cell.NearestCaster, surface.NearDepth);
                cells[key] = cell;
            }
            surfaces.Add(surface);
        }

        private void CheckLights()
        {
            bool urp = pipeline == PipelineKind.Universal;
            bool globallyOff = !urp && QualitySettings.shadows == ShadowQuality.Disable;
            bool mainOff = urp && Member(pipelineAsset, "supportsMainLightShadows") is false;
            bool additionalOff = urp && Member(pipelineAsset, "supportsAdditionalLightShadows") is false;
            float? distance = urp ? Member(pipelineAsset, "shadowDistance") as float? : QualitySettings.shadowDistance;
            var main = mainOff ? MainDirectional(lights) : null;
            foreach (var light in lights)
            {
                if (!light.isActiveAndEnabled || light.intensity <= 0f) continue;
                var type = light.type;
                bool directional = type == LightType.Directional;
                bool bakedArea = IsBakedArea(light) && !light.bakingOutput.isBaked;
                bool shadows = light.lightmapBakeType != LightmapBakeType.Baked && light.shadows != LightShadows.None
                    && (directional || type == LightType.Point || type == LightType.Spot);
                if (!shadows && !bakedArea) continue;
                float range = light.range;
                if (!directional && range <= 0f) continue;

                int layers = light.cullingMask;
                uint renderingLayers = useRenderingLayers ? RenderingLayers(light) : uint.MaxValue;
                var origin = directional ? Vector3.zero : light.transform.position;
                float radiusSquared = directional ? float.PositiveInfinity : range * range;
                Vector3 spotDirection = type == LightType.Spot ? light.transform.forward : Vector3.zero;
                float spotCosine = type == LightType.Spot ? Mathf.Cos(light.spotAngle * Mathf.Deg2Rad * 0.5f) : -1f;
                bool off = globallyOff || main == light || (additionalOff && !directional);
                bool hasLit = false, hasCaster = false, near = false;
                foreach (var cell in cells.Values)
                {
                    if ((layers & cell.Layers) == 0 || (renderingLayers & cell.RenderingLayers) == 0
                        || cell.Bounds.SqrDistance(origin) >= radiusSquared) continue;
                    if ((hasLit || !cell.Lit) && (!shadows || !cell.CastsShadows
                        || (hasCaster && (off || near || cell.NearestCaster > distance.GetValueOrDefault(float.PositiveInfinity)))))
                        continue;
                    for (int i = cell.First; i >= 0; i = surfaces[i].Next)
                    {
                        var surface = surfaces[i];
                        surfaceVisits++;
                        if ((layers & surface.Layer) == 0
                            || (useRenderingLayers && (renderingLayers & surface.RenderingLayers) == 0)
                            || surface.Bounds.SqrDistance(origin) >= radiusSquared) continue;

                        // A caster can intersect a spot cone without its centre being inside it.
                        // Count such a caster as potentially near before testing the centre for reach.
                        near |= surface.CastsShadows && surface.NearDepth <= distance.GetValueOrDefault(float.PositiveInfinity);
                        if (spotCosine > 0f && Vector3.Dot(spotDirection, (surface.Bounds.center - origin).normalized) < spotCosine)
                            continue;
                        hasLit |= surface.Lit;
                        hasCaster |= surface.CastsShadows;
                        if (hasLit && (!shadows || !cell.CastsShadows || hasCaster && (near || off))) break;
                    }
                    if (hasLit && (!shadows || hasCaster && (near || off))) break;
                }

                if (!hasLit) continue;
                if (bakedArea)
                    notes.Add("bakedArea", light, "Baked area light", "has no baked data, so bake lighting or use a realtime point light.");
                else if (hasCaster && globallyOff)
                    notes.Add("qualityShadow", light, "Light", "requests shadows but Quality has shadows disabled, so enable them in Quality Settings.");
                else if (hasCaster && off)
                    notes.Add(directional ? "mainShadow" : "additionalShadow", light, "Light",
                        $"requests shadows but {Name(pipelineAsset)} disables its shadow type, so enable {(directional ? "Main" : "Additional")} Light Shadows.");
                else if (hasCaster && !near && distance.HasValue && !playing)
                    notes.Add("shadowDistance", light, "Light", "has its in-view shadow casters beyond Shadow Distance, so raise Shadow Distance or move closer.");
            }
        }

        private bool IsBakedArea(Light light) =>
            (pipeline == PipelineKind.BuiltIn || pipeline == PipelineKind.Universal)
            && (light.type == LightType.Rectangle || light.type == LightType.Disc)
            && light.lightmapBakeType == LightmapBakeType.Baked;

        private static uint RenderingLayers(Light light)
        {
            var data = light.GetComponent("UniversalAdditionalLightData");
            // URP exposes this as int, uint or RenderingLayerMask depending on version.
            var layers = Member(data, "renderingLayers") ?? Member(data, "renderingLayerMask");
            if (layers != null && !(layers is int) && !(layers is uint)) layers = Member(layers, "value");
            if (layers is uint unsigned) return unsigned;
            if (layers is int signed) return unchecked((uint)signed);
            return unchecked((uint)light.renderingLayerMask);
        }

        private static Light MainDirectional(Light[] lights)
        {
            Light brightest = null;
            bool tied = false;
            var sun = RenderSettings.sun;
            foreach (var light in lights)
            {
                if (!light.isActiveAndEnabled || light.type != LightType.Directional
                    || light.lightmapBakeType == LightmapBakeType.Baked) continue;
                if (light == sun) return light;
                if (brightest == null || light.intensity > brightest.intensity)
                {
                    brightest = light;
                    tied = false;
                }
                else if (light.intensity == brightest.intensity) tied = true;
            }
            return tied ? null : brightest;
        }

        private static bool MissingProbeBake(ReflectionProbe probe) =>
            probe.isActiveAndEnabled && probe.mode == ReflectionProbeMode.Baked && probe.bakedTexture == null;

        private void CheckReflectionProbes()
        {
            foreach (var probe in probes)
            {
                if (!MissingProbeBake(probe)) continue;
                var bounds = probe.bounds;
                foreach (var surface in surfaces)
                {
                    if (!surface.Reflects || !bounds.Contains(surface.ProbePosition)) continue;
                    notes.Add("probeBake", probe, "Reflection probe", "is Baked without a cubemap for reflective objects in view, so bake the probe.");
                    break;
                }
            }
        }

        internal static object Member(object target, string name) => TryMember(target, name, out var value) ? value : null;

        internal static bool TryMember(object target, string name, out object value)
        {
            value = null;
            if (target == null || target is Object item && item == null) return false;
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
            var type = target.GetType();
            var property = type.GetProperty(name, flags);
            if (property != null)
            {
                value = property.GetValue(target);
                return true;
            }
            var field = type.GetField(name, flags);
            if (field == null) return false;
            value = field.GetValue(target);
            return true;
        }
    }
}
