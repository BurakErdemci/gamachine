import asyncio
import sys
from types import ModuleType, SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentic import approval_mode, mailbox, team_inbox
from agentic.agent_runner import _read_only_tool_allowed, _read_only_tool_declared
from agentic.approval_policy import ambient_turn
from providers.agy_provider import AGY_UNITYAI_MCP_HINT
from providers import unityai_tool_text
from routes import team_mail_routes
from spawn_env import READ_ONLY_ENV
from tests.test_mailbox import env  # noqa: F401
from tests.test_mail_tool_routing import _client, _request
from tools import tool_registry
from unity_ai_mcp import chat_tools, mail_server, server
from unity_ai_mcp.tools import team_tools


class TeamError(Exception):
    def __init__(self, code, message):
        self.code = code
        self.message = message


class Link:
    def __init__(self):
        self.state = "online"
        self.sent = []

    def status(self):
        return {"state": self.state, "teammate": "Ada"}

    async def list_remote_chats(self):
        return [
            {"id": 23, "title": "Scene", "busy": True},
            {"id": 24, "title": "Prefabs", "busy": False},
        ]

    async def send_note(self, note):
        if self.state == "teammate_offline":
            raise TeamError("offline", "Takım arkadaşın çevrimdışı; mesaj gitmedi.")
        self.sent.append(note)
        return {"status": "accepted"}


@pytest.fixture
def linked(env, monkeypatch):
    link = Link()
    transport = ModuleType("remote.team_link")
    transport.TeamError = TeamError
    transport.get_link = lambda: link
    monkeypatch.setitem(sys.modules, "remote.team_link", transport)
    monkeypatch.setenv("LOCAL_APP_TOKEN", "test-team-token")
    monkeypatch.setattr(team_mail_routes, "_service", None)
    headers = {"X-Session-Token": "test-team-token"}
    app = FastAPI()
    app.include_router(team_mail_routes.create_team_mail_router(env.db))
    chat = env.db.create_conversation(1, "Local")
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, link=link, headers=headers, chat=chat, db=env.db)


def _send(linked, chat=None, **overrides):
    body = {"conversation_id": linked.chat if chat is None else chat,
            "to": 23, "body": " Shared scene edit. ", **overrides}
    return linked.client.post("/team/send", json=body, headers=linked.headers)


@pytest.mark.parametrize("factory", [
    server.create_server, mail_server.create_server,
    lambda: chat_tools.create_claude_server("gamachineHarness,gamachineMail"),
])
@pytest.mark.parametrize("read_only", [False, True])
def test_team_stdio_catalog(factory, read_only, monkeypatch):
    monkeypatch.setenv(READ_ONLY_ENV, "1" if read_only else "0")
    names = {tool.name for tool in asyncio.run(factory().list_tools())}
    team_names = names & {"team_chats", "team_send"}
    assert team_names == (set() if read_only else {"team_chats", "team_send"})


@pytest.mark.parametrize("tool", ["team_chats", "team_send"])
def test_team_api_registry_and_claude_family_allowlist(tool):
    assert tool_registry.is_async_tool(tool)
    assert tool in {entry["name"] for entry in tool_registry.TOOL_DEFINITIONS}
    assert not _read_only_tool_allowed(tool, {})
    assert not _read_only_tool_declared(tool)
    assert chat_tools.family_tool(f"mcp__gamachine__{tool}") in mailbox.CLAUDE_TOOL_NAMES


@pytest.mark.parametrize("name", [
    unityai_tool_text.on_unityai_server, unityai_tool_text.mcp_double_underscore,
    lambda tool: "unityai_" + tool,
])
def test_cli_instructions_name_team_tools(name):
    instructions = unityai_tool_text.mail_and_fallback(name)
    for tool in ("team_chats", "team_send"):
        assert name(tool) in instructions
        assert tool in AGY_UNITYAI_MCP_HINT
    assert "call_mcp_tool" in AGY_UNITYAI_MCP_HINT


@pytest.mark.parametrize("tool", ["team_chats", "team_send"])
def test_unity_mcp_gate_refuses_team_tools(tool):
    approval_mode.set_mode("balanced", source="test")
    with _client() as client:
        data = _request(client, "team-1", tool, {})
        assert data["status"] == "resolved" and data["approved"] is False
        assert "unityai" in data["error"]
        assert not client.get("/mcp-pending").json()["pending"]


def test_routes_require_local_token(linked):
    for method, path in [("GET", "/team/chats"), ("POST", "/team/send"),
                         ("GET", "/team/auto-wake"), ("PUT", "/team/auto-wake")]:
        assert linked.client.request(method, path, json={"enabled": True}).status_code == 401


def test_chats_reports_state_teammate_titles_and_busy(linked):
    response = linked.client.get("/team/chats", params={"conversation_id": linked.chat},
                                 headers=linked.headers)
    assert response.status_code == 200
    result = response.json()
    assert result["state"] == "online" and result["teammate"] == "Ada"
    assert 'Ada' in result["text"]
    assert '#23 "Scene" (çalışıyor)' in result["text"]
    assert '#24 "Prefabs" (boşta)' in result["text"]


def test_auto_wake_setting_round_trip(linked, monkeypatch):
    monkeypatch.setattr(approval_mode, "_ui_secret", b"desktop")
    ui = {**linked.headers, "X-Gamachine-UI-Secret": "desktop"}
    path = "/team/auto-wake"
    assert linked.client.get(path, headers=linked.headers).json() == {"enabled": True}
    response = linked.client.put(path, headers=ui, json={"enabled": False})
    assert response.json() == {"enabled": False}
    assert team_inbox.auto_wake_enabled(linked.db) is False


@pytest.mark.parametrize("incoming_depth,outgoing_depth", [(0, 1), (1, 2), (2, None)])
def test_send_builds_note_and_limits_team_depth(linked, incoming_depth, outgoing_depth):
    linked.db.set_setting("team.name", "Ece")
    with ambient_turn(".", "auto", linked.chat, mail_depth=2), team_inbox.team_turn(
        linked.chat, incoming_depth
    ):
        response = _send(linked)
    if outgoing_depth is None:
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "chain_limit"
        assert not linked.link.sent
    else:
        assert response.json() == {"status": "accepted", "message": "Gönderildi."}
        (note,) = linked.link.sent
        assert UUID(note.pop("uuid")).version == 4
        assert note == {
            "to": 23, "body": "Shared scene edit.", "depth": outgoing_depth,
            "from_chat": {"id": linked.chat, "title": "Local"}, "from_name": "Ece",
        }
    assert team_inbox.turn_depth(linked.chat) == 0


def test_offline_preserves_exact_turkish_error(linked):
    linked.link.state = "teammate_offline"
    with ambient_turn(".", "auto", linked.chat):
        response = _send(linked)
    assert response.status_code == 503
    assert team_tools._error_text(response) == "Takım arkadaşın çevrimdışı; mesaj gitmedi."
    assert not linked.link.sent


def test_missing_link_reports_state_and_send_error(linked, monkeypatch):
    monkeypatch.setattr(sys.modules["remote.team_link"], "get_link", lambda: None)
    assert linked.client.get("/team/chats", headers=linked.headers).json()["state"] == "off"
    with ambient_turn(".", "auto", linked.chat):
        response = _send(linked)
    assert response.json()["detail"]["code"] == "not_linked"


def test_side_chat_cannot_list_or_send(linked):
    side = linked.db.create_side_chat(linked.chat, 1)
    params = {"conversation_id": side}
    assert linked.client.get("/team/chats", params=params, headers=linked.headers).status_code == 403
    with ambient_turn(".", "auto", side):
        assert _send(linked, chat=side).status_code == 403
    assert not linked.link.sent


def test_api_tools_use_the_same_service(linked):
    async def call(name, args):
        return await tool_registry.execute_tool_async(name, args, ".", conversation_id=linked.chat)

    assert "Ada" in asyncio.run(call("team_chats", {}))["content"]
    with ambient_turn(".", "auto", linked.chat):
        assert asyncio.run(call("team_send", {"to": 23, "message": "Hello"})) == {
            "success": True, "content": "Gönderildi."}
    assert linked.link.sent[0]["from_name"] == "Takım arkadaşı"
