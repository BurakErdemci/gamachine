"""Claude-only helper CLI session release: checked and evicted inside the
provider in one step, swept periodically when idle, and Stop never waits."""
import asyncio
import time

import pytest

from agentic import subagents
from providers import agy_session, claude_sdk_session as cs, codex_session
from tests.test_subagents import (  # noqa: F401  (fixtures are used by name)
    _Runner, _idle, _main, _post, _start, _until, env, network_guard,
)

pytestmark = pytest.mark.asyncio


class _Sess:
    """A stand-in registered in the real registry; only the fields the
    release check reads, plus a close() that records."""

    def __init__(self, cid, sid="sess-1", idle_for=10_000.0):
        self.conversation_id = cid
        self.session_id = sid
        self._turn_lock = asyncio.Lock()
        self._turn_active = False
        self._active_tasks = {}
        self._last_cli_msg_at = time.time() - idle_for
        self._broken = False
        self.closed = False

    def _retire(self):
        pass

    async def close(self):
        self.closed = True


@pytest.fixture
def reg(monkeypatch):
    monkeypatch.setattr(cs, "_SESSIONS", {})
    return cs._SESSIONS


async def test_R1_idle_claude_session_is_released(reg):
    s = reg[901] = _Sess(901)
    assert await cs.release_idle_session(901, idle_s=60) is True
    assert s.closed and 901 not in reg


async def test_R2_busy_lock_blocks_release(reg):
    s = reg[902] = _Sess(902)
    await s._turn_lock.acquire()
    assert await cs.release_idle_session(902) is False
    assert not s.closed and 902 in reg


async def test_R3_active_turn_or_background_task_blocks_release(reg):
    a = reg[903] = _Sess(903); a._turn_active = True
    b = reg[904] = _Sess(904); b._active_tasks = {"t1": "bash job"}
    assert await cs.release_idle_session(903) is False
    assert await cs.release_idle_session(904) is False
    assert not a.closed and not b.closed


async def test_R4_no_session_id_blocks_release(reg):
    s = reg[905] = _Sess(905, sid=None)
    assert await cs.release_idle_session(905) is False and not s.closed


async def test_R5_recent_activity_blocks_idle_release(reg):
    s = reg[906] = _Sess(906, idle_for=5.0)
    assert await cs.release_idle_session(906, idle_s=60) is False and not s.closed
    assert await cs.release_idle_session(906, idle_s=0) is True and s.closed


async def test_R6_agent_stop_on_finished_helper_releases_only_claude(env, monkeypatch):
    calls = []

    async def _claude(cid, idle_s=0.0):
        calls.append(("claude", cid)); return True

    async def _other(cid):
        calls.append(("other", cid))

    monkeypatch.setattr(cs, "release_idle_session", _claude)
    for mod in (codex_session, agy_session):
        monkeypatch.setattr(mod, "close_session", _other)
    parent = _main(env)
    started = await _start(env, parent)
    child = started["chat_id"]
    await _idle(parent, child)
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert ("claude", child) in calls and not any(k == "other" for k, _ in calls)
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"
    assert "released" in out["text"]


async def test_R7_stop_says_not_released_when_release_refused(env, monkeypatch):
    async def _no(cid, idle_s=0.0):
        return False

    monkeypatch.setattr(cs, "release_idle_session", _no)
    parent = _main(env)
    started = await _start(env, parent)
    await _idle(parent, started["chat_id"])
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert "released" not in out["text"] and "is not running" in out["text"]


async def test_R8_queued_input_or_running_row_blocks_release(env, monkeypatch):
    calls = []

    async def _claude(cid, idle_s=0.0):
        calls.append(cid); return True

    monkeypatch.setattr(cs, "release_idle_session", _claude)
    parent = _main(env)
    started = await _start(env, parent)
    child = started["chat_id"]
    await _idle(parent, child)
    mid = env.db.add_message(child, "user", "bekleyen")
    env.db.queue_turn_input(child, mid, "user")
    assert await subagents.release(child) is False
    env.db.claim_turn_inputs(child)
    env.db.set_subagent_status(started["agent_id"], "running")
    assert await subagents.release(child) is False
    assert calls == []


async def test_R9_sweep_releases_idle_helpers_but_never_ordinary_chats(env, monkeypatch):
    seen = []

    async def _claude(cid, idle_s=0.0):
        seen.append((cid, idle_s)); return True

    monkeypatch.setattr(cs, "release_idle_session", _claude)
    parent = _main(env)
    started = await _start(env, parent)
    child = started["chat_id"]
    await _idle(parent, child)
    monkeypatch.setattr(cs, "live_session_ids", lambda: [parent, child])
    await subagents.sweep_once()
    assert (child, subagents.IDLE_RELEASE_S) in seen
    assert all(cid != parent for cid, _ in seen)


async def test_R10_parent_stop_does_not_wait_per_child(env):
    parent = _main(env)
    kids = []
    for _ in range(3):
        st = await _start(env, parent)
        _Runner.scripts[st["chat_id"]] = ["hang"]
        kids.append(st)
    await asyncio.sleep(0.05)
    t0 = time.monotonic()
    await _post(env, "/subagents/stop", conversation_id=parent, agent_id=kids[0]["agent_id"])
    from agentic import subagents as sa
    await sa.stop_children(parent)
    assert time.monotonic() - t0 < 2.0


async def test_release_hook_error_does_not_raise_or_change_status(env, monkeypatch):
    async def _boom(_cid, idle_s=0.0):
        raise RuntimeError("release hook failed")

    monkeypatch.setattr(cs, "release_idle_session", _boom)
    parent = _main(env)
    started = await _start(env, parent)
    await _idle(parent, started["chat_id"])
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert out["status"] == "done"
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"
    assert "released" not in out["text"] and "is not running" in out["text"]


async def test_released_helper_continues_on_stored_session(env, monkeypatch):
    async def _claude(_cid, idle_s=0.0):
        return True

    monkeypatch.setattr(cs, "release_idle_session", _claude)
    parent = _main(env)
    started = await _start(env, parent)
    child = started["chat_id"]
    await _idle(parent, child)
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert "released" in out["text"]
    await _post(env, "/subagents/message", conversation_id=parent,
                agent_id=started["agent_id"], text="Bir de testleri say.")
    await _idle(parent, child)
    assert _Runner.of(child)[-1] == "Bir de testleri say."
    last = [kw for kw in _Runner.kwargs if kw.get("conversation_id") == child][-1]
    assert last.get("resume_id") == "sess-1"


async def test_sweep_task_runs_periodically_and_cancels_on_reset(env, monkeypatch):
    seen = []

    async def _claude(cid, idle_s=0.0):
        seen.append((cid, idle_s))
        return True

    monkeypatch.setattr(subagents, "SWEEP_S", 0.02)
    monkeypatch.setattr(cs, "release_idle_session", _claude)
    parent = _main(env)
    started = await _start(env, parent)
    child = started["chat_id"]
    monkeypatch.setattr(cs, "live_session_ids", lambda: [child])
    await _idle(parent, child)
    task = subagents._SWEEP_TASK
    assert task is not None and not task.done()
    await _until(lambda: (child, subagents.IDLE_RELEASE_S) in seen, timeout=2.0)
    subagents.reset()
    await asyncio.sleep(0)
    assert task.cancelled() or task.done()
