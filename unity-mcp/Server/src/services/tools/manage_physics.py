from typing import Annotated, Any, Literal, Optional, get_args

from fastmcp import Context
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from transport.unity_transport import send_with_unity_instance
from transport.legacy.unity_connection import async_send_command_with_retry

PhysicsAction = Literal[
    "ping",
    "get_settings",
    "set_settings",
    "get_collision_matrix",
    "set_collision_matrix",
    "create_physics_material",
    "configure_physics_material",
    "assign_physics_material",
    "add_joint",
    "configure_joint",
    "remove_joint",
    "raycast",
    "raycast_all",
    "linecast",
    "shapecast",
    "overlap",
    "validate",
    "simulate_step",
    "apply_force",
    "get_rigidbody",
    "configure_rigidbody",
]

ALL_ACTIONS: list[str] = list(get_args(PhysicsAction))


@mcp_for_unity_tool(
    group="core",
    description=(
        "Manage Unity physics settings, collisions, materials, joints, queries and simulation.\n"
        "Vectors: [x,y,z] in 3D, [x,y] in 2D unless specified."
    ),
    annotations=ToolAnnotations(title="Manage Physics", destructiveHint=True),
)
async def manage_physics(
    ctx: Context,
    action: Annotated[PhysicsAction, ""],
    dimension: Annotated[
        Optional[str],
        "3d (default) or 2d. validate defaults to both. Force and Rigidbody actions auto-detect.",
    ] = None,
    settings: Annotated[Optional[dict[str, Any]], ""] = None,
    layer_a: Annotated[Optional[str], "Layer name or index."] = None,
    layer_b: Annotated[Optional[str], "Layer name or index."] = None,
    collide: Annotated[Optional[bool], "Default true."] = None,
    name: Annotated[Optional[str], ""] = None,
    path: Annotated[Optional[str], "Folder on create, asset on configure."] = None,
    dynamic_friction: Annotated[Optional[float], "3D, 0–1."] = None,
    static_friction: Annotated[Optional[float], "3D, 0–1."] = None,
    bounciness: Annotated[Optional[float], "0–1."] = None,
    friction: Annotated[Optional[float], "2D material friction."] = None,
    friction_combine: Annotated[Optional[str], "Average, Minimum, Multiply or Maximum."] = None,
    bounce_combine: Annotated[Optional[str], "Same modes as friction_combine."] = None,
    material_path: Annotated[Optional[str], "Asset path for assignment."] = None,
    target: Annotated[Optional[str], "GameObject name or instance ID."] = None,
    collider_type: Annotated[Optional[str], "Collider class to assign to."] = None,
    search_method: Annotated[Optional[str], "Target lookup method."] = None,
    joint_type: Annotated[
        Optional[str],
        "3D: fixed, hinge, spring, character, configurable. 2D: distance, fixed, friction, hinge, "
        "relative, slider, spring, target, wheel.",
    ] = None,
    connected_body: Annotated[Optional[str], "Joint body target."] = None,
    motor: Annotated[Optional[dict[str, Any]], "{targetVelocity, force, freeSpin}."] = None,
    limits: Annotated[Optional[dict[str, Any]], "{min, max, bounciness}."] = None,
    spring: Annotated[Optional[dict[str, Any]], "{spring, damper, targetPosition}."] = None,
    drive: Annotated[Optional[dict[str, Any]], "For ConfigurableJoint."] = None,
    properties: Annotated[Optional[dict[str, Any]], "Joint, material or Rigidbody fields."] = None,
    origin: Annotated[Optional[list[float]], "Ray/shape cast origin."] = None,
    direction: Annotated[Optional[list[float]], "Ray/shape cast direction."] = None,
    max_distance: Annotated[Optional[float], "Default unlimited."] = None,
    layer_mask: Annotated[Optional[str], "Layer name or integer mask as text."] = None,
    query_trigger_interaction: Annotated[Optional[str], "3D: UseGlobal, Ignore or Collide."] = None,
    shape: Annotated[Optional[str], "Overlap/shapecast: sphere (3D), circle (2D), box, capsule."] = None,
    position: Annotated[Optional[list[float]], "Overlap center or applied force point."] = None,
    size: Annotated[
        Optional[Any],
        "Sphere/circle and 3D capsule cast: radius. Box: 3D half-extents or 2D [width,height]. "
        "Capsule overlap: {radius,height,direction} in 3D. 2D capsule: {width,height,direction}.",
    ] = None,
    start: Annotated[Optional[list[float]], "Linecast."] = None,
    end: Annotated[Optional[list[float]], "Linecast."] = None,
    point1: Annotated[Optional[list[float]], "3D capsule cast endpoint."] = None,
    point2: Annotated[Optional[list[float]], "Other 3D capsule cast endpoint."] = None,
    height: Annotated[Optional[float], "3D capsule cast without endpoints, default 2."] = None,
    capsule_direction: Annotated[Optional[int], "3D capsule axis: 0=X, 1=Y (default), 2=Z."] = None,
    angle: Annotated[Optional[float], "2D cast rotation in degrees."] = None,
    force: Annotated[Optional[list[float]], "For apply_force."] = None,
    force_mode: Annotated[
        Optional[str],
        "Force or Impulse. 3D also Acceleration or VelocityChange.",
    ] = None,
    force_type: Annotated[Optional[str], "normal (default) or explosion (3D only)."] = None,
    torque: Annotated[Optional[list[float]], "In 2D use [z]."] = None,
    explosion_position: Annotated[Optional[list[float]], "Center [x,y,z]."] = None,
    explosion_radius: Annotated[Optional[float], ""] = None,
    explosion_force: Annotated[Optional[float], ""] = None,
    upwards_modifier: Annotated[Optional[float], "For explosions."] = None,
    steps: Annotated[Optional[int], "1–100, default 1."] = None,
    step_size: Annotated[Optional[float], "Seconds, default fixedDeltaTime."] = None,
    page_size: Annotated[Optional[int], "validate, default 50."] = None,
    cursor: Annotated[Optional[int], "validate offset."] = None,
    component_index: Annotated[Optional[int], "Zero-based within component type, default first."] = None,
) -> dict[str, Any]:
    """Manage 3D and 2D physics: settings, collision matrix, materials, joints, queries, validation, simulation."""

    action_lower = action.lower()
    if action_lower not in ALL_ACTIONS:
        return {
            "success": False,
            "message": f"Unknown action '{action}'. Valid: {', '.join(ALL_ACTIONS)}",
        }

    unity_instance = await get_unity_instance_from_context(ctx)

    params_dict: dict[str, Any] = {"action": action_lower}

    param_map = {
        "dimension": dimension,
        "settings": settings,
        "layer_a": layer_a,
        "layer_b": layer_b,
        "collide": collide,
        "name": name,
        "path": path,
        "dynamic_friction": dynamic_friction,
        "static_friction": static_friction,
        "bounciness": bounciness,
        "friction": friction,
        "friction_combine": friction_combine,
        "bounce_combine": bounce_combine,
        "material_path": material_path,
        "target": target,
        "collider_type": collider_type,
        "search_method": search_method,
        "joint_type": joint_type,
        "connected_body": connected_body,
        "motor": motor,
        "limits": limits,
        "spring": spring,
        "drive": drive,
        "properties": properties,
        "origin": origin,
        "direction": direction,
        "max_distance": max_distance,
        "layer_mask": layer_mask,
        "query_trigger_interaction": query_trigger_interaction,
        "shape": shape,
        "position": position,
        "size": size,
        "start": start,
        "end": end,
        "point1": point1,
        "point2": point2,
        "height": height,
        "capsule_direction": capsule_direction,
        "angle": angle,
        "force": force,
        "force_mode": force_mode,
        "force_type": force_type,
        "torque": torque,
        "explosion_position": explosion_position,
        "explosion_radius": explosion_radius,
        "explosion_force": explosion_force,
        "upwards_modifier": upwards_modifier,
        "steps": steps,
        "step_size": step_size,
        "page_size": page_size,
        "cursor": cursor,
    }
    if component_index is not None:
        params_dict["componentIndex"] = component_index
    for key, val in param_map.items():
        if val is not None:
            params_dict[key] = val

    result = await send_with_unity_instance(
        async_send_command_with_retry, unity_instance, "manage_physics", params_dict
    )
    return result if isinstance(result, dict) else {"success": False, "message": str(result)}
