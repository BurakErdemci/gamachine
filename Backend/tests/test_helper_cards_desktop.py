"""Desktop's helper poll and the provider gates share one card lifecycle."""
import asyncio

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from agentic import approval_mode, cards, subagents, turn_events
from agentic.agent_runner import AgentRunner
from database import DatabaseManager
from providers.claude_sdk_session import ClaudeSDKSession
from providers.codex_session import CodexSession
from routes.conversation_routes import create_conversation_router

CODEX_METHOD = "item/commandExecution/requestApproval"
COMMAND = "echo generated > scratch.txt"
QUESTIONS = [{
    "question": "Which output?", "header": "Output", "multiSelect": False,
    "options": [{"label": "Summary", "description": "Keep only the verdict"}],
}]


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "CODEX_HOME"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("LOCAL_APP_TOKEN", "test-token")
    monkeypatch.setattr(approval_mode, "current_mode", lambda: "balanced")
    cards.reset()
    turn_events.RING.reset()
    db = DatabaseManager(str(tmp_path / "cards.db"))
    app = FastAPI()
    app.include_router(create_conversation_router(db, {}))
    parent = db.create_conversation(1, "Parent")
    child = db.create_subagent(parent, 1, "builder", "subscription", "test-model", "medium", "running")
    yield app, db, parent, child
    subagents.reset()
    cards.set_tagger(None)
    cards.set_ledger(None)
    cards.reset()
    turn_events.RING.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["claude", "codex", "question"])
@pytest.mark.parametrize("finish", ["desktop", "phone", "timeout", "stop"])
async def test_helper_card_matches_stream_and_closes(app_env, tmp_path, provider, finish):
    app, _, parent, child = app_env
    child_id = child["child_conv"]
    timeout = 0.8 if finish == "timeout" else 5
    if provider == "codex":
        session = CodexSession(child_id, cwd=str(tmp_path), approval_timeout=timeout)
        work = session._resolve_approval(CODEX_METHOD, {"command": COMMAND, "cwd": str(tmp_path)})
    else:
        session = ClaudeSDKSession(child_id, cwd=str(tmp_path), approval_timeout=timeout)
        work = (session._can_use_tool("AskUserQuestion", {"questions": QUESTIONS}, None)
                if provider == "question" else session._can_use_tool("Bash", {"command": COMMAND}, None))

    session._out_q = asyncio.Queue()
    task = asyncio.create_task(work)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test", headers={"X-Session-Token": "test-token"}) as client:
        try:
            wire = await asyncio.wait_for(session._out_q.get(), timeout=3)
            kind = "question" if provider == "question" else "command"
            gate_id = wire["gate_id"]
            before = await client.get("/mcp-pending")
            assert before.status_code == 200
            [entry] = before.json()["pending"].values()
            assert entry["kind"] == kind
            assert entry["tool"] == {"claude": "Bash", "codex": CODEX_METHOD, "question": "AskUserQuestion"}[provider]
            assert entry["conversation_id"] == child_id
            assert entry["parent_conversation_id"] == parent
            assert entry["agent_label"] == "builder (test-model)"
            assert 0 < entry["remaining_s"] <= timeout
            for key in ("command", "title", "risk_reason", "risk_detail", "questions"):
                if key in wire:
                    assert entry[key] == wire[key]
            assert "params" not in entry

            [public] = cards.list_pending(child_id)
            assert public["card_id"] == gate_id and "command" not in public
            assert "risk_detail" not in public and "remaining_s" not in public
            if kind == "question":
                assert public["questions"] == [{"question": "Which output?", "multi": False, "options": ["Summary"]}]
            else:
                assert "scratch.txt" in entry["command"]
                assert entry["risk_reason"] and "risk_detail" in entry

            if finish == "desktop":
                path, body = (("question-answer", {"answers": {"Which output?": "Summary"}})
                              if kind == "question" else ("command-approval", {"approved": True}))
                assert (await client.post(f"/{path}/{gate_id}", json=body)).json()["status"] == "ok"
            elif finish == "phone":
                decision = "answer" if kind == "question" else "approve"
                assert cards.answer_card(gate_id, decision, {"Which output?": "Summary"}, device="phone:test")["status"] == "ok"
            elif finish == "stop":
                assert (await subagents.stop(parent, child["id"]))["status"] == "stopped"

            result = await asyncio.wait_for(task, timeout=3)
            allowed = finish in ("desktop", "phone")
            if provider == "codex":
                assert result == ("accept" if allowed else "decline")
            else:
                assert result.behavior == ("allow" if allowed else "deny")
                if allowed and kind == "question":
                    assert result.updated_input["answers"] == {"Which output?": "Summary"}
            assert (await client.get("/mcp-pending")).json()["pending"] == {}
            closed = cards.get(gate_id)
            assert closed.outcome == {"desktop": "answered" if kind == "question" else "approved",
                                      "phone": "answered" if kind == "question" else "approved",
                                      "timeout": "timed_out", "stop": "cancelled"}[finish]
            assert closed.desktop_payload is None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_normal_cards_stay_in_stream_and_api_helper_cards_are_polled(app_env, tmp_path):
    app, _, parent, child = app_env
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test", headers={"X-Session-Token": "test-token"}) as client:
        normal = AgentRunner(provider_type="anthropic", api_key="k", model_name="m",
                             workspace_path=str(tmp_path), conversation_id=parent)
        helper = AgentRunner(provider_type="anthropic", api_key="k", model_name="m",
                             workspace_path=str(tmp_path), conversation_id=child["child_conv"])
        args = {"command": COMMAND}
        with normal._approval_gate(normal._approval_prompt("run_command", args)) as (own_event, own_id):
            with helper._approval_gate(helper._approval_prompt("run_command", args)) as (helper_event, helper_id):
                pending = (await client.get("/mcp-pending")).json()["pending"]
                assert own_event.type == "command_approval_needed"
                assert own_id not in pending
                assert list(pending) == [helper_id]
                assert all(pending[helper_id][key] == value for key, value in helper_event.data.items())
                assert pending[helper_id]["parent_conversation_id"] == parent
        assert (await client.get("/mcp-pending")).json()["pending"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["mcp__gamachine__compile_check", "mcp__gamachineHarness__compile_check"])
async def test_claude_harness_compile_is_allowed_without_a_card(app_env, tmp_path, tool):
    _, _, _, child = app_env
    session = ClaudeSDKSession(child["child_conv"], cwd=str(tmp_path), approval_timeout=0.05)
    session._out_q = asyncio.Queue()
    result = await session._can_use_tool(tool, {}, None)
    assert result.behavior == "allow"
    assert session._out_q.empty()
    assert cards.list_pending() == []

    result = await session._can_use_tool("mcp__gamachine__custom_tool", {}, None)
    assert result.behavior == "deny"
    assert session._out_q.get_nowait()["risk_reason"] == "mcp_unknown_tool"


@pytest.mark.asyncio
async def test_api_lane_offers_existing_compile_tool_without_approval(app_env, tmp_path):
    _, db, parent, _ = app_env
    lane = tmp_path / ".gamachine" / "lanes" / "worker"
    lane.mkdir(parents=True)
    child = db.create_subagent(parent, 1, "worker", "anthropic", "test-model", "medium", "running",
                               workspace=str(lane))
    db.begin_lane_operation(str(tmp_path), "worker", child["child_conv"], [])
    runner = AgentRunner(provider_type="anthropic", api_key="k", model_name="m",
                         workspace_path=str(lane), conversation_id=child["child_conv"])
    server = runner._lane_compile_server()
    [tool] = await server.list_tools()
    assert tool.name == "compile_check"
    assert runner._approval_prompt(tool.name, {}) is None
    result = await server.call_tool(tool.name, {})
    assert "unity_needed" in result.content[0].text
    assert "lane's main project is not a Unity project" in result.content[0].text
    assert cards.list_pending() == []
