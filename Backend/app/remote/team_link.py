"""One live, project-bound conversation between two backends."""
from __future__ import annotations

import asyncio
import os
from typing import Awaitable, Callable

from remote import crypto as C
from remote import team_rpc

PROJECT = "team.project"
TIMEOUT_S = 10.0
_link: TeamLink | None = None


def get_link() -> TeamLink | None:
    return _link


class TeamError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message or {
            "offline": "Takım arkadaşın çevrimdışı; mesaj gitmedi.",
            "version": "Takım arkadaşının Gamachine sürümü uyumsuz",
            "timeout": "Takım arkadaşından zamanında yanıt gelmedi.",
            "not_linked": "Takım bağlantısı yok.",
        }.get(code, code)
        super().__init__(self.message)


class TeamLink:
    def __init__(self, db, role: str, project: str | None, name: str, peer_id: str,
                 teammate: str | None = None):
        self.db = db
        self.role = role
        self.project = project
        self.name = name
        self.peer_id = peer_id
        self.teammate = teammate
        self.state = "teammate_offline"
        self._send: Callable[[dict], Awaitable[bool]] | None = None
        self._pending: dict[str, tuple[str, asyncio.Future]] = {}

    def status(self) -> dict:
        return {"state": self.state, "role": self.role, "teammate": self.teammate,
                "project": self.project}

    def activate(self) -> None:
        global _link
        _link = self

    def attach(self, send: Callable[[dict], Awaitable[bool]]) -> None:
        self.disconnect()
        self._send = send
        self.state = "connecting"

    def disconnect(self) -> None:
        self._send = None
        for _, pending in self._pending.values():
            if not pending.done():
                pending.set_result(None)
        self._pending.clear()
        if self.state != "off":
            self.state = "teammate_offline"

    def close(self) -> None:
        global _link
        self.disconnect()
        self.state = "off"
        if _link is self:
            _link = None

    def greeting(self) -> dict:
        return {"team_v": team_rpc.VERSION, "name": self.name,
                "project_label": os.path.basename(self.project or "")}

    def accept_greeting(self, data: dict) -> None:
        version = data.get("team_v")
        if type(version) is not int or version != team_rpc.VERSION:
            self.state = "version_mismatch"
            raise TeamError("version")
        if not isinstance(data.get("name"), str) or not isinstance(data.get("project_label"), str):
            raise TeamError("bad_request")
        self.teammate = data["name"]
        self.state = "online"

    async def receive(self, obj) -> None:
        if not isinstance(obj, dict) or self._send is None:
            return
        if "re" in obj:
            rid = obj["re"]
            slot = self._pending.get(rid) if isinstance(rid, str) else None
            if slot is not None and not slot[1].done():
                method, pending = slot
                # Apply the handshake before the next buffered request can
                # arrive, even if the coroutine awaiting hello hasn't resumed.
                try:
                    result = self._result(obj)
                    if method == "team_hello":
                        self.accept_greeting(result)
                except TeamError as exc:
                    if method == "team_hello" and exc.code == "version":
                        self.state = "version_mismatch"
                    pending.set_result(exc)
                else:
                    pending.set_result(result)
            return
        reply = team_rpc.dispatch(self, obj)
        if reply is not None:
            await self._send(reply)

    def require_online(self) -> None:
        if self.state == "version_mismatch":
            raise TeamError("version")
        if self.state != "online":
            raise TeamError("not_linked" if self.state == "off" else "offline")

    async def _request(self, method: str, **params) -> dict:
        send = self._send
        if method != "team_hello":
            self.require_online()
        if send is None:
            raise TeamError("offline")
        rid = C.random_b64u(16)
        pending = asyncio.get_running_loop().create_future()
        self._pending[rid] = method, pending

        async def exchange():
            if send is not self._send or not await send({"id": rid, "type": method, **params}):
                raise TeamError("offline")
            return await pending

        try:
            reply = await asyncio.wait_for(exchange(), TIMEOUT_S)
        except asyncio.TimeoutError:
            raise TeamError("timeout") from None
        finally:
            self._pending.pop(rid, None)
        if reply is None or send is not self._send:
            raise TeamError("offline")
        if isinstance(reply, TeamError):
            raise reply
        return reply

    @staticmethod
    def _result(reply: dict) -> dict:
        if reply.get("ok") is False and isinstance(reply.get("error"), str):
            message = reply.get("message")
            raise TeamError(reply["error"], message if isinstance(message, str) else "")
        if reply.get("ok") is not True or not isinstance(reply.get("result"), dict):
            raise TeamError("bad_reply")
        return reply["result"]

    async def hello(self) -> None:
        try:
            await self._request("team_hello", **self.greeting())
        except TeamError as exc:
            if exc.code != "version":
                raise

    async def list_remote_chats(self) -> list[dict]:
        result = await self._request("team_list_chats")
        if not isinstance(result.get("chats"), list):
            raise TeamError("bad_reply")
        return result["chats"]

    async def send_note(self, note: dict) -> dict:
        self.require_online()
        team_rpc.check_depth(note)
        result = await self._request("team_note", note=note)
        if result.get("status") != "accepted":
            raise TeamError("bad_reply")
        return {"status": "accepted"}
