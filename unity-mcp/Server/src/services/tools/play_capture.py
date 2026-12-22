"""play_capture: render one game camera or a numbered sheet of views."""
from typing import Annotated, Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools._playtest_common import GROUP, MAX_SIZE, MIN_SIZE, error, is_int, send, shape_image_result, validate_views

FORMATS = ("jpeg", "png")


@mcp_for_unity_tool(
    group=GROUP,
    description=(
        "Render the open scene through a game camera in edit mode or play mode. Returns one downscaled preview "
        "image (longest side <= max_size, default 640, up to 1280; small UI text may be unreadable) plus data {frame, path (full-resolution PNG under "
        "Library/GamachineCaptures/; open it to read small UI text), width, height, full_width, full_height, camera, paused, "
        "play_mode, render_ms, mime}. Flat images include blank and blank_reason. "
        "no_effect lists settings ignored in the picture. "
        "Failures: {success: false, error}. "
        "Use views instead of camera for a numbered sheet (default 1280 px). Ask for a camera name, {camera}, {eye, look, fov?}, "
        "{eye, yaw, pitch}, or {random, seed?} for reachable places. Up to 12 pictures, counting each random pick. "
        "Each view has a full-resolution PNG path or an error."
    ),
    annotations=ToolAnnotations(title="Play Capture", destructiveHint=False),
)
async def play_capture(
    ctx: Context,
    max_size: Annotated[int | None, "longest side of the returned image, px, 16..1280"] = None,
    format: Literal["jpeg", "png"] = "jpeg",
    camera: Annotated[str | None, "camera name; default main camera"] = None,
    views: Annotated[list[str | dict[str, Any]] | None, "1 to 12 views; a random entry counts as its requested number"] = None,
) -> dict[str, Any] | ToolResult:
    if max_size is None:
        max_size = MAX_SIZE if views is not None else 640
    if not is_int(max_size) or not MIN_SIZE <= max_size <= MAX_SIZE:
        return error(f"max_size must be an integer in {MIN_SIZE}..{MAX_SIZE}, got {max_size!r}.")
    fmt = (format or "").lower()
    if fmt not in FORMATS:
        return error(f"format must be one of {', '.join(FORMATS)}, got {format!r}.")
    params: dict[str, Any] = {"max_size": max_size, "format": fmt}
    if camera is not None:
        if not isinstance(camera, str) or not camera.strip():
            return error("camera must be a non-empty camera name.")
        if views is not None:
            return error("Use either camera or views.")
        params["camera"] = camera.strip()
    if views is not None:
        issue = validate_views(views)
        if issue:
            return error(issue)
        params["views"] = views

    response = await send(ctx, "play_capture", params)
    if views is not None and response.get("success"):
        data = response.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("views"), list):
            return error("This Unity package did not return views. Update the MCP for Unity package and try again.")
    return shape_image_result(response)
