"""Architect probe: a finished helper's CLI session is released (closed) so it
stops holding memory, by the main agent's agent_stop or by itself after an idle
period, and agent_message still continues it on its stored session."""
import asyncio

import pytest

from agentic import subagents
from providers import agy_session, claude_sdk_session, codex_session
from tests.test_subagents import (  # noqa: F401  (fixtures are used by name)
    _Runner, _idle, _main, _post, _start, _until, env, network_guard,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def closed(env, monkeypatch):
    seen = []

    async def _record(cid):
        seen.append(cid)

    for mod in (claude_sdk_session, codex_session, agy_session):
        monkeypatch.setattr(mod, "close_session", _record)
    return seen


async def _finished_child(env):
    parent = _main(env)
    started = await _start(env, parent)
    child = started["chat_id"]
    await _idle(parent, child)
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"
    return parent, started, child


async def test_P1_agent_stop_on_a_finished_helper_releases_its_session(env, closed):
    parent, started, child = await _finished_child(env)
    closed.clear()
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    await _until(lambda: child in closed)
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"  # a release keeps the result status
    assert "released" in out["text"].lower() or "closed" in out["text"].lower()


async def test_P2_a_released_helper_continues_on_its_stored_session(env, closed):
    parent, started, child = await _finished_child(env)
    await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    await _until(lambda: child in closed)
    await _post(env, "/subagents/message", conversation_id=parent,
                agent_id=started["agent_id"], text="Bir de testleri say.")
    await _idle(parent, child)
    assert _Runner.of(child)[-1] == "Bir de testleri say."
    last = [kw for kw in _Runner.kwargs if kw.get("conversation_id") == child][-1]
    assert last.get("resume_id") == "sess-1"


async def test_P3_an_idle_finished_helper_is_released_by_itself(env, closed, monkeypatch):
    monkeypatch.setattr(subagents, "IDLE_RELEASE_S", 0.05)
    parent, started, child = await _finished_child(env)
    await _until(lambda: child in closed, timeout=3.0)
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"


async def test_P4_a_helper_messaged_again_is_not_released_mid_turn(env, closed, monkeypatch):
    monkeypatch.setattr(subagents, "IDLE_RELEASE_S", 0.15)
    parent, started, child = await _finished_child(env)
    _Runner.scripts[child] = ["hold", ("response", {"content": "ikinci"}),
                              ("done", {"iterations": 1, "stop_reason": "complete", "session_id": "sess-1"})]
    await _post(env, "/subagents/message", conversation_id=parent,
                agent_id=started["agent_id"], text="devam")
    await asyncio.sleep(0.4)  # well past the idle period of the first result
    assert child not in closed
    _Runner.holds.setdefault(child, asyncio.Event()).set()
    await _idle(parent, child)


async def test_provider_close_error_on_release_does_not_raise_or_change_status(env, monkeypatch):
    seen = []

    async def _boom(_cid):
        raise RuntimeError("provider close failed")

    def _recorder(name):
        async def _close(cid):
            seen.append((name, cid))
        return _close

    monkeypatch.setattr(claude_sdk_session, "close_session", _boom)
    monkeypatch.setattr(codex_session, "close_session", _recorder("codex"))
    monkeypatch.setattr(agy_session, "close_session", _recorder("agy"))

    parent, started, child = await _finished_child(env)
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert out["status"] == "done"
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"
    assert ("codex", child) in seen and ("agy", child) in seen
