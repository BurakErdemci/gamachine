"""Sub-agent routes: what the agent_* MCP tools call (agentic/subagents.py).

The unityai server and the Claude agents server call these with the app token
and the chat they were spawned for, like the mailbox routes. The caller chat
must be one of the local user's ordinary chats, not a side chat and not a
sub-agent's own chat (depth 1); a sub-agent is only reachable from the chat
that started it. Calls that change something also need a turn of the caller
in flight: a tool call only comes out of a running turn.

The desktop UI calls list, overview and fuse with the app token. Continue
and say also require the UI secret. The JSON contract is in
SUBAGENTS_API.md next to this file.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, Header, HTTPException

from agentic import approval_mode, subagent_cleanup, subagents
from auth_utils import _check_token, get_current_user

logger = logging.getLogger(__name__)

# What a row of the chat list needs of a running helper's progress.
_ROW_PROGRESS = ("phase", "step", "steps_done", "idle_s")
_NOT_FOUND = "Sohbet bulunamadı."
_DEPTH = "A sub-agent cannot start or manage sub-agents (depth 1). / Alt ajan alt ajan yönetemez."


def _turn_in_flight(conv_id: int) -> bool:
    from agentic.approval_policy import conversation_turn_in_flight
    if conversation_turn_in_flight(conv_id):
        return True
    try:
        # A Claude continuation can bypass AgentRunner. A stream turn can
        # outlive it after Stop. A background task alone grants neither.
        from providers.claude_sdk_session import peek_session
        sess = peek_session(conv_id)
        return sess is not None and (
            sess.trusted_unprompted_turn is True or sess.trusted_stream_turn is True
        )
    except Exception:
        return False


def _as_id(value: Any) -> Any:
    """A chat or agent id as JSON may carry it: an int, or a string of digits
    (the desktop renderer sends ids it read from the DOM as strings)."""
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return value


def create_subagent_router(db: Any,
                           list_models: Optional[Callable[..., Awaitable[dict]]] = None) -> APIRouter:
    router = APIRouter()

    def _caller(token: str, conv_id: Any, live: bool = False) -> int:
        """The local user id when `conv_id` may manage sub-agents."""
        user_id, _ = get_current_user(db, token)
        try:
            owner = db.get_conversation_owner(conv_id) if type(conv_id) is int else None
        except Exception:
            owner = None
        if type(owner) is not int or owner != user_id:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        if db.get_side_of(conv_id) is not None:
            raise HTTPException(status_code=403, detail="A side chat cannot use sub-agents.")
        # Read directly: a failed lookup must refuse (500), not pass as "not a child".
        if db.get_agent_of(conv_id) is not None:
            raise HTTPException(status_code=403, detail=_DEPTH)
        if live and not _turn_in_flight(conv_id):
            raise HTTPException(status_code=403,
                                detail="Sub-agents are managed only from a chat's running turn.")
        return user_id

    async def _catalog() -> dict:
        if list_models is None:
            return {}
        try:
            # No cloud merge: sub-agents are CLI models only.
            return await list_models(None)
        except Exception:
            logger.exception("[subagents] model catalog not read")
            return {}

    def _refused(exc: subagents.SubagentError) -> HTTPException:
        detail: Any = exc.message
        if exc.extra:
            detail = {"message": exc.message, "code": exc.code, **exc.extra}
        return HTTPException(status_code=exc.status, detail=detail)

    @router.get("/subagents/models")
    async def subagent_models(conversation_id: Optional[int] = None,
                              x_session_token: str = Header(alias="X-Session-Token", default="")):
        user_id = _caller(x_session_token, conversation_id)
        return {"text": subagents.models_text(user_id, await _catalog())}

    @router.post("/subagents/start")
    async def subagent_start(body: dict,
                             x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        parent = _as_id(body.get("conversation_id"))
        user_id = _caller(x_session_token, parent, live=True)
        catalog = await _catalog()
        try:
            return subagents.start(parent, user_id, model=body.get("model"),
                                   effort=body.get("effort"), brief=body.get("brief"),
                                   name=body.get("name"), catalog=catalog,
                                   lane=body.get("lane"), lane_mode=body.get("lane_mode", "editorless"),
                                   claimed_files=body.get("claimed_files"))
        except subagents.SubagentError as exc:
            raise _refused(exc)

    @router.post("/subagents/message")
    async def subagent_message(body: dict,
                               x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        parent = _as_id(body.get("conversation_id"))
        _caller(x_session_token, parent, live=True)
        try:
            return subagents.message(parent, _as_id(body.get("agent_id")), body.get("text"))
        except subagents.SubagentError as exc:
            raise _refused(exc)

    @router.post("/subagents/say")
    async def subagent_say(body: dict,
                           x_session_token: str = Header(alias="X-Session-Token", default=""),
                           x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default="")):
        _check_token(x_session_token)
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Only the user interface can send a user's message.")
        parent = _as_id(body.get("conversation_id"))
        _caller(x_session_token, parent)
        try:
            receipt = subagents.message(parent, _as_id(body.get("agent_id")), body.get("text"), from_user=True)
            subagents.on_progress(parent)
            return receipt
        except subagents.SubagentError as exc:
            raise _refused(exc)

    @router.post("/subagents/stop")
    async def subagent_stop(body: dict,
                            x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        parent = _as_id(body.get("conversation_id"))
        # No running turn needed: the desktop's and the phone's Stop buttons call this
        # with the same app token as the agent tool, and a stop is always safe.
        _caller(x_session_token, parent)
        try:
            return await subagents.stop(parent, _as_id(body.get("agent_id")))
        except subagents.SubagentError as exc:
            raise _refused(exc)

    @router.post("/subagents/close")
    async def subagent_close(body: dict,
                             x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        parent = _as_id(body.get("conversation_id"))
        _caller(x_session_token, parent)
        try:
            return await subagents.close(parent, _as_id(body.get("agent_id")))
        except subagents.SubagentError as exc:
            raise _refused(exc)

    @router.post("/subagents/lane-merge")
    async def subagent_lane_merge(body: dict,
                                  x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        parent = _as_id(body.get("conversation_id"))
        user_id = _caller(x_session_token, parent, live=True)
        try:
            return await subagents.merge_lane(parent, user_id, body.get("lane"),
                                              commit_pending=body.get("commit_pending") is True,
                                              operation_id=body.get("operation_id"))
        except subagents.SubagentError as exc:
            raise _refused(exc)

    @router.get("/subagents/list")
    async def subagent_list(conversation_id: Optional[int] = None,
                            x_session_token: str = Header(alias="X-Session-Token", default=""),
                            agent_id: Optional[int] = None):
        if agent_id is not None:
            _caller(x_session_token, conversation_id)
            try:
                return subagents.result(conversation_id, agent_id)
            except subagents.SubagentError as exc:
                raise _refused(exc)
        user_id, _ = get_current_user(db, x_session_token)
        cutoff = time.time() - 86400
        state, rows = db.subagent_poll(conversation_id, user_id, cutoff, subagents.helper_protection_snapshot())
        if state is None or state[0] != user_id:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        if state[1] is not None:
            raise HTTPException(status_code=403, detail="A side chat cannot use sub-agents.")
        if state[2] is not None:
            raise HTTPException(status_code=403, detail=_DEPTH)
        for row in rows:
            row["progress"] = subagents.row_progress(row)
            row["context"] = subagents.row_context(row)
            row["pictures"] = [] if row["older"] or row["dismissed"] else subagents.row_pictures(row)
            row.pop("queued_input", None)
        return {"agents": rows, "fuse": subagents.fuse_state(conversation_id, held=state[3]),
                "text": subagents.list_text(conversation_id, rows)}

    @router.get("/subagents/overview")
    async def subagent_overview(x_session_token: str = Header(alias="X-Session-Token", default=""),
                                conversation_id: Optional[int] = None, older: bool = False,
                                cursor: Optional[str] = None):
        user_id, _ = get_current_user(db, x_session_token)
        page = None
        if older:
            _caller(x_session_token, conversation_id)
            if cursor is not None:
                try:
                    at, agent = cursor.split(":", 1)
                    page = (float(at), int(agent))
                    if not math.isfinite(page[0]) or page[1] <= 0 or page[1] >= 2 ** 63:
                        raise ValueError
                except ValueError:
                    raise HTTPException(status_code=422, detail="Invalid sub-agent cursor.")
        rows, counts, next_page = db.subagent_overview(
            user_id, time.time() - 86400, subagents.helper_protection_snapshot(),
            conversation_id if older else None, page)
        for row in rows:
            full = subagents.row_progress(row)
            row["context"] = subagents.row_context(row)
            row["progress"] = full and {k: full.get(k) for k in _ROW_PROGRESS}
            if full and "wait" in full:
                row["progress"]["wait"] = full["wait"]
            row.pop("queued_input", None)
            if "protected" in row:
                row["protected"] = bool(row["protected"])
        if older:
            return {"agents": rows, "cursor": f"{next_page[0]}:{next_page[1]}" if next_page else None}
        return {"agents": rows, "older": counts}

    def _dismiss_target(body: dict, token: str) -> tuple:
        parent = _as_id(body.get("conversation_id"))
        _caller(token, parent)
        agent = _as_id(body.get("agent_id"))
        if agent is not None:
            row = db.get_subagent(agent) if type(agent) is int and 0 < agent < 2 ** 63 else None
            if row is None or row["parent_conv"] != parent:
                raise HTTPException(status_code=404, detail="Sub-agent not found in this chat.")
        return parent, agent

    @router.post("/subagents/dismiss")
    async def subagent_dismiss(body: dict,
                               x_session_token: str = Header(alias="X-Session-Token", default="")):
        parent, agent = _dismiss_target(body, x_session_token)
        at = time.time()
        ids = db.dismiss_subagents(parent, agent, at, subagents.waiting_card_snapshot())
        return {"dismissed": len(ids), **({"dismissed_at": at, "agent_ids": ids} if ids else {})}

    @router.post("/subagents/restore")
    async def subagent_restore(body: dict,
                               x_session_token: str = Header(alias="X-Session-Token", default="")):
        parent, agent = _dismiss_target(body, x_session_token)
        at = body.get("dismissed_at")
        if at is not None and (type(at) not in (int, float) or not 0 < at < 1e12):
            raise HTTPException(status_code=422, detail="Invalid dismissal time.")
        return {"restored": db.restore_finished_subagents(parent, agent, dismissed_at=at)}

    @router.get("/subagents/retention")
    async def subagent_retention(x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        return {"days": subagent_cleanup.retention_days(db.get_setting(subagent_cleanup.RETENTION_SETTING))}

    @router.post("/subagents/retention")
    async def set_subagent_retention(body: dict,
                                     x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        days = body.get("days")
        if type(days) is not int or days not in subagent_cleanup.RETENTION_OPTIONS:
            raise HTTPException(status_code=422, detail="Retention days must be 0, 7, 30 or 90.")
        db.set_setting(subagent_cleanup.RETENTION_SETTING, str(days))
        return {"days": days}

    @router.get("/subagents/fuse")
    async def subagent_fuse(conversation_id: Optional[int] = None,
                            x_session_token: str = Header(alias="X-Session-Token", default="")):
        _caller(x_session_token, conversation_id)
        return subagents.fuse_state(conversation_id)

    @router.post("/subagents/continue")
    async def subagent_continue(body: dict,
                                x_session_token: str = Header(alias="X-Session-Token", default=""),
                                x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default="")):
        """Only the desktop or a paired phone may release held results."""
        _check_token(x_session_token)
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Only the user interface can continue.")
        parent = _as_id(body.get("conversation_id")) if isinstance(body, dict) else None
        _caller(x_session_token, parent)
        try:
            return subagents.continue_held(parent, in_flight=_turn_in_flight)
        except subagents.SubagentError as exc:
            # The UI tells the refusals apart by code.
            raise HTTPException(status_code=exc.status,
                                detail={"message": exc.message, "code": exc.code, **exc.extra})

    @router.get("/subagents/result")
    async def subagent_result(conversation_id: Optional[int] = None, agent_id: Optional[int] = None,
                              x_session_token: str = Header(alias="X-Session-Token", default="")):
        _caller(x_session_token, conversation_id)
        try:
            return subagents.result(conversation_id, agent_id)
        except subagents.SubagentError as exc:
            raise _refused(exc)

    return router
