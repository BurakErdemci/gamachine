"""Shared scene and play ownership for Unity MCP chats."""
from dataclasses import dataclass, field
import json
import os
import re
from threading import RLock
from time import monotonic

import unity_lanes
import unity_tool_policy
from action_risk import _fold
from agentic import approval_policy

EDITORLESS_TOOLS = frozenset({
    "scene_visit", "play_session", "play_step", "play_run", "play_capture", "game_hooks", "read_console",
})
_PLAY_TOOLS = EDITORLESS_TOOLS - {"scene_visit", "read_console"} | {"run_playtest"}
_LOCK = RLock()
WAIT_TTL_S = 60
# Longer than approval + dispatch + a play mode transition. A missing receipt
# can expire, but elapsed time alone never proves the game has stopped.
CALL_TTL_S = 360


@dataclass(frozen=True)
class Owner:
    chat: int
    name: str
    helper: bool
    since: float = field(default_factory=lambda: monotonic(), compare=False)


@dataclass
class PlayLease:
    owner: Owner
    touched: float
    visiting: bool = False
    ended: bool = False
    pending: dict[str, "Operation"] = field(default_factory=dict)


@dataclass(frozen=True)
class Operation:
    owner: Owner
    scene: str | None = None
    release_scene: bool = False
    new_scene: bool = False
    new_play: bool = False
    started: float = field(default_factory=lambda: monotonic())


@dataclass(frozen=True)
class Waiter:
    intent: str
    last: float
    scene: str | None


_SCENES: dict[tuple[str, str], Owner] = {}
_HELD_RESULTS: dict[int, int] = {}
_PLAYS: dict[str, PlayLease] = {}
# Dict insertion order is the queue. Renewing a chat's entry keeps its place.
_WAITING: dict[str, dict[int, Waiter]] = {}


def _queue(project: str, now: float) -> dict:
    queue = _WAITING.get(project, {})
    for chat, waiter in list(queue.items()):
        if now - waiter.last >= WAIT_TTL_S:
            del queue[chat]
    if not queue:
        _WAITING.pop(project, None)
    return queue


def _scene_blocker(project: str, chat: int, waiter: Waiter) -> Owner | None:
    owner = _SCENES.get((project, waiter.scene))
    return owner if owner and owner.chat != chat else None


def _wait_info(project: str, queue: dict, chat: int, now: float) -> dict:
    lease = _PLAYS.get(project)
    blocker = _scene_blocker(project, chat, queue[chat])
    owner = lease.owner if lease else blocker
    return {"for": queue[chat].intent, "position": list(queue).index(chat) + 1,
            "holder": owner.name if owner else None,
            "held_s": int(now - owner.since) if owner else 0}


def wait_progress(chat: int) -> dict | None:
    with _LOCK:
        now = monotonic()
        for project in list(_WAITING):
            queue = _queue(project, now)
            if chat in queue:
                return _wait_info(project, queue, chat, now)
    return None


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


def _apply_receipts(project: str, receipts: dict, playing: bool | None, now: float) -> None:
    lease = _PLAYS.get(project)
    if not lease:
        return
    for ticket, op in list(lease.pending.items()):
        receipt = receipts.get(ticket)
        missing = not isinstance(receipt, dict)
        if missing:
            if now - op.started < CALL_TTL_S:
                continue
            receipt = {}
        scene_key = (project, op.scene)
        success = receipt.get("success") is True
        if (op.scene is not None and _SCENES.get(scene_key) == op.owner
                and (not op.owner.helper or op.release_scene and success
                     or op.new_scene and (missing or receipt.get("unsent") is True))):
            _SCENES.pop(scene_key, None)
        del lease.pending[ticket]
        if not lease.pending and (
            lease.visiting
            or playing is not True and receipt.get("playing") is False
            or op.new_play and receipt.get("unsent") is True
        ):
            _PLAYS.pop(project, None)
    if playing is False and not lease.pending:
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
    # Gate release takes the gate lock before the scene lock. Check a stale
    # owner's gate outside the scene lock, then match the lease again below.
    with _LOCK:
        prior = _PLAYS.get(project)
    idle_lease = None
    if prior and prior.owner.chat != chat and monotonic() - prior.touched >= CALL_TTL_S:
        from agentic import turn_runner
        if not turn_runner.busy(prior.owner.chat):
            idle_lease = prior
    with _LOCK:
        now = monotonic()
        _apply_receipts(project, receipts or {}, playing, now)
        lease = _PLAYS.get(project)
        needs_editor = tool == "scene_visit"
        play_start = play_stop = False
        scene = None
        target = None
        conflict = None
        release_scene = False
        for name, arguments in commands:
            if name == "scene_visit" and tool == "batch_execute":
                return "Call scene_visit directly so its scene can be reserved and its picture returned.", False
            relevant, starts, stops = _play_intent(name, arguments)
            needs_editor |= relevant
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
                    if (project, path) not in _SCENES:
                        return refusal, False
                    target, conflict = path, refusal
            action = _action(arguments)
            if name == "scene_visit" and action in ("edit", "copy", "publish", "discard"):
                # Unity validates the path again, including links.
                path = _scene_key(arguments.get("target"))
                if path is None:
                    return "scene_visit: use the plain scene path, such as Assets/Scenes/Main.unity.", False
                refusal = _scene_refusal(db, project, path, chat)
                if refusal:
                    if (project, path) not in _SCENES:
                        return refusal, False
                    target, conflict = path, refusal
                scene = path
                release_scene = action in ("publish", "discard")

        if not needs_editor:
            return None, False
        helper = db.get_subagent_by_child(chat)
        if helper and helper["status"] != "running":
            return f"{helper['name']}'s turn has ended. Resume the helper before using its tools.", False
        queue = _queue(project, now)
        # An owner must still be able to publish/discard a scene. Skip waiters
        # blocked on that scene until it is released, retaining their order.
        first = next((cid for cid, w in queue.items()
                      if cid == chat or not _scene_blocker(project, cid, w)), chat) == chat
        if lease:
            owner_chat = lease.owner.chat
            if (db.get_conversation_owner(owner_chat) is None
                    or (lease is idle_lease and now - lease.touched >= CALL_TTL_S
                        and not approval_policy.conversation_turn_in_flight(owner_chat))):
                lease.ended = True
            elif owner_chat == chat and first and not conflict:
                lease.ended = False
        # A stopped/crashed owner's game still has to exit. Only a standalone
        # stop through normal approval can recover it, never a batch of writes.
        recoverable = lease and lease.ended and not lease.pending and not lease.visiting
        recovery = recoverable and first and tool == "play_session" and play_stop
        owner_active = lease and lease.owner.chat == chat and not lease.ended
        if conflict or (not owner_active and not recovery and (lease or not first)):
            queue[chat] = Waiter("scene_visit" if tool == "scene_visit" else "play", now, target)
            _WAITING[project] = queue
            info = _wait_info(project, queue, chat, now)
            holder = f"{info['holder']} for {info['held_s']}s" if info["holder"] else "nobody (0s), reserved for #1"
            hint = " Call play_session(action='stop') to end the abandoned game first." if recoverable and first else ""
            return ((f"{conflict} " if conflict else "") +
                    f"Editor queue #{info['position']}, held by {holder}.{hint} "
                    f"retry in 3s (place expires after {WAIT_TTL_S}s without a retry)."), False
        if not recovery:
            queue.pop(chat, None)
            if not queue:
                _WAITING.pop(project, None)
        if lease:
            lease.touched = now
        if not (scene or play_start or play_stop or tool == "scene_visit"):
            return None, False
        owner = Owner(chat, helper["name"] if helper else db.get_conversation_title(chat) or f"chat #{chat}",
                      helper is not None)
        new_scene = bool(scene and (project, scene) not in _SCENES)
        if scene and (owner.helper or ticket):
            _SCENES.setdefault((project, scene), owner)
            _HELD_RESULTS.pop(chat, None)
        new_play = play_start and lease is None
        if not lease and (ticket or play_start):
            lease = _PLAYS[project] = PlayLease(owner, now, visiting=tool == "scene_visit")
        elif lease and play_start:
            lease.visiting = False
        if ticket:
            lease.pending[ticket] = Operation(owner, scene, release_scene, new_scene, new_play)
        return None, bool(ticket)


def release_play(chat: int) -> None:
    """End the turn's claim, retaining a barrier until Unity confirms edit mode."""
    with _LOCK:
        for project, queue in list(_WAITING.items()):
            queue.pop(chat, None)
            if not queue:
                del _WAITING[project]
        for lease in _PLAYS.values():
            if lease.owner.chat == chat:
                lease.ended = True


def release_unless_held(chat: int) -> None:
    with _LOCK:
        if chat in _HELD_RESULTS:
            release_play(chat)
        else:
            release_chat(chat)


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
            if helper is None or helper["status"] != "running":
                release_chat(chat)
            return


def release_chat(chat: int) -> None:
    with _LOCK:
        release_play(chat)
        _HELD_RESULTS.pop(chat, None)
        for key, owner in list(_SCENES.items()):
            if owner.chat == chat:
                del _SCENES[key]


def reset() -> None:
    with _LOCK:
        _SCENES.clear()
        _HELD_RESULTS.clear()
        _PLAYS.clear()
        _WAITING.clear()
