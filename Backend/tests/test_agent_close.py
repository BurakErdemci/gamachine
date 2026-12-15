"""Tests for agent_close, session open/released status in agent_list,
low-RAM immediate sweep release, and updated guidance."""
import asyncio
import json
import types

import httpx
import pytest
from fastapi import HTTPException

import harness_notes
import unity_lanes
from agentic import subagents
from providers import claude_sdk_session as cs
from tests.test_helper_release import _Sess, reg  # noqa: F401
from tests.test_subagents import (  # noqa: F401
    CLAUDE, _Runner, _ep, _idle, _main, _post, _start, env, network_guard,
)
from unity_ai_mcp import agent_tools_server
from unity_ai_mcp import server as unityai
from unity_ai_mcp.tools import agent_tools

pytestmark = pytest.mark.asyncio


async def test_agent_close_on_finished_statuses_releases_once(env, reg, monkeypatch):
    parent = _main(env)
    calls = []
    real_release = cs.release_idle_session

    async def _spy(cid, idle_s=0.0):
        calls.append((cid, idle_s))
        return await real_release(cid, idle_s)

    monkeypatch.setattr(cs, "release_idle_session", _spy)
    for status in (subagents.DONE, subagents.IDLE, subagents.ERROR, subagents.STOPPED):
        calls.clear()
        kid = await _start(env, parent, model=CLAUDE, name=f"kid-{status}")
        child = kid["chat_id"]
        await _idle(parent, child)
        env.db.set_subagent_status(kid["agent_id"], status)
        sess = reg[child] = _Sess(child, sid=f"sess-{status}")

        out = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
        assert calls == [(child, 0.0)]
        assert out["status"] == status
        assert out["released"] is True
        assert "released" in out["text"]
        assert child not in reg
        await asyncio.sleep(0.05)
        assert sess.closed
        assert env.db.get_subagent(kid["agent_id"])["status"] == status


async def test_agent_close_on_running_refuses_and_names_agent_stop(env, reg):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    _Runner.scripts[child] = ["hold", ("done", {})]
    await asyncio.sleep(0.02)
    sess = reg[child] = _Sess(child)
    try:
        with pytest.raises(HTTPException) as exc:
            await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
        assert exc.value.status_code == 409
        assert "agent_stop" in str(exc.value.detail)
        assert child in reg and not sess.closed
        assert env.db.get_subagent(kid["agent_id"])["status"] == subagents.RUNNING
    finally:
        _Runner.holds.setdefault(child, asyncio.Event()).set()
        await _idle(parent, child)


@pytest.mark.parametrize(("blocker", "expected"), [
    ("queued", "has queued messages"),
    ("running", "is now running"),
    ("unavailable", "session release is unavailable"),
    ("hook_error", "CLI session could not be released"),
    ("background_task", "has an open CLI session that cannot be released yet"),
])
async def test_agent_close_reports_release_refusal(env, reg, monkeypatch, blocker, expected):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)
    sess = reg[child] = cs.ClaudeSDKSession(child)
    sess._started = True
    sess.session_id = "sess-refusal"
    if blocker == "queued":
        mid = env.db.add_message(child, "user", "Pending message")
        env.db.queue_turn_input(child, mid, "user")
    elif blocker == "running":
        def running_row(cid):
            assert cid == child
            return {"status": subagents.RUNNING}

        monkeypatch.setattr(env.db, "get_subagent_by_child", running_row)
    elif blocker == "unavailable":
        monkeypatch.setattr(subagents, "_RELEASE_CHILD", None)
    elif blocker == "hook_error":
        async def fail_release(cid, idle_s):
            raise OSError("Cannot close the session")

        monkeypatch.setattr(subagents, "_RELEASE_CHILD", fail_release)
    else:
        sess._active_tasks["task"] = "background task"

    out = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert out["released"] is False
    assert expected in out["text"]
    assert reg[child] is sess
    assert child not in subagents._RELEASED


async def test_agent_close_releases_interrupted_helper(env, reg):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)
    env.db.set_subagent_status(kid["agent_id"], subagents.INTERRUPTED)
    sess = reg[child] = _Sess(child)

    out = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])

    assert out["released"] is True
    assert out["status"] == subagents.INTERRUPTED
    assert env.db.get_subagent(kid["agent_id"])["status"] == subagents.INTERRUPTED
    assert child not in reg
    await asyncio.sleep(0.05)
    assert sess.closed


@pytest.mark.parametrize("shutdown_raises", [True, False], ids=["raises", "returns"])
async def test_agent_close_requires_observed_cli_exit(env, reg, shutdown_raises):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)

    proc = types.SimpleNamespace(returncode=None)

    class Client:
        _transport = types.SimpleNamespace(_process=proc)

        async def __aexit__(self, *args):
            self._transport._process = None
            if shutdown_raises:
                raise OSError("Shutdown failed")

    sess = reg[child] = cs.ClaudeSDKSession(child)
    sess._client = Client()
    sess._started = True
    sess.session_id = "sess-shutdown"
    sess._resumable = True

    out = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert proc.returncode is None
    assert out["released"] is False
    assert "CLI session could not be released" in out["text"]
    assert child not in subagents._RELEASED
    repeat = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert "CLI session could not be released" in repeat["text"]
    assert child not in subagents._RELEASED

    proc.returncode = 0
    after_exit = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert after_exit["released"] is True
    assert child in subagents._RELEASED


async def test_agent_close_retries_using_detached_process(env, reg):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)

    class Process:
        returncode = None
        killed = False

        def kill(self):
            self.killed = True

        async def wait(self):
            assert self.killed
            self.returncode = 1
            return self.returncode

    process = Process()

    class Client:
        _transport = types.SimpleNamespace(_process=process)

        async def __aexit__(self, *args):
            self._transport = None

    session = reg[child] = cs.ClaudeSDKSession(child)
    session._client = Client()
    session._started = True
    session.session_id = "sess-retry"
    session._resumable = True

    first = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert first["released"] is False and not process.killed
    second = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert process.killed and process.returncode == 1
    assert second["released"] is True


async def test_agent_close_waits_for_exit_without_marking_a_resumed_helper(env, reg):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)
    closing = asyncio.Event()
    allow_exit = asyncio.Event()

    class SlowSession(_Sess):
        async def close(self):
            closing.set()
            await allow_exit.wait()
            return await super().close()

    sess = reg[child] = SlowSession(child)
    reply = asyncio.create_task(
        _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    )
    try:
        await asyncio.wait_for(closing.wait(), 2)
        assert not reply.done()
        assert child not in subagents._RELEASED
        subagents.note_turn_start(child)
        replacement = reg[child] = _Sess(child)
    finally:
        allow_exit.set()
        out = await asyncio.wait_for(reply, 2)

    assert out["released"] is True and sess.closed
    assert reg[child] is replacement
    assert child not in subagents._RELEASED


async def test_agent_close_on_other_chat_or_child_refuses_and_needs_no_running_turn(env, reg):
    parent_a = _main(env, title="A")
    parent_b = _main(env, title="B")
    kid = await _start(env, parent_a, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent_a, child)
    sess = reg[child] = _Sess(child)

    with pytest.raises(HTTPException) as exc:
        await _post(env, "/subagents/close", conversation_id=parent_b, agent_id=kid["agent_id"])
    assert exc.value.status_code == 404
    assert child in reg and not sess.closed

    with pytest.raises(HTTPException) as child_exc:
        await _post(env, "/subagents/close", conversation_id=child, agent_id=kid["agent_id"])
    assert child_exc.value.status_code == 403

    # Same owner/live checks as agent_stop: allowed even when no parent turn is in flight.
    env.in_flight.discard(parent_a)
    out = await _post(env, "/subagents/close", conversation_id=str(parent_a), agent_id=str(kid["agent_id"]))
    assert out["released"] is True
    await asyncio.sleep(0.05)
    assert sess.closed


async def test_agent_close_retains_failed_process_after_helper_restarts(env, reg):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)
    closing = asyncio.Event()
    allow_close = asyncio.Event()

    class Process:
        returncode = None
        kill_attempts = 0
        can_exit = False

        def kill(self):
            self.kill_attempts += 1
            if not self.can_exit:
                raise PermissionError("Process still running")

        async def wait(self):
            assert self.can_exit
            self.returncode = 1
            return self.returncode

    process = Process()

    class Client:
        _transport = types.SimpleNamespace(_process=process)

        async def __aexit__(self, *args):
            closing.set()
            await allow_close.wait()
            self._transport = None

    old = reg[child] = cs.ClaudeSDKSession(child)
    old._client = Client()
    old._started = True
    old.session_id = "sess-old"
    old._resumable = True
    reply = asyncio.create_task(
        _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    )
    try:
        await asyncio.wait_for(closing.wait(), 2)
        subagents.note_turn_start(child)
        replacement = cs.get_session(child)
    finally:
        allow_close.set()
        outcome = await asyncio.wait_for(reply, 2)

    assert outcome["released"] is False
    assert replacement is not old and reg[child] is replacement
    assert child not in subagents._RELEASED

    await cs.close_all_sessions()
    assert process.kill_attempts == 1 and process.returncode is None
    process.can_exit = True
    await cs.close_all_sessions()
    assert process.kill_attempts == 2 and process.returncode == 1
    await cs.close_all_sessions()
    assert process.kill_attempts == 2


async def test_agent_close_double_close_is_a_noop(env, reg, monkeypatch):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)
    sess = reg[child] = _Sess(child)

    calls = []
    real_release = cs.release_idle_session

    async def _spy(cid, idle_s=0.0):
        calls.append((cid, idle_s))
        return await real_release(cid, idle_s)

    monkeypatch.setattr(cs, "release_idle_session", _spy)
    first = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    second = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])

    assert first["released"] is True
    assert second["released"] is False
    assert second["already_released"] is True
    assert "already released" in second["text"]
    assert len(calls) == 1
    await asyncio.sleep(0.05)
    assert sess.closed


async def test_agent_message_after_close_resumes_on_stored_session(env, reg):
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    await _idle(parent, child)
    s = reg[child] = _Sess(child, sid="sess-1")

    out = await _post(env, "/subagents/close", conversation_id=parent, agent_id=started["agent_id"])
    assert out["released"] is True
    assert child not in reg
    await asyncio.sleep(0.05)
    assert s.closed

    await _post(env, "/subagents/message", conversation_id=parent,
                agent_id=started["agent_id"], text="Follow up after close.")
    await _idle(parent, child)
    assert _Runner.of(child)[-1] == "Follow up after close."
    last = [kw for kw in _Runner.kwargs if kw.get("conversation_id") == child][-1]
    assert last.get("resume_id") == "sess-1"


async def test_low_ram_sweep_releases_idle_finished_helpers_at_once(env, reg, monkeypatch):
    assert subagents.IDLE_RELEASE_S == 300
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    await _idle(parent, child)

    # Normal RAM: sweep uses IDLE_RELEASE_S (300 s), so a 1 s idle session stays open.
    sess = reg[child] = _Sess(child, idle_for=1.0)
    reg[parent] = _Sess(parent, idle_for=1.0)
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 4 * unity_lanes.GB)
    await subagents.sweep_once()
    assert child in reg and not sess.closed

    # Measurement failure (None): falls back to IDLE_RELEASE_S.
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: None)
    await subagents.sweep_once()
    assert child in reg and not sess.closed

    # Low RAM (< LOW_FREE_RAM_BYTES): releases idle finished helper immediately, never parent.
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 1 * unity_lanes.GB)
    await subagents.sweep_once()
    assert child not in reg
    assert parent in reg and not reg[parent].closed
    await asyncio.sleep(0.05)
    assert sess.closed


async def test_agent_list_shows_session_open_then_released_then_cleared_on_resume(env, reg):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)

    reg[child] = _Sess(child, sid="sess-list-1")
    open_list = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "session open" in open_list["text"]
    assert "released" not in open_list["text"]

    await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    closed_list = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "done - released; agent_message continues it" in closed_list["text"]
    assert "session open" not in closed_list["text"]

    await _post(env, "/subagents/message", conversation_id=parent,
                agent_id=kid["agent_id"], text="Resume")
    await _idle(parent, child)
    resumed_list = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released" not in resumed_list["text"]


@pytest.mark.parametrize("started", [True, False], ids=["exited", "never-started"])
async def test_agent_list_omits_open_marker_for_dead_claude_session(env, reg, started):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    child = kid["chat_id"]
    await _idle(parent, child)
    sess = reg[child] = cs.ClaudeSDKSession(child)
    sess._started = started
    if started:
        sess._client = types.SimpleNamespace(
            _transport=types.SimpleNamespace(_process=types.SimpleNamespace(returncode=0)),
        )
    sess.session_id = "sess-dead"
    sess._resumable = True

    listed = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "session open" not in listed["text"]
    out = await _post(env, "/subagents/close", conversation_id=parent, agent_id=kid["agent_id"])
    assert out["released"] is False
    assert "has no open CLI session" in out["text"]


async def test_agent_close_tool_surface_call_and_docs(monkeypatch):
    assert "agent_close" in subagents.TOOLS
    assert agent_tools.TOOLS == subagents.TOOLS
    claude_tools = {t.name: t for t in await agent_tools_server.create_server().list_tools()}
    unity_tools = {t.name: t for t in await unityai.create_server(".").list_tools()}
    assert "agent_close" in claude_tools
    assert "agent_close" in unity_tools

    close_desc = claude_tools["agent_close"].description.lower()
    assert "interrupted" in close_desc and "interrupted" in unity_tools["agent_close"].description.lower()
    assert "follow up" in close_desc and "keep it open" in close_desc
    assert "agent_message" in close_desc and "resume" in close_desc
    assert "resumes a closed helper" in claude_tools["agent_message"].description.lower()
    assert "session is still open or released" in claude_tools["agent_list"].description.lower()

    note = harness_notes.read("subagents")["content"]
    assert "agent_close" in note
    assert "when you will not follow up" in note
    assert "keep it open if a follow-up is likely" in note
    assert "agent_message can resume a closed helper" in note

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"text": "closed"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(agent_tools, "BACKEND_URL", "http://backend.stub")
    monkeypatch.setattr(agent_tools.httpx, "AsyncClient",
                        lambda *a, **kw: real_client(*a, transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("GAMACHINE_CONVERSATION_ID", "42")
    assert await agent_tools.agent_close(7) == "closed"
    assert calls == [("POST", "/subagents/close", {"conversation_id": 42, "agent_id": 7})]
