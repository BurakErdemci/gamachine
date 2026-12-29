import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agentic import approval_mode, subagents
from remote import ui_dispatch
from tests.test_subagents import _idle, _main, _results, _Runner, _start, _until, env, network_guard

APP_TOKEN = "test-app-token"
UI_SECRET = "test-ui-secret"


@pytest.fixture
async def call(env, monkeypatch):
    app = FastAPI()
    app.include_router(env.srouter)
    app.include_router(env.router)
    monkeypatch.setenv("LOCAL_APP_TOKEN", APP_TOKEN)
    monkeypatch.setattr(approval_mode, "_ui_secret", UI_SECRET.encode())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        async def say(parent, helper, text, secret=UI_SECRET):
            return await http.post("/subagents/say", headers={
                "X-Session-Token": APP_TOKEN, "X-Gamachine-UI-Secret": secret},
                json={"conversation_id": parent, "agent_id": helper, "text": text})
        yield say


async def test_say_requires_the_user_ui_and_keeps_chat_ownership(env, call, monkeypatch):
    monkeypatch.setattr(subagents, "message", lambda *a, **kw: {"status": "queued"})
    assert (await call(_main(env), 999, "hello", secret="")).status_code == 403
    foreign = env.db.create_conversation(2, "Foreign")
    assert (await call(foreign, 999, "hello")).status_code == 404


async def test_say_queues_literal_words_and_reports_once_with_no_parent_wake_on_send(env, call, monkeypatch):
    monkeypatch.delenv("LOCAL_APP_TOKEN")
    parent = _main(env)
    started = await _start(env, parent)
    child, helper = started["chat_id"], started["agent_id"]
    _Runner.scripts[child] = ["hold", ("response", {"content": "Finished"}), ("done", {"stop_reason": "complete"})]
    await _until(lambda: child in _Runner.holds)
    monkeypatch.setenv("LOCAL_APP_TOKEN", APP_TOKEN)
    words = "/note @Derya\nKeep this in two lines."
    response = await call(parent, helper, words)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["status"] == "queued"
    assert not _Runner.of(parent)
    assert subagents.fuse_count(parent) == 0
    message = env.db.get_conversation_messages(child)[-1]
    assert message["id"] == receipt["message_id"]
    assert (message["role"], message["content"], message["helper_user"], message["helper_user_pending"]) == (
        "user", words, True, True)

    _Runner.holds[child].set()
    await _idle(parent, child)
    assert len(_Runner.of(child)) == 2
    assert _Runner.of(child)[1].startswith("[GAMACHINE USER MESSAGE]")
    assert _Runner.of(child)[1].endswith(words)
    delivered, = [m for m in env.db.get_conversation_messages(child) if m["id"] == receipt["message_id"]]
    assert not delivered["helper_user_pending"]
    notes = [line for result in _results(env.db, parent) for line in result.splitlines()
             if "The user wrote to this helper directly" in line]
    assert len(notes) == 1
    assert '"/note @Derya Keep this in two lines."' in notes[0]


async def test_say_resumes_a_finished_helper_and_refuses_invalid_text(env, call, monkeypatch):
    monkeypatch.delenv("LOCAL_APP_TOKEN")
    parent = _main(env)
    started = await _start(env, parent)
    child, helper = started["chat_id"], started["agent_id"]
    await _idle(child)
    monkeypatch.setenv("LOCAL_APP_TOKEN", APP_TOKEN)
    assert (await call(parent, helper, " ")).status_code == 400
    assert (await call(parent, helper, "x" * 8001)).status_code == 400
    assert (await call(parent, helper + 1000, "Continue")).status_code == 404
    response = await call(parent, helper, "Continue")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "started"
    await _idle(child)
    assert _Runner.of(child)[-1].endswith("Continue")


async def test_paired_phone_uses_the_user_route_with_the_dispatchers_secret(env, monkeypatch):
    parent = _main(env)
    started = await _start(env, parent)
    child, helper = started["chat_id"], started["agent_id"]
    await _idle(child)
    app = FastAPI()
    app.include_router(env.srouter)
    monkeypatch.setenv("LOCAL_APP_TOKEN", APP_TOKEN)
    monkeypatch.setattr(approval_mode, "_ui_secret", UI_SECRET.encode())
    monkeypatch.setattr(ui_dispatch, "read_local_app_token", lambda: APP_TOKEN)
    dispatcher = ui_dispatch.UiDispatcher(SimpleNamespace(), app)
    response = await dispatcher.http(SimpleNamespace(device_label="Test phone"), {
        "method": "POST", "path": "/subagents/say",
        "body": {"conversation_id": parent, "agent_id": helper, "text": "Hello from the phone"},
    }, rid=1)
    assert response["status"] == 200
    assert json.loads(response["body"])["status"] == "started"
    await _idle(child)
    assert _Runner.of(child)[-1].endswith("Hello from the phone")


async def test_say_refuses_a_compacted_helper(env, call, monkeypatch):
    monkeypatch.delenv("LOCAL_APP_TOKEN")
    parent = _main(env)
    started = await _start(env, parent)
    await _idle(started["chat_id"])
    with sqlite3.connect(env.path) as conn:
        conn.execute("UPDATE subagents SET compacted_at = 1 WHERE id = ?", (started["agent_id"],))
    monkeypatch.setenv("LOCAL_APP_TOKEN", APP_TOKEN)
    response = await call(parent, started["agent_id"], "Continue")
    assert response.status_code == 409
    assert "was cleaned" in response.json()["detail"]


async def test_say_does_not_reset_a_paused_parent_and_quotes_a_bounded_excerpt(env, call, monkeypatch):
    monkeypatch.delenv("LOCAL_APP_TOKEN")
    parent = _main(env)
    started = await _start(env, parent)
    child, helper = started["chat_id"], started["agent_id"]
    await _idle(child)
    subagents.pause_results(parent)
    previous_fuse = subagents.fuse_count(parent)
    previous_turns = len(_Runner.of(parent))
    monkeypatch.setenv("LOCAL_APP_TOKEN", APP_TOKEN)
    words = "Begin here.\n" + "x" * 200 + " The end."
    assert (await call(parent, helper, words)).status_code == 200
    await _idle(child)
    assert len(_Runner.of(parent)) == previous_turns
    assert subagents.fuse_count(parent) == previous_fuse
    assert env.db.count_held_results(parent) == 1
    note = next(line for line in _results(env.db, parent)[-1].splitlines()
                if line.startswith("The user wrote to this helper directly:"))
    assert '"Begin here. ' in note
    assert "The end." not in note
    assert len(note) < 160
