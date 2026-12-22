"""play_capture: render the game camera as one inline image."""
from typing import Annotated, Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools._playtest_common import GROUP, error, is_int, send, shape_image_result

MIN_SIZE = 16
MAX_SIZE = 1280
FORMATS = ("jpeg", "png")


@mcp_for_unity_tool(
    group=GROUP,
    description=(
        "Render the open scene through a game camera in edit mode or play mode. Returns one downscaled preview "
        "image (longest side <= max_size, default 640, up to 1280; small UI text may be unreadable) plus data {frame, path (full-resolution PNG under "
        "Library/GamachineCaptures/; open it to read small UI text), width, height, full_width, full_height, camera, paused, "
        "play_mode, render_ms, mime}. Flat images include blank and blank_reason. "
        "Failures: {success: false, error}."
    ),
    annotations=ToolAnnotations(title="Play Capture", destructiveHint=False),
)
async def play_capture(
    ctx: Context,
    max_size: Annotated[int, "longest side of the returned image, px, 16..1280"] = 640,
    format: Literal["jpeg", "png"] = "jpeg",
    camera: Annotated[str | None, "camera name; default main camera"] = None,
) -> dict[str, Any] | ToolResult:
    if not is_int(max_size) or not MIN_SIZE <= max_size <= MAX_SIZE:
        return error(f"max_size must be an integer in {MIN_SIZE}..{MAX_SIZE}, got {max_size!r}.")
    fmt = (format or "").lower()
    if fmt not in FORMATS:
        return error(f"format must be one of {', '.join(FORMATS)}, got {format!r}.")
    params: dict[str, Any] = {"max_size": max_size, "format": fmt}
    if camera is not None:
        if not isinstance(camera, str) or not camera.strip():
            return error("camera must be a non-empty camera name.")
        params["camera"] = camera.strip()
    return shape_image_result(await send(ctx, "play_capture", params))
