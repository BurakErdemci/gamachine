"""Claude-only helper CLI session release: checked and evicted inside the
provider in one step, closed off-caller, swept periodically when idle, and
Stop runs children concurrently without blocking on cleanup."""
import asyncio
import time

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage, UserMessage

from agentic import subagents, turn_runner
from providers import agy_session, claude_sdk_session as cs, codex_session
from tests.test_subagents import (  # noqa: F401  (fixtures are used by name)
    CLAUDE, CODEX, _Runner, _ep, _http_turn, _idle, _main, _post, _start, _until, env, network_guard,
)

pytestmark = pytest.mark.asyncio


class _Sess:
    """A stand-in registered in the real registry; only the fields the
    release check reads, plus a close() that records."""

    def __init__(self, cid, sid="sess-1", idle_for=10_000.0, close_s=0.0):
        self.conversation_id = cid
        self.session_id = sid
        self._resumable = True
        self._lock_waiters = 0
        self._pending_injects = []
        self._turn_lock = asyncio.Lock()
        self._turn_active = False
        self._active_tasks = {}
        self._last_cli_msg_at = time.time() - idle_for
        self._broken = False
        self._retired = False
        self.close_s = close_s
        self.closed = False

    @property
    def is_live(self):
        return not self.closed and not self._broken

    def _retire(self):
        self._retired = True

    async def close(self):
        if self.close_s > 0:
            await asyncio.sleep(self.close_s)
        self.closed = True
        return True


class _FakeClient:
    def __init__(self, hold=None):
        self.hold = hold
        self.exited = 0
        self.queried = []

    async def __aexit__(self, *a):
        if self.hold is not None:
            await self.hold.wait()
        self.exited += 1

    async def query(self, m):
        self.queried.append(m)

    async def get_context_usage(self):
        raise RuntimeError("context usage unavailable on fake transport")


def _real_session(cid, sid="sess-1", idle_for=10_000.0, resumable=True):
    s = cs.ClaudeSDKSession(cid)
    s._client = _FakeClient()
    s._started = True
    s.session_id = sid
    s._resumable = resumable
    s._last_cli_msg_at = time.time() - idle_for
    return s


@pytest.fixture
def reg(monkeypatch):
    monkeypatch.setattr(cs, "_SESSIONS", {})
    monkeypatch.setattr(cs, "_CLOSE_TASKS", set())
    return cs._SESSIONS


async def test_R1_idle_claude_session_is_released(reg):
    s = reg[901] = _Sess(901)
    assert await cs.release_idle_session(901, idle_s=60)
    assert 901 not in reg
    await asyncio.sleep(0.05)
    assert s.closed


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
    assert await cs.release_idle_session(906, idle_s=0)
    await asyncio.sleep(0.05)
    assert s.closed


async def test_absent_session_returns_false(reg):
    assert await cs.release_idle_session(9999) is False


async def test_resumable_guard_blocks_until_completed_turn(reg):
    s = reg[910] = _Sess(910)
    s._resumable = False
    assert await cs.release_idle_session(910) is False
    assert 910 in reg and not s.closed

    # Real ClaudeSDKSession: init sets session_id, error turn leaves _resumable=False,
    # only a normal done completion sets _resumable=True.
    real = cs.ClaudeSDKSession(911)
    assert real._resumable is False
    reg[911] = real
    real._started = True
    real._last_cli_msg_at = time.time() - 10_000
    await real._on_message(SystemMessage(subtype="init", data={"session_id": "init-sid"}))
    assert real.session_id == "init-sid" and real._resumable is False
    assert await cs.release_idle_session(911) is False and 911 in reg

    real._out_q = asyncio.Queue()
    real._begin_turn()
    await real._finish_turn(error="failed before done")
    real._out_q = None
    assert real._resumable is False
    assert await cs.release_idle_session(911) is False and 911 in reg

    class _DoneClient(_FakeClient):
        async def query(self, m):
            await real._on_message(UserMessage(content=m, parent_tool_use_id=None))
            await real._on_message(ResultMessage(
                subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                num_turns=1, session_id="init-sid", result="ok"))

    real._client = _DoneClient()
    events = [ev async for ev in real.stream("go")]
    assert any(ev.get("type") == "done" and ev.get("session_id") == "init-sid" for ev in events)
    assert real._resumable is True
    assert await cs.release_idle_session(911)
    assert 911 not in reg
    await asyncio.sleep(0.05)
    assert real._client is None


async def test_pending_injects_block_release(reg):
    s = reg[912] = _Sess(912)
    s._pending_injects = [{"text": "queued CLI text"}]
    assert await cs.release_idle_session(912) is False
    assert 912 in reg and not s.closed


async def test_lock_waiters_block_release_and_protect_queued_stream(reg):
    s = reg[913] = _Sess(913)
    s._lock_waiters = 1
    assert await cs.release_idle_session(913) is False
    assert 913 in reg and not s.closed

    # Real ClaudeSDKSession.stream() waiting on _turn_lock blocks release.
    class _StreamClient(_FakeClient):
        def __init__(self, sess):
            super().__init__()
            self.sess = sess

        async def query(self, text):
            self.queried.append((text, cs._SESSIONS.get(self.sess.conversation_id) is self.sess))
            await self.sess._on_message(UserMessage(content=text, parent_tool_use_id=None))
            await self.sess._on_message(ResultMessage(
                subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                num_turns=1, session_id="sess-914", result=f"ans:{text}"))

    old = _real_session(914, sid="sess-914", resumable=True)
    client = _StreamClient(old)
    old._client = client
    reg[914] = old
    assert old._lock_waiters == 0

    await old._turn_lock.acquire()
    waiter = asyncio.create_task(_collect_stream(old, "queued"))
    await asyncio.sleep(0)
    assert old._lock_waiters == 1
    rel_task = asyncio.create_task(cs.release_idle_session(914))
    old._turn_lock.release()
    assert await rel_task is False
    assert reg.get(914) is old
    events = await asyncio.wait_for(waiter, 2.0)
    assert any(e.get("content") == "ans:queued" for e in events)
    assert client.queried == [("queued", True)]
    assert old._lock_waiters == 0
    assert await cs.release_idle_session(914)
    await asyncio.sleep(0.05)
    assert old._client is None


async def _collect_stream(sess, text):
    return [ev async for ev in sess.stream(text)]


async def test_evict_happens_before_any_await(reg):
    started = asyncio.Event()
    allow_close = asyncio.Event()

    class _BlockingCloseClient(_FakeClient):
        async def __aexit__(self, *a):
            started.set()
            await allow_close.wait()

    s = _real_session(915, sid="sess-915", resumable=True)
    s._client = _BlockingCloseClient()
    reg[915] = s
    rel_task = asyncio.create_task(cs.release_idle_session(915, idle_s=60))
    await asyncio.wait_for(started.wait(), 2.0)
    assert 915 not in reg
    fresh = cs.get_session(915)
    assert fresh is not s and reg[915] is fresh
    allow_close.set()
    assert await asyncio.wait_for(rel_task, 2.0)
    await asyncio.gather(*list(cs._CLOSE_TASKS), return_exceptions=True)
    assert reg[915] is fresh and not fresh._retired
    assert s._client is None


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
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    await _idle(parent, child)
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert ("claude", child) in calls and not any(k == "other" for k, _ in calls)
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"
    assert "released" in out["text"]


async def test_stop_text_has_no_busy_or_sweep_for_codex_agy_and_already_released(env, reg, monkeypatch):
    monkeypatch.setattr(codex_session, "_SESSIONS", {})
    monkeypatch.setattr(agy_session, "_SESSIONS", {})
    parent = _main(env)
    # 1. Codex helper: plain "is not running" text, no busy/sweep sentence.
    codex_kid = await _start(env, parent, model=CODEX)
    await _idle(parent, codex_kid["chat_id"])
    codex_sess = codex_session.get_session(codex_kid["chat_id"])
    out_codex = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=codex_kid["agent_id"])
    assert out_codex["text"] == f"Sub-agent #{codex_kid['agent_id']} is not running (done)."
    assert codex_session._SESSIONS.get(codex_kid["chat_id"]) is codex_sess

    # 2. agy helper: plain "is not running" text, agy session untouched.
    agy_row = env.db.create_subagent(parent, 1, "agy-kid", "subscription", "agy", "high", subagents.DONE)
    agy_sess = agy_session.get_session(agy_row["child_conv"])
    out_agy = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=agy_row["id"])
    assert out_agy["text"] == f"Sub-agent #{agy_row['id']} is not running (done)."
    assert agy_session._SESSIONS.get(agy_row["child_conv"]) is agy_sess

    # 3. Claude helper: first stop releases; second stop (already released) has no busy/sweep text.
    claude_kid = await _start(env, parent, model=CLAUDE)
    cid = claude_kid["chat_id"]
    await _idle(parent, cid)
    reg[cid] = _Sess(cid)
    first = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=claude_kid["agent_id"])
    assert "CLI session is closing" in first["text"]
    second = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=claude_kid["agent_id"])
    assert second["text"] == f"Sub-agent #{claude_kid['agent_id']} is not running (done)."
    await asyncio.sleep(0.05)


async def test_close_is_not_awaited_by_agent_stop_and_survives_sweep_cancel(env, reg):
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    await _idle(parent, child)
    s = reg[child] = _Sess(child, close_s=1.5)
    t0 = time.monotonic()
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    dt = time.monotonic() - t0
    assert dt < 0.5 and child not in reg
    assert "CLI session is closing" in out["text"]
    assert child not in subagents._RELEASED
    assert isinstance(cs._CLOSE_TASKS, set) and cs._CLOSE_TASKS
    # Cancelling the sweep via subagents.reset() must not cancel the in-flight close.
    subagents.reset()
    await asyncio.sleep(1.7)
    assert s.closed


async def test_R8_queued_input_or_running_row_blocks_release(env, monkeypatch):
    calls = []

    async def _claude(cid, idle_s=0.0):
        calls.append(cid); return True

    monkeypatch.setattr(cs, "release_idle_session", _claude)
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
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
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    await _idle(parent, child)
    monkeypatch.setattr(cs, "live_session_ids", lambda: [parent, child])
    await subagents.sweep_once()
    assert (child, subagents.IDLE_RELEASE_S) in seen
    assert all(cid != parent for cid, _ in seen)


async def test_R10_parent_stop_stops_three_children_concurrently(env, monkeypatch):
    parent = _main(env)
    kids = []
    for _ in range(3):
        st = await _start(env, parent, model=CLAUDE)
        _Runner.scripts[st["chat_id"]] = ["hang"]
        kids.append(st)
    await asyncio.sleep(0.05)
    real = subagents._stop_row

    async def slow_stop(row):
        await asyncio.sleep(1.0)
        await real(row)

    monkeypatch.setattr(subagents, "_stop_row", slow_stop)
    t0 = time.monotonic()
    assert await subagents.stop_children(parent) == 3
    dt = time.monotonic() - t0
    assert dt < 2.0


async def test_stop_children_logs_error_and_continues_siblings(env, monkeypatch):
    parent = _main(env)
    k1 = await _start(env, parent, model=CLAUDE)
    k2 = await _start(env, parent, model=CLAUDE)
    _Runner.scripts[k1["chat_id"]] = ["hang"]
    _Runner.scripts[k2["chat_id"]] = ["hang"]
    await asyncio.sleep(0.05)
    real = subagents._stop_row
    stopped = []

    async def flaky(row):
        if row["id"] == k1["agent_id"]:
            raise RuntimeError("stop failed")
        await real(row)
        stopped.append(row["id"])

    monkeypatch.setattr(subagents, "_stop_row", flaky)
    assert await subagents.stop_children(parent) == 2
    assert stopped == [k2["agent_id"]]


async def test_release_hook_error_does_not_raise_or_change_status(env, monkeypatch):
    async def _boom(_cid, idle_s=0.0):
        raise RuntimeError("release hook failed")

    monkeypatch.setattr(cs, "release_idle_session", _boom)
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    await _idle(parent, started["chat_id"])
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert out["status"] == "done"
    assert env.db.get_subagent(started["agent_id"])["status"] == "done"
    assert out["text"] == f"Sub-agent #{started['agent_id']} is not running (done)."


async def test_released_helper_continues_on_stored_session(env, reg):
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    await _idle(parent, child)
    s = reg[child] = _Sess(child, sid="sess-1")
    out = await _post(env, "/subagents/stop", conversation_id=parent, agent_id=started["agent_id"])
    assert "CLI session is closing" in out["text"]
    assert child not in reg
    await asyncio.sleep(0.05)
    assert s.closed
    await _post(env, "/subagents/message", conversation_id=parent,
                agent_id=started["agent_id"], text="Bir de testleri say.")
    await _idle(parent, child)
    assert _Runner.of(child)[-1] == "Bir de testleri say."
    last = [kw for kw in _Runner.kwargs if kw.get("conversation_id") == child][-1]
    assert last.get("resume_id") == "sess-1"


async def test_one_sweep_task_per_process(env):
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    await _idle(parent, started["chat_id"])
    first_task = subagents._SWEEP_TASK
    assert first_task is not None and not first_task.done()
    for _ in range(5):
        subagents._ensure_sweep()
    assert subagents._SWEEP_TASK is first_task
    subagents.reset()
    await asyncio.sleep(0)
    assert first_task.done() and subagents._SWEEP_TASK is None


async def test_sweep_survives_exception_in_one_pass(env, monkeypatch):
    calls = []

    async def flaky_sweep():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("transient sweep error")

    monkeypatch.setattr(subagents, "SWEEP_S", 0.01)
    monkeypatch.setattr(subagents, "sweep_once", flaky_sweep)
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    await _idle(parent, started["chat_id"])
    await _until(lambda: len(calls) >= 3, timeout=3.0)
    subagents.reset()
    await asyncio.sleep(0)


async def test_sweep_task_runs_periodically_and_cancels_on_reset(env, monkeypatch):
    seen = []

    async def _claude(cid, idle_s=0.0):
        seen.append((cid, idle_s))
        return True

    monkeypatch.setattr(subagents, "SWEEP_S", 0.02)
    monkeypatch.setattr(cs, "release_idle_session", _claude)
    parent = _main(env)
    started = await _start(env, parent, model=CLAUDE)
    child = started["chat_id"]
    monkeypatch.setattr(cs, "live_session_ids", lambda: [child])
    await _idle(parent, child)
    task = subagents._SWEEP_TASK
    assert task is not None and not task.done()
    await _until(lambda: (child, subagents.IDLE_RELEASE_S) in seen, timeout=2.0)
    subagents.reset()
    await asyncio.sleep(0)
    assert task.cancelled() or task.done()


async def test_close_all_sessions_waits_for_in_flight_release_close(reg):
    hold = asyncio.Event()
    s = _real_session(920, sid="sess-920", resumable=True)
    client = _FakeClient(hold=hold)
    s._client = client
    reg[920] = s
    assert await cs.release_idle_session(920)
    await asyncio.sleep(0.05)
    asyncio.get_running_loop().call_later(0.2, hold.set)
    await asyncio.wait_for(cs.close_all_sessions(), timeout=5.0)
    assert [t for t in cs._CLOSE_TASKS if not t.done()] == []
    assert client.exited == 1


async def test_lock_waiters_returns_to_zero_on_busy_timeout_and_cancels(reg):
    s = _real_session(921, sid="sess-921", resumable=True)
    reg[921] = s
    await s._turn_lock.acquire()

    # 1. lock_timeout=0 busy raise
    with pytest.raises(cs.SessionBusyError):
        await _collect_stream_kw(s, "x", lock_timeout=0)
    assert s._lock_waiters == 0

    # 2 & 3. lock_timeout timeout and cancel while waiting
    t_timeout = asyncio.create_task(_collect_stream_kw(s, "x", lock_timeout=0.2))
    t_cancel = asyncio.create_task(_collect_stream_kw(s, "x", lock_timeout=30))
    await asyncio.sleep(0.05)
    assert s._lock_waiters == 2
    t_cancel.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_cancel
    with pytest.raises(cs.SessionBusyError):
        await t_timeout
    assert s._lock_waiters == 0

    # 4. cancel right after the lock is released, before the waiter wakes
    t_race = asyncio.create_task(_collect_stream_kw(s, "x", lock_timeout=30))
    await asyncio.sleep(0.02)
    assert s._lock_waiters == 1
    s._turn_lock.release()
    t_race.cancel()
    await asyncio.sleep(0.05)
    assert s._lock_waiters == 0
    assert not s._turn_lock.locked()


async def _collect_stream_kw(sess, text, **kw):
    return [ev async for ev in sess.stream(text, **kw)]


async def test_idle_release_is_five_minutes():
    assert subagents.IDLE_RELEASE_S == 300


async def test_list_marks_released_helper_and_clears_on_turn_start(env, monkeypatch):
    parent = _main(env)

    async def _yes(cid, idle_s=0.0):
        return True

    monkeypatch.setattr(cs, "release_idle_session", _yes)
    released_kid = await _start(env, parent, model=CLAUDE)
    await _idle(parent, released_kid["chat_id"])
    before = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released" not in before["text"]

    await _post(env, "/subagents/stop", conversation_id=parent, agent_id=released_kid["agent_id"])
    after_stop = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "done - released; agent_message continues it" in after_stop["text"]

    subagents.note_turn_start(released_kid["chat_id"])
    after_start = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released" not in after_start["text"]

    async def _no(cid, idle_s=0.0):
        return False

    monkeypatch.setattr(cs, "release_idle_session", _no)
    kept_kid = await _start(env, parent, model=CLAUDE)
    await _idle(parent, kept_kid["chat_id"])
    await _post(env, "/subagents/stop", conversation_id=parent, agent_id=kept_kid["agent_id"])
    after_no = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released" not in after_no["text"]


async def _release_claude_helper(env, monkeypatch):
    async def _yes(cid, idle_s=0.0):
        return True

    monkeypatch.setattr(cs, "release_idle_session", _yes)
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    await _idle(parent, kid["chat_id"])
    await _post(env, "/subagents/stop", conversation_id=parent, agent_id=kid["agent_id"])
    return parent, kid


async def test_direct_user_turn_on_released_helper_clears_released_mark(env, monkeypatch):
    parent, kid = await _release_claude_helper(env, monkeypatch)
    before = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released; agent_message continues it" in before["text"]

    cid = kid["chat_id"]
    _Runner.scripts[cid] = ["hold", ("response", {"content": "x"}), ("done", {})]
    t = asyncio.create_task(_http_turn(env, cid, "hello directly"))
    try:
        await _until(lambda: any("hello directly" in m for m in _Runner.of(cid)))
        during = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
        assert turn_runner.busy(cid)
        assert "released" not in during["text"], during["text"]
    finally:
        _Runner.holds.setdefault(cid, asyncio.Event()).set()
        await t


async def test_forget_progress_removes_released_mark(env, monkeypatch):
    parent, kid = await _release_claude_helper(env, monkeypatch)
    cid = kid["chat_id"]
    before = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released; agent_message continues it" in before["text"]

    subagents.forget_progress(cid)
    after = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert "released" not in after["text"]
    assert cid not in subagents._RELEASED


async def test_reset_removes_released_mark(env, monkeypatch):
    _, kid = await _release_claude_helper(env, monkeypatch)
    cid = kid["chat_id"]
    assert cid in subagents._RELEASED

    subagents.reset()
    assert cid not in subagents._RELEASED


async def test_running_row_never_shows_released_mark(env):
    parent = _main(env)
    kid = await _start(env, parent, model=CLAUDE)
    cid = kid["chat_id"]
    await _idle(parent, cid)

    _Runner.scripts[cid] = ["hold", ("response", {"content": "x"}), ("done", {})]
    await _post(env, "/subagents/message", conversation_id=parent, agent_id=kid["agent_id"], text="keep running")
    try:
        await _until(lambda: env.db.get_subagent(kid["agent_id"])["status"] == subagents.RUNNING
                     and cid in _Runner.holds)
        with subagents._LOCK:
            subagents._RELEASED.add(cid)
        listed = await _ep(env.srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
        assert subagents.RUNNING in listed["text"]
        assert "released" not in listed["text"]
    finally:
        _Runner.holds.setdefault(cid, asyncio.Event()).set()
        await _idle(parent, cid)
