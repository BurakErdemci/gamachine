"""Defines the batch_execute tool for orchestrating multiple Unity MCP commands."""
from __future__ import annotations

import logging
import functools
from typing import Annotated, Any

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from services.tools._playtest_common import image_result, is_resendable, split_image_result
from transport.unity_transport import send_with_unity_instance
from transport.legacy.unity_connection import async_send_command_with_retry

logger = logging.getLogger(__name__)

# Fallback used when the Unity-side configured limit is not yet known.
DEFAULT_MAX_COMMANDS_PER_BATCH = 25

# Hard ceiling matching the C# AbsoluteMaxCommandsPerBatch.
ABSOLUTE_MAX_COMMANDS_PER_BATCH = 100

# Module-level cache for the Unity-configured limit (populated from editor state).
_cached_max_commands: int | None = None


async def _get_max_commands_from_editor_state(ctx: Context) -> int:
    """
    Attempt to read the configured batch limit from the Unity editor state.
    Falls back to DEFAULT_MAX_COMMANDS_PER_BATCH if unavailable.
    """
    global _cached_max_commands
    if _cached_max_commands is not None:
        return _cached_max_commands

    try:
        from services.resources.editor_state import get_editor_state

        state_resp = await get_editor_state(ctx)
        data = state_resp.data if hasattr(state_resp, "data") else (
            state_resp.get("data") if isinstance(state_resp, dict) else None
        )
        if isinstance(data, dict):
            settings = data.get("settings")
            if isinstance(settings, dict):
                limit = settings.get("batch_execute_max_commands")
                if isinstance(limit, int) and 1 <= limit <= ABSOLUTE_MAX_COMMANDS_PER_BATCH:
                    _cached_max_commands = limit
                    return limit
    except Exception as exc:
        logger.debug("Could not read batch limit from editor state: %s", exc)

    return DEFAULT_MAX_COMMANDS_PER_BATCH


def invalidate_cached_max_commands() -> None:
    """Reset the cached limit so the next call re-reads from editor state."""
    global _cached_max_commands
    _cached_max_commands = None


@mcp_for_unity_tool(
    name="batch_execute",
    meta={"anthropic/alwaysLoad": True},
    description=(
        "Group Unity edits (e.g. set 10 properties). "
        f"Limit {DEFAULT_MAX_COMMANDS_PER_BATCH}, max {ABSOLUTE_MAX_COMMANDS_PER_BATCH}. "
        "Chain create then configure via target '$[0].data.instanceID' (zero-based)."
    ),
    annotations=ToolAnnotations(
        title="Batch Execute",
        destructiveHint=True,
    ),
)
async def batch_execute(
    ctx: Context,
    commands: Annotated[list[dict[str, Any]], "List of commands with 'tool' and 'params' keys."],
    parallel: Annotated[bool | None,
                        "Attempt to run read-only commands in parallel"] = None,
    fail_fast: Annotated[bool | None,
                         "Stop processing after the first failure"] = None,
    max_parallelism: Annotated[int | None,
                               "Hint for the maximum number of parallel workers"] = None,
) -> dict[str, Any] | ToolResult:
    """Proxy the batch_execute tool to the Unity Editor transporter."""
    unity_instance = await get_unity_instance_from_context(ctx)

    if not isinstance(commands, list) or not commands:
        raise ValueError(
            "'commands' must be a non-empty list of command specifications")

    max_commands = await _get_max_commands_from_editor_state(ctx)
    if len(commands) > max_commands:
        raise ValueError(
            f"batch_execute supports up to {max_commands} commands (configured in Unity); received {len(commands)}"
        )

    normalized_commands: list[dict[str, Any]] = []
    for index, command in enumerate(commands):
        if not isinstance(command, dict):
            raise ValueError(
                f"Command at index {index} must be an object with 'tool' and 'params' keys")

        tool_name = command.get("tool")
        params = command.get("params", {})

        if not tool_name or not isinstance(tool_name, str):
            raise ValueError(
                f"Command at index {index} is missing a valid 'tool' name")

        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ValueError(
                f"Command '{tool_name}' must specify parameters as an object/dict")

        if "unity_instance" in params:
            raise ValueError(
                f"Command '{tool_name}' at index {index} contains 'unity_instance'. "
                "Per-command instance routing is not supported inside batch_execute. "
                "Set unity_instance on the outer batch_execute call to route the entire batch."
            )

        normalized_commands.append({
            "tool": tool_name,
            "params": params,
        })

    payload: dict[str, Any] = {
        "commands": normalized_commands,
    }

    if parallel is not None:
        payload["parallel"] = bool(parallel)
    if fail_fast is not None:
        payload["failFast"] = bool(fail_fast)
    if max_parallelism is not None:
        payload["maxParallelism"] = int(max_parallelism)

    # The legacy sender resends the whole batch after a "reloading" reply, although
    # Unity may already have run it; only a batch of resendable commands may go
    # twice (external audit 2026-09-25: a batched play_step was sent twice).
    send_fn = async_send_command_with_retry
    if not all(is_resendable(c["tool"], c["params"]) for c in normalized_commands):
        send_fn = functools.partial(async_send_command_with_retry, retry_on_reload=False)
    response = await send_with_unity_instance(
        send_fn,
        unity_instance,
        "batch_execute",
        payload,
    )
    return _shape_batch_images(response)


def _shape_batch_images(response: dict[str, Any]) -> dict[str, Any] | ToolResult:
    data = response.get("data") if isinstance(response, dict) else None
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return response

    text_rows = list(rows)
    images = []
    for index, row in enumerate(rows):
        result = row.get("result") if isinstance(row, dict) else None
        if not isinstance(result, dict):
            continue
        text_result, direct_images = split_image_result(result, data_key=None)
        if row.get("tool") == "execute_code":
            text_result, nested_images = split_image_result(text_result, data_key="capture")
        elif row.get("tool") == "play_step":
            text_result, nested_images = split_image_result(text_result, image_key="image")
        else:
            text_result, nested_images = split_image_result(text_result, extra_image_keys=("last_frame",))
        if direct_images or nested_images:
            text_rows[index] = {**row, "result": text_result}
            images.extend(direct_images)
            images.extend(nested_images)

    if not images:
        return response
    return image_result({**response, "data": {**data, "results": text_rows}}, images)
