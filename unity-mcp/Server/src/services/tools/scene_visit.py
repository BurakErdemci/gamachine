"""Edit one scene atomically in Unity's shared editor."""
from typing import Annotated, Any, Literal
import re
import uuid

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.registry.tool_actions import SceneVisitBadStep, validate_scene_visit_step_tools
from services.tools._playtest_common import is_transport_failure, send_or_transport_failure
from services.tools.utils import extract_screenshot_images

_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def _scene_path(path: str | None) -> str:
    if isinstance(path, str):
        path = path.replace(chr(92), "/")
        if (path[:7].casefold() == "assets/" and path.lower().endswith(".unity")
                and not any(part in ("", ".", "..") for part in path.split("/"))
                and ":" not in path and chr(0) not in path):
            return "Assets/" + path[7:]
    raise ValueError("Use a project-relative scene path such as Assets/Scenes/Main.unity.")


def _bad_step_reply(error: SceneVisitBadStep, request_id: str | None) -> dict[str, Any]:
    return {
        "success": False,
        "error": str(error),
        "data": {"kind": "bad_step", "index": error.index, "requestId": request_id or uuid.uuid4().hex},
    }


@mcp_for_unity_tool(
    description=(
        "When several agents edit different scenes in one Unity editor, visit only the scene "
        "you own. Send every edit step in one call. Unity saves only your scene and restores "
        "the user's open scenes. Look at the returned picture and visit again to refine it. "
        "For shared main scenes, copy first, edit your copy, then publish. Use discard to "
        "drop a copy or status with request_id to recover the outcome of a lost reply."
    ),
    annotations=ToolAnnotations(title="Scene Visit", destructiveHint=True),
)
async def scene_visit(
    ctx: Context,
    action: Literal["edit", "copy", "publish", "discard", "status"],
    target: Annotated[str | None, "Path under the main project's Assets folder."] = None,
    request_id: Annotated[str | None, "Opaque visit ID. Required for a useful status lookup."] = None,
    source: Annotated[str | None, "Scene to copy."] = None,
    steps: Annotated[list[dict[str, Any]] | None, "Up to 60 ordered tool/params objects."] = None,
    capture: Annotated[bool | None, "Return an inline PNG for edit. Defaults to true."] = None,
    max_resolution: Annotated[int | None, "Maximum PNG dimension. Defaults to 640."] = None,
) -> dict[str, Any] | ToolResult:
    if request_id is None:
        request_id = uuid.uuid4().hex
    try:
        payload = _payload(action, target, request_id, source, steps, capture, max_resolution)
    except SceneVisitBadStep as exc:
        return _bad_step_reply(exc, request_id)
    except ValueError as exc:
        data = {"requestId": request_id}
        if str(exc).startswith("Use a project-relative"):
            data["kind"] = "bad_target"
        return {"success": False, "error": str(exc), "data": data}

    result = await send_or_transport_failure(ctx, "scene_visit", payload)
    if action != "status" and is_transport_failure(result):
        status = await send_or_transport_failure(
            ctx, "scene_visit", {"action": "status", "requestId": request_id}
        )
        data = status.get("data")
        if isinstance(data, dict) and data.get("status") == "finished" and isinstance(data.get("reply"), dict):
            result = data["reply"]
        else:
            result = {
                "success": False,
                "error": "Scene visit reply was lost. Check status for this request_id.",
                "data": data if isinstance(data, dict) else {},
            }
    data = result.get("data")
    result = {**result, "data": {**(data if isinstance(data, dict) else {}), "requestId": request_id}}
    return extract_screenshot_images(result) or result


def _payload(action, target, request_id, source, steps, capture, max_resolution) -> dict[str, Any]:
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise ValueError("request_id must be 8 to 64 ASCII letters, digits, underscores or hyphens.")
    if action not in ("edit", "copy", "publish", "discard", "status"):
        raise ValueError("Unknown scene_visit action.")
    payload = {"action": action, "requestId": request_id}
    if action != "status" or target is not None:
        payload["target"] = _scene_path(target)
    if action == "copy":
        payload["source"] = _scene_path(source)
    elif source is not None:
        raise ValueError("source is only accepted for copy.")
    if action != "edit":
        if any(value is not None for value in (steps, capture, max_resolution)):
            raise ValueError("steps, capture and max_resolution are only accepted for edit.")
        return payload

    if steps is None:
        steps = []
    if not isinstance(steps, list) or len(steps) > 60:
        raise ValueError("steps must be a list of at most 60 objects.")
    validate_scene_visit_step_tools(steps)
    for index, step in enumerate(steps):
        if (not isinstance(step, dict) or set(step) - {"tool", "params"}
                or not isinstance(step.get("params", {}), dict)
                or "unity_instance" in step.get("params", {})):
            raise ValueError(f"Step {index} must have a tool name and a params object without routing.")
    if capture is not None and type(capture) is not bool:
        raise ValueError("capture must be a boolean.")
    if max_resolution is not None and (type(max_resolution) is not int or max_resolution < 1):
        raise ValueError("max_resolution must be a positive integer.")
    payload.update(
        steps=[{"tool": step["tool"], "params": step.get("params", {})} for step in steps],
        capture=True if capture is None else capture,
        maxResolution=640 if max_resolution is None else max_resolution,
    )
    return payload
