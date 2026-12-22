using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using MCPForUnity.Editor.Helpers;
using MCPForUnity.Runtime.Helpers;
using Newtonsoft.Json.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Pool;
using Object = UnityEngine.Object;
using PipelineKind = MCPForUnity.Editor.Helpers.RenderPipelineUtility.PipelineKind;

namespace MCPForUnity.Editor.Tools.Playtest
{
    internal sealed class NoEffect
    {
        private const int MaxNotes = 8;
        private const string CameraDataType = "UniversalAdditionalCameraData";
        private static readonly ShaderTagId PipelineTag = new ShaderTagId("RenderPipeline");
        private static readonly string[] Maps = { "_BumpMap", "_MetallicGlossMap", "_OcclusionMap", "_ParallaxMap" };
        private static readonly Type VolumeType = Type.GetType("UnityEngine.Rendering.Volume, Unity.RenderPipelines.Core.Runtime");
        private static readonly Type PostProcessType = Type.GetType(
            "UnityEngine.Rendering.IPostProcessComponent, Unity.RenderPipelines.Core.Runtime");
        private static readonly MethodInfo IsPostProcessActive = PostProcessType?.GetMethod("IsActive");

        private readonly Camera camera;
        private readonly RenderPipelineAsset pipelineAsset;
        private readonly PipelineKind pipeline;
        private readonly Plane[] planes;
        private readonly Vector3[] planeExtents;
        private readonly int cameraMask;
        private readonly Vector3 cameraPosition;
        private readonly Vector3 cameraForward;
        private readonly JArray notes = new JArray();
        private readonly List<Material> materials = new List<Material>();
        private readonly List<MonoBehaviour> behaviours = new List<MonoBehaviour>();
        private readonly Dictionary<Shader, ShaderKind> shaders;
        private readonly Dictionary<Material, MaterialFacts> checkedMaterials;
        private readonly List<Surface> surfaces;
        private readonly bool useRenderingLayers;
        private Light[] lights;
        private ReflectionProbe[] probes;
        private bool checkLightSurfaces;
        private bool checkProbeSurfaces;

        private enum ShaderKind { Other, Lit, Error, WrongPipeline }

        private struct MaterialFacts
        {
            internal Shader Shader;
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
        }

        private NoEffect(Camera camera, List<Surface> surfaces, Dictionary<Shader, ShaderKind> shaders,
            Dictionary<Material, MaterialFacts> checkedMaterials)
        {
            this.camera = camera;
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

        internal static JArray Inspect(Camera camera, Renderer[] renderers)
        {
            using (ListPool<Surface>.Get(out var surfaces))
            using (DictionaryPool<Shader, ShaderKind>.Get(out var shaders))
            using (DictionaryPool<Material, MaterialFacts>.Get(out var checkedMaterials))
            {
                var check = new NoEffect(camera, surfaces, shaders, checkedMaterials);
                if (check.pipeline == PipelineKind.Universal)
                    check.CheckUniversal();
                else if (check.pipeline == PipelineKind.HighDefinition)
                    check.CheckHighDefinitionVolumes();

                if (check.pipeline == PipelineKind.BuiltIn || check.pipeline == PipelineKind.Universal)
                    check.CheckSkybox();

                if (!check.Full) check.FindSurfaceChecks();

                foreach (var renderer in renderers)
                {
                    if (check.Full) break;
                    check.CheckRenderer(renderer);
                }

                if (!check.Full && surfaces.Count != 0)
                {
                    if (check.checkLightSurfaces) check.CheckLights();
                    if (!check.Full && check.checkProbeSurfaces) check.CheckReflectionProbes();
                }

                return check.notes;
            }
        }

        private bool Full => notes.Count >= MaxNotes;

        private void Add(string sentence)
        {
            if (!Full) notes.Add(sentence);
        }

        private static string Name(Object item)
        {
            string name = item.name.Replace('\r', ' ').Replace('\n', ' ');
            return $"'{(name.Length <= 70 ? name : name.Substring(0, 67) + "...")}'";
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
                if (light.intensity == 0f || (light.type != LightType.Directional && light.range == 0f)
                    || light.shadows != LightShadows.None || IsBakedArea(light))
                {
                    checkLightSurfaces = true;
                    break;
                }
            }

            if (pipeline != PipelineKind.BuiltIn && pipeline != PipelineKind.Universal) return;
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
            if (!renderer.enabled || renderer.forceRenderingOff) return;
            var gameObject = renderer.gameObject;
            if (!gameObject.activeInHierarchy) return;
            var shadowMode = renderer.shadowCastingMode;
            int layer = 1 << gameObject.layer;
            if ((cameraMask & layer) == 0) return;

            var bounds = renderer.bounds;
            if (!Finite(bounds.min) || !Finite(bounds.max))
            {
                if (shadowMode != ShadowCastingMode.ShadowsOnly && Sees(renderer.transform.position))
                    Add($"Renderer {Name(renderer)} has NaN or infinite bounds and can be culled, so fix its mesh bounds or transform.");
                return;
            }

            Mesh mesh = null;
            MeshFilter filter = null;
            bool needsMesh = renderer is MeshRenderer || renderer is SkinnedMeshRenderer;
            if (renderer is SkinnedMeshRenderer skinned) mesh = skinned.sharedMesh;
            else if (renderer is MeshRenderer && renderer.TryGetComponent(out filter)) mesh = filter.sharedMesh;

            if (needsMesh && mesh == null)
            {
                if (shadowMode != ShadowCastingMode.ShadowsOnly && Sees(renderer.transform.position)
                    && (Application.isPlaying || !ScriptReferencesMesh(renderer, filter)))
                    Add($"Renderer {Name(renderer)} has no mesh to draw, so assign a mesh.");
                return;
            }

            if (!IntersectsFrustum(bounds)) return;
            int subMeshes = mesh != null ? mesh.subMeshCount : 0;
            if (mesh != null && subMeshes == 0) return;
            if (shadowMode == ShadowCastingMode.ShadowsOnly)
            {
                if (checkLightSurfaces)
                    surfaces.Add(new Surface { Bounds = bounds, Layer = layer,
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
            for (int slot = 0; slot < slots && !Full; slot++)
            {
                var material = slot < materials.Count ? materials[slot] : null;
                if (material == null)
                {
                    if (needsMesh)
                        Add($"Renderer {Name(renderer)} has no material in slot {slot}, so assign a material for that slot.");
                    continue;
                }

                if (!checkedMaterials.TryGetValue(material, out var facts))
                {
                    var shader = material.shader;
                    facts = new MaterialFacts { Shader = shader, Kind = Classify(shader) };
                    checkedMaterials.Add(material, facts);
                }

                if (facts.Kind == ShaderKind.Error || facts.Kind == ShaderKind.WrongPipeline)
                {
                    if (!facts.Diagnosed)
                    {
                        facts.Diagnosed = true;
                        checkedMaterials[material] = facts;
                        if (facts.Kind == ShaderKind.Error)
                            Add($"Material {Name(material)} on {Name(renderer)} uses an error shader, so assign a working shader.");
                        else
                            Add($"Material {Name(material)} on {Name(renderer)} uses {Name(facts.Shader)}, which targets a different render pipeline, so choose a shader for the active {(pipelineAsset == null ? "Built-in pipeline" : Name(pipelineAsset) + " pipeline")}.");
                    }
                    continue;
                }

                usableMaterial = true;
                if (facts.Kind != ShaderKind.Lit) continue;
                lit = true;
                if (pipeline == PipelineKind.HighDefinition) continue;
                // Only query blocks for materials whose overrides could affect a finding.
                if (!facts.Diagnosed || facts.Reflects)
                {
                    propertyBlock ??= renderer.HasPropertyBlock();
                    if (propertyBlock.Value) continue;
                }
                if (!facts.Diagnosed)
                {
                    CheckLitMaterial(material, renderer);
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
                surfaces.Add(new Surface
                {
                    Bounds = bounds, Layer = layer, Lit = lit,
                    RenderingLayers = useRenderingLayers ? renderer.renderingLayerMask : 0,
                    CastsShadows = shadowMode != ShadowCastingMode.Off, Reflects = reflects,
                    ProbePosition = anchor != null ? anchor.position : bounds.center,
                });
            }
        }

        private bool ScriptReferencesMesh(Renderer renderer, MeshFilter filter)
        {
            // In Edit Mode, an owner script can supply this mesh when the game starts.
            renderer.GetComponentsInParent(false, behaviours);
            foreach (var behaviour in behaviours)
            {
                if (behaviour == null || !behaviour.isActiveAndEnabled) continue;
                using (var serialized = new SerializedObject(behaviour))
                {
                    var property = serialized.GetIterator();
                    while (property.NextVisible(true))
                    {
                        if (property.propertyType != SerializedPropertyType.ObjectReference) continue;
                        var reference = property.objectReferenceValue;
                        if (reference == renderer || filter != null && reference == filter) return true;
                    }
                }
            }
            return false;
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
            else if ((pipeline == PipelineKind.BuiltIn && standard) || (pipeline == PipelineKind.Universal && urpLit)
                || (pipeline == PipelineKind.HighDefinition && shader.name == "HDRP/Lit"))
                kind = ShaderKind.Lit;
            else
                kind = ShaderKind.Other;
            shaders.Add(shader, kind);
            return kind;
        }

        private bool WrongPipeline(Shader shader, bool standard)
        {
            if (pipeline == PipelineKind.Custom) return false;
            if (standard) return pipeline != PipelineKind.BuiltIn;
            string expected = pipeline == PipelineKind.Universal ? "UniversalPipeline"
                : pipeline == PipelineKind.HighDefinition ? "HDRenderPipeline" : "";
            if (shader.subshaderCount == 0) return false;
            for (int i = 0; i < shader.subshaderCount; i++)
            {
                var tag = shader.FindSubshaderTagValue(i, PipelineTag);
                // An untagged pass can be compatible with more than one pipeline.
                if (tag == ShaderTagId.none || tag.name == expected) return false;
            }
            return true;
        }

        private void CheckLitMaterial(Material material, Renderer renderer)
        {
            string Prefix() => $"Material {Name(material)} on {Name(renderer)}";
            var shader = material.shader;
            if (material.HasColor("_EmissionColor") && KeywordOff(material, "_EMISSION"))
            {
                var emission = material.GetColor("_EmissionColor");
                if (emission.maxColorComponent > 0f)
                    Add($"{Prefix()} has an emission colour but _EMISSION is off, so enable _EMISSION.");
            }

            bool urp = pipeline == PipelineKind.Universal;
            foreach (string map in Maps)
            {
                if (Full) return;
                if (urp && map == "_MetallicGlossMap" && material.GetFloat("_WorkflowMode") < 0.5f) continue;
                string strength = map == "_BumpMap" ? "_BumpScale"
                    : map == "_OcclusionMap" ? "_OcclusionStrength"
                    : map == "_ParallaxMap" ? "_Parallax" : null;
                if (strength != null && material.HasFloat(strength) && material.GetFloat(strength) == 0f) continue;
                string keyword = MaterialOps.TextureKeyword(shader, map);
                if (keyword != null && material.HasTexture(map) && material.GetTexture(map) != null && KeywordOff(material, keyword))
                    Add($"{Prefix()} has {map} assigned but {keyword} is off, so enable {keyword}.");
            }

            string color = urp ? "_BaseColor" : "_Color";
            string surface = urp ? "_Surface" : "_Mode";
            if (material.HasColor(color) && material.HasFloat(surface) && material.GetFloat(surface) == 0f
                && !material.IsKeywordEnabled("_ALPHATEST_ON")
                && !material.IsKeywordEnabled("_SURFACE_TYPE_TRANSPARENT")
                && !material.IsKeywordEnabled("_ALPHABLEND_ON")
                && !material.IsKeywordEnabled("_ALPHAPREMULTIPLY_ON")
                && !(material.HasFloat("_AlphaClip") && material.GetFloat("_AlphaClip") > 0f)
                && material.GetColor(color).a < 1f)
                Add($"{Prefix()} has {color} alpha below 1 on an opaque surface, so use Transparent to show opacity.");
        }

        private static bool KeywordOff(Material material, string name)
        {
            var keyword = material.shader.keywordSpace.FindKeyword(name);
            return keyword.isValid && !material.IsKeywordEnabled(keyword)
                && (!keyword.isOverridable || !Shader.IsKeywordEnabled(name));
        }

        private bool Reflects(Material material)
        {
            string property = pipeline == PipelineKind.Universal ? "_EnvironmentReflections" : "_GlossyReflections";
            return material.HasFloat(property) && material.GetFloat(property) > 0f
                && !material.IsKeywordEnabled(pipeline == PipelineKind.Universal
                    ? "_ENVIRONMENTREFLECTIONS_OFF" : "_GLOSSYREFLECTIONS_OFF");
        }

        private void CheckSkybox()
        {
            if (camera.clearFlags != CameraClearFlags.Skybox || RenderSettings.skybox != null) return;
            var local = camera.GetComponent<Skybox>();
            if (local != null && local.enabled && local.material != null) return;
            Add($"Camera {Name(camera)} clears to Skybox but has no skybox material, so assign one in Lighting or on the camera.");
        }

        private void CheckUniversal()
        {
            var data = camera.GetComponent(CameraDataType);
            if (Member(data, "renderType")?.ToString() == "Overlay") return;
            var renderer = SelectedRenderer(data);
            bool stack = Member(data, "cameraStack") is IList cameras && cameras.Count != 0;
            bool postOff = !stack && (data == null || Member(data, "renderPostProcessing") is false);
            bool postDataMissing = !stack && renderer != null
                && TryMember(renderer, "postProcessData", out var postData) && (Object)postData == null;
            var trigger = Member(data, "volumeTrigger") as Transform;
            if (data == null || Member(data, "volumeLayerMask") is LayerMask)
            {
                int mask = Member(data, "volumeLayerMask") is LayerMask layers ? layers.value : 1;
                CheckVolumes(mask, trigger != null ? trigger.position : cameraPosition, postOff,
                    postDataMissing ? renderer : null);
            }

            if (renderer != null && Member(renderer, "rendererFeatures") is IEnumerable features)
            {
                foreach (var feature in features)
                {
                    if (Full) break;
                    if (feature is Object asset && asset != null && Member(feature, "isActive") is false)
                        Add($"Renderer feature {Name(asset)} on {Name(renderer)} is switched off, so enable it on that renderer asset for it to run.");
                }
            }
        }

        private Object SelectedRenderer(Component cameraData)
        {
            if (!(Member(pipelineAsset, "m_RendererDataList") is IList renderers)
                || !(Member(pipelineAsset, "m_DefaultRendererIndex") is int index)) return null;
            if (Member(cameraData, "m_RendererIndex") is int requested && requested >= 0
                && requested < renderers.Count && renderers[requested] is Object chosen && chosen != null) return chosen;
            return index >= 0 && index < renderers.Count ? renderers[index] as Object : null;
        }

        private void CheckHighDefinitionVolumes()
        {
            var data = camera.GetComponent("HDAdditionalCameraData");
            if (!(Member(data, "volumeLayerMask") is LayerMask layers)) return;
            var trigger = Member(data, "volumeAnchorOverride") as Transform;
            CheckVolumes(layers, trigger != null ? trigger.position : cameraPosition, false, null);
        }

        private void CheckVolumes(int mask, Vector3 trigger, bool postOff, Object missingPostData)
        {
            if (VolumeType == null) return;
            var colliders = new List<Collider>();
            bool reportedPost = false;
            foreach (var item in UnityFindObjectsCompat.FindAll(VolumeType))
            {
                if (Full) break;
                if (!(item is Behaviour volume) || !volume.isActiveAndEnabled
                    || !(Member(volume, "isGlobal") is bool global) || !(Member(volume, "weight") is float weight))
                    continue;

                bool onLayer = (mask & (1 << volume.gameObject.layer)) != 0;
                bool hasCollider = true;
                if (!global)
                {
                    if (Member(volume, "colliders") is IList runtimeColliders)
                    {
                        colliders.Clear();
                        foreach (var collider in runtimeColliders)
                            if (collider is Collider typed) colliders.Add(typed);
                    }
                    else
                        volume.GetComponents(colliders);

                    hasCollider = LocalVolumeReaches(colliders, trigger, out bool reaches);
                    Vector3 position = volume.transform.position;
                    if (hasCollider ? !reaches : !(Sees(position) || (position - trigger).sqrMagnitude < 1e-6f)) continue;
                }

                bool hasInstance = VolumeType.GetMethod("HasInstantiatedProfile")?.Invoke(volume, null) is true;
                var profile = Member(volume, hasInstance ? "profile" : "sharedProfile") as Object;
                bool active = false;
                bool overridden = false;
                bool postActive = false;
                if (profile != null && Member(profile, "components") is IEnumerable components)
                {
                    foreach (var component in components)
                    {
                        if (!(component is Object asset) || asset == null || !(Member(component, "active") is true)) continue;
                        active = true;
                        if (!HasOverride(component)) continue;
                        overridden = true;
                        if (PostProcessType != null && PostProcessType.IsInstanceOfType(component)
                            && IsPostProcessActive?.Invoke(component, null) is true) postActive = true;
                    }
                }

                if (!onLayer)
                {
                    if (hasCollider && weight > 0f && overridden)
                        Add($"Volume {Name(volume)} is on a layer camera {Name(camera)} does not read, so add that layer to its Volume Mask.");
                }
                else if (!hasCollider)
                {
                    if (weight > 0f && overridden)
                        Add($"Local volume {Name(volume)} has no enabled collider to define its area, so add one around the volume trigger.");
                }
                else if (profile == null)
                    Add($"Volume {Name(volume)} is enabled without a profile, so assign a Volume Profile to supply overrides.");
                else if (weight == 0f)
                    Add($"Volume {Name(volume)} has weight 0, so its profile is ignored, so raise its weight.");
                else if (!active)
                    Add($"Volume {Name(volume)} has no active override in {Name(profile)}, so activate the intended override.");
                else if (!overridden)
                    Add($"Volume {Name(volume)} has no checked override parameter in {Name(profile)}, so check the parameter you want to apply.");
                else if (!reportedPost && weight > 0f && postActive)
                {
                    if (postOff)
                        Add($"Volume {Name(volume)} has active post effects but camera {Name(camera)} has Post Processing off, so turn it on.");
                    if (missingPostData != null)
                        Add($"Volume {Name(volume)} has active post effects but renderer {Name(missingPostData)} has no Post-process Data, so assign it on the renderer asset.");
                    reportedPost = postOff || missingPostData != null;
                }
            }
        }

        private static bool LocalVolumeReaches(List<Collider> colliders, Vector3 trigger, out bool reaches)
        {
            reaches = false;
            bool enabled = false;
            foreach (var collider in colliders)
            {
                if (collider == null || !collider.enabled) continue;
                enabled = true;
                if (!(collider is BoxCollider || collider is SphereCollider || collider is CapsuleCollider
                    || collider is MeshCollider mesh && mesh.convex)) continue;
                if (collider.bounds.Contains(trigger) && (collider.ClosestPoint(trigger) - trigger).sqrMagnitude <= 1e-10f)
                {
                    reaches = true;
                    break;
                }
            }
            return enabled;
        }

        private static bool HasOverride(object component)
        {
            if (component.GetType().GetMethod("AnyPropertiesIsOverridden", Type.EmptyTypes)?.Invoke(component, null) is bool result)
                return result;
            if (Member(component, "parameters") is IEnumerable parameters)
            {
                foreach (var parameter in parameters)
                    if (Member(parameter, "overrideState") is true) return true;
            }
            return false;
        }

        private void CheckLights()
        {
            bool urp = pipeline == PipelineKind.Universal;
            bool builtIn = pipeline == PipelineKind.BuiltIn;
            bool mainShadowsOff = urp && Member(pipelineAsset, "supportsMainLightShadows") is false;
            bool additionalShadowsOff = urp && Member(pipelineAsset, "supportsAdditionalLightShadows") is false;
            float? distance = builtIn ? QualitySettings.shadowDistance : Member(pipelineAsset, "shadowDistance") as float?;
            var main = urp && mainShadowsOff ? MainDirectional(lights) : null;
            bool globallyOff = builtIn && QualitySettings.shadows == ShadowQuality.Disable;

            foreach (var light in lights)
            {
                if (Full) break;
                if (!light.isActiveAndEnabled) continue;
                bool directional = light.type == LightType.Directional;
                bool bakedArea = IsBakedArea(light);
                if (!directional && !bakedArea && light.type != LightType.Point && light.type != LightType.Spot) continue;
                var transform = light.transform;
                Vector3 origin = transform.position;
                bool zeroRange = !directional && light.range == 0f;
                if (zeroRange && !Sees(origin)) continue;
                bool reaches = false;
                bool hasCaster = false;
                bool casterNear = false;
                uint lightLayers = useRenderingLayers ? RenderingLayers(light) : uint.MaxValue;
                foreach (var surface in surfaces)
                {
                    if ((light.cullingMask & surface.Layer) == 0
                        || (useRenderingLayers && (lightLayers & surface.RenderingLayers) == 0)) continue;
                    if (!directional && !zeroRange && !LightReaches(light, origin, transform.forward, surface.Bounds)) continue;
                    reaches |= surface.Lit;
                    if (light.shadows == LightShadows.None || !surface.CastsShadows) continue;
                    hasCaster = true;
                    if (!distance.HasValue || NearShadowDistance(surface.Bounds, distance.Value)) casterNear = true;
                }

                if (!reaches) continue;
                if (light.intensity == 0f)
                    Add($"Light {Name(light)} has intensity 0 and emits no light, so raise its intensity.");
                else if (zeroRange)
                    Add($"Light {Name(light)} has range 0 and reaches no surface, so raise its range.");
                // Point, spot and directional lights can be previewed in the Editor without a bake.
                else if (bakedArea && !light.bakingOutput.isBaked)
                    Add($"Baked area light {Name(light)} has no baked data, so bake lighting or use a realtime point light.");
                else if (light.lightmapBakeType != LightmapBakeType.Baked && light.shadows != LightShadows.None && hasCaster)
                {
                    if (globallyOff)
                        Add($"Light {Name(light)} requests shadows but Quality has shadows disabled, so enable them in Quality Settings.");
                    else if ((mainShadowsOff && main == light) || (additionalShadowsOff && !directional))
                        Add($"Light {Name(light)} requests shadows but {Name(pipelineAsset)} disables its shadow type, so enable {(directional ? "Main" : "Additional")} Light Shadows.");
                    else if (!casterNear && distance.HasValue && (builtIn || urp))
                        Add($"Light {Name(light)} has its in-view shadow casters beyond Shadow Distance, so raise Shadow Distance or move closer.");
                }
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

        private static bool LightReaches(Light light, Vector3 origin, Vector3 forward, Bounds bounds)
        {
            if (bounds.SqrDistance(origin) >= light.range * light.range) return false;
            if (light.type != LightType.Spot) return true;
            var offset = bounds.center - origin;
            return offset.sqrMagnitude < light.range * light.range
                && Vector3.Dot(forward, offset.normalized) >= Mathf.Cos(light.spotAngle * Mathf.Deg2Rad * 0.5f);
        }

        private bool NearShadowDistance(Bounds bounds, float distance)
        {
            float nearDepth = Vector3.Dot(bounds.center - cameraPosition, cameraForward)
                - Vector3.Dot(bounds.extents, new Vector3(Mathf.Abs(cameraForward.x), Mathf.Abs(cameraForward.y), Mathf.Abs(cameraForward.z)));
            return nearDepth <= distance;
        }

        private static bool MissingProbeBake(ReflectionProbe probe) =>
            probe.isActiveAndEnabled && probe.mode == ReflectionProbeMode.Baked && probe.bakedTexture == null;

        private void CheckReflectionProbes()
        {
            foreach (var probe in probes)
            {
                if (Full) break;
                if (!MissingProbeBake(probe)) continue;
                var bounds = probe.bounds;
                foreach (var surface in surfaces)
                {
                    if (!surface.Reflects || !bounds.Contains(surface.ProbePosition)) continue;
                    Add($"Reflection probe {Name(probe)} is Baked without a cubemap for reflective objects in view, so bake the probe.");
                    break;
                }
            }
        }

        private static object Member(object target, string name) => TryMember(target, name, out var value) ? value : null;

        private static bool TryMember(object target, string name, out object value)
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
