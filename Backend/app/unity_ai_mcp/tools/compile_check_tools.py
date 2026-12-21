"""Editorless C# compile-check tool for the unityai MCP server.

Never modifies any Unity project's Library, Assets, or ProjectSettings.
Defaults ``source_root`` to the current workspace/lane and ``reference_project``
to the lane's main Unity project, taken from the lane path
(``<project>/.gamachine/lanes/<name>``), or to the workspace itself when it is
a compiled project root outside any lane. Files inside the workspace never pick
the reference.
Strictly contains both roots and honours read-only turns.
"""

from __future__ import annotations

import asyncio
import os
import threading
from typing import Callable

from mcp.server.mcpserver import MCPServer

import action_risk
import unity_compile_check
from path_containment import resolve_within
from spawn_env import read_only_refusal

TOOL_COMPILE_CHECK = "compile_check"

_DESCRIPTION = (
    "Fast, read-only C# feedback without opening Unity. Checks a snapshot of Assets scripts "
    "against the main project's cached Bee editor inputs and player inputs when available. "
    "The verdict explains when and why the player cache was skipped. "
    "'no_errors_found' means csc found no errors in the reported checks. "
    "'errors' gives diagnostics for the first failing assembly. Both results can differ from "
    "Unity because packages, platform and settings can be stale. "
    "'unity_needed' means no usable result (missing, changed, unsupported or refused inputs, "
    "busy or timed out). Before tests or merge, run refresh_unity with these changes in Unity "
    "and wait for compile_status = clean. "
    "source_root defaults to the workspace and must stay inside it. reference_project is "
    "the lane's main project or the compiled workspace itself. timeout_s includes the slot "
    "wait (default 60, range 5-180)."
)

def _refused(reason: str) -> str:
    return unity_compile_check.CompileCheckResult(
        verdict=unity_compile_check.VERDICT_UNITY_NEEDED,
        reason=reason,
    ).format_text()


def _same_realpath(a: str, b: str) -> bool:
    if os.path.normcase(a) == os.path.normcase(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _resolve_candidate(raw_path: str, base: str) -> str:
    expanded = os.path.expanduser(raw_path)
    joined = expanded if os.path.isabs(expanded) else os.path.join(base, expanded)
    return os.path.realpath(joined)


def register_compile_check_tools(mcp: MCPServer, get_workspace: Callable[[], str]) -> None:
    @mcp.tool(name=TOOL_COMPILE_CHECK, description=_DESCRIPTION)
    async def compile_check_tool(
        source_root: str = "",
        reference_project: str = "",
        timeout_s: float = unity_compile_check.DEFAULT_TIMEOUT_S,
    ) -> str:
        if (refusal := read_only_refusal()) is not None:
            return refusal

        workspace = get_workspace()
        if not isinstance(workspace, str) or not workspace.strip():
            return _refused("refused: workspace path is empty")
        workspace_real = os.path.realpath(os.path.expanduser(workspace.strip()))

        raw_source = source_root.strip() if isinstance(source_root, str) else ""
        if raw_source:
            if action_risk.gamachine_secret_target(raw_source, workspace_real) is not None:
                return _refused(f"refused: source_root targets a Gamachine secret ({raw_source})")
            resolved_source = resolve_within(raw_source, workspace_real)
            if resolved_source is None:
                return _refused(f"refused: source_root is outside the current workspace ({raw_source})")
        else:
            resolved_source = workspace_real

        if action_risk.gamachine_secret_target(resolved_source, workspace_real) is not None:
            return _refused("refused: source_root targets a Gamachine secret")

        allowed_ref, ref_err = unity_compile_check.resolve_reference_project(workspace_real)
        allowed_ref_real = os.path.realpath(allowed_ref) if allowed_ref else None

        raw_ref = reference_project.strip() if isinstance(reference_project, str) else ""
        if raw_ref:
            if action_risk.gamachine_secret_target(raw_ref, workspace_real) is not None:
                return _refused(f"refused: reference_project targets a Gamachine secret ({raw_ref})")
            if allowed_ref_real is None:
                return _refused(
                    f"refused: reference_project is not allowed ({ref_err or 'no reference project derived from workspace'})"
                )
            candidate_ref_real = _resolve_candidate(raw_ref, workspace_real)
            if not _same_realpath(candidate_ref_real, allowed_ref_real):
                return _refused(
                    f"refused: reference_project does not match the project derived from workspace ({raw_ref})"
                )
            resolved_ref = allowed_ref_real
        else:
            if allowed_ref_real is None:
                return _refused(ref_err or "reference project could not be derived from workspace")
            resolved_ref = allowed_ref_real

        if action_risk.gamachine_secret_target(resolved_ref, workspace_real) is not None:
            return _refused("refused: reference_project targets a Gamachine secret")

        try:
            timeout_val = float(timeout_s)
        except (TypeError, ValueError):
            timeout_val = unity_compile_check.DEFAULT_TIMEOUT_S

        # Cancelling an await alone does not stop a to_thread worker.
        cancel = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(
            unity_compile_check.compile_check,
            resolved_source,
            resolved_ref,
            timeout_s=timeout_val,
            caller_root=workspace_real,
            cancel_event=cancel,
        ))
        try:
            result = await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(worker)
            raise
        return result.format_text()
