"""Sub-agent tools for the MCP servers (unityai and the Claude agents server).

The tools only carry the call: the backend's `/subagents/*` routes decide
everything (who may start, which model and effort, depth 1) and word the
answer, so this file imports nothing from `agentic`. The calling chat comes
from GAMACHINE_CONVERSATION_ID, never from the model.
"""
import logging
from typing import Optional

import httpx
from mcp.server.mcpserver import MCPServer

from spawn_env import read_only_refusal
from unity_ai_mcp.approval_bridge import BACKEND_URL, _conversation_id_from_env, _get_headers

logger = logging.getLogger(__name__)

# Same names as agentic.subagents.TOOLS (a test holds them equal).
TOOL_MODELS = "agent_models"
TOOL_START = "agent_start"
TOOL_MESSAGE = "agent_message"
TOOL_STOP = "agent_stop"
TOOL_CLOSE = "agent_close"
TOOL_LIST = "agent_list"
TOOL_RESULT = "agent_result"
TOOL_LANE_MERGE = "lane_merge"
TOOLS = (TOOL_MODELS, TOOL_START, TOOL_MESSAGE, TOOL_STOP, TOOL_CLOSE, TOOL_LIST, TOOL_RESULT, TOOL_LANE_MERGE)

_NO_CHAT = "This tool works only from inside a Gamachine chat."
_UNREACHABLE = "Gamachine could not be reached; nothing was done."
_EDITOR_REASON_REFUSAL = (
    "Refused: lane_mode='editor' requires a one-sentence editor_reason explaining why the "
    "main Unity editor cannot serve. Default workflow: use lane_mode='editorless' so helpers "
    "write and commit code with compile_check, then run play tests, scene checks and captures "
    "in the single main editor after lane_merge (one helper's work at a time: merge, refresh, "
    "play, hand findings back with agent_message) or run prepared tests side by side with "
    "run_playtest(fixtures=[...]). Reserve lane_mode='editor' (~6 GB RAM) for work that "
    "cannot be checked in the main editor (for example, iterating on a scene in isolation "
    "before it can be merged)."
)

# Shared by every tool description: the rules the backend enforces or the
# model must keep on its own.
_RULES = (
    "Sub-agents run other connected CLI models in the background, in this chat's folder. "
    "Depth 1: a sub-agent cannot start sub-agents. There is no count limit, but start only "
    "what the job needs. Before starting two or more sub-agents that write files in the same "
    "folder, ask the user (offer a separate worktree). A result arrives in this chat by "
    "itself when the sub-agent finishes; check agent_list when you decide what to do next "
    "or the user asks how it goes, and do not poll agent_list in a loop.")


def _detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except Exception:
        detail = None
    if isinstance(detail, dict):
        detail = detail.get("message")
    return str(detail or f"HTTP {resp.status_code}")


async def _call(method: str, path: str, *, params: Optional[dict] = None,
                body: Optional[dict] = None, timeout: float = 30.0) -> str:
    conversation_id = _conversation_id_from_env()
    if conversation_id is None:
        return _NO_CHAT
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            if method == "GET":
                resp = await client.get(f"{BACKEND_URL}{path}", headers=_get_headers(),
                                        params={"conversation_id": conversation_id, **(params or {})})
            else:
                resp = await client.post(f"{BACKEND_URL}{path}", headers=_get_headers(),
                                         json={"conversation_id": conversation_id, **(body or {})})
    except Exception as e:
        logger.warning("[agents] %s failed: %s", path, e)
        if path == "/subagents/lane-merge":
            return "The merge reply was lost. Check the project and retry with the same operation_id."
        return _UNREACHABLE
    if resp.status_code != 200:
        return f"Refused: {_detail(resp)}"
    try:
        return str(resp.json().get("text") or "")
    except Exception:
        return _UNREACHABLE


async def agent_models() -> str:
    return await _call("GET", "/subagents/models")


async def agent_start(model: str, brief: str, effort: str = "auto", name: str = "",
                      lane: str = "", lane_mode: str = "editorless",
                      claimed_files: Optional[list[str]] = None,
                      editor_reason: str = "") -> str:
    # A helper runs as an ordinary turn, so a read-only turn must not start or steer one.
    if (refusal := read_only_refusal()) is not None:
        return refusal
    reason = editor_reason.strip() if isinstance(editor_reason, str) else ""
    if lane_mode == "editor" and not reason:
        return _EDITOR_REASON_REFUSAL
    body = {"model": model, "brief": brief, "effort": effort, "name": name}
    if lane:
        body["lane"] = lane
    if lane_mode != "editorless":
        body["lane_mode"] = lane_mode
    if claimed_files:
        body["claimed_files"] = claimed_files
    return await _call("POST", "/subagents/start", body=body)


async def agent_message(agent_id: int, text: str) -> str:
    if (refusal := read_only_refusal()) is not None:
        return refusal
    return await _call("POST", "/subagents/message", body={"agent_id": agent_id, "text": text})


async def agent_stop(agent_id: int) -> str:
    return await _call("POST", "/subagents/stop", body={"agent_id": agent_id})


async def agent_close(agent_id: int) -> str:
    return await _call("POST", "/subagents/close", body={"agent_id": agent_id})


async def agent_list() -> str:
    return await _call("GET", "/subagents/list")


async def agent_result(agent_id: int) -> str:
    return await _call("GET", "/subagents/result", params={"agent_id": agent_id})


async def lane_merge(lane: str, commit_pending: bool = False, operation_id: str = "") -> str:
    if (refusal := read_only_refusal()) is not None:
        return refusal
    body = {"lane": lane}
    if operation_id:
        body["operation_id"] = operation_id
    if commit_pending:
        body["commit_pending"] = True
    return await _call("POST", "/subagents/lane-merge", body=body, timeout=910.0)


def register_agent_tools(mcp: MCPServer) -> None:
    @mcp.tool(name=TOOL_MODELS, description=(
        "Lists the connected CLI providers' models and the effort levels each accepts, for "
        "agent_start. " + _RULES))
    async def agent_models_tool() -> str:
        return await agent_models()

    @mcp.tool(name=TOOL_START, description=(
        "Starts a sub-agent: a hidden helper chat on `model` (an id from agent_models) with "
        "`effort` (one of that model's levels, default auto), working on `brief`. Write the "
        "brief so it stands alone (goal, files, limits, what to report); the sub-agent ends "
        "with a self-contained report, which comes back here as its result (long results are "
        "cut; agent_result gives the full text). `name` is an optional short label. "
        "`lane`: optional Unity worktree name (lowercase letters, digits, hyphen). Ask first. "
        "Single-editor default: named lanes default to lane_mode='editorless'. Helpers write "
        "and commit code in editorless lanes with compile_check (reserve separate "
        "project-relative paths in claimed_files per helper). Run play tests, scene checks "
        "and captures in the single main Unity editor after lane_merge, one helper's work at "
        "a time (merge, refresh, play, then hand findings back with agent_message); run "
        "prepared tests side by side in the main editor with run_playtest(fixtures=[...]). "
        "lane_mode='editor' is the exception (~6 GB RAM) for work that cannot be checked in "
        "the main editor (for example, iterating on a scene or prefab in isolation before "
        "merge); it requires a one-sentence `editor_reason` stating why the main editor "
        "cannot serve. " + _RULES))
    async def agent_start_tool(model: str, brief: str, effort: str = "auto", name: str = "",
                               lane: str = "", lane_mode: str = "editorless",
                               claimed_files: Optional[list[str]] = None,
                               editor_reason: str = "") -> str:
        return await agent_start(model, brief, effort, name, lane, lane_mode, claimed_files,
                                 editor_reason)

    @mcp.tool(name=TOOL_MESSAGE, description=(
        "Sends `text` to sub-agent `agent_id`. A running sub-agent gets it at its next turn "
        "boundary (it is not interrupted); a finished, closed, stopped or interrupted one "
        "continues with it (agent_message resumes a closed helper on its stored session). " + _RULES))
    async def agent_message_tool(agent_id: int, text: str) -> str:
        return await agent_message(agent_id, text)

    @mcp.tool(name=TOOL_STOP, description=(
        "Stops sub-agent `agent_id`: its running turn and its queued messages. Its approval "
        "cards are refused. For a finished helper, use agent_close instead to free its CLI "
        "session when no follow-up is coming; keep it open if a follow-up is likely."))
    async def agent_stop_tool(agent_id: int) -> str:
        return await agent_stop(agent_id)

    @mcp.tool(name=TOOL_CLOSE, description=(
        "Closes a finished sub-agent's (`agent_id`) CLI session immediately to free memory "
        "when you will not follow up; keep it open if a follow-up is likely. Allowed only when "
        "status is done, idle, error, stopped or interrupted (use agent_stop for a running helper). Closing "
        "does not lose the helper: agent_message can resume a closed helper on its stored session."))
    async def agent_close_tool(agent_id: int) -> str:
        return await agent_close(agent_id)

    @mcp.tool(name=TOOL_LIST, description=(
        "Lists this chat's sub-agents with their model, effort, status (running, done, idle, "
        "error, stopped, interrupted), whether a finished helper's session is still open or "
        "released, and the start of their last result; under a running one, "
        "what it is doing now (phase, current tool and target, steps done and failed, elapsed "
        "time, its last line, and 'no activity for N min' after 90 s without an event). Check "
        "it when you decide what to do next or the user asks. Results arrive on their own; do "
        "not call this in a loop to wait."))
    async def agent_list_tool() -> str:
        return await agent_list()

    @mcp.tool(name=TOOL_RESULT, description=(
        "Returns the full last result of sub-agent `agent_id` (the result sent to this chat "
        "is cut at about 6 KB). For a running one: its live progress (phase, current step, "
        "the last 5 steps, counts, elapsed time, its last line); its result still arrives by "
        "itself, so do not call this in a loop."))
    async def agent_result_tool(agent_id: int) -> str:
        return await agent_result(agent_id)

    @mcp.tool(name=TOOL_LANE_MERGE, description=(
        "Merges a finished Unity lane into the user's current branch and removes the lane "
        "(git; scenes and prefabs through Unity's YAML merge). Call it after the lane's "
        "helper has finished and committed. Unity's own settings noise is discarded only "
        "after the merge happened; uncommitted helper work, a conflict or local changes of the "
        "user's folder in files the lane writes stop the merge and change nothing (nothing "
        "in the lane is cleaned or copied). A lane folder that cannot be removed after the "
        "merge stays: the result names it, nothing retries it. "
        "`commit_pending` (default false): when true, the helper's remaining uncommitted "
        "files are first committed on the lane branch ('Commit pending helper work in lane "
        "<name>') and then merged; use it when the helper's result says its lane holds "
        "uncommitted work you want. Local untracked provider configuration is skipped. "
        "Review tracked provider configuration before using commit_pending. "
        "Lane commits that add local provider configuration block the merge. "
        "For editorless lanes pass the operation_id from agent_start. "
        "Gamachine applies one lane at a time and waits for a clean Unity verdict before committing. "
        "The editorless main merge skips Git commit hooks, including pre-commit and commit-msg. "
        "If the original chat was deleted, the same project owner can request its operation ID "
        "by calling lane_merge without an ID, then review the lane and retry with that ID. "
        "Retry with the same id if disconnected. For editor lanes run refresh_unity after merging."))
    async def lane_merge_tool(lane: str, commit_pending: bool = False, operation_id: str = "") -> str:
        return await lane_merge(lane, commit_pending, operation_id)
