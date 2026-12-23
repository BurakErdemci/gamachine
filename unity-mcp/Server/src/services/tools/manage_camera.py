from typing import Annotated, Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from services.tools.utils import build_screenshot_params, extract_screenshot_images
from transport.unity_transport import send_with_unity_instance
from transport.legacy.unity_connection import async_send_command_with_retry

# All possible actions grouped by category
SETUP_ACTIONS = ["ping", "ensure_brain", "get_brain_status"]

CREATION_ACTIONS = ["create_camera"]

CONFIGURATION_ACTIONS = [
    "set_target", "set_priority", "set_lens",
    "set_body", "set_aim", "set_noise",
]

EXTENSION_ACTIONS = ["add_extension", "remove_extension"]

CONTROL_ACTIONS = [
    "set_blend", "force_camera", "release_override", "list_cameras",
]

CAPTURE_ACTIONS = ["screenshot", "screenshot_multiview"]

ALL_ACTIONS = SETUP_ACTIONS + CREATION_ACTIONS + CONFIGURATION_ACTIONS + EXTENSION_ACTIONS + CONTROL_ACTIONS + CAPTURE_ACTIONS


@mcp_for_unity_tool(
    group="core",
    description=(
        "Create and configure Unity and Cinemachine cameras.\n"
        "ping reports Cinemachine availability. create_camera falls back to a basic Camera.\n"
        "Use play_capture for pictures. Legacy screenshot remains available, and "
        "screenshot_multiview forces surround and inline PNG."
    ),
    annotations=ToolAnnotations(
        title="Manage Camera",
        destructiveHint=True,
    ),
)
async def manage_camera(
    ctx: Context,
    action: Annotated[str, "One of: " + ", ".join(ALL_ACTIONS)],
    target: Annotated[str | None, "Camera name, hierarchy path or instance ID."] = None,
    search_method: Annotated[
        Literal["by_id", "by_name", "by_path"] | None,
        "Target lookup defaults to by_name.",
    ] = None,
    properties: Annotated[
        dict[str, Any] | str | None,
        "ensure_brain: camera defaults to main.\n"
        "create_camera: name, preset (Cinemachine default follow).\n"
        "set_target: follow or lookAt. set_priority: priority (basic Camera depth).\n"
        "set_lens: fieldOfView, nearClipPlane, farClipPlane, orthographicSize, dutch.\n"
        "set_body/set_aim: bodyType/aimType to swap, plus component properties.\n"
        "set_noise: amplitudeGain, frequencyGain.\n"
        "add_extension/remove_extension: extensionType (e.g. CinemachineConfiner2D).\n"
        "set_blend: style (e.g. Cut, EaseInOut, Linear), duration in seconds.",
    ] = None,
    # --- screenshot params ---
    screenshot_file_name: Annotated[str | None, "Default: timestamp."] = None,
    screenshot_super_size: Annotated[int | str | None, "Integer scale multiplier ≥1, default 1."] = None,
    camera: Annotated[
        str | None,
        "Camera name, path or ID. Standard game capture includes Screen Space - Overlay UI when "
        "omitted. Direct rendering excludes it.",
    ] = None,
    include_image: Annotated[
        bool | str | None,
        "Inline PNG, default false for a standard screenshot.",
    ] = None,
    max_resolution: Annotated[
        int | str | None,
        "Inline longest edge in pixels, default 640 (batch tiles: 480).",
    ] = None,
    capture_source: Annotated[
        Literal["game_view", "scene_view"] | None,
        "Default game_view. scene_view uses the active Scene View.",
    ] = None,
    batch: Annotated[str | None, "surround (6 angles) or orbit (configurable grid)."] = None,
    view_target: Annotated[
        str | int | list[float] | None,
        "GameObject name/path/ID or [x,y,z]. Aims game camera or frames Scene View.",
    ] = None,
    view_position: Annotated[list[float] | str | None, "World [x,y,z] for positioned capture."] = None,
    view_rotation: Annotated[
        list[float] | str | None,
        "Euler [x,y,z] in degrees, takes precedence over view_target.",
    ] = None,
    orbit_angles: Annotated[int | str | None, "Orbit azimuth samples, default 8, max 36."] = None,
    orbit_elevations: Annotated[
        list[float] | str | None,
        "Orbit elevations in degrees, default [0,30,-15].",
    ] = None,
    orbit_distance: Annotated[float | str | None, "Orbit radius, default auto."] = None,
    orbit_fov: Annotated[float | str | None, "Orbit FOV in degrees, default 60."] = None,
    output_folder: Annotated[
        str | None,
        "Project-relative or absolute inside project. Defaults to Editor preference, then "
        "Assets/Screenshots.",
    ] = None,
) -> dict[str, Any] | ToolResult:
    """Unified camera management tool (Unity Camera + Cinemachine)."""

    action_normalized = action.lower()

    if action_normalized not in ALL_ACTIONS:
        categories = {
            "Setup": SETUP_ACTIONS,
            "Creation": CREATION_ACTIONS,
            "Configuration": CONFIGURATION_ACTIONS,
            "Extensions": EXTENSION_ACTIONS,
            "Control": CONTROL_ACTIONS,
            "Capture": CAPTURE_ACTIONS,
        }
        category_list = "; ".join(
            f"{cat}: {', '.join(actions)}" for cat, actions in categories.items()
        )
        return {
            "success": False,
            "message": (
                f"Unknown action '{action}'. Available actions by category — {category_list}. "
                "Run with action='ping' to check Cinemachine availability."
            ),
        }

    unity_instance = await get_unity_instance_from_context(ctx)

    params_dict: dict[str, Any] = {"action": action_normalized}
    if properties is not None:
        params_dict["properties"] = properties
    if target is not None:
        params_dict["target"] = target
    if search_method is not None:
        params_dict["searchMethod"] = search_method

    # Screenshot params — only relevant for screenshot/screenshot_multiview actions
    if action_normalized in CAPTURE_ACTIONS:
        err = build_screenshot_params(
            params_dict,
            screenshot_file_name=screenshot_file_name,
            screenshot_super_size=screenshot_super_size,
            camera=camera,
            include_image=include_image,
            max_resolution=max_resolution,
            capture_source=capture_source,
            batch=batch,
            view_target=view_target,
            orbit_angles=orbit_angles,
            orbit_elevations=orbit_elevations,
            orbit_distance=orbit_distance,
            orbit_fov=orbit_fov,
            view_position=view_position,
            view_rotation=view_rotation,
            output_folder=output_folder,
        )
        if err is not None:
            return err

    result = await send_with_unity_instance(
        async_send_command_with_retry,
        unity_instance,
        "manage_camera",
        params_dict,
    )

    if not isinstance(result, dict):
        return {"success": False, "message": str(result)}

    # For capture actions, check for inline images to return as ImageContent
    if action_normalized in CAPTURE_ACTIONS:
        image_result = extract_screenshot_images(result)
        if image_result is not None:
            return image_result

    return result
