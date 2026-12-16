"""Two isolated backends, the loopback relay, and only the inbox interface faked."""
import asyncio
import os
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

import agentic
from agentic import approval_mode
from remote import team_link
from remote.team_link import TeamError, TeamLink
from routes.team_routes import create_team_router
from tests.test_peer_client import other, pair  # noqa: F401
from tests.test_remote_bridge import enable, env, until  # noqa: F401


def note(depth=1):
    return {"uuid": str(uuid.uuid4()), "to": 3, "body": "Birlikte çalışalım",
            "from_chat": {"id": 2, "title": "Design"}, "from_name": "Ada", "depth": depth}


@pytest.fixture
def inbox(monkeypatch):
    calls = []

    def list_shared_chats(db, path):
        calls.append(("list", db, path))
        return [{"id": 3, "title": path, "busy": False}]

    def deliver(db, path, peer_id, item):
        calls.append(("deliver", db, path, peer_id, item))
        return {"status": "accepted"}

    fake = SimpleNamespace(list_shared_chats=list_shared_chats, deliver=deliver, calls=calls)
    monkeypatch.setattr(agentic, "team_inbox", fake, raising=False)
    return fake


async def test_encrypted_simultaneous_requests_both_ways(env, other, inbox):
    await pair(env, other)
    hub, peer = env.bridge.team_link, other.team_link
    assert hub.status() == {"role": "hub", "project": "hub-project", "teammate": "Ada", "state": "online"}
    assert peer.status() == {"role": "peer", "project": "peer-project", "teammate": "Gamachine", "state": "online"}
    a, b = note(), note(2)
    results = await asyncio.gather(hub.list_remote_chats(), peer.list_remote_chats(),
                                   hub.send_note(a), peer.send_note(b))
    assert results == [[{"id": 3, "title": project, "busy": False}]
                       for project in ("peer-project", "hub-project")] + [{"status": "accepted"}] * 2
    assert len(inbox.calls) == 4
    assert ("list", other.db, peer.project) in inbox.calls
    assert ("list", env.db, hub.project) in inbox.calls
    assert ("deliver", other.db, peer.project, other.peer_client.pair_id, a) in inbox.calls
    assert ("deliver", env.db, hub.project, other.peer_client.device_id, b) in inbox.calls
    assert not any(a["uuid"] in frame or "team_note" in frame for frame in env.relay.pc_frames)


async def test_in_memory_relay_hello_gates_dispatch_and_presence_has_no_reply(inbox):
    hub = TeamLink(None, "hub", "game", "Host", "device")
    peer = TeamLink(None, "peer", "other", "Ada", "room")
    frames = []

    def relay(target):
        async def forward(obj):
            frames.append(obj)
            await target.receive(obj)
            return True
        return forward

    hub.attach(relay(peer))
    peer.attach(relay(hub))
    await hub.receive({"type": "team_list_chats", "id": "early"})
    assert frames.pop()["error"] == "offline"
    assert not inbox.calls
    await peer.hello()
    assert frames[0] == {"id": frames[1]["re"], "type": "team_hello", "team_v": 1,
                         "name": "Ada", "project_label": "other"}
    assert frames[1]["result"] == hub.greeting()
    frames.clear()
    await peer.receive({"id": "p", "type": "team_presence", "online": False})
    assert not frames and peer.state == "online"
    assert await hub.send_note(note()) == {"status": "accepted"}
    assert (await peer.list_remote_chats())[0]["title"] == "game"
    assert frames[0]["id"] == frames[1]["re"] and frames[2]["id"] == frames[3]["re"]


@pytest.mark.parametrize("code", ["rate_limited", "unknown_chat", "empty", "too_long", "not_bound"])
async def test_receiver_errors_round_trip(env, other, inbox, code):
    await pair(env, other)
    inbox.deliver = lambda *args: {"error": code, "message": "Teslim edilmedi"}
    with pytest.raises(TeamError) as exc:
        await other.team_link.send_note(note())
    assert (exc.value.code, exc.value.message) == (code, "Teslim edilmedi")


@pytest.mark.parametrize("depth", [0, 3, True, 1.0, None, "2"])
async def test_chain_limit_on_both_sides(depth, inbox):
    sent = []

    async def send(obj):
        sent.append(obj)
        return True

    link = TeamLink(None, "hub", "game", "local", "remote")
    link.attach(send)
    link.accept_greeting(link.greeting())
    with pytest.raises(TeamError) as exc:
        await link.send_note(note(depth))
    assert exc.value.code == "chain_limit" and not sent
    await link.receive({"id": "r", "type": "team_note", "note": note(depth)})
    assert sent == [{"re": "r", "ok": False, "error": "chain_limit"}]
    assert not inbox.calls


@pytest.mark.parametrize("version", [0, 2, "1", True, 1.0, None])
async def test_bad_version_fails_closed_both_ways(env, other, inbox, version, monkeypatch):
    greeting = TeamLink.greeting

    def wrong_version(self):
        obj = greeting(self)
        if self.role == "peer":
            obj["team_v"] = version
        return obj

    monkeypatch.setattr(TeamLink, "greeting", wrong_version)
    await enable(env)
    invite = await env.bridge.start_pairing("team", "hub")
    await other.join_team(invite["qr_url"], "peer", "Ada")
    await until(lambda: env.bridge.pending_pairing() is not None)
    await env.bridge.approve_pairing()
    await until(lambda: other.team_link.state == "version_mismatch")
    for link in (env.bridge.team_link, other.team_link):
        assert link.state == "version_mismatch"
        with pytest.raises(TeamError) as exc:
            await link.list_remote_chats()
        assert exc.value.code == "version"
        assert exc.value.message == "Takım arkadaşının Gamachine sürümü uyumsuz"
    assert not inbox.calls


async def test_timeout_ignores_wrong_late_or_duplicate_re_and_disconnect_fails_inflight(monkeypatch):
    assert team_link.TIMEOUT_S == 10
    monkeypatch.setattr(team_link, "TIMEOUT_S", 0.15)
    sent = asyncio.Queue()

    async def send(obj):
        sent.put_nowait(obj)
        return True

    link = TeamLink(None, "peer", "game", "Ada", "peer")
    link.attach(send)
    link.accept_greeting(link.greeting())
    task = asyncio.create_task(link.send_note(note()))
    first = await asyncio.wait_for(sent.get(), 1)
    await link.receive({"re": "wrong", "ok": True, "result": {"status": "accepted"}})
    with pytest.raises(TeamError) as exc:
        await task
    assert exc.value.code == "timeout"
    assert not link._pending
    task = asyncio.create_task(link.list_remote_chats())
    second = await asyncio.wait_for(sent.get(), 1)
    assert first["id"] != second["id"]
    for rid in (first["id"], second["id"], second["id"]):
        await link.receive({"re": rid, "ok": True, "result": {"chats": [{"title": rid}]}})
    assert await task == [{"title": second["id"]}]
    task = asyncio.create_task(link.send_note(note()))
    await asyncio.wait_for(sent.get(), 1)
    link.disconnect()
    with pytest.raises(TeamError) as exc:
        await task
    assert exc.value.code == "offline"
    assert not link._pending


async def test_disable_reenable_and_remove(env, other, inbox):
    await pair(env, other)
    hub, peer = env.bridge.team_link, other.team_link
    await env.bridge.disable()
    assert hub.state == "teammate_offline"
    await until(lambda: peer.state == "teammate_offline")
    for link in (hub, peer):
        with pytest.raises(TeamError) as exc:
            await link.send_note(note())
        assert exc.value.code == "offline"
        assert exc.value.message == "Takım arkadaşın çevrimdışı; mesaj gitmedi."
    await enable(env)
    await until(lambda: hub.state == peer.state == "online")
    assert not inbox.calls
    assert (await hub.list_remote_chats())[0]["title"] == peer.project
    assert await env.bridge.remove_device(hub.peer_id)
    assert env.bridge.team_link is None and not env.bridge.sessions
    await until(lambda: other.team_link is None)
    for link in (hub, peer):
        with pytest.raises(TeamError) as exc:
            await link.list_remote_chats()
        assert exc.value.code == "not_linked"


def client(bridge):
    app = FastAPI()
    app.include_router(create_team_router(bridge))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


TOKEN = {"X-Session-Token": "local"}
UI = {**TOKEN, "X-Gamachine-UI-Secret": "desktop"}


@pytest.fixture
def auth(monkeypatch):
    monkeypatch.setenv("LOCAL_APP_TOKEN", "local")
    monkeypatch.setattr(approval_mode, "_ui_secret", b"desktop")


async def test_team_routes_check_token_and_ui_secret(env, auth):
    async with client(env.bridge) as api:
        for method, path in (("GET", "/status"), ("POST", "/invite"), ("GET", "/pending"),
                             ("POST", "/approve"), ("POST", "/reject"), ("POST", "/join"), ("DELETE", "")):
            response = await api.request(method, "/team" + path, json={})
            assert response.status_code == 401, path
        for path in ("invite", "approve", "join"):
            assert (await api.post("/team/" + path, json={}, headers=TOKEN)).status_code == 403
        response = await api.post("/team/invite", json={"project_path": "game"}, headers=UI)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "remote_off"
        assert (await api.get("/team/status", headers=TOKEN)).json() == {"state": "off"}


async def test_team_router_pair_and_delete(env, other, auth):
    await enable(env)
    async with client(env.bridge) as hub, client(other) as peer:
        paths = [str(env.tmp_path / name) for name in ("A", "B")]
        offer = (await hub.post("/team/invite", json={"project_path": paths[0]}, headers=UI)).json()
        assert offer["link"] == offer["qr_url"]
        join = {"name": "Ada", "link": offer["link"], "project_path": paths[1]}
        sas = (await peer.post("/team/join", json=join, headers=UI)).json()["sas"]
        await until(lambda: env.bridge.pending_pairing() is not None)
        pending = (await hub.get("/team/pending", headers=TOKEN)).json()["pending"]
        assert pending["sas"] == sas and pending["source"] == "team"
        assert (await hub.post("/team/approve", headers=UI)).json()["device"]["kind"] == "peer"
        await until(lambda: other.team_link.state == "online")
        for api, db, path in zip((hub, peer), (env.db, other.db), paths):
            status = (await api.get("/team/status", headers=TOKEN)).json()
            assert status["state"] == "online"
            assert status["project"] == db.get_setting("team.project") == os.path.normcase(os.path.realpath(path))
        assert (await hub.delete("/team", headers=TOKEN)).json() == {"state": "off"}
        assert not env.bridge.store.peer()
        await until(lambda: other.team_link is None)


async def test_team_endpoints_cannot_consume_a_phone_approval(env, other, auth):
    await enable(env)
    offer = await env.bridge.start_pairing("qr")
    await other.join_team(offer["qr_url"], "game", "Ada")
    await until(lambda: env.bridge.pending_pairing() is not None)
    async with client(env.bridge) as api:
        assert (await api.get("/team/pending", headers=TOKEN)).json() == {"pending": None}
        assert (await api.post("/team/approve", headers=UI)).status_code == 404
        assert (await api.post("/team/reject", headers=TOKEN)).json() == {"rejected": False}
        assert env.bridge.pending_pairing()["source"] == "qr"
    assert await env.bridge.reject_pairing()
    await until(lambda: other.team_link is None)
