"""Single-editor default workflow for sub-agent lanes and editor_reason guard."""
import asyncio
import json
import types

import httpx
import pytest

import harness_notes
from tests.test_subagents import network_guard  # noqa: F401  (autouse fixture)
from unity_ai_mcp import agent_tools_server
from unity_ai_mcp import server as unityai
from unity_ai_mcp.tools import agent_tools

STUB_URL = "http://backend.stub"


@pytest.fixture
def backend(monkeypatch):
    calls = []
    replies = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        status, payload = replies.get(request.url.path, (200, {"text": "OK " + request.url.path}))
        return httpx.Response(status, json=payload)

    real = httpx.AsyncClient
    monkeypatch.setattr(agent_tools, "BACKEND_URL", STUB_URL)
    monkeypatch.setattr(
        agent_tools.httpx,
        "AsyncClient",
        lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setenv("GAMACHINE_CONVERSATION_ID", "42")
    return types.SimpleNamespace(calls=calls, replies=replies)


def _start_tool(server):
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    return tools["agent_start"]


def test_editorless_remains_the_default_in_schema_and_call(backend):
    for server in (agent_tools_server.create_server(), unityai.create_server(".")):
        params = _start_tool(server).input_schema["properties"]
        assert params["lane_mode"]["default"] == "editorless"
        assert "editor_reason" in params
        assert params["editor_reason"]["default"] == ""

    reply = asyncio.run(agent_tools.agent_start("gpt-6-luna", "write movement", lane="move"))
    assert reply == "OK /subagents/start"
    assert backend.calls == [
        ("POST", "/subagents/start", {
            "conversation_id": 42,
            "model": "gpt-6-luna",
            "brief": "write movement",
            "effort": "auto",
            "name": "",
            "lane": "move",
        }),
    ]


@pytest.mark.parametrize("reason", [None, "", "   \t\n "])
def test_editor_lane_without_reason_is_refused_with_default_workflow(backend, reason):
    kwargs = {"lane": "scene-a", "lane_mode": "editor"}
    if reason is not None:
        kwargs["editor_reason"] = reason

    reply = asyncio.run(agent_tools.agent_start("gpt-6-luna", "run playtests", **kwargs))
    assert backend.calls == []
    assert reply.startswith("Refused:")
    for phrase in ("editor_reason", "editorless", "compile_check", "lane_merge",
                   "main editor", "agent_message", "run_playtest", "~6 GB"):
        assert phrase in reply, phrase


def test_editor_lane_with_reason_proceeds(backend):
    reason = "Helper must iterate on the lighting scene in isolation before merge."
    backend.replies["/subagents/start"] = (200, {"text": 'Sub-agent #3 "scene-a" started in lane "scene-a".'})

    reply = asyncio.run(agent_tools.agent_start(
        "gpt-6-luna",
        "adjust lighting",
        lane="scene-a",
        lane_mode="editor",
        editor_reason=f"  {reason}  ",
    ))
    assert backend.calls == [
        ("POST", "/subagents/start", {
            "conversation_id": 42,
            "model": "gpt-6-luna",
            "brief": "adjust lighting",
            "effort": "auto",
            "name": "",
            "lane": "scene-a",
            "lane_mode": "editor",
        }),
    ]
    assert reply == 'Sub-agent #3 "scene-a" started in lane "scene-a".'


def test_subagents_guide_and_tool_description_steer_to_single_main_editor():
    note = harness_notes.read("subagents")["content"]
    assert 'Use lane_mode="editor" for a helper needing scene tools or play tests' not in note
    for phrase in ("editorless", "compile_check", "lane_merge", "main Unity editor",
                   "agent_message", "run_playtest(fixtures=[...])", "editor_reason",
                   "~6 GB", "isolation"):
        assert phrase in note, phrase

    for server in (agent_tools_server.create_server(), unityai.create_server(".")):
        desc = _start_tool(server).description
        assert "Use lane_mode='editor' only for helpers needing their own batch Unity editor" not in desc
        for phrase in ("editorless", "compile_check", "lane_merge", "main Unity editor",
                       "agent_message", "run_playtest(fixtures=[...])", "editor_reason",
                       "~6 GB", "isolation"):
            assert phrase in desc, phrase
