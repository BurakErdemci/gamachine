"""Board requests over the paired loopback transport and local team routes."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from agentic import mailbox, team_board
from agentic.agent_runner import _read_only_tool_allowed, _read_only_tool_declared
from agentic.approval_policy import ambient_turn
from remote import team_link, team_rpc
from remote.team_link import TeamError, TeamLink
from routes import team_mail_routes
from spawn_env import READ_ONLY_ENV
from tests.test_mail_tool_routing import _client, _request
from tests.test_peer_client import other, pair  # noqa: F401
from tests.test_remote_bridge import env, pair_phone, until  # noqa: F401
from tests.test_team_authority import set_kind
from tests.test_team_link import TOKEN, UI, auth, client  # noqa: F401
from tools import tool_registry
from unity_ai_mcp import chat_tools, mail_server, server
from unity_ai_mcp.tools import team_tools

CHAT = {"id": 1, "title": "Level"}
TOOLS = {"team_board", "team_claim", "team_release"}
REQUESTS = [
    {"type": "team_board_get"},
    {"type": "team_board_claim", "chat": CHAT, "owner_name": "Ada", "paths": ["A"], "doing": "Sky"},
    {"type": "team_board_release", "chat": {"id": 1}},
]


@pytest.mark.parametrize("frame", REQUESTS, ids=["get", "claim", "release"])
@pytest.mark.parametrize("role,state,project,rid,error", [
    ("hub", "connecting", "game", "1", "offline"),
    ("hub", "version_mismatch", "game", "2", "version"),
    ("hub", "online", None, "3", "not_bound"),
    ("peer", "online", "game", "4", "not_allowed"),
    ("hub", "online", "game", "", "not_allowed"),
])
def test_board_frame_requires_handshake_binding_direction_and_request_id(frame, role, state, project, rid, error):
    link = TeamLink(None, role, project, "Ece", "other")
    link.state = state
    reply = team_rpc.dispatch(link, {"id": rid, **frame})
    assert reply["re"] == rid and reply["ok"] is False and reply["error"] == error


@pytest.mark.parametrize("action,changes,code", [
    ("claim", {"chat": None}, "bad_request"),
    ("claim", {"chat": {"id": 1}}, "bad_request"),
    ("claim", {"chat": {**CHAT, "title": 4}}, "bad_request"),
    ("claim", {"chat": {**CHAT, "id": True}}, "unknown_chat"),
    ("claim", {"chat": {**CHAT, "id": 2**63}}, "unknown_chat"),
    ("claim", {"owner_name": []}, "bad_request"),
    ("claim", {"doing": None}, "bad_request"),
    ("claim", {"paths": []}, "bad_path"),
    ("claim", {"paths": ["New", "A//B"]}, "bad_path"),
    ("claim", {"paths": ["A"] * 21}, "too_many"),
    ("release", {"chat": "1"}, "bad_request"),
    ("release", {"chat": {}}, "unknown_chat"),
    ("release", {"chat": {"id": 0}}, "unknown_chat"),
    ("release", {"chat": {"id": 1.0}}, "unknown_chat"),
    ("release", {"paths": "A"}, "bad_path"),
    ("release", {"paths": ["A", "../B"]}, "bad_path"),
    ("release", {"paths": ["A"] * 21}, "too_many"),
])
def test_hub_rejects_invalid_peer_mutations_without_changing_claim(env, action, changes, code):
    link = TeamLink(env.db, "hub", "game", "Ece", "other")
    link.accept_greeting(link.greeting())
    team_board.claim(env.db, "peer", "Ada", CHAT, ["A"], "Original")
    before = team_board.get(env.db)
    frame = next(item for item in REQUESTS if item["type"] == "team_board_" + action)
    reply = team_rpc.dispatch(link, {"id": "request", **frame, **changes})
    assert reply["ok"] is False and reply["error"] == code
    assert team_board.get(env.db) == before


@pytest.mark.parametrize("method,args", [
    ("board_get", ()), ("board_claim", (CHAT, "Ada", ["A"], "Sky")), ("board_release", (1,)),
])
@pytest.mark.parametrize("state,expected", [
    ("off", "not_linked"), ("teammate_offline", "offline"), ("version_mismatch", "version"),
])
async def test_peer_cannot_fall_back_to_local_board(method, args, state, expected):
    peer = TeamLink(None, "peer", "game", "Ada", "hub")
    peer.state = state
    with pytest.raises(TeamError) as error:
        await getattr(peer, method)(*args)
    assert error.value.code == expected


@pytest.mark.parametrize("method,args,result", [
    ("board_get", (), {"entries": [], "rev": True}),
    ("board_get", (), {"entries": {}, "rev": 1}),
    ("board_get", (), {"entries": []}),
    ("board_claim", (CHAT, "Ada", ["A"], "Sky"), {"status": "claimed", "entry": None}),
    ("board_claim", (CHAT, "Ada", ["A"], "Sky"), {"status": "released", "entry": {}}),
    ("board_release", (1,), {"status": "claimed", "entry": None}),
    ("board_release", (1,), {"status": "released"}),
    ("board_release", (1,), {"status": "released", "entry": "A"}),
])
async def test_malformed_hub_success_is_not_reported_as_success(method, args, result):
    peer = TeamLink(None, "peer", "game", "Ada", "hub")

    async def send(frame):
        await peer.receive({"re": frame["id"], "ok": True, "result": result})
        return True

    peer.attach(send)
    peer.accept_greeting(peer.greeting())
    with pytest.raises(TeamError) as error:
        await getattr(peer, method)(*args)
    assert error.value.code == "bad_reply"


async def test_peer_conflict_disjoint_claim_and_events(env, other, monkeypatch):
    await pair(env, other)
    hub, peer = env.bridge.team_link, other.team_link
    events = []
    receive = peer.receive

    async def capture(frame):
        if frame.get("type") == "team_board_changed":
            events.append(frame["rev"])
        await receive(frame)

    monkeypatch.setattr(peer, "receive", capture)
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    monkeypatch.setattr(team_board, "_now", lambda: now)
    first = await hub.board_claim(CHAT, "Ece", ["Assets/Scenes"], "Lighting")
    with pytest.raises(TeamError) as error:
        await peer.board_claim(CHAT, "Ada", ["Other", "assets\\Scenes\\Main.unity"], "Sky")
    assert error.value.code == "conflict"
    assert error.value.details == [{"path": "assets/Scenes/Main.unity", "held_path": "Assets/Scenes",
                                    "owner_name": "Ece", "chat_title": "Level", "doing": "Lighting"}]
    second = await peer.board_claim(CHAT, "Ada", ["Assets/Scene"], "Sky")
    assert first["entry"]["side"] == "hub" and second["entry"]["side"] == "peer"
    expected = {"entries": [first["entry"], second["entry"]], "rev": 2}
    assert await hub.board_get() == await peer.board_get() == expected
    assert team_board.get(other.db) == {"entries": [], "rev": 0}
    assert await peer.board_release(1) == {"status": "released", "entry": None}
    assert (await hub.board_get())["entries"] == [first["entry"]]
    now += timedelta(hours=6)
    assert await peer.board_get() == {"entries": [], "rev": 4}
    await until(lambda: len(events) >= 4)
    assert events == [1, 2, 3, 4]


@pytest.mark.parametrize("remove", ["delete", "device", "all"])
async def test_removal_clears_both_sides(env, other, auth, remove):
    await pair(env, other)
    hub = env.bridge.team_link
    await hub.board_claim(CHAT, "Ece", ["A"], "Lighting")
    await other.team_link.board_claim(CHAT, "Ada", ["B"], "Sky")
    await env.bridge.disable()
    assert len((await hub.board_get())["entries"]) == 2
    if remove == "delete":
        async with client(env.bridge) as api:
            assert (await api.delete("/team", headers=UI)).json() == {"state": "off"}
    elif remove == "device":
        assert await env.bridge.remove_device(hub.peer_id)
    else:
        assert await env.bridge.remove_all_devices() == 1
    assert team_board.get(env.db)["entries"] == []
    with pytest.raises(TeamError) as error:
        await hub.board_claim(CHAT, "Ece", ["A"], "Lighting")
    assert error.value.code == "not_linked"


async def test_hub_shutdown_preserves_board(env, other):
    await pair(env, other)
    hub = env.bridge.team_link
    claim = await hub.board_claim(CHAT, "Ece", ["A"], "Lighting")
    await env.bridge.shutdown()
    assert team_board.get(env.db)["entries"] == [claim["entry"]]


@pytest.mark.parametrize("kind", ["phone", "web"])
async def test_non_peer_cannot_use_board(env, kind):
    phone = await pair_phone(env, connect=False)
    set_kind(env, phone, kind)
    await phone.connect()
    assert (await phone.hello())["type"] == "hello_ack"
    for method in ("team_board_get", "team_board_claim", "team_board_release", "team_board_changed"):
        assert await phone.request(method) == {"id": phone.seq, "ok": False, "error": "not_allowed"}


async def test_only_hub_answers_and_side_cannot_be_selected(env, other):
    await pair(env, other)
    hub, peer = env.bridge.team_link, other.team_link
    with pytest.raises(TeamError) as error:
        await hub._request("team_board_get")
    assert error.value.code == "not_allowed"
    with pytest.raises(TeamError) as error:
        await peer._request("team_board_claim", chat=CHAT, owner_name="Ada", paths=["../x"], doing="Sky")
    assert error.value.code == "bad_path" and "../x" in error.value.message
    result = await peer._request("team_board_claim", side="hub", chat=CHAT, owner_name="Ada",
                                 paths=["Assets\\Scenes"], doing="Sky")
    assert result["entry"]["side"] == "peer" and result["entry"]["paths"] == ["Assets/Scenes"]
    assert (await hub.board_release(1))["entry"] is None
    assert (await peer.board_get())["entries"] == [result["entry"]]


async def test_sender_validates_before_sending_and_maps_old_hub_error():
    peer = TeamLink(None, "peer", "project", "Ada", "hub")
    frames = []

    async def send(frame):
        frames.append(frame)
        await peer.receive({"re": frame["id"], "ok": False, "error": "not_allowed"})
        return True

    peer.attach(send)
    peer.accept_greeting(peer.greeting())
    with pytest.raises(TeamError) as error:
        await peer.board_claim(CHAT, "Ada", ["Assets/*"], "Sky")
    assert error.value.code == "bad_path"
    with pytest.raises(TeamError) as error:
        await peer.board_release(1, ["path"] * 21)
    assert error.value.code == "too_many" and frames == []
    with pytest.raises(TeamError) as error:
        await peer.board_claim(CHAT, "Ada", ["Assets\\Scenes/"], "Sky")
    assert error.value.code == "version" and frames[0]["paths"] == ["Assets/Scenes"]


async def test_board_timeout(monkeypatch):
    peer = TeamLink(None, "peer", "project", "Ada", "hub")

    async def no_reply(frame):
        return True

    peer.attach(no_reply)
    peer.accept_greeting(peer.greeting())
    assert team_link.TIMEOUT_S == 10
    monkeypatch.setattr(team_link, "TIMEOUT_S", 0.05)
    with pytest.raises(TeamError) as error:
        await peer.board_get()
    assert error.value.code == "timeout" and not peer._pending


@pytest.fixture
async def local(env, auth, monkeypatch):
    project = str(env.tmp_path / "Game")
    cid = env.db.create_conversation(1, "Level", workspace=project)
    hub = TeamLink(env.db, "hub", project, "Ece", "device")
    monkeypatch.setattr(team_link, "_link", hub)
    monkeypatch.setattr(team_mail_routes, "_service", None)
    app = FastAPI()
    app.include_router(team_mail_routes.create_team_mail_router(env.db))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        yield api, hub, cid, app


async def test_local_token_and_off_state(local, monkeypatch):
    api, _, _, _ = local
    for method, path in (("GET", "/team/board"), ("POST", "/team/claim"), ("POST", "/team/release")):
        assert (await api.request(method, path, json={})).status_code == 401
    monkeypatch.setattr(team_link, "_link", None)
    assert (await api.get("/team/board", headers=TOKEN)).json() == {"state": "off", "entries": []}


@pytest.mark.parametrize("action", ["claim", "release"])
async def test_board_write_requires_bound_running_chat(local, action):
    api, hub, cid, _ = local
    payload = {"conversation_id": cid, "paths": ["Assets"], "doing": "Sky"}
    send = await api.post("/team/send", headers=TOKEN, json=payload)
    response = await api.post("/team/" + action, headers=TOKEN, json=payload)
    assert response.status_code == send.status_code == 403 and response.json() == send.json()
    payload["from_ui"] = "true" if action == "release" else True
    assert (await api.post("/team/" + action, headers=TOKEN, json=payload)).status_code == 403
    wrong = hub.db.create_conversation(1, "Other", workspace=hub.project + "-other")
    for chat in (wrong, hub.db.create_side_chat(cid, 1)):
        with ambient_turn(".", "auto", chat):
            response = await api.post("/team/" + action, headers=TOKEN, json={**payload, "conversation_id": chat})
        assert response.status_code == 403


async def test_ui_release_only_own_entry_even_for_same_chat_number(local):
    api, hub, cid, _ = local
    remote = team_board.claim(hub.db, "peer", "Ada", {"id": cid, "title": "Level"}, ["Assets"], "Sky")
    body = {"conversation_id": cid, "from_ui": True}
    assert (await api.post("/team/release", headers=UI, json=body)).status_code == 403
    with ambient_turn(".", "auto", cid):
        response = await api.post("/team/claim", headers=TOKEN,
                                  json={**body, "paths": ["Assets/A"], "doing": "Lights"})
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["code"] == "conflict" and detail["conflicts"][0]["owner_name"] == "Ada"
        assert detail["message"] == 'Çakışma: Assets/A şu an Ada · "Level" sohbetinde (Sky). Önce team_send ile konuş.'
        ok = await api.post("/team/claim", headers=TOKEN, json={**body, "paths": ["A", "B"], "doing": "Lights"})
        assert ok.json()["entry"]["side"] == "hub"
    partial = await api.post("/team/release", headers=UI, json={**body, "paths": ["A"]})
    assert partial.json()["entry"]["paths"] == ["B"]
    assert (await api.post("/team/release", headers=UI, json=body)).json()["entry"] is None
    assert (await api.get("/team/board", headers=TOKEN)).json() == {
        "state": hub.state, "entries": [remote["entry"]], "rev": 4}


async def test_peer_routes_use_remote_owner_and_only_release_peer_paths(env, other, auth, monkeypatch):
    await pair(env, other)
    hub, peer = env.bridge.team_link, other.team_link
    cid = other.db.create_conversation(1, "Art", workspace=peer.project)
    held = await hub.board_claim({"id": cid, "title": "World"}, "Ece", ["Assets/Scenes"], "Light")
    monkeypatch.setattr(team_mail_routes, "_service", None)
    app = FastAPI()
    app.include_router(team_mail_routes.create_team_mail_router(other.db))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers=TOKEN) as api:
        with ambient_turn(peer.project, "auto", cid):
            payload = {"conversation_id": cid, "doing": "Sky", "owner_name": "Ignored", "side": "hub"}
            conflict = await api.post("/team/claim", json={**payload, "paths": ["Assets"]})
            assert conflict.status_code == 409
            assert conflict.json()["detail"]["conflicts"][0]["owner_name"] == "Ece"
            response = await api.post("/team/claim", json={**payload, "paths": ["Assets/Art"]})
            entry = response.json()["entry"]
            assert (entry["owner_name"], entry["side"], entry["chat_title"]) == ("Ada", "peer", "Art")
        assert (await api.get("/team/board")).json()["entries"] == [held["entry"], entry]
        release = {"conversation_id": cid, "from_ui": True, "side": "hub"}
        assert (await api.post("/team/release", headers=UI, json=release)).status_code == 200
        assert (await api.post("/team/release", headers=UI, json=release)).status_code == 403
        assert (await hub.board_get())["entries"] == [held["entry"]]


@pytest.mark.parametrize("action,paths,code", [
    ("claim", ["Assets/../Other"], "bad_path"),
    ("claim", ["Assets/Scenes"] * 21, "too_many"),
    ("release", ["Assets", "Assets/*"], "bad_path"),
    ("release", ["Assets/Scenes"] * 21, "too_many"),
])
async def test_route_path_errors_leave_existing_claim_intact(local, action, paths, code):
    api, hub, cid, _ = local
    saved = await hub.board_claim({"id": cid, "title": "Level"}, "Ece", ["Assets"], "Light")
    with ambient_turn(hub.project, "auto", cid):
        body = {"conversation_id": cid, "doing": "Change", "paths": paths}
        response = await api.post("/team/" + action, json=body, headers=TOKEN)
    assert response.status_code == 400 and response.json()["detail"]["code"] == code
    assert await hub.board_get() == {"entries": [saved["entry"]], "rev": 1}


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_unity_gate_redirects_board_tools_without_an_approval_card(name):
    assert name in mailbox.TEAM_TOOLS
    with _client() as api:
        result = _request(api, "board-1", name, {})
        assert result["status"] == "resolved" and result["approved"] is False
        assert result["error"] == mailbox.wrong_server_refusal(name)
        assert api.get("/mcp-pending").json()["pending"] == {}


@pytest.mark.parametrize("name", sorted(TOOLS))
@pytest.mark.parametrize("read_only", [True, False])
async def test_claude_board_permissions(name, read_only):
    from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
    from providers.claude_sdk_session import ClaudeSDKSession

    packed = f"mcp__gamachine__{name}"
    original = f"mcp__gamachineMail__{name}"
    assert chat_tools.family_tool(packed) == original
    assert original in mailbox.CLAUDE_TOOL_NAMES
    session = ClaudeSDKSession(conversation_id=4343, cwd=".", auto_approve=False,
                               approval_timeout=1.0, read_only=read_only)
    session._out_q = asyncio.Queue()
    decision = await session._can_use_tool(packed, {}, None)
    assert isinstance(decision, PermissionResultDeny if read_only else PermissionResultAllow)
    assert session._out_q.empty()


@pytest.mark.parametrize("factory", [
    server.create_server, mail_server.create_server, lambda: chat_tools.create_claude_server("gamachineMail"),
])
@pytest.mark.parametrize("read_only", [True, False])
async def test_tool_visibility(factory, read_only, monkeypatch):
    monkeypatch.setenv(READ_ONLY_ENV, "1" if read_only else "0")
    names = {tool.name for tool in await factory().list_tools()}
    assert names & TOOLS == (set() if read_only else TOOLS)
    for name in TOOLS:
        assert tool_registry.is_async_tool(name)
        assert not _read_only_tool_declared(name)
        assert not _read_only_tool_allowed(name, {})


async def test_api_and_stdio_tools_share_text_and_chat_identity(local, monkeypatch):
    _, hub, cid, app = local
    monkeypatch.setenv(READ_ONLY_ENV, "0")
    monkeypatch.setenv("GAMACHINE_CONVERSATION_ID", str(cid))
    monkeypatch.setattr(team_tools, "_get_headers", lambda: TOKEN)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.ASGITransport(app=app), **kwargs))

    async def call(name, **params):
        return await tool_registry.execute_tool_async(name, params, ".", conversation_id=cid)

    assert await team_tools.team_board() == "Pano boş."
    with ambient_turn(".", "auto", cid):
        assert await team_tools.team_claim(["Assets\\Levels"], "Light") == "Ayrıldı: Assets/Levels"
        team_board.claim(hub.db, "peer", "Ada", {"id": cid, "title": "Level"}, ["Art"], "Sky")
        text = 'Ece (sen) · "Level" · Light · Assets/Levels\nAda · "Level" · Sky · Art'
        assert await team_tools.team_board() == text
        assert await call("team_board") == {"success": True, "content": text}
        conflict = 'Çakışma: Art şu an Ada · "Level" sohbetinde (Sky). Önce team_send ile konuş.'
        assert await team_tools.team_claim(["Art"], "UI") == conflict
        assert await call("team_claim", paths=["Art"], doing="UI") == {"success": False, "error": conflict}
        assert await team_tools.team_release() == "Bırakıldı."
        assert await call("team_claim", paths=["UI"], doing="HUD") == {"success": True, "content": "Ayrıldı: UI"}
        assert await call("team_release") == {"success": True, "content": "Bırakıldı."}
