"""Editorless C# compile-check tool for the unityai MCP server.

Read-only: never modifies any Unity project's Library, Assets, or ProjectSettings.
Defaults ``source_root`` to the current workspace/lane and ``reference_project``
to that lane's main Unity project (or the workspace itself if it has a compiled Library).
"""

from __future__ import annotations

import asyncio
from typing import Callable

from mcp.server.mcpserver import MCPServer

import unity_compile_check

TOOL_COMPILE_CHECK = "compile_check"

_DESCRIPTION = (
    "Fast, read-only editorless C# compile check for a Unity project or Gamachine lane "
    "(no Unity editor or lane Library required). Checks both editor and player targets "
    "against the reference project's last Unity-compiled Library/Bee response files and "
    "returns one of three verdicts: "
    "'compiles' (both editor and player C# compiled against the last Unity state — NOT "
    "Unity's 'clean' verdict; new types, domain reload, Burst/ILPP, and run_tests still "
    "require Unity via refresh_unity + compile_status), "
    "'errors' (Unity-format file(line,col): error CSxxxx: message diagnostics; stops at "
    "the first failing assembly), or "
    "'unity_needed' (with the reason when packages, asmdefs, defines, csc.rsp, Unity "
    "version, or reference Bee files differ or are missing). "
    "`source_root` defaults to the current workspace/lane; `reference_project` defaults "
    "to the lane's main Unity project (or the workspace itself if compiled); `timeout_s` "
    "caps total runtime (default 60, range 5-180)."
)


def register_compile_check_tools(mcp: MCPServer, get_workspace: Callable[[], str]) -> None:
    @mcp.tool(name=TOOL_COMPILE_CHECK, description=_DESCRIPTION)
    async def compile_check_tool(
        source_root: str = "",
        reference_project: str = "",
        timeout_s: float = unity_compile_check.DEFAULT_TIMEOUT_S,
    ) -> str:
        resolved_source = source_root.strip() if isinstance(source_root, str) and source_root.strip() else get_workspace()
        resolved_ref = reference_project.strip() if isinstance(reference_project, str) and reference_project.strip() else None
        try:
            timeout_val = float(timeout_s)
        except (TypeError, ValueError):
            timeout_val = unity_compile_check.DEFAULT_TIMEOUT_S

        result = await asyncio.to_thread(
            unity_compile_check.compile_check,
            resolved_source,
            resolved_ref,
            timeout_s=timeout_val,
        )
        return result.format_text()
