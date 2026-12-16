"""The entire allowlist for authenticated team sessions, in either direction."""
from __future__ import annotations

import logging

from remote import team_link

VERSION = 1
logger = logging.getLogger(__name__)


def check_depth(note: dict) -> None:
    depth = note.get("depth") if isinstance(note, dict) else None
    if type(depth) is not int or depth not in (1, 2):
        raise team_link.TeamError("chain_limit")


def _handle(link: team_link.TeamLink, req: dict) -> dict:
    method = req.get("type")
    if method == "team_hello":
        link.accept_greeting(req)
        return link.greeting()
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
    if req.get("type") == "team_presence":
        return None
    try:
        if not isinstance(rid, str) or not rid:
            raise team_link.TeamError("not_allowed")
        return {"re": rid, "ok": True, "result": _handle(link, req)}
    except team_link.TeamError as exc:
        reply = {"re": rid, "ok": False, "error": exc.code}
        if exc.message != exc.code:
            reply["message"] = exc.message
        return reply
    except Exception:
        logger.exception("[team] inbox request failed")
        return {"re": rid, "ok": False, "error": "internal"}
