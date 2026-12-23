from typing import Annotated, Any, Optional

from fastmcp import Context
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from transport.unity_transport import send_with_unity_instance
from transport.legacy.unity_connection import async_send_command_with_retry

VOLUME_ACTIONS = [
    "volume_create", "volume_add_effect", "volume_set_effect",
    "volume_remove_effect", "volume_get_info", "volume_set_properties",
    "volume_list_effects", "volume_create_profile",
]

BAKE_ACTIONS = [
    "bake_start", "bake_cancel", "bake_status", "bake_clear",
    "bake_reflection_probe", "bake_get_settings", "bake_set_settings",
    "bake_create_light_probe_group", "bake_create_reflection_probe",
    "bake_set_probe_positions",
]

STATS_ACTIONS = [
    "stats_get", "stats_list_counters", "stats_set_scene_debug", "stats_get_memory",
]

PIPELINE_ACTIONS = [
    "pipeline_get_info", "pipeline_set_quality",
    "pipeline_get_settings", "pipeline_set_settings",
]

FEATURE_ACTIONS = [
    "feature_list", "feature_add", "feature_remove",
    "feature_configure", "feature_toggle", "feature_reorder",
]

SKYBOX_ACTIONS = [
    "skybox_get", "skybox_set_material", "skybox_set_properties",
    "skybox_set_ambient", "skybox_set_fog", "skybox_set_reflection",
    "skybox_set_sun",
]

ALL_ACTIONS = (
    ["ping"] + VOLUME_ACTIONS + BAKE_ACTIONS + STATS_ACTIONS
    + PIPELINE_ACTIONS + FEATURE_ACTIONS + SKYBOX_ACTIONS
)


@mcp_for_unity_tool(
    group="core",
    description=(
        "Manage volumes, light baking, rendering stats, pipeline settings, renderer features and "
        "skybox lighting.\n"
        "ping reports pipeline support. Volumes need URP/HDRP, features need URP, and baking runs "
        "in Edit mode."
    ),
    annotations=ToolAnnotations(title="Manage Graphics", destructiveHint=True),
)
async def manage_graphics(
    ctx: Context,
    action: Annotated[str, "One of: " + ", ".join(ALL_ACTIONS)],
    target: Annotated[
        Optional[str],
        "GameObject name or instance ID. Volume operations can use the first Volume by default.",
    ] = None,
    effect: Annotated[Optional[str], "Type from volume_list_effects."] = None,
    parameters: Annotated[
        Optional[dict[str, Any]],
        "Effect overrides or skybox material properties.",
    ] = None,
    properties: Annotated[
        Optional[dict[str, Any]],
        "Volume, feature or skybox properties (e.g. tint, exposure, rotation).",
    ] = None,
    settings: Annotated[
        Optional[dict[str, Any]],
        "Bake/pipeline settings or feature_configure properties.",
    ] = None,
    name: Annotated[Optional[str], "New object name or feature selector."] = None,
    is_global: Annotated[Optional[bool], "Default true on creation."] = None,
    weight: Annotated[Optional[float], "Volume weight, 0–1."] = None,
    priority: Annotated[Optional[float], "Volume priority."] = None,
    profile_path: Annotated[Optional[str], "VolumeProfile asset."] = None,
    effects: Annotated[Optional[list[dict[str, Any]]], "volume_create: [{type, parameters}]."] = None,
    path: Annotated[
        Optional[str],
        "Asset path for volume_create_profile, skybox material or reflection cubemap.",
    ] = None,
    level: Annotated[Optional[str], "Quality name or index."] = None,
    position: Annotated[Optional[list[float]], "Probe position [x,y,z]."] = None,
    grid_size: Annotated[Optional[list[int]], "Light probe counts [x,y,z]."] = None,
    spacing: Annotated[Optional[float], "Light probe spacing."] = None,
    size: Annotated[Optional[list[float]], "Reflection probe size [x,y,z]."] = None,
    resolution: Annotated[Optional[int], "Reflection resolution in pixels."] = None,
    mode: Annotated[Optional[str], "Probe mode (default Baked) or scene debug mode."] = None,
    hdr: Annotated[Optional[bool], "For reflection probes."] = None,
    box_projection: Annotated[Optional[bool], "For reflection probes."] = None,
    positions: Annotated[Optional[list[list[float]]], "Light probe positions [x,y,z]."] = None,
    index: Annotated[Optional[int], "Feature selector, or use name."] = None,
    active: Annotated[Optional[bool], "feature_toggle defaults to false."] = None,
    order: Annotated[Optional[list[int]], "Each feature index once."] = None,
    # bake_start
    async_bake: Annotated[Optional[bool], "bake_start defaults to true."] = None,
    # feature_add
    feature_type: Annotated[Optional[str], "Required for feature_add."] = None,
    material: Annotated[Optional[str], "Feature or skybox material asset path."] = None,
    # skybox / environment
    color: Annotated[Optional[list[float]], "Ambient or fog [r,g,b,a]."] = None,
    intensity: Annotated[Optional[float], "Ambient or reflection."] = None,
    ambient_mode: Annotated[Optional[str], "Skybox, Trilight, Flat or Custom."] = None,
    equator_color: Annotated[Optional[list[float]], "Trilight [r,g,b,a]."] = None,
    ground_color: Annotated[Optional[list[float]], "Trilight [r,g,b,a]."] = None,
    fog_enabled: Annotated[Optional[bool], ""] = None,
    fog_mode: Annotated[Optional[str], "Linear, Exponential or ExponentialSquared."] = None,
    fog_color: Annotated[Optional[list[float]], "[r,g,b,a]."] = None,
    fog_density: Annotated[Optional[float], "Exponential modes."] = None,
    fog_start: Annotated[Optional[float], "Linear start distance."] = None,
    fog_end: Annotated[Optional[float], "Linear end distance."] = None,
    bounces: Annotated[Optional[int], "Reflection bounces."] = None,
    reflection_mode: Annotated[Optional[str], "Skybox or Custom."] = None,
) -> dict[str, Any]:
    action_lower = action.lower()
    if action_lower not in ALL_ACTIONS:
        return {
            "success": False,
            "message": f"Unknown action '{action}'. Valid actions: {', '.join(ALL_ACTIONS)}",
        }

    unity_instance = await get_unity_instance_from_context(ctx)

    params_dict: dict[str, Any] = {"action": action_lower}

    # Map all non-None params
    param_map = {
        "target": target, "effect": effect, "parameters": parameters,
        "properties": properties, "settings": settings, "name": name,
        "is_global": is_global, "weight": weight, "priority": priority,
        "profile_path": profile_path, "effects": effects, "path": path,
        "level": level, "position": position, "grid_size": grid_size,
        "spacing": spacing, "size": size, "resolution": resolution,
        "mode": mode, "hdr": hdr, "box_projection": box_projection,
        "positions": positions, "index": index, "active": active,
        "order": order, "async": async_bake, "type": feature_type,
        "material": material, "color": color, "intensity": intensity,
        "ambient_mode": ambient_mode, "equator_color": equator_color,
        "ground_color": ground_color, "fog_enabled": fog_enabled,
        "fog_mode": fog_mode, "fog_color": fog_color,
        "fog_density": fog_density, "fog_start": fog_start,
        "fog_end": fog_end, "bounces": bounces,
        "reflection_mode": reflection_mode,
    }
    for key, val in param_map.items():
        if val is not None:
            params_dict[key] = val

    result = await send_with_unity_instance(
        async_send_command_with_retry, unity_instance, "manage_graphics", params_dict
    )
    return result if isinstance(result, dict) else {"success": False, "message": str(result)}
