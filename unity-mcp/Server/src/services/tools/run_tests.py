"""Async Unity Test Runner jobs: start + poll."""
from __future__ import annotations

import asyncio
import functools
import logging
import time
from typing import Annotated, Any, Literal

from fastmcp import Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from models import MCPResponse
from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from services.tools.compile_status import live_verdict, read_compile_status
from services.tools.preflight import preflight
import transport.unity_transport as unity_transport
from transport.legacy.unity_connection import _is_reloading_response, async_send_command_with_retry
from transport.plugin_hub import PluginHub
from utils.focus_nudge import nudge_unity_focus, should_nudge, reset_nudge_backoff

logger = logging.getLogger(__name__)

# Strong references to background fire-and-forget tasks to prevent premature GC.
_background_tasks: set[asyncio.Task] = set()


async def _get_unity_project_path(unity_instance: str | None) -> str | None:
    """Get the project root path for a Unity instance (for focus nudging).

    Args:
        unity_instance: Unity instance hash or "Name@hash" format or None

    Returns:
        Project root path (e.g., "/Users/name/project"), or falls back to project_name if path unavailable
    """
    if not unity_instance:
        return None

    try:
        registry = PluginHub._registry
        if not registry:
            return None

        # Parse Name@hash format if present (middleware stores instances as "Name@hash")
        target_hash = unity_instance
        if "@" in target_hash:
            _, _, target_hash = target_hash.rpartition("@")
        if not target_hash:
            return None

        # Get session by hash
        session_id = await registry.get_session_id_by_hash(target_hash)
        if not session_id:
            return None

        session = await registry.get_session(session_id)
        if not session:
            return None

    except Exception as e:
        # Re-raise cancellation errors so task cancellation propagates
        if isinstance(e, asyncio.CancelledError):
            raise
        logger.debug(f"Could not get Unity project path: {e}")
        return None
    else:
        # Return full path if available, otherwise fall back to project name
        if session.project_path:
            return session.project_path
        return session.project_name if session.project_name else None


class RunTestsSummary(BaseModel):
    total: int
    passed: int
    failed: int
    skipped: int
    durationSeconds: float
    resultState: str


class RunTestsTestResult(BaseModel):
    name: str
    fullName: str
    state: str
    durationSeconds: float
    message: str | None = None
    stackTrace: str | None = None
    output: str | None = None


class RunTestsResult(BaseModel):
    mode: str
    summary: RunTestsSummary
    results: list[RunTestsTestResult] | None = None


class RunTestsStartData(BaseModel):
    job_id: str
    status: str
    mode: str | None = None
    include_details: bool | None = None
    include_failed_tests: bool | None = None
    compile: dict[str, Any] | None = None


class RunTestsStartResponse(MCPResponse):
    data: RunTestsStartData | None = None


class TestJobFailure(BaseModel):
    full_name: str | None = None
    message: str | None = None


class TestJobProgress(BaseModel):
    completed: int | None = None
    total: int | None = None
    current_test_full_name: str | None = None
    current_test_started_unix_ms: int | None = None
    last_finished_test_full_name: str | None = None
    last_finished_unix_ms: int | None = None
    stuck_suspected: bool | None = None
    editor_is_focused: bool | None = None
    blocked_reason: str | None = None
    failures_so_far: list[TestJobFailure] | None = None
    failures_capped: bool | None = None


class GetTestJobData(BaseModel):
    job_id: str
    status: str
    mode: str | None = None
    started_unix_ms: int | None = None
    finished_unix_ms: int | None = None
    last_update_unix_ms: int | None = None
    progress: TestJobProgress | None = None
    error: str | None = None
    result: RunTestsResult | None = None
    compile: dict[str, Any] | None = None


class GetTestJobResponse(MCPResponse):
    data: GetTestJobData | None = None


# With scripts that do not compile, Unity keeps the last good assemblies loaded: a test
# assembly that just failed to compile is simply absent, and the run reports
# "succeeded" with 0 tests.
_UNTRUSTED_COMPILE = ("errors", "stale")


_FINISHED = ("succeeded", "failed", "cancelled")


async def _compile_verdict(unity_instance: str | None) -> tuple[dict[str, Any], bool]:
    """The live verdict, and whether an "unknown" one only means the package has no
    get_compile_status handler (an older package) rather than a failed read."""
    read = await read_compile_status(
        unity_instance, scan=True, attempts=2,
        send_fn=async_send_command_with_retry, route_fn=unity_transport.send_with_unity_instance)
    return live_verdict(read.status, read.problem), read.unsupported


# The start and clear commands are not idempotent. The legacy sender's reload retry
# resends after a reply it reads as reloading, and that reply can follow execution
# (the same class refresh_unity.send_mutation handles for script writes). Bound into
# the sender as well, so a router that drops keyword arguments cannot re-enable it.
_send_once = functools.partial(async_send_command_with_retry, retry_on_reload=False)


async def _send_run_command(unity_instance: str | None, params: dict[str, Any]) -> Any:
    response = await unity_transport.send_with_unity_instance(
        _send_once, unity_instance, "run_tests", params, retry_on_reload=False)
    succeeded = response.get("success", True) if isinstance(response, dict) else getattr(response, "success", False)
    if not succeeded and _is_reloading_response(response):
        return MCPResponse(
            success=False, error="Unity is reloading; please retry", hint="retry",
            message=("Unity answered that it is reloading. The command was not resent and may already have run; "
                     "retrying is safe: a second start is refused while a job runs, a second clear finds "
                     "nothing to clear."),
            data={"reason": "reloading", "retry_after_ms": 1000})
    return response


def _unity_error(response: dict[str, Any]) -> MCPResponse:
    """An error Unity answered. The plugin's own compile gate answers in the shape this server's
    gate does (error "compile" or "busy", data.compile), so it passes through as is; only the
    retry hint of a "busy" answer is added, since the plugin's error responses carry none."""
    out = MCPResponse(**response)
    if out.error == "busy" and out.hint is None:
        out.hint = "retry"
    return out


def _poll_error(response: dict[str, Any]) -> GetTestJobResponse | MCPResponse:
    """The plugin turns a finished job whose compile verdict is not clean into error "compile"
    with the job as data (status failed, data.result kept); it is typed like the server's own."""
    data = response.get("data")
    if response.get("error") == "compile" and isinstance(data, dict) and data.get("job_id"):
        return GetTestJobResponse(**response)
    return _unity_error(response)


def _compile_refusal(verdict: dict[str, Any]) -> MCPResponse:
    kind = verdict["verdict"]
    if kind == "errors":
        message = ("Scripts do not compile (data.compile lists the errors). Tests would run against the "
                   "last good assemblies, and a test assembly that failed to compile would report 0 tests. "
                   "Fix the errors, then run the tests again.")
    else:
        message = ("Script files changed on disk since the last compile; tests would run the old code. "
                   "Call refresh_unity(compile='request') and run the tests once its verdict is clean.")
    return MCPResponse(success=False, error="compile", message=message, data={"compile": verdict})


def _untrusted_pass(data: dict[str, Any], verdict: dict[str, Any]) -> GetTestJobResponse:
    total = ((data.get("result") or {}).get("summary") or {}).get("total")
    prefix = "The run found 0 tests. " if total == 0 else f"The run reported a pass ({total} tests), but it does not count. "
    kind = verdict["verdict"]
    if kind == "errors":
        body = ("Scripts do not compile now (data.compile lists the errors), so the run may have tested the "
                "last good assemblies, and a test assembly that failed to compile reports no tests. "
                "Fix the errors, then run the tests again.")
    elif kind == "stale":
        body = ("Script files changed on disk since the last compile, so the run tested the old code. "
                "Call refresh_unity(compile='request') and run the tests again once its verdict is clean.")
    elif kind in ("compiling", "pending"):
        body = ("A compile, asset import or domain reload is in progress now, so the scripts may differ from "
                "the ones the run tested and their compile result is not final. Wait until compile_status "
                "says clean, then run the tests again.")
    else:
        body = ("The compile status could not be read or trusted (data.compile.note says why), so it is not "
                "known whether the run tested compiling, current scripts. Call compile_status and run the "
                "tests again once it is clean.")
    return GetTestJobResponse(success=False, error="compile", message=prefix + body + " data.result keeps the run's summary.",
                              data={**data, "status": "failed", "compile": verdict})


async def _judge_finished_job(response: dict[str, Any], unity_instance: str | None) -> GetTestJobResponse | MCPResponse:
    data = response.get("data") or {}
    if data.get("status") not in _FINISHED:
        return GetTestJobResponse(**response)
    # Read after the job finished: scripts can stop compiling while a run is in progress.
    # Only a clean verdict lets a pass stand; an older package without the handler
    # keeps its pass, as run_tests lets it start.
    verdict, unsupported = await _compile_verdict(unity_instance)
    if data.get("status") == "succeeded" and verdict["verdict"] != "clean" and not unsupported:
        return _untrusted_pass(data, verdict)
    return GetTestJobResponse(**{**response, "data": {**data, "compile": verdict}})


@mcp_for_unity_tool(
    group="testing",
    description=(
        "Starts a Unity test run asynchronously and returns a job_id immediately. Poll with get_test_job for progress. "
        "Refuses with error='compile' and data.compile (the compile_status verdict) when scripts do not compile or "
        "changed on disk since the last compile, since the run would test old assemblies. Answers error='busy' "
        "(hint retry) while compiling or when the compile status cannot be read. The Unity package refuses the "
        "same way itself, so a start that does not come through this tool (the CLI) is gated too."
    ),
    annotations=ToolAnnotations(
        title="Run Tests",
        destructiveHint=True,
    ),
)
async def run_tests(
    ctx: Context,
    mode: Annotated[Literal["EditMode", "PlayMode"],
                    "Unity test mode to run"] = "EditMode",
    test_names: Annotated[list[str] | str,
                          "Full names of specific tests to run"] | None = None,
    group_names: Annotated[list[str] | str,
                           "Same as test_names, except it allows for Regex"] | None = None,
    category_names: Annotated[list[str] | str,
                              "NUnit category names to filter by"] | None = None,
    assembly_names: Annotated[list[str] | str,
                              "Assembly names to filter tests by"] | None = None,
    include_failed_tests: Annotated[bool,
                                    "Include details for failed/skipped tests only (default: false)"] = False,
    include_details: Annotated[bool,
                               "Include details for all tests (default: false)"] = False,
    init_timeout: Annotated[int | None,
                            "Initialization timeout in milliseconds. PlayMode tests may need longer "
                            "due to domain reload (default: 15000). Recommended: 120000 for PlayMode."] = None,
    clear_stuck: Annotated[bool,
                           "Clear an orphaned running job instead of starting a run. Use when a job "
                           "was lost to a domain reload and is blocking every subsequent run. Only a stuck "
                           "job is released: no progress for 60 s once Unity no longer shows the run as "
                           "running, or for 5 minutes while it does (before the run starts, its init "
                           "timeout); a job still making progress is left running (data.cleared false)."] = False,
) -> RunTestsStartResponse | MCPResponse:
    unity_instance = await get_unity_instance_from_context(ctx)

    # Before init_timeout validation and preflight: requires_no_tests would reject the very call
    # that exists to release the orphaned job.
    if clear_stuck:
        response = await _send_run_command(unity_instance, {"clear_stuck": True})
        if isinstance(response, MCPResponse):
            return response
        if isinstance(response, dict):
            return MCPResponse(**response)
        return MCPResponse(success=False, error=str(response))

    if init_timeout is not None and init_timeout <= 0:
        return MCPResponse(success=False, error="init_timeout must be a positive integer (milliseconds) or None")

    gate = await preflight(ctx, requires_no_tests=True, wait_for_no_compile=True, refresh_if_dirty=True)
    if isinstance(gate, MCPResponse):
        return gate

    verdict, unsupported = await _compile_verdict(unity_instance)
    if verdict["verdict"] in _UNTRUSTED_COMPILE:
        return _compile_refusal(verdict)
    if verdict["verdict"] in ("compiling", "pending"):
        return MCPResponse(success=False, error="busy", message="compiling", hint="retry",
                           data={"reason": "compiling", "retry_after_ms": 500, "compile": verdict})
    # An older package without the handler cannot say either way, so it keeps running tests as it
    # always did; any other non-clean verdict (a failed, timed-out or malformed read) proves nothing.
    if verdict["verdict"] != "clean" and not unsupported:
        return MCPResponse(
            success=False, error="busy", hint="retry",
            message=("The compile status could not be read, so it is not known whether scripts compile "
                     "(data.compile.note says why). No test run was started; retry, or call compile_status."),
            data={"reason": "compile_status_unknown", "retry_after_ms": 1000, "compile": verdict})

    def _coerce_string_list(value) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, str):
            return [value] if value.strip() else None
        if isinstance(value, list):
            result = [str(v).strip() for v in value if v and str(v).strip()]
            return result if result else None
        return None

    params: dict[str, Any] = {"mode": mode}
    if (t := _coerce_string_list(test_names)):
        params["testNames"] = t
    if (g := _coerce_string_list(group_names)):
        params["groupNames"] = g
    if (c := _coerce_string_list(category_names)):
        params["categoryNames"] = c
    if (a := _coerce_string_list(assembly_names)):
        params["assemblyNames"] = a
    if include_failed_tests:
        params["includeFailedTests"] = True
    if include_details:
        params["includeDetails"] = True
    if init_timeout is not None and init_timeout > 0:
        params["initTimeout"] = init_timeout

    response = await _send_run_command(unity_instance, params)
    if isinstance(response, MCPResponse):
        return response
    if isinstance(response, dict):
        if not response.get("success", True):
            return _unity_error(response)
        if isinstance(response.get("data"), dict):
            data = response["data"]
            # The plugin read its snapshot at start time; the preflight one is older.
            response = {**response, "data": {**data, "compile": data.get("compile") or verdict}}
        return RunTestsStartResponse(**response)
    return MCPResponse(success=False, error=str(response))


@mcp_for_unity_tool(
    group="testing",
    description=(
        "Polls an async Unity test job by job_id. Status is running, succeeded or failed; the summary "
        "is in data.result. A finished job carries data.compile (the live compile_status verdict); a succeeded "
        "run counts only when that verdict is clean. Otherwise (errors, stale, compiling, pending, or a status "
        "that cannot be read) it is reported as a failure (error='compile', data.status failed, data.result "
        "kept), not a green result. The Unity package makes the same correction itself."
    ),
    annotations=ToolAnnotations(
        title="Get Test Job",
        readOnlyHint=True,
    ),
)
async def get_test_job(
    ctx: Context,
    job_id: Annotated[str, "Job id returned by run_tests"],
    include_failed_tests: Annotated[bool,
                                    "Include details for failed/skipped tests only (default: false)"] = False,
    include_details: Annotated[bool,
                               "Include details for all tests (default: false)"] = False,
    wait_timeout: Annotated[int | None,
                            "If set, wait up to this many seconds for tests to complete before returning. "
                            "Reduces polling frequency and avoids client-side loop detection. "
                            "Recommended: 30-60 seconds. Returns immediately if tests complete sooner."] = None,
) -> GetTestJobResponse | MCPResponse:
    unity_instance = await get_unity_instance_from_context(ctx)

    params: dict[str, Any] = {"job_id": job_id}
    if include_failed_tests:
        params["includeFailedTests"] = True
    if include_details:
        params["includeDetails"] = True

    async def _fetch_status() -> dict[str, Any]:
        return await unity_transport.send_with_unity_instance(
            async_send_command_with_retry,
            unity_instance,
            "get_test_job",
            params,
        )

    # If wait_timeout is specified, poll server-side until complete or timeout
    if wait_timeout and wait_timeout > 0:
        deadline = asyncio.get_event_loop().time() + wait_timeout
        poll_interval = 2.0  # Poll Unity every 2 seconds
        prev_last_update_unix_ms = None

        # Get project path once for focus nudging (multi-instance support)
        project_path = await _get_unity_project_path(unity_instance)

        while True:
            response = await _fetch_status()

            if not isinstance(response, dict):
                return MCPResponse(success=False, error=str(response))

            if not response.get("success", True):
                return _poll_error(response)

            # Check if tests are done
            data = response.get("data", {})
            status = data.get("status", "")
            if status in ("succeeded", "failed", "cancelled"):
                return await _judge_finished_job(response, unity_instance)

            # Detect progress and reset exponential backoff
            last_update_unix_ms = data.get("last_update_unix_ms")
            if prev_last_update_unix_ms is not None and last_update_unix_ms != prev_last_update_unix_ms:
                # Progress detected - reset exponential backoff for next potential stall
                reset_nudge_backoff()
                logger.debug(f"Test job {job_id} made progress - reset nudge backoff")
            prev_last_update_unix_ms = last_update_unix_ms

            # Check if Unity needs a focus nudge to make progress
            # This handles OS-level throttling (e.g., macOS App Nap) that can
            # stall PlayMode tests when Unity is in the background.
            # Uses exponential backoff: 1s, 2s, 4s, 8s, 10s max between nudges.
            progress = data.get("progress") or {}
            editor_is_focused = progress.get("editor_is_focused", True)
            current_time_ms = int(time.time() * 1000)

            if should_nudge(
                status=status,
                editor_is_focused=editor_is_focused,
                last_update_unix_ms=last_update_unix_ms,
                mode=data.get("mode"),
                current_time_ms=current_time_ms,
                # Use default stall_threshold_ms (3s)
            ):
                logger.info(f"Test job {job_id} appears stalled (unfocused Unity), attempting nudge...")
                # Lazily resolve project path if not yet available (registry may have become ready)
                if project_path is None:
                    project_path = await _get_unity_project_path(unity_instance)
                # Pass project path for multi-instance support
                nudged = await nudge_unity_focus(unity_project_path=project_path)
                if nudged:
                    logger.info(f"Test job {job_id} nudge completed")

            # Check timeout
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                # Timeout reached, return current status
                return GetTestJobResponse(**response)

            # Wait before next poll (but don't exceed remaining time)
            await asyncio.sleep(min(poll_interval, remaining))
    
    # No wait_timeout - return immediately (original behavior)
    response = await _fetch_status()
    if not isinstance(response, dict):
        return MCPResponse(success=False, error=str(response))
    if not response.get("success", True):
        return _poll_error(response)

    # Fire-and-forget nudge check: even without wait_timeout, clients may poll
    # externally. Check if Unity needs a nudge on every call so stalls get
    # detected regardless of polling style.
    data = response.get("data", {})
    status = data.get("status", "")
    if status == "running":
        progress = data.get("progress") or {}
        editor_is_focused = progress.get("editor_is_focused", True)
        last_update_unix_ms = data.get("last_update_unix_ms")
        current_time_ms = int(time.time() * 1000)
        if should_nudge(
            status=status,
            editor_is_focused=editor_is_focused,
            last_update_unix_ms=last_update_unix_ms,
            mode=data.get("mode"),
            current_time_ms=current_time_ms,
        ):
            logger.info(f"Test job {job_id} appears stalled (unfocused Unity), scheduling background nudge...")
            project_path = await _get_unity_project_path(unity_instance)
            task = asyncio.create_task(nudge_unity_focus(unity_project_path=project_path))
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)

    return await _judge_finished_job(response, unity_instance)
