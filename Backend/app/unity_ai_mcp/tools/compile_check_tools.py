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
from typing import Callable

from mcp.server.mcpserver import MCPServer

import action_risk
import unity_compile_check
from path_containment import resolve_within
from spawn_env import read_only_refusal

TOOL_COMPILE_CHECK = "compile_check"

_DESCRIPTION = (
    "Fast editorless C# compile check for a Unity project or Gamachine lane "
    "(no Unity editor or lane Library required; never modifies project files). "
    "Checks both editor and player targets against the reference project's last "
    "Unity-compiled Library/Bee response files and returns one of three verdicts: "
    "'compiles' (both editor and player C# compiled against the last Unity state — NOT "
    "Unity's 'clean' verdict; new types, domain reload, Burst/ILPP, and run_tests still "
    "require Unity via refresh_unity + compile_status), "
    "'errors' (Unity-format file(line,col): error CSxxxx: message diagnostics; stops at "
    "the first failing assembly), or "
    "'unity_needed' (with the reason when packages, asmdefs, defines, csc.rsp, Unity "
    "version, embedded package sources, scripting settings, or reference Bee files differ/are "
    "missing or newer than the last Unity compile, or a path or link is refused). "
    "`source_root` defaults to the current workspace/lane (must be the workspace or inside it); "
    "`reference_project` defaults to the lane's main Unity project (or the workspace itself "
    "when it is a compiled project outside any lane); `timeout_s` caps total runtime including "
    "the wait for a free slot (default 60, range 5-180)."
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

        result = await asyncio.to_thread(
            unity_compile_check.compile_check,
            resolved_source,
            resolved_ref,
            timeout_s=timeout_val,
            caller_root=workspace_real,
        )
        return result.format_text()
