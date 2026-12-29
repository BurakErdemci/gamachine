"""Helper reports from real SDK events with the local fake runner and database."""
import asyncio

import httpx
import pytest
from fastapi import FastAPI

from agentic import approval_mode, subagents, wake_queue
from providers import claude_sdk_session as sdk
from schemas import ChatRequest
from tests.test_claude_cancel_background import _assistant, _notified, _result, _started
from tests.test_claude_midturn_inject import _session
from tests.test_subagent_lanes import _lanes_idle, _start_lane, lanes_env
from tests.test_subagents import (CLAUDE, DONE, _Runner, _ep, _http_turn, _idle, _main, ar,
                                  _results, _start, _until, env, network_guard)


async def _working(env, monkeypatch):
    parent = _main(env)
    helper = await _start(env, parent, model=CLAUDE, effort="auto")
    child = helper["chat_id"]
    session = _session(child)
    monkeypatch.setitem(sdk._SESSIONS, child, session)
    original = _Runner.run

    async def run(runner, message):
        if runner.kw["conversation_id"] == child and not session._client.queries:
            _Runner.calls.append((child, message))
            async for event in session.stream(message):
                yield ar.AgentEvent(event["type"], {k: v for k, v in event.items() if k != "type"})
        else:
            async for event in original(runner, message):
                yield event

    monkeypatch.setattr(_Runner, "run", run)
    await _until(lambda: session._client.queries)
    await session._on_message(_started("build", "Build", "local_bash"))
    await session._on_message(_assistant("Build started"))
    await session._on_message(_result("Build started"))
    await _idle()
    return parent, child, session


@pytest.fixture
async def waiting_helper(env, monkeypatch):
    monkeypatch.setattr("agentic.chat_titles.after_reply", lambda *args, **kwargs: None)
    return await _working(env, monkeypatch)


@pytest.mark.parametrize("end", ["retire", "close", "crash", "eof", "stop", "mixed"])
async def test_helper_lost_background_report_once(env, monkeypatch, waiting_helper, end):
    parent, child, session = waiting_helper
    if end == "stop":
        await subagents.stop(parent, env.db.get_subagent_by_child(child)["id"])
    if end == "mixed":
        await session._on_message(_started("other", "Other", "local_bash"))
        await session._on_message(_notified("other"))
    if end in ("crash", "eof"):
        async def broken():
            if end == "crash":
                raise OSError("disconnected")
            if False:  # Empty async stream on EOF.
                yield

        monkeypatch.setattr(session._client, "receive_messages", broken, raising=False)
        await session._reader_loop()
        assert not session.background_pending
    elif end == "close":
        await session.close()
    else:
        session._retire()
    await session.close()
    await _idle()
    reports = _results(env.db, parent)
    status = env.db.get_subagent_by_child(child)["status"]
    assert not wake_queue.task_pending(child)
    if end == "stop":
        assert status == "stopped" and len(reports) == 1
    else:
        assert status == "error" and len(reports) == 2
        assert "background work was lost" in reports[-1]
        assert subagents.progress(child)["phase"] != "waiting_background"


async def _claim_wake(env, child):
    response = await _ep(env.router, "/chat-stream")(
        ChatRequest(conversation_id=child, message="continue", origin="wake", user_id=1),
        x_session_token="", x_ui_lang=None)
    return [frame async for frame in response.body_iterator]


async def test_a_helper_keeps_reporting_past_the_chat_limit(env, monkeypatch, waiting_helper):
    monkeypatch.setattr(sdk, "_TASKS_DONE_GRACE_S", 0)
    parent, child, session = waiting_helper
    task = "build"
    for i in range(wake_queue.MAX_CHAIN + 2):
        await session._on_message(_notified(task))
        await _until(lambda: wake_queue.pending(child))
        wake_queue.issue_ticket(child, wake_queue.drain(child))
        task = f"task-{i}"
        session._active_tasks[task] = "Build"
        _Runner.replies[child] = f"Finished step {i}"
        await _claim_wake(env, child)
        await _idle()
        assert _results(env.db, parent)[-1].endswith(f"Finished step {i}")


@pytest.mark.parametrize("ticketed", [True, False])
async def test_helper_wakes_end_at_the_cap_whatever_it_says_and_a_new_assignment_resets(env, waiting_helper, ticketed):
    parent, child, session = waiting_helper
    for i in range(wake_queue.MAX_HELPER_CHAIN):
        _Runner.replies[child] = f"Build {i} started"
        wake_queue.issue_ticket(child, ["tasks_done|build"])
        await _claim_wake(env, child)
        await _idle()
    assert wake_queue.chain(child) == wake_queue.MAX_HELPER_CHAIN
    await session._on_message(_notified("build"))
    session._cancel_grace()
    await session._grace_fire(0)
    if ticketed:
        wake_queue.issue_ticket(child, wake_queue.drain(child))
        await _claim_wake(env, child)
        await _claim_wake(env, child)
    else:
        response = await _ep(env.router, "/conversations/{conv_id}/wake-stream")(
            conv_id=child, x_session_token="", x_ui_lang=None)
        stream = asyncio.create_task(anext(response.body_iterator))
        try:
            await _until(lambda: not wake_queue.pending(child), timeout=1)
        finally:
            stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)
    await _idle()
    row = env.db.get_subagent_by_child(child)
    assert row["status"] == "error"
    reason = f"stopped after {wake_queue.MAX_HELPER_CHAIN} self-started turns without a commit or a new message"
    assert sum(reason in msg for msg in _results(env.db, parent)) == 1
    assert not wake_queue.task_pending(child)
    subagents.message(parent, row["id"], "New assignment")
    assert wake_queue.chain(child) == 0
    await _idle()


async def test_helper_waits_then_cli_reports_once(env, monkeypatch):
    parent, child, session = await _working(env, monkeypatch)
    assert env.db.get_subagent_by_child(child)["status"] == "running"
    assert "waiting for its background work" in subagents.list_text(parent)
    assert subagents.progress(child)["phase"] == "waiting_background"
    assert not await subagents.release(child)
    await session._on_message(_notified("build"))
    assert session._drain_state == "grace"
    await session._on_message(_assistant("Build passed"))
    await session._on_message(_result("Build passed"))
    await session._on_message(_notified("build"))
    await _idle()
    assert wake_queue.pending(child) == 0
    assert [r.splitlines()[-1] for r in _results(env.db, parent)] == ["Build started", "Build passed"]
    assert env.db.get_subagent_by_child(child)["status"] == "done"
    assert sum("Build passed" in msg for msg in _Runner.of(parent)) == 1


async def test_helper_wake_ticket_reports_once(env, monkeypatch):
    monkeypatch.setattr(sdk, "_TASKS_DONE_GRACE_S", 0)
    parent, child, session = await _working(env, monkeypatch)
    await session._on_message(_notified("build"))
    await _until(lambda: wake_queue.pending(child))
    wake_queue.issue_ticket(child, wake_queue.drain(child))
    _Runner.replies[child] = "Fallback report"
    for _ in range(2):
        response = await _ep(env.router, "/chat-stream")(
            ChatRequest(conversation_id=child, message="continue", origin="wake", user_id=1),
            x_session_token="", x_ui_lang=None)
        async for _ in response.body_iterator:
            pass
    await _idle()
    assert [r.splitlines()[-1] for r in _results(env.db, parent)] == ["Build started", "Fallback report"]
    assert env.db.get_subagent_by_child(child)["status"] == "done"


async def test_helper_cli_finishes_before_first_stream_drains(env, monkeypatch):
    parent = _main(env)
    child = (await _start(env, parent, model=CLAUDE, effort="auto"))["chat_id"]
    session = _session(child)
    monkeypatch.setitem(sdk._SESSIONS, child, session)
    _Runner.scripts[child] = [("response", {"content": "First"}), "hold", DONE]
    await _until(lambda: child in _Runner.holds)
    for text in ("Second", "Third"):
        await session._on_message(_assistant(text))
        await session._on_message(_result(text))
    _Runner.holds[child].set()
    await _idle()
    assert [r.splitlines()[-1] for r in _results(env.db, parent)] == ["First", "Second", "Third"]
    assert env.db.get_subagent_by_child(child)["last_result"] == "Third"


async def test_helper_first_completions_reset_but_repeated_reports_trip_the_fuse(env):
    parent = _main(env)
    for i in range(subagents.FUSE_LIMIT + 1):
        helper = await _start(env, parent, name=str(i))
        await _idle()
    assert len(_Runner.of(parent)) == subagents.FUSE_LIMIT + 1
    for _ in range(subagents.FUSE_LIMIT):
        subagents.message(parent, helper["agent_id"], "again")
        await _idle()
    assert subagents.fuse_state(parent)["held"] == 1
    assert any("commit" in msg["content"] for msg in env.db.get_conversation_messages(parent)
               if msg["content"].startswith(subagents.FUSE_MARKER))
    await _start(env, parent)
    await _idle()
    assert subagents.fuse_state(parent)["held"] == 0
    assert _Runner.of(parent)[-1].count(subagents.RESULT_MARKER) == 2


async def test_helper_accepted_midturn_input_resets_fuse(env):
    parent = _main(env)
    helper = await _start(env, parent)
    await _idle()
    _Runner.scripts[parent] = [("user_injected", {"text": "go on"}), DONE]
    subagents.message(parent, helper["agent_id"], "again")
    await _idle()
    assert subagents.fuse_count(parent) == 0
    assert env.db.get_conversation_messages(parent)[-1]["content"] == "go on"


async def test_helper_continue_rejects_app_token_alone(env, monkeypatch):
    parent = _main(env)
    subagents.pause_results(parent)
    await _start(env, parent)
    await _idle()
    env.in_flight.clear()
    app = FastAPI()
    app.include_router(env.srouter)
    monkeypatch.setenv("LOCAL_APP_TOKEN", "test-app")
    monkeypatch.setattr(approval_mode, "_ui_secret", b"test-ui")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        for headers in ({}, {"X-Gamachine-UI-Secret": "wrong"}):
            response = await http.post("/subagents/continue", json={"conversation_id": parent},
                                       headers={"X-Session-Token": "test-app", **headers})
            assert response.status_code == 403
            assert subagents.fuse_state(parent)["held"] == 1


async def test_helper_lane_waits_for_cli_before_stopping_editor(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    helper = await _start_lane(env, parent, lane="build", model=CLAUDE, effort="auto")
    child = helper["chat_id"]
    session = _session(child)
    monkeypatch.setitem(sdk._SESSIONS, child, session)
    await session._on_message(_started())
    await _until(lambda: _results(env.db, parent))
    await _idle()
    assert state.created[0].state == "ready" and not state.stopped
    assert not subagents._TURN_END_TASKS
    await session._on_message(_notified())
    await session._on_message(_assistant("Committed"))
    await session._on_message(_result("Committed"))
    await _lanes_idle()
    assert state.stopped == state.created
    assert len(_results(env.db, parent)) == 2


async def test_helper_stop_wins_over_late_cli_report_and_wake(env, monkeypatch):
    parent, child, session = await _working(env, monkeypatch)
    row = env.db.get_subagent_by_child(child)
    await subagents.stop(parent, row["id"])
    await session._on_message(_notified("build"))
    await session._on_message(_assistant("Late"))
    await session._on_message(_result("Late"))
    wake_queue.issue_ticket(child, ["tasks_done|build"])
    response = await _ep(env.router, "/chat-stream")(
        ChatRequest(conversation_id=child, message="continue", origin="wake", user_id=1),
        x_session_token="", x_ui_lang=None)
    async for _ in response.body_iterator:
        pass
    await _idle()
    assert len(_Runner.of(child)) == len(_results(env.db, parent)) == 1
    assert env.db.get_subagent_by_child(child)["status"] == "stopped"


@pytest.mark.parametrize("where", ["parent", "helper"])
async def test_helper_commit_resets_limit_in_the_actual_turn_workspace(env, monkeypatch, tmp_path, where):
    parent = _main(env)
    workspace = tmp_path / "workspace"
    lane = tmp_path / "lane"
    for path in (workspace, lane):
        (path / ".git").mkdir(parents=True)
    env.db.save_workspace(1, str(lane))
    helper = await _start(env, parent)
    env.db.save_workspace(1, str(workspace))
    heads = {str(workspace): "a", str(lane): "b"}

    def git_out(directory, *args):
        if args[0] == "rev-list":
            return args[2]
        assert args == ("rev-parse", "--verify", "HEAD")
        return heads[directory]

    monkeypatch.setattr(subagents.unity_lanes, "_git_out", git_out)
    await _idle()
    subagents.message(parent, helper["agent_id"], "repeat")
    await _idle()
    assert subagents.fuse_count(parent) == 2
    target = parent if where == "parent" else helper["chat_id"]
    _Runner.scripts[target] = ["hold", ("response", {"content": "done"}), DONE]
    subagents.message(parent, helper["agent_id"], "commit")
    await _until(lambda: target in _Runner.holds)
    heads[str(workspace if where == "parent" else lane)] = "new"
    _Runner.holds[target].set()
    await _idle()
    assert subagents.fuse_count(parent) == (0 if where == "parent" else 1)


async def test_helper_direct_chat_turn_and_detached_injection(env):
    parent = _main(env)
    child = (await _start(env, parent))["chat_id"]
    await _idle()
    _Runner.replies[child] = "Direct reply"
    await _http_turn(env, child, "Follow up")
    await _idle()
    assert _results(env.db, parent)[-1].endswith("Direct reply")
    assert subagents.fuse_count(parent) == 1
    sdk._INJECT_SAVE_CB(parent, "", "continue")
    assert subagents.fuse_count(parent) == 0


async def test_helper_commit_during_background_wait_resets_an_existing_assignment(env, monkeypatch, tmp_path):
    workspace = tmp_path / "lane"
    (workspace / ".git").mkdir(parents=True)
    env.db.save_workspace(1, str(workspace))
    head = "before"
    monkeypatch.setattr(subagents.unity_lanes, "_git_out", lambda directory, *args: head)
    parent = _main(env)
    helper = await _start(env, parent, model=CLAUDE, effort="auto")
    child = helper["chat_id"]
    await _idle()
    session = _session(child)
    monkeypatch.setitem(sdk._SESSIONS, child, session)
    await session._on_message(_started())
    subagents.message(parent, helper["agent_id"], "again")
    await _idle()
    assert subagents.fuse_count(parent) == 2
    head = "after"
    await session._on_message(_notified())
    await session._on_message(_assistant("Background commit"))
    await session._on_message(_result("Background commit"))
    await _until(lambda: len(_results(env.db, parent)) == 3)
    await _idle()
    assert subagents.fuse_count(parent) == 1
    assert env.db.get_subagent_by_child(child)["last_result"] == "Background commit"
