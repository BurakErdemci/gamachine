"""Start and inspect a background play of the current deterministic session."""
import asyncio
import math
import time
from typing import Annotated, Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools._playtest_common import (
    GROUP, error, is_int, is_number, parse_list, parse_object, send,
    shape_image_result, string_list,
)

monotonic = time.monotonic
sleep = asyncio.sleep


def _number(value: Any, low: float, high: float | None = None) -> bool:
    try:
        return (is_number(value) and value >= low and (high is None or value <= high)
                and math.isfinite(value))
    except OverflowError:
        return False


def _result(response, full):
    data = response.get("data")
    if not full and isinstance(data, dict):
        # Keep the last preview, verdicts and per-seed diagnostics. A later
        # status request can retrieve the same job without replaying it.
        compact = {k: v for k, v in data.items() if k not in ("image_base64", "mime", "sheet_order")}
        for key in ("results", "completed_results"):
            rows = data.get(key)
            if isinstance(rows, list):
                compact[key] = [_summary(row, keep_final_capture=key == "completed_results") for row in rows]
        response = {**response, "data": compact}
    return shape_image_result(response, extra_image_keys=("last_frame",))


def _summary(row, *, keep_final_capture):
    # Unity can supply the count and diagnostics before thinning the capture list.
    if not isinstance(row, dict) or "capture_count" in row:
        return row
    result = {k: v for k, v in row.items()
              if k not in ("timeline", "captures", "timing_source", "memory_source", "gc_alloc_mb")}
    if not result.get("motion_faults"):
        result.pop("motion_faults", None)
    captures = row.get("captures") or []
    if captures:
        result["capture_count"] = len(captures)
        failures = [item for item in captures if isinstance(item, dict) and item.get("error")]
        if failures:
            result["capture_errors"] = failures
        faults = [item for item in captures if isinstance(item, dict) and item.get("why") == "fault"]
        if faults:
            result["captures"] = faults
        if keep_final_capture:
            final = next((item for item in reversed(captures) if isinstance(item, dict)
                          and item.get("why") == "end" and item.get("path") and not item.get("error")), None)
            if final is not None:
                result.setdefault("captures", []).append(final)
    return result


@mcp_for_unity_tool(
    group=GROUP,
    description=(
        "Background play of an active play_session, up to 1800 game seconds per run. "
        "start returns immediately; status reads progress; wait polls for at most 200 wall "
        "seconds; stop finishes the current job. Optional seeds (1..50) restart through "
        "level.restart, with a 3600 game-second batch limit. Returns per-run summaries "
        "and a final preview. Request status with full=true for timelines, captures and contact sheet. "
        "Use action=play_bench (start with headless=true) to time runs without camera or image work. "
        "until {hook: state hook name, op: == != < > <= >=, value}: stop when true. "
        "Seeds only seed UnityEngine.Random (see play_session). "
        "Input is applied only in each run's first segment (at most 600 frames, "
        "possibly shorter at the first sample or capture). "
        "capture_every_seconds applies to a single run; a batch captures each run's final frame. "
        "During a batch, completed_results lists finished runs with final capture paths when available. "
        "Camera runs report motion faults and may include fault captures. All runs report frame_ms and mark "
        "untrustworthy timing with a reason; busy_with names other processes using noticeable CPU."
    ),
    annotations=ToolAnnotations(title="Play Run", destructiveHint=True),
)
async def play_run(
    ctx: Context,
    action: Literal["start", "play_bench", "status", "wait", "stop"] = "start",
    seconds: Annotated[float, "game seconds per run, 1..1800"] = 120,
    seeds: Annotated[list[int] | None, "1..50 ints; each run restarts via level.restart {seed}"] = None,
    autopilot: bool = True,
    input: list[dict[str, Any]] | None = None,
    until: Annotated[dict[str, Any] | None, "{hook: state hook name, op: == != < > <= >=, value}"] = None,
    stop_on_error: bool = True,
    watch: list[str] | None = None,
    sample_seconds: Annotated[float, "game seconds between samples, clamped to 0.5..60"] = 5,
    capture_every_seconds: Annotated[float | None, "single run only, >= 1"] = None,
    camera: str | None = None,
    timeout_seconds: float = 180,
    full: bool = False,
    headless: bool = False,
) -> dict[str, Any] | ToolResult:
    if not isinstance(action, str) or action.lower() not in ("start", "play_bench", "status", "wait", "stop"):
        return error("action must be start, play_bench, status, wait or stop.")
    action = action.lower()
    if not isinstance(full, bool) or not isinstance(headless, bool):
        return error("full and headless must be booleans.")
    reply_params = {} if full else {"compact": True}
    if action in ("status", "stop"):
        return _result(await send(ctx, "play_run", {"action": action, **reply_params}), full)
    if action == "wait":
        if not _number(timeout_seconds, -math.inf):
            return error("timeout_seconds must be a finite number.")
        budget = max(1, min(200, timeout_seconds))
        deadline = monotonic() + budget
        last = {"success": True, "data": {"status": "running"}}
        while monotonic() < deadline:
            try:
                response = await asyncio.wait_for(
                    send(ctx, "play_run", {"action": "status", **reply_params}),
                    timeout=max(0.001, deadline - monotonic()),
                )
            except asyncio.TimeoutError:
                break
            last = response
            data = response.get("data")
            status = data.get("status") if isinstance(data, dict) else None
            if response.get("success") is False or status == "done":
                return _result(response, full)
            if response.get("_mcp_status") != "pending" and status != "running":
                return _result(response, full)
            await sleep(min(1, max(0, deadline - monotonic())))
        return _result({**last, "message": f"play_run still running after {budget:g} s; call wait again."}, full)

    headless = headless or action == "play_bench"
    if headless and (camera is not None or capture_every_seconds is not None):
        return error("headless runs cannot take camera or capture_every_seconds.")
    if not _number(seconds, 1, 1800):
        return error("seconds must be a finite number in 1..1800.")
    batch, err = parse_list(seeds, "seeds")
    if err:
        return error(err)
    if batch is not None:
        if not 1 <= len(batch) <= 50 or not all(is_int(s) and -(2**31) <= s < 2**31 for s in batch):
            return error("seeds must contain 1..50 signed 32-bit integers.")
        if seconds * len(batch) > 3600:
            return error("seconds * number of seeds must be <= 3600.")
    if batch is not None and len(batch) > 1 and capture_every_seconds is not None:
        return error(
            "capture_every_seconds applies to a single run; a batch of seeds captures only each run's final frame. "
            "Remove capture_every_seconds or run one seed."
        )
    if not isinstance(autopilot, bool) or not isinstance(stop_on_error, bool):
        return error("autopilot and stop_on_error must be booleans.")
    if not _number(sample_seconds, -math.inf):
        return error("sample_seconds must be a finite number.")
    sample_seconds = max(0.5, min(60, sample_seconds))
    if capture_every_seconds is not None and not _number(capture_every_seconds, 1):
        return error("capture_every_seconds must be a finite number >= 1.")
    if camera is not None and (not isinstance(camera, str) or not camera.strip()):
        return error("camera must be a non-empty string.")
    hooks, err = string_list(watch, "watch")
    if err or (hooks is not None and len(hooks) > 20):
        return error(err or "watch must contain at most 20 hook names.")
    items, err = parse_list(input, "input")
    if err:
        return error(err)
    # Import only at call time: importing another tool during discovery changes registration order.
    from services.tools.play_step import _validate_input, _validate_until

    if items:
        err = _validate_input(items, 600)
        if err:
            return error(err)
        if any(item.get("value") is not None and not _number(item["value"], -3.402823466e38, 3.402823466e38) for item in items):
            return error("input.value must be a finite float.")
    condition, err = parse_object(until, "until")
    if err:
        return error(err)
    if condition is not None:
        err = _validate_until(condition)
        if err:
            return error(err)
    params = {"action": "start", "seconds": seconds, "autopilot": autopilot,
              "stop_on_error": stop_on_error, "sample_seconds": sample_seconds, **reply_params}
    if headless:
        params["headless"] = True
    for key, value in (("seeds", batch), ("input", items), ("until", condition),
                       ("watch", hooks), ("capture_every_seconds", capture_every_seconds), ("camera", camera)):
        if value is not None:
            params[key] = value
    response = await send(ctx, "play_run", params)
    data = response.get("data")
    if response.get("success") and isinstance(data, dict):
        response = {**response, "data": {**data, "sample_seconds": sample_seconds}}
    return _result(response, full)
