"""play_capture: render one game camera or a numbered sheet of views."""
import math
from typing import Annotated, Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools._playtest_common import GROUP, MAX_SIZE, MIN_SIZE, error, is_int, is_number, send, shape_image_result

FORMATS = ("jpeg", "png")
MAX_VIEWS = 12
VIEW_FORMS = "{camera}, {eye, look, fov?}, {eye, yaw, pitch}, or {random, seed?}"


def _finite(value: Any) -> bool:
    return is_number(value) and -3.4028234e38 <= value <= 3.4028234e38 and math.isfinite(value)


def _point(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(_finite(item) for item in value)


def _validate_views(views: list[dict[str, Any]]) -> str | None:
    if not isinstance(views, list) or not 1 <= len(views) <= MAX_VIEWS:
        return "views must be a list of 1 to 12 view objects."
    total = 0
    for index, view in enumerate(views, 1):
        keys = set(view) if isinstance(view, dict) else set()
        prefix = f"views[{index}]"
        count = 1
        if keys == {"camera"}:
            if not isinstance(view["camera"], str) or not view["camera"].strip():
                return f"{prefix}: camera must be a non-empty name."
        elif keys in ({"eye", "look"}, {"eye", "look", "fov"}):
            if not _point(view["eye"]) or not _point(view["look"]) or view["eye"] == view["look"]:
                return f"{prefix}: eye and look must be distinct finite [x,y,z] points."
            if "fov" in view and (not _finite(view["fov"]) or not 0 < view["fov"] < 180):
                return f"{prefix}: fov must be greater than 0 and less than 180."
        elif keys == {"eye", "yaw", "pitch"}:
            if not _point(view["eye"]) or not _finite(view["yaw"]) or not _finite(view["pitch"]):
                return f"{prefix}: eye must be a finite [x,y,z] point, and yaw and pitch must be finite numbers."
        elif keys in ({"random"}, {"random", "seed"}):
            count = view["random"]
            if not is_int(count) or not 1 <= count <= MAX_VIEWS:
                return f"{prefix}: random must be an integer in 1..12."
            seed = view.get("seed", 1)
            if not is_int(seed) or not -(2**31) <= seed < 2**31:
                return f"{prefix}: seed must be a signed 32-bit integer."
        else:
            return f"{prefix}: expected one of {VIEW_FORMS}."
        total += count
    if total > MAX_VIEWS:
        return "views must ask for at most 12 pictures after expanding random entries."
    return None


@mcp_for_unity_tool(
    group=GROUP,
    description=(
        "Render the open scene through a game camera in edit mode or play mode. Returns one downscaled preview "
        "image (longest side <= max_size, default 640, up to 1280; small UI text may be unreadable) plus data {frame, path (full-resolution PNG under "
        "Library/GamachineCaptures/; open it to read small UI text), width, height, full_width, full_height, camera, paused, "
        "play_mode, render_ms, mime}. Flat images include blank and blank_reason. "
        "Failures: {success: false, error}. "
        "Use views instead of camera for a numbered sheet (default 1280 px). Ask for {camera}, {eye, look, fov?}, "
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
    views: Annotated[list[dict[str, Any]] | None, "1 to 12 views; a random entry counts as its requested number"] = None,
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
        issue = _validate_views(views)
        if issue:
            return error(issue)
        params["views"] = views

    response = await send(ctx, "play_capture", params)
    if views is not None and response.get("success"):
        data = response.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("views"), list):
            return error("This Unity package did not return views. Update the MCP for Unity package and try again.")
    return shape_image_result(response)
