"""The entire allowlist for authenticated team sessions, in either direction."""
from __future__ import annotations

import logging

from agentic import team_board
from remote import team_link

VERSION = 1
BOARD_METHODS = ("team_board_get", "team_board_claim", "team_board_release")
logger = logging.getLogger(__name__)


def check_depth(note: dict) -> None:
    depth = note.get("depth") if isinstance(note, dict) else None
    if type(depth) is not int or depth not in (1, 2):
        raise team_link.TeamError("chain_limit")


def board(link: team_link.TeamLink, side: str, req: dict) -> dict:
    if link.role != "hub":
        raise team_link.TeamError("not_allowed")
    if not link.project:
        raise team_link.TeamError("not_bound")
    try:
        if req["type"] == "team_board_get":
            return team_board.get(link.db)
        chat = req.get("chat")
        if req["type"] == "team_board_claim":
            return team_board.claim(link.db, side, req.get("owner_name"), chat,
                                    req.get("paths"), req.get("doing"))
        if req["type"] == "team_board_release" and isinstance(chat, dict):
            return team_board.release(link.db, side, chat.get("id"), req.get("paths"))
        raise team_link.TeamError("bad_request")
    except team_board.BoardError as exc:
        raise team_link.TeamError(exc.code, exc.message, exc.conflicts) from exc


def _handle(link: team_link.TeamLink, req: dict) -> dict:
    method = req.get("type")
    if method == "team_hello":
        link.accept_greeting(req)
        return link.greeting()
    if method in BOARD_METHODS:
        link.require_online()
        return board(link, "peer", req)
    if method not in ("team_list_chats", "team_note"):
        raise team_link.TeamError("not_allowed")
    link.require_online()
    if not link.project:
        raise team_link.TeamError("not_bound")
    if method == "team_note":
        check_depth(req.get("note"))

    # Delivery may notify asyncio wake waiters on this loop. Acknowledge only
    # after the inbox has committed, using the local binding and device id.
    from agentic import team_inbox
    if method == "team_list_chats":
        return {"chats": team_inbox.list_shared_chats(link.db, link.project)}
    result = team_inbox.deliver(link.db, link.project, link.peer_id, req["note"])
    if "error" in result:
        raise team_link.TeamError(result["error"], result.get("message"))
    return result


def dispatch(link: team_link.TeamLink, req: dict) -> dict | None:
    rid = req.get("id")
    if req.get("type") == "team_presence" or (
            req.get("type") == "team_board_changed" and link.role == "peer"):
        return None
    try:
        if not isinstance(rid, str) or not rid:
            raise team_link.TeamError("not_allowed")
        return {"re": rid, "ok": True, "result": _handle(link, req)}
    except team_link.TeamError as exc:
        reply = {"re": rid, "ok": False, "error": exc.code}
        if exc.message != exc.code:
            reply["message"] = exc.message
        if exc.code == "conflict":
            reply["conflicts"] = exc.details
        return reply
    except Exception:
        logger.exception("[team] inbox request failed")
        return {"re": rid, "ok": False, "error": "internal"}
