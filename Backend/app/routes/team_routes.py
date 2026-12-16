"""Local team controls. Opening a link requires the same UI proof as pairing a phone."""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends, Header, HTTPException

from agentic import approval_mode
from auth_utils import _check_token
from remote.bridge import BridgeError, RemoteBridge
from remote.team_link import TeamError


def _local(x_session_token: str = Header(alias="X-Session-Token", default="")):
    _check_token(x_session_token)


def _ui(x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default="")):
    if not approval_mode.check_ui_secret(x_ui_secret):
        raise HTTPException(status_code=403, detail="Takım bağlantısı yalnız uygulama arayüzünden açılabilir.")


def _project(body: dict) -> str:
    path = body.get("project_path")
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise HTTPException(status_code=400, detail={"code": "bad_project"})
    return os.path.normcase(os.path.realpath(path))


def create_team_router(bridge: RemoteBridge) -> APIRouter:
    router = APIRouter(prefix="/team", dependencies=[Depends(_local)])

    @router.get("/status")
    async def status():
        link = bridge.team_link
        return link.status() if link else {"state": "off"}

    @router.post("/invite", dependencies=[Depends(_ui)])
    async def invite(body: dict):
        try:
            offer = await bridge.start_pairing(source="team", project=_project(body))
        except BridgeError as exc:
            raise HTTPException(status_code=exc.status, detail={"code": exc.code})
        return {"link": offer["qr_url"], **offer}

    def team_pending():
        item = bridge.pending_pairing()
        return item if item and item["source"] == "team" else None

    @router.get("/pending")
    async def pending():
        return {"pending": team_pending()}

    @router.post("/approve", dependencies=[Depends(_ui)])
    async def approve():
        if team_pending() is None:
            raise HTTPException(status_code=404, detail={"code": "no_pending_pairing"})
        try:
            return await bridge.approve_pairing()
        except BridgeError as exc:
            raise HTTPException(status_code=exc.status, detail={"code": exc.code})

    @router.post("/reject", dependencies=[Depends(_ui)])
    async def reject():
        return {"rejected": team_pending() is not None and await bridge.reject_pairing()}

    @router.post("/join", dependencies=[Depends(_ui)])
    async def join(body: dict):
        try:
            sas = await bridge.join_team(body.get("link"), _project(body), body.get("name"))
        except BridgeError as exc:
            raise HTTPException(status_code=exc.status, detail={"code": exc.code})
        except TeamError as exc:
            raise HTTPException(status_code=503, detail={"code": exc.code, "message": exc.message})
        except ValueError:
            raise HTTPException(status_code=400, detail={"code": "bad_invite"})
        return {"sas": sas}

    @router.delete("", dependencies=[Depends(_ui)])
    async def remove():
        await bridge.remove_team()
        return {"state": "off"}

    return router
