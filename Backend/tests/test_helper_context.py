"""Helper occupancy is measured, and a threshold crossing travels with the result."""
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from agentic import subagents, turn_runner
from database import DatabaseManager
from providers import codex_session
from routes.conversation_routes import create_conversation_router
from routes.subagent_routes import create_subagent_router


@pytest.fixture
def helpers(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = DatabaseManager(str(tmp_path / "context.db"))
    create_conversation_router(db, {})
    router = create_subagent_router(db)
    endpoints = {route.path: route.endpoint for route in router.routes}
    parent = db.create_conversation(1, "Parent")
    measured = db.create_subagent(parent, 1, "Ada", "subscription", "gpt-6-luna", "high", "running")
    unknown = db.create_subagent(parent, 1, "Ece", "subscription", "cursor-auto", "high", "running")
    session = SimpleNamespace(context_reading={"percent": 62, "used": 6200, "window": 10000})
    monkeypatch.setattr(codex_session, "peek_session", lambda cid: session if cid == measured["child_conv"] else None)
    yield db, parent, measured, unknown, session, endpoints
    subagents.reset()


@pytest.mark.asyncio
async def test_list_and_overview_report_only_measured_context(helpers):
    db, parent, measured, unknown, session, endpoints = helpers
    db.add_message(unknown["child_conv"], "assistant", "x" * 190000)
    for path in ("/subagents/list", "/subagents/overview"):
        result = await endpoints[path](conversation_id=parent, x_session_token="")
        by_id = {row["id"]: row for row in result["agents"]}
        assert by_id[measured["id"]]["context"] == session.context_reading
        assert by_id[unknown["id"]]["context"] is None
    text = subagents.list_text(parent)
    by_name = {line.split('"')[1]: line for line in text.splitlines() if line.startswith("#")}
    assert "memory 62 %" in by_name["Ada"]
    assert "memory" not in by_name["Ece"]


def test_result_warns_once_per_crossing(helpers, monkeypatch):
    db, parent, measured, _, session, _ = helpers
    reports = []

    def deliver(cid, text, origin):
        assert cid == parent
        reports.append(text)
        return "queued"

    monkeypatch.setattr(turn_runner, "start_background_turn", deliver)
    child = measured["child_conv"]
    for pct in (84, 85, 91, None, 95, 84, 86):
        session.context_reading = None if pct is None else {
            "percent": pct, "used": pct * 100, "window": 10000,
        }
        subagents.child_turn_ended(child, "Work report", None, False, None)

    assert ["fresh helper" in report for report in reports] == [False, True, False, False, False, False, True]
    assert "handover brief" in reports[1]
    assert "files" in reports[1] and "decisions" in reports[1]
    assert len(db.list_subagents(parent)) == 2


def test_a_changed_helper_uses_its_current_provider_reading(helpers, monkeypatch):
    from agentic import agent_runner

    db, _, measured, _, _, _ = helpers
    child = measured["child_conv"]
    db.set_conversation_model(child, "subscription", "cursor-auto")
    assert subagents.row_context(measured) is None

    db.set_conversation_model(child, "openai", "gpt-5")
    reading = {"percent": 37, "used": 3700, "window": 10000}
    monkeypatch.setattr(agent_runner, "api_context_reading", lambda cid: {
        **reading, "provider": "openai", "model": "gpt-5",
    } if cid == child else None)
    assert subagents.row_context(measured) == reading
