"""Refuse a Gamachine chat's tool call when the targeted Unity editor has another project open.

The backend owns the comparison (it knows which project Gamachine has open);
this module only reports where the call is about to go. Fail CLOSED: a backend
that cannot be reached means the project cannot be verified.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
import os
import time
from threading import RLock
import uuid

import httpx

from services.registry.tool_actions import (
    _MAX_DEPTH,
    _key_folded,
    tool_entry,
    validate_scene_visit_step_tools,
)
from transport.approval_gate import _BACKEND_URL, _headers
from transport.plugin_hub import PluginHub

_CHECK_TIMEOUT = 3.0
_CACHE_TTL = 3.0
_UNREACHABLE = "Gamachine'e ulaşılamadı; Unity projesi doğrulanamadı, istek gönderilmedi."

# Only ordinary project checks are cached. Ownership can change on every call.
_cache: dict[tuple[int, str], tuple[float, str | None]] = {}
_SCOPE_TOOLS = frozenset({
    "scene_visit", "play_session", "play_step", "play_run", "play_capture", "game_hooks", "read_console",
    "manage_editor", "run_playtest", "run_tests", "batch_execute", "execute_menu_item",
})
_RECEIPTS: dict[str, dict[str, dict]] = {}
_RECEIPT_LOCK = RLock()


@dataclass
class ProjectCheck:
    tool: str
    args: dict
    project: str = ""
    operation_id: str | None = None

    def finish(self, result=None, *, unsent: bool = False) -> None:
        """Send completion with the next project check, including across chats."""
        if self.operation_id is None:
            return
        payload = result if isinstance(result, dict) else getattr(result, "structured_content", None)
        if not isinstance(payload, dict):
            for block in getattr(result, "content", ()):
                if getattr(block, "type", None) == "text":
                    try:
                        payload = json.loads(block.text)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(payload, dict):
                        break
        payload = payload if isinstance(payload, dict) else {}
        data = payload.get("data")
        receipt = {"success": payload.get("success") is True, "unsent": unsent}
        if isinstance(data, dict) and type(data.get("playing")) is bool:
            receipt["playing"] = data["playing"]
        with _RECEIPT_LOCK:
            _RECEIPTS.setdefault(self.project, {})[self.operation_id] = receipt


_SCOPE_FIELDS = frozenset({"action", "target", "scene", "mode", "menupath", "source"})


def _aliases(params: Mapping, name: str) -> dict:
    return {key: value for key, value in params.items()
            if isinstance(key, str) and _key_folded(key) == name}


def _project_aliases(aliases: dict, project) -> dict:
    if len(aliases) < 2:
        return {key: project(value) for key, value in aliases.items()}

    originals = {key: json.dumps(value, sort_keys=True) for key, value in aliases.items()}
    conflict = len(set(originals.values())) > 1
    try:
        projected = {key: project(value) for key, value in aliases.items()}
    except ValueError:
        if not conflict:
            raise
        projected = {}
    if conflict and len({json.dumps(value, sort_keys=True) for value in projected.values()}) < 2:
        # Pruning an unused payload must not hide a conflict between container spellings.
        ids = {value: index for index, value in enumerate(dict.fromkeys(originals.values()))}
        return {key: ids[value] for key, value in originals.items()}
    return projected


def _scope_steps(steps, depth: int, *, batch: bool, validate_visit: bool) -> list:
    if depth >= _MAX_DEPTH:
        raise ValueError(f"Tool call nesting exceeds {_MAX_DEPTH} levels.")
    if batch and (not isinstance(steps, list) or not steps):
        raise ValueError("batch_execute: 'commands' must be a non-empty list.")
    if validate_visit:
        validate_scene_visit_step_tools(steps)

    scoped = []
    for index, step in enumerate(steps):
        name = step.get("tool") if isinstance(step, Mapping) else None
        if not isinstance(name, str) or not name.strip():
            if batch:
                raise ValueError(f"batch_execute: command {index} must have a tool name.")
            # The scene-visit tool validates its step envelopes before dispatch.
            scoped.append({})
            continue

        def scope_params(params):
            if batch and params is not None and not isinstance(params, Mapping):
                raise ValueError(f"batch_execute: command {index} needs a params object.")
            return _scope_args(name, params, depth + 1) if isinstance(params, Mapping) else params

        command = _aliases(step, "tool")
        params = _aliases(step, "params")
        command.update(_project_aliases(params, scope_params))
        if batch and not params:
            command["params"] = {}
        scoped.append(command)
    return scoped


def _scope_args(tool: str, params: Mapping, depth: int = 0) -> dict:
    """Keep ownership fields and their spellings, omitting tool payloads."""
    args = {key: value for key, value in params.items()
            if isinstance(key, str) and _key_folded(key) in _SCOPE_FIELDS}
    if tool == "batch_execute":
        commands = _aliases(params, "commands")
        if not commands:
            raise ValueError("batch_execute: 'commands' is required.")
        args.update(_project_aliases(commands, lambda value: _scope_steps(
            value, depth, batch=True, validate_visit=False)))
    elif tool == "scene_visit":
        edit = any(isinstance(value, str) and value.lower() == "edit"
                   for value in _aliases(params, "action").values())
        args.update(_project_aliases(_aliases(params, "steps"), lambda value: _scope_steps(
            value, depth, batch=False, validate_visit=depth == 0 and edit)
            if isinstance(value, list) else value))
    return args


def project_check(tool: str | None, params) -> ProjectCheck | None:
    if tool in _SCOPE_TOOLS:
        return ProjectCheck(tool, _scope_args(tool, params if isinstance(params, Mapping) else {}))
    return None


def _menu_needs_play_state(args: dict) -> bool:
    # Match the backend's menu intents so only play controls query the editor.
    for value in _aliases(args, "menupath").values():
        if not isinstance(value, str):
            continue
        parts = [part.strip() for part in value.casefold().split("/") if part.strip()]
        if value.strip().startswith("$[") or (
                parts[:-1] in (["edit"], ["edit", "play mode"])
                and re.match(r"(play|pause|step|stop)\b", parts[-1])):
            return True
    return False


async def _editor_playing(ctx) -> bool | None:
    # Read the actual editor, including a user pressing Stop outside MCP.
    from services.tools._playtest_common import send_or_transport_failure

    try:
        response = await send_or_transport_failure(ctx, "get_editor_state", {})
        state = response["data"]["editor"]["play_mode"]
        if state.get("is_changing") is True:
            return True
        value = state.get("is_playing")
        return value if type(value) is bool else None
    except (KeyError, TypeError, AttributeError):
        return None


_RELOAD_POLL_S = 0.25
_AMBIGUOUS_TARGET = "Birden fazla Unity editörü bağlı ve hedef seçilmedi; istek gönderilmedi."


def is_server_only_tool(tool_name: str | None) -> bool:
    """True for tools the ledger marks `unity_target=None`: they never open the Unity project.

    The ledger, not the runtime registry: the registry also marks tools that do
    reach Unity (execute_custom_tool, unity_dialog, unity_window_capture) with
    unity_target=None, and those must stay checked.
    """
    entry = tool_entry(tool_name) if isinstance(tool_name, str) else None
    return bool(entry) and str(entry.get("note", "")).startswith("unity_target=None")


def _same_path(a: str, b: str) -> bool:
    if os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b)):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def select_session_by_path(paths: dict[str, str], project_path: str) -> tuple[str | None, str | None]:
    """The one session (of {session_id: project root}) that has `project_path` open, or an error text."""
    matches = [sid for sid, path in paths.items() if path and _same_path(path, project_path)]
    name = os.path.basename(os.path.normpath(project_path))
    if not matches:
        return None, f"Unity'de bu proje açık değil: {name}."
    if len(matches) > 1:
        return None, f"Bu proje Unity'de birden fazla kez açık: {name}; hangisine gönderileceği belirsiz."
    return matches[0], None


async def chat_workspace(conversation_id: int, tool: str | None = None) -> str | None:
    """The chat's workspace folder from the backend, or None on any failure."""
    body = {"conversation_id": conversation_id}
    if tool in _SCOPE_TOOLS:
        body["tool"] = tool
    try:
        async with httpx.AsyncClient(timeout=_CHECK_TIMEOUT) as client:
            resp = await client.post(
                f"{_BACKEND_URL}/mcp-chat-workspace",
                json=body,
                headers=_headers(),
            )
        if resp.status_code != 200:
            return None
        body = resp.json()
        workspace = body.get("workspace") if isinstance(body, dict) else None
        return workspace if isinstance(workspace, str) and workspace else None
    except Exception:
        return None


async def _resolve_project_path(ctx) -> str:
    # Lazy: manage_build imports the transport package, so a module-level
    # import here would be circular.
    from services.tools.manage_build import _target_project_path

    # A domain reload drops the editor's session for a moment; wait for it
    # like PluginHub._resolve_session_id does before calling the target unknown.
    deadline = time.monotonic() + PluginHub.session_wait_budget()
    while True:
        project_path = await _target_project_path(ctx) or ""
        if project_path or time.monotonic() >= deadline:
            return project_path
        await asyncio.sleep(_RELOAD_POLL_S)


async def project_scope_refusal(ctx, conversation_id: int | None,
                                check: ProjectCheck | None = None) -> str | None:
    if conversation_id is None or not os.environ.get("LOCAL_APP_TOKEN", ""):
        return None
    try:
        # Two editors and no named target never resolve into one, so no reload wait.
        from services.tools import get_unity_instance_from_context

        if not await get_unity_instance_from_context(ctx) and len(await PluginHub.session_project_paths()) >= 2:
            return _AMBIGUOUS_TARGET
    except Exception:
        return _UNREACHABLE
    project_path = await _resolve_project_path(ctx)
    request = {"conversation_id": conversation_id, "project_path": project_path}
    key = (conversation_id, project_path)
    now = time.monotonic()
    receipts = {}
    if check is None:
        cached = _cache.get(key)
        if cached is not None and now - cached[0] < _CACHE_TTL:
            return cached[1]
    else:
        check.project = os.path.normcase(os.path.realpath(project_path)) if project_path else ""
        ticket = uuid.uuid4().hex
        with _RECEIPT_LOCK:
            receipts = dict(_RECEIPTS.get(check.project, {}))
        needs_play_state = check.tool != "read_console" and (
            check.tool != "execute_menu_item" or _menu_needs_play_state(check.args)
        )
        playing = await _editor_playing(ctx) if needs_play_state else None
        request.update(tool=check.tool, args=check.args, operation_id=ticket,
                       receipts=receipts, playing=playing)
    try:
        async with httpx.AsyncClient(timeout=_CHECK_TIMEOUT) as client:
            resp = await client.post(
                f"{_BACKEND_URL}/mcp-project-check",
                json=request,
                headers=_headers(),
            )
        if resp.status_code != 200:
            return _UNREACHABLE
        body = resp.json()
        if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
            return _UNREACHABLE
        detail = body.get("detail")
        refusal = None if body["ok"] else (detail if isinstance(detail, str) and detail else _UNREACHABLE)
    except Exception:
        return _UNREACHABLE
    if check is not None:
        if body.get("receipt_expected") is True and not refusal:
            check.operation_id = ticket
        if body.get("receipts_applied") is True and receipts:
            with _RECEIPT_LOCK:
                pending = _RECEIPTS.get(check.project, {})
                for completed in receipts:
                    pending.pop(completed, None)
                if not pending:
                    _RECEIPTS.pop(check.project, None)
    else:
        for stale in [k for k, (stored, _) in _cache.items() if now - stored >= _CACHE_TTL]:
            del _cache[stale]
        _cache[key] = (now, refusal)
    return refusal
