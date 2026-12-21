"""Shared scene and play ownership for Unity MCP chats."""
from dataclasses import dataclass, field
import json
import os
import re
from threading import RLock

import unity_lanes
import unity_tool_policy
from action_risk import _fold

EDITORLESS_TOOLS = frozenset({
    "scene_visit", "play_session", "play_step", "play_run", "play_capture", "game_hooks", "read_console",
})
_PLAY_TOOLS = EDITORLESS_TOOLS - {"scene_visit", "read_console"} | {"run_playtest"}
_LOCK = RLock()


@dataclass(frozen=True)
class Owner:
    chat: int
    name: str
    helper: bool


@dataclass
class PlayLease:
    owner: Owner
    pending: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Operation:
    owner: Owner
    project: str
    play_start: bool = False
    play_stop: bool = False
    scene: str | None = None
    release_scene: bool = False
    new_scene: bool = False
    new_play: bool = False


_SCENES: dict[tuple[str, str], Owner] = {}
_HELD_RESULTS: dict[int, int] = {}
_PLAYS: dict[str, PlayLease] = {}
_OPERATIONS: dict[str, Operation] = {}


def _project_key(project: str) -> str:
    return os.path.normcase(os.path.realpath(project))


def _scene_key(path) -> str | None:
    if not isinstance(path, str):
        return None
    parts = path.replace(chr(92), "/").split("/")
    if (parts[0].casefold() != "assets" or not parts[-1].lower().endswith(".unity")
            # Windows drops a trailing dot or space and may resolve an 8.3 short name.
            or any(part != part.rstrip(". ") or not part or re.search(r"~\d", part) for part in parts)
            or ":" in path or chr(0) in path):
        return None
    return "/".join(parts).casefold()


def _scene_refusal(db, project: str, scene: str, chat: int) -> str | None:
    owner = _SCENES.get((project, scene))
    if owner is not None and owner.chat != chat:
        if owner.helper and db.get_subagent_by_child(owner.chat) is None:
            _SCENES.pop((project, scene), None)
        else:
            return f"{scene} is owned by {owner.name}. Wait for their result or use a different scene."
    for lane in db.lane_operations(project):
        if lane["child_conv"] != chat and unity_lanes.claim_overlap([scene], lane["claims"]):
            row = db.get_subagent_by_child(lane["child_conv"])
            name = row["name"] if row else lane["lane"]
            return f"{scene} is claimed by {name} in lane {lane['lane']}. Choose another scene or finish that lane."
    return None


def lane_claim_refusal(db, project: str, claims: list, chat: int | None) -> str | None:
    with _LOCK:
        for (root, scene), owner in _SCENES.items():
            if root == project and owner.chat != chat and unity_lanes.claim_overlap([scene], claims):
                if not owner.helper or db.get_subagent_by_child(owner.chat) is not None:
                    return f"{scene} is owned by {owner.name}. Wait for their result or reserve a different file."
    return None


class _ConflictingParameters(ValueError):
    pass


def _fold_params(params: dict) -> dict:
    folded = {}
    for key, value in params.items():
        name = _fold(key)
        if name is None:
            continue
        if name in folded and json.dumps(folded[name], sort_keys=True) != json.dumps(value, sort_keys=True):
            raise _ConflictingParameters(f"Conflicting spellings for '{name}'.")
        folded[name] = value
    return folded


def _fold_step(step: dict) -> dict:
    command = _fold_params(step)
    if isinstance(command.get("params"), dict):
        command["params"] = _fold_params(command["params"])
    return command


def _commands(tool: str, params: dict, depth: int = 0):
    yield tool, params
    if tool != "batch_execute" or depth >= 8:
        return
    commands = params.get("commands")
    if not isinstance(commands, list):
        return
    for step in commands:
        if isinstance(step, dict):
            command = _fold_step(step)
            name, inner = command.get("tool"), command.get("params")
            if isinstance(name, str):
                yield from _commands(name, inner if isinstance(inner, dict) else {}, depth + 1)


def _action(params: dict) -> str | None:
    action = params.get("action")
    return action.lower() if isinstance(action, str) else None


def play_menu_item(path: str) -> str | None:
    """`play`, `pause`, `step` or `stop` when a menu path controls play mode, however it is spelled.
    project_scope.py in the Unity server carries the same rule."""
    parts = [part.strip() for part in path.casefold().split("/") if part.strip()]
    if parts[:-1] not in (["edit"], ["edit", "play mode"]):
        return None
    match = re.match(r"(play|pause|step|stop)\b(?! mode$)", parts[-1])
    return match[1] if match else None


def _play_intent(tool: str, params: dict) -> tuple[bool, bool, bool]:
    action = _action(params)
    action_reference = bool(action and action.startswith("$["))
    if tool == "manage_editor":
        starts = action == "play" or action_reference
        return starts or action in ("pause", "stop"), starts, action == "stop"
    if tool == "execute_menu_item":
        path = params.get("menupath")
        if isinstance(path, str):
            if path.strip().startswith("$["):
                return True, True, False
            item = play_menu_item(path)
            return item is not None, item == "play", item == "stop"
    if tool == "run_tests":
        mode = str(params.get("mode", "")).casefold()
        enters = mode == "playmode" or mode.startswith("$[")
        return enters, enters, False
    if tool == "run_playtest":
        return True, action in (None, "start", "fixtures") or action_reference, False
    if tool == "play_session":
        return True, action == "start" or action_reference, action == "stop"
    return tool in _PLAY_TOOLS, False, False


def _apply_receipts(project: str, receipts: dict) -> None:
    for ticket, receipt in receipts.items():
        op = _OPERATIONS.get(ticket)
        if op is None or op.project != project or not isinstance(receipt, dict):
            continue
        del _OPERATIONS[ticket]
        scene_key = (project, op.scene)
        success = receipt.get("success") is True
        if (op.scene is not None and _SCENES.get(scene_key) == op.owner
                and (not op.owner.helper or op.release_scene and success
                     or op.new_scene and receipt.get("unsent") is True)):
            _SCENES.pop(scene_key, None)
        lease = _PLAYS.get(project)
        if lease is None or lease.owner != op.owner:
            continue
        lease.pending.discard(ticket)
        if not lease.pending and (
            receipt.get("playing") is False
            or op.play_stop and not op.play_start and success
            or op.new_play and receipt.get("unsent") is True
        ):
            _PLAYS.pop(project, None)


def admit(db, project: str, chat: int, tool: str, params: dict, *,
          ticket: str | None = None, playing: bool | None = None,
          receipts: dict | None = None) -> tuple[str | None, bool]:
    """Apply finished call outcomes and reserve ownership before approval."""
    try:
        params = _fold_params(params)
        commands = list(_commands(tool, params))
        steps = params.get("steps") if tool == "scene_visit" and _action(params) == "edit" else None
        if isinstance(steps, list):
            steps = [_fold_step(step) if isinstance(step, dict) else step for step in steps]
    except _ConflictingParameters as exc:
        return str(exc), False
    if steps is not None:
        if not isinstance(steps, list):
            return "scene_visit: 'steps' must be a list.", False
        policy = unity_tool_policy._load()
        if policy is None or not hasattr(policy, "validate_scene_visit_step_tools"):
            return "scene_visit: step tool policy is unavailable.", False
        try:
            policy.validate_scene_visit_step_tools(steps)
        except policy.SceneVisitBadStep as exc:
            return str(exc), False
    project = _project_key(project)
    with _LOCK:
        _apply_receipts(project, receipts or {})
        lease = _PLAYS.get(project)
        if lease is not None and (db.get_conversation_owner(lease.owner.chat) is None
                                  or playing is False and not lease.pending):
            _PLAYS.pop(project, None)
            lease = None

        play_start = play_stop = False
        scene = None
        release_scene = False
        for name, arguments in commands:
            if name == "scene_visit" and tool == "batch_execute":
                return "Call scene_visit directly so its scene can be reserved and its picture returned.", False
            relevant, starts, stops = _play_intent(name, arguments)
            if (relevant or name == "scene_visit") and lease and lease.owner.chat != chat:
                return f"Busy, played by {lease.owner.name}; retry after they stop.", False
            play_start |= starts
            play_stop |= stops
            if name == "play_session" and starts:
                named = arguments.get("scene")
                named = named.strip() if isinstance(named, str) else named
                path = _scene_key(named)
                if named and path is None:
                    # Unity would resolve this spelling to a scene that may belong to someone else.
                    return "play_session: use the plain scene path, such as Assets/Scenes/Main.unity.", False
                refusal = _scene_refusal(db, project, path, chat) if path else None
                if refusal:
                    return refusal, False
            action = _action(arguments)
            if name == "scene_visit" and action in ("edit", "copy", "publish", "discard"):
                # Unity validates the path again, including links.
                path = _scene_key(arguments.get("target"))
                if path is None:
                    return "scene_visit: use the plain scene path, such as Assets/Scenes/Main.unity.", False
                refusal = _scene_refusal(db, project, path, chat)
                if refusal:
                    return refusal, False
                scene = path
                release_scene = action in ("publish", "discard")

        if not (scene or play_start or play_stop):
            return None, False
        helper = db.get_subagent_by_child(chat)
        if helper and helper["status"] != "running":
            return f"{helper['name']}'s turn has ended. Resume the helper before using its tools.", False
        owner = Owner(chat, helper["name"] if helper else db.get_conversation_title(chat) or f"chat #{chat}",
                      helper is not None)
        new_scene = bool(scene and (project, scene) not in _SCENES)
        if scene and (owner.helper or ticket):
            _SCENES[(project, scene)] = owner
            _HELD_RESULTS.pop(chat, None)
        new_play = play_start and lease is None
        if new_play:
            lease = _PLAYS[project] = PlayLease(owner)
        if ticket:
            if lease and (play_start or play_stop):
                lease.pending.add(ticket)
            _OPERATIONS[ticket] = Operation(owner, project, play_start, play_stop,
                                             scene, release_scene, new_scene, new_play)
        elif play_stop and not play_start:
            _PLAYS.pop(project, None)
        return None, bool(ticket)


def release_play(chat: int) -> None:
    with _LOCK:
        for project, lease in list(_PLAYS.items()):
            if lease.owner.chat == chat:
                del _PLAYS[project]
        for ticket, operation in list(_OPERATIONS.items()):
            if operation.owner.chat == chat and operation.scene is None:
                del _OPERATIONS[ticket]


def hold_scene_until_result_queued(chat: int, message_id: int) -> None:
    with _LOCK:
        if any(owner.chat == chat for owner in _SCENES.values()):
            _HELD_RESULTS[chat] = message_id


def held_result_queued(db, message_id: int) -> None:
    with _LOCK:
        for chat, held_id in list(_HELD_RESULTS.items()):
            if held_id != message_id:
                continue
            del _HELD_RESULTS[chat]
            helper = db.get_subagent_by_child(chat)
            if helper is not None and helper["status"] != "running":
                release_chat(chat)
            return


def release_chat(chat: int) -> None:
    with _LOCK:
        release_play(chat)
        _HELD_RESULTS.pop(chat, None)
        for key, owner in list(_SCENES.items()):
            if owner.chat == chat:
                del _SCENES[key]
        for ticket, operation in list(_OPERATIONS.items()):
            if operation.owner.chat == chat:
                del _OPERATIONS[ticket]


def reset() -> None:
    with _LOCK:
        _SCENES.clear()
        _HELD_RESULTS.clear()
        _PLAYS.clear()
        _OPERATIONS.clear()
