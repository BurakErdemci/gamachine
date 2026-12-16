"""Local-token endpoints and in-process tool service for team notes."""
from __future__ import annotations

from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, StrictBool

from agentic import mailbox, team_inbox
from agentic.approval_policy import conversation_turn_in_flight
from auth_utils import _check_token, get_current_user

_OFFLINE = "Takım arkadaşın çevrimdışı; mesaj gitmedi."
_TRANSPORT_MESSAGES = {
    "offline": _OFFLINE,
    "timeout": "Takım arkadaşı zamanında yanıt vermedi. Teslimat doğrulanamadı.",
    "not_linked": "Takım bağlantısı kurulmadı.",
    "version": "Takım arkadaşının Gamachine sürümü uyumsuz",
}
_ERROR_STATUS = {
    "unknown_chat": 404, "empty": 400, "too_long": 400, "chain_limit": 409,
    "rate_limited": 429, "not_bound": 409, "not_linked": 409, "offline": 503,
    "timeout": 504, "version": 409,
}


def _error(code: str, message: str | None = None) -> HTTPException:
    if not message:
        message = _TRANSPORT_MESSAGES.get(code) or team_inbox.ERRORS.get(code, code)
    return HTTPException(_ERROR_STATUS.get(code, 502), {"code": code, "message": message})


def _transport():
    # The peer transport is provided by the team link module at merge.
    try:
        from remote.team_link import TeamError, get_link
    except ModuleNotFoundError as exc:
        if exc.name != "remote.team_link":
            raise
        raise _error("not_linked") from exc
    link = get_link()
    if link is None:
        raise _error("not_linked")
    return link, TeamError


def _chat_text(state: str, name: str | None, chats: list[dict]) -> str:
    label = {
        "off": "Bağlı değil", "connecting": "Bağlanıyor", "online": "Çevrimiçi",
        "teammate_offline": "Takım arkadaşı çevrimdışı", "version_mismatch": "Sürüm uyumsuz",
    }.get(state, state)
    header = f"Takım bağlantısı · {label}"
    if name:
        header += f" · {mailbox.clean_title(name)}"
    lines = [
        f'#{chat["id"]} "{mailbox.clean_title(chat["title"])}" '
        f'({"çalışıyor" if chat["busy"] else "boşta"})'
        for chat in chats
    ]
    return "\n".join([header, *(lines or ["Paylaşılan sohbet yok."])])


class TeamMail:
    def __init__(self, db):
        self.db = db

    def require_chat(self, conversation_id, user_id: int) -> None:
        if (type(conversation_id) is not int or not 0 < conversation_id < 2**63
                or self.db.get_conversation_owner(conversation_id) != user_id):
            raise _error("unknown_chat", "Sohbet bulunamadı.")

    async def chats(self, conversation_id: int | None, user_id: int) -> dict:
        if conversation_id is not None:
            self.require_chat(conversation_id, user_id)
            if self.db.get_side_of(conversation_id) is not None:
                raise HTTPException(403, "Yan sohbet salt okunur; takım sohbetleri listelenmedi.")
        try:
            link, team_error = _transport()
        except HTTPException as exc:
            if exc.detail["code"] != "not_linked":
                raise
            return {"state": "off", "teammate": None, "chats": [],
                    "text": _chat_text("off", None, [])}
        status = link.status()
        state = status["state"]
        name = status.get("teammate")
        chats = []
        if state == "online":
            try:
                chats = await link.list_remote_chats()
            except team_error as exc:
                raise _error(exc.code, exc.message) from exc
        return {"state": state, "teammate": name, "chats": chats,
                "text": _chat_text(state, name, chats)}

    async def send(self, conversation_id, to, body, user_id: int) -> dict:
        self.require_chat(conversation_id, user_id)
        if self.db.get_side_of(conversation_id) is not None:
            raise HTTPException(403, "Yan sohbet salt okunur; not gönderilmedi.")
        if not conversation_turn_in_flight(conversation_id):
            raise HTTPException(403, "Not yalnız şu an çalışan bir sohbetten gönderilebilir.")
        if type(to) is not int or not 0 < to < 2**63:
            raise _error("unknown_chat")
        if code := team_inbox.body_error(body):
            raise _error(code)
        depth = team_inbox.turn_depth(conversation_id) + 1
        if depth > mailbox.MAX_DEPTH:
            raise _error("chain_limit")
        link, team_error = _transport()
        note = {
            "uuid": str(uuid4()), "to": to, "body": body.strip(), "depth": depth,
            "from_chat": {"id": conversation_id, "title": self.db.get_conversation_title(conversation_id)},
            "from_name": self.db.get_setting("team.name") or team_inbox.TEAMMATE,
        }
        try:
            result = await link.send_note(note)
        except team_error as exc:
            raise _error(exc.code, exc.message) from exc
        return {**result, "message": "Gönderildi."}


_service: TeamMail | None = None


def get_service() -> TeamMail | None:
    return _service


class _AutoWake(BaseModel):
    enabled: StrictBool


def create_team_mail_router(db) -> APIRouter:
    global _service
    router = APIRouter(prefix="/team")
    service = _service = TeamMail(db)

    @router.get("/chats")
    async def chats(conversation_id: Optional[int] = None,
                    x_session_token: str = Header(alias="X-Session-Token", default="")):
        user_id, _ = get_current_user(db, x_session_token)
        return await service.chats(conversation_id, user_id)

    @router.post("/send")
    async def send(body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        user_id, _ = get_current_user(db, x_session_token)
        return await service.send(body.get("conversation_id"), body.get("to"), body.get("body"), user_id)

    @router.get("/auto-wake")
    async def get_auto_wake(x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        return {"enabled": team_inbox.auto_wake_enabled(db)}

    @router.put("/auto-wake")
    async def put_auto_wake(body: _AutoWake,
                            x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        db.set_setting(team_inbox.AUTO_WAKE_SETTING, "1" if body.enabled else "0")
        return {"enabled": body.enabled}

    return router
