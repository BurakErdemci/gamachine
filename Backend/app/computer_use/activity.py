"""Latest computer action per conversation, for the desktop's live presence.

In memory only: the desktop polls it once a second to decide whether to show
the live indicator and which window to mirror. Only calls that were let
through (allowed outright or approved on a card) count: a denied or pending
call drove nothing, and mirroring a refused app's window would show the user
something the agent was never allowed to touch.
A finished turn is ended explicitly so the desktop drops the live presence at once.
"""
import threading
import time

ACTIVE_SECONDS = 15.0
# The driver RPC has a 130 s read timeout. A lost completion must expire too.
INPUT_SECONDS = 135.0
SCREEN_TOOLS = frozenset("computer_" + name for name in (
    "click double_click right_click type_text press_key hotkey scroll drag set_value "
    "run_steps launch_app invoke_menu bring_to_front"
).split())
# A conversation silent this long is forgotten, so the map cannot grow forever.
FORGET_SECONDS = 3600.0
RECORDED_DECISIONS = ("allow", "approved")

_lock = threading.Lock()
_conversations = {}


def _int_or_none(value):
    return value if type(value) is int else None


def _str_or_none(value):
    return value if isinstance(value, str) and value else None


def record(conversation_id, tool, params, decision, now=None, *, input_id=None, input_tool=None):
    """Remember one computer call; ignored unless it was let through."""
    if decision not in RECORDED_DECISIONS:
        return
    if type(conversation_id) is not int or conversation_id <= 0:
        return
    if not isinstance(params, dict):
        params = {}
    now = time.time() if now is None else now
    action = {
        "tool": tool if isinstance(tool, str) else None,
        "bundle_id": _str_or_none(params.get("bundle_id")),
        "app_name": _str_or_none(params.get("app_name")),
        "pid": _int_or_none(params.get("pid")),
        "window_id": _int_or_none(params.get("window_id")),
        "at": int(now * 1000),
        "decision": decision,
        # The call takes the real mouse or keyboard, or raises the window (server.py `_foreground`).
        "foreground": params.get("foreground") is True,
    }
    with _lock:
        for cid, entry in list(_conversations.items()):
            if now - entry["last_at"] > FORGET_SECONDS:
                del _conversations[cid]
        entry = _conversations.get(conversation_id)
        if entry is not None:
            _expire_inputs(entry, now)
        if entry is None or "ended_at" in entry or (not entry["inputs"] and now - entry["last_at"] > ACTIVE_SECONDS):
            entry = {"started_at": now, "target": None, "last_screen": None, "inputs": {}, "last_input": None}
            _conversations[conversation_id] = entry
        entry["last_at"] = now
        entry["last"] = action
        if isinstance(tool, str) and tool.rsplit("__", 1)[-1] in SCREEN_TOOLS:
            entry["last_screen"] = action
        # Pid-less tools (app list, clipboard) keep mirroring the last window.
        if action["pid"] is not None:
            entry["target"] = {key: action[key] for key in ("bundle_id", "app_name", "pid", "window_id")}
        if input_id is not None:
            entry["inputs"][input_id] = {
                "start_at": now, "end_at": None, "tool": input_tool or tool, "target": entry["target"],
            }


def _finish_input(entry, token, now):
    movement = entry["inputs"].pop(token)
    movement["end_at"] = now
    if entry["last_input"] is None or movement["start_at"] >= entry["last_input"]["start_at"]:
        entry["last_input"] = movement
    entry["last_at"] = max(entry["last_at"], now)


def _expire_inputs(entry, now):
    for token, movement in list(entry["inputs"].items()):
        expires = movement["start_at"] + INPUT_SECONDS
        if now >= expires:
            # A lost completion cannot extend either foreground time or activity after this deadline.
            entry["inputs"].pop(token)


def finish_input(conversation_id, input_id, now=None):
    """Finish only the dispatch that started with this token."""
    now = time.time() if now is None else now
    with _lock:
        entry = _conversations.get(conversation_id)
        if entry is not None:
            _expire_inputs(entry, now)
            if input_id in entry["inputs"]:
                _finish_input(entry, input_id, now)


def end(conversation_id, now=None):
    """End an existing conversation's live presence when its turn finishes."""
    if type(conversation_id) is not int or conversation_id <= 0:
        return
    now = time.time() if now is None else now
    with _lock:
        entry = _conversations.get(conversation_id)
        if entry is not None:
            _expire_inputs(entry, now)
            for input_id in list(entry["inputs"]):
                _finish_input(entry, input_id, now)
            entry["ended_at"] = now


def snapshot(now=None):
    """The most recently active conversation, or an inactive answer.

    Times are epoch milliseconds, the unit the desktop clock uses.
    """
    now = time.time() if now is None else now
    with _lock:
        best = owner = None
        for cid, entry in _conversations.items():
            if "ended_at" in entry:
                continue
            _expire_inputs(entry, now)
            for movement in entry["inputs"].values():
                if owner is None or movement["start_at"] >= owner[2]["start_at"]:
                    owner = (cid, entry, movement)
            if now - entry["last_at"] <= ACTIVE_SECONDS and (best is None or entry["last_at"] > best[1]["last_at"]):
                best = (cid, entry)
        if owner is not None:
            cid, entry, movement = owner
            target = movement["target"]
        elif best is not None:
            cid, entry = best
            movement = entry["last_input"]
            target = entry["target"]
        else:
            ended = any("ended_at" in entry and now - entry["ended_at"] <= ACTIVE_SECONDS
                        for entry in _conversations.values())
            return {"active": False, "conversation_id": None, "started_at": None,
                    "last": None, "target": None, "ended": ended}
        return {
            "active": True,
            "ended": False,
            "conversation_id": cid,
            "started_at": int(entry["started_at"] * 1000),
            "last": dict(entry["last"]),
            "target": dict(target) if target else None,
            "last_screen": dict(entry["last_screen"]) if entry["last_screen"] else None,
            "foreground": None if movement is None else {
                "tool": movement["tool"],
                "start_at": int(movement["start_at"] * 1000),
                "end_at": int(movement["end_at"] * 1000) if movement["end_at"] is not None else None,
                "expires_at": int((movement["start_at"] + INPUT_SECONDS) * 1000),
            },
        }


def reset():
    with _lock:
        _conversations.clear()
