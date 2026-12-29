"""Turn delivery across transport, session and window boundaries. Scripted providers only."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentic import turn_events, turn_input, turn_replies
from agentic.agent_runner import AgentEvent
from providers import agy_session
from remote.chats import recent_messages
from tests.test_claude_midturn_inject import _assistant, _result, _session
from tests.test_codex_session_caps import live_session
from tests.test_queue_consumed_event import hold, post, release
from tests.test_subagents import (DONE, _Runner, _ep, _http_turn, _idle, _main, _rows, _until,
                                  env, network_guard)  # noqa: F401


@pytest.fixture(autouse=True)
def scripted(monkeypatch):
    monkeypatch.setattr("unity_ai_mcp.unity_mcp_manager.unity_mcp_manager.is_running", lambda: False)
    monkeypatch.setattr("agentic.chat_titles.after_reply", lambda *a, **kw: None)


def enqueue(db, cid, text):
    return db.enqueue_request(cid, dict(message=text, client_id=text, user_id=1), lambda: None)[0]


def test_phone_excludes_all_drafts_before_ordering_and_limit(env):
    db, cid = env.db, _main(env)
    db.add_message(cid, "user", "first")
    delayed = enqueue(db, cid, "second")
    db.add_message(cid, "assistant", "answer")
    db.claim_turn_inputs(cid, opening=True)
    handed = enqueue(db, cid, "handed")
    enqueue(db, cid, "claimed")
    db.claim_turn_inputs(cid, boundary=lambda _: True)
    db.input_state(cid, [handed], "handed")
    enqueue(db, cid, "waiting")
    assert db.get_conversation_messages(cid)[2]["id"] == delayed
    assert [m["text"] for m in recent_messages(db, cid, 2)] == ["answer", "second"]
    assert len(db.pending_turn_input_ids(cid)) == 3


async def test_confirmed_block_survives_close_before_next_text(env, monkeypatch):
    cid = _main(env)
    mid = enqueue(env.db, cid, "injected")
    changes = []
    monkeypatch.setattr(turn_input, "_publish", lambda c, frame: changes.append(frame["type"]))

    async def events():
        yield AgentEvent("text", {"content": "prefix"})
        yield AgentEvent("tool_result", {})

    stream = turn_input.with_boundaries(cid, events())
    await anext(stream)
    turn_input.mcp_guide(cid, SimpleNamespace(), "guide")
    offer = (await turn_input.attach(cid))["offer"]
    assert turn_input.confirm(cid, offer)
    assert (await anext(stream)).type == "tool_result"
    changes.clear()
    await stream.aclose()
    assert not env.db.pending_turn_input_ids(cid)
    assert _rows(env.db, cid) == [("assistant", "prefix"), ("user", "injected")]
    assert changes == ["queue_changed"]
    assert turn_replies.get(cid, mid)["status"] == "stopped"


@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_close_recovers_user_item_unread_in_provider_queue(env, provider):
    cid = _main(env)
    if provider == "claude":
        session = _session(cid)
    else:
        session, _ = live_session({"turn/start": {"result": {"turn": {"id": "t"}}}})
        session.conversation_id = cid
    stream = session.stream("first")
    first = asyncio.create_task(anext(stream))
    await _until(lambda: session._out_q is not None)
    session._out_q.put_nowait({"type": "status"})
    assert (await first)["type"] == "status"
    enqueue(env.db, cid, "sent")
    if provider == "claude":
        assert await session.deliver_waiting()
        await session._on_user_echo("sent", session._pending_injects[0]["uuid"])
    else:
        await session._deliver_waiting("t")
        await session._emit_user_injected("sent")
    assert session._out_q.qsize() == 1
    await stream.aclose()
    assert not env.db.pending_turn_input_ids(cid)
    assert _rows(env.db, cid) == [("user", "sent")]


async def test_claude_echo_after_hook_cancellation_answers_original_row(env, monkeypatch):
    session = _session(_main(env))
    cid = session.conversation_id
    await session._on_message(_assistant("before"))
    mid = enqueue(env.db, cid, "follow")
    entered, finish = asyncio.Event(), asyncio.Event()

    async def delayed_query(text, message_id, priority):
        entered.set()
        await finish.wait()

    monkeypatch.setattr(session, "_query_with_id", delayed_query)
    hook = asyncio.create_task(session.deliver_waiting())
    await asyncio.wait_for(entered.wait(), 1)
    message_id = session._pending_injects[0]["uuid"]
    hook.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hook
    finish.set()
    await session._on_user_echo("follow", message_id)
    await session._on_message(_assistant("answer"))
    await session._on_message(_result("answer"))
    assert not env.db.pending_turn_input_ids(cid)
    assert _rows(env.db, cid) == [("assistant", "before"), ("user", "follow"), ("assistant", "answer")]
    assert turn_replies.get(cid, mid)["assistant_row_id"] == env.db.last_message_id(cid)


@pytest.mark.parametrize("success", [True, False])
async def test_cancelled_caller_does_not_retract_inflight_write(env, success):
    cid = _main(env)
    owner = await hold(env, cid)
    mid = enqueue(env.db, cid, "follow")
    entered, finish = asyncio.Event(), asyncio.Event()

    async def send(texts, frame):
        entered.set()
        await finish.wait()
        return success

    task = asyncio.create_task(turn_input.hand_over(cid, send))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert env.db.withdraw_inputs(cid, mid)[0] == "claimed"
    finish.set()
    async with asyncio.timeout(1):
        async with turn_input._locks[cid]:
            assert env.db.withdraw_inputs(cid, mid)[0] == ("claimed" if success else "withdrawn")
    await release(cid, owner)
    assert _Runner.of(cid) == ["first"]


@pytest.mark.parametrize("terminal,status", [(DONE, "done"), (("error", {"message": "failed"}), "error"),
                                             (("done", {"stop_reason": "cancelled"}), "stopped")])
async def test_mcp_messages_share_the_turn_reply(env, terminal, status):
    cid = _main(env)
    _Runner.scripts[cid] = [("text", {"content": "before"}), "hold", ("text", {"content": "answer"}), terminal]
    task = asyncio.create_task(_http_turn(env, cid, "first"))
    await _until(lambda: cid in _Runner.holds)
    ids = [enqueue(env.db, cid, msg) for msg in ("one", "two")]
    turn_input.mcp_guide(cid, SimpleNamespace(), "guide")
    assert turn_input.confirm(cid, (await turn_input.attach(cid))["offer"])
    await release(cid, task)
    rows = env.db.get_conversation_messages(cid)
    assert [r["content"] for r in rows] == ["first", "before", "one", "two", "answer"]
    for mid in ids:
        assert turn_replies.get(cid, mid) == {
            "state": "ended", "assistant_row_id": rows[-1]["id"], "status": status}


@pytest.mark.parametrize("background", [True, False])
@pytest.mark.parametrize("now", [True, False])
async def test_api_cut_ends_blocked_read_and_keeps_partial_answer(env, background, now):
    cid = _main(env)
    env.db.save_api_key(1, "anthropic", "scripted")
    env.db.set_conversation_model(cid, "anthropic", "claude-sonnet-5")
    _Runner.scripts[cid] = [("text", {"content": "partial"}), "hold", ("response", {"content": "late"}), DONE]
    if background:
        await post(env, cid, "a", "first")
    else:
        task = asyncio.create_task(_http_turn(env, cid, "first"))
    await _until(lambda: cid in _Runner.holds)
    _Runner.scripts[cid] = None
    if now:
        await post(env, cid, "b", "next", when="now")
    else:
        stop = _ep(env.router, "/chat-stop/{conversation_id}", "POST")
        assert (await stop(cid, ""))["status"] == "ok"
    await _idle(cid, timeout=2)
    if not background:
        frames = [json.loads(f.removeprefix("data: ")) for f in await task]
        assert [f["stop_reason"] for f in frames if f["type"] == "done"] == ["cancelled"]
    ends = [e for e in turn_events.since(cid)["events"] if e["kind"] == "turn_end"]
    assert [e["status"] for e in ends] == (["stopped", "done"] if now else ["stopped"])
    assert _rows(env.db, cid)[:2] == [("user", "first"), ("assistant", "partial")]
    assert _Runner.of(cid) == (["first", "next"] if now else ["first"])


async def test_no_session_to_interrupt_keeps_actual_terminal(env):
    cid = _main(env)
    task = await hold(env, cid)
    await post(env, cid, "b", "next", when="now")
    await release(cid, task)
    ends = [e for e in turn_events.since(cid)["events"] if e["kind"] == "turn_end"]
    assert [e["status"] for e in ends] == ["done", "done"]


@pytest.mark.parametrize("provider", ["claude", "codex", "cursor", "copilot", "opencode"])
def test_discarded_command_session_does_not_export_resume_id(monkeypatch, provider):
    from tests.test_guide_once_per_session import _claude_runner, _claude_turn, _codex_runner
    from tests.test_side_turn_order import _oneshot_prompts

    history = "USER: earlier"
    plan = [[{"type": "done", "session_id": "command-id"}]]
    if provider == "claude":
        runner, _, prompts = _claude_runner(monkeypatch, 773, plan)
        runner.context = history
        done = _claude_turn(runner, "/context")[-1]
        assert prompts == ["/context"]
        runner, session, prompts = _claude_runner(monkeypatch, 773, [])
        runner.context, runner.resume_id = history, done.resume_id
        _claude_turn(runner, "ordinary")
        session.session_id = "new"
        _claude_turn(runner, "later")
    elif provider == "codex":
        turn, _ = _codex_runner(monkeypatch, 773, plan)
        turn.runner.context = history
        done = turn("/context")[-1]
        turn, prompts = _codex_runner(monkeypatch, 773, [])
        turn.runner.context = history
        turn("ordinary")
        turn("later")
    else:
        events = []
        _oneshot_prompts(f"{provider}-auto", provider, ["/context"], context=history, events=events)
        done = events[0][-1]
        prompts = _oneshot_prompts(f"{provider}-auto", provider, ["ordinary", "later"], context=history)
    assert done.type == "done" and done.resume_id is None
    assert [p.count(history) for p in prompts] == [1, 0]


async def test_agy_command_debt_survives_stop():
    from tests.test_agy_stream_session import TestAgyStreamSession
    harness = TestAgyStreamSession()
    await harness.asyncSetUp()
    try:
        runner = harness.runner()
        done = [e async for e in runner._run_agy_session("/context")][-1]
        assert done.type == "done" and done.resume_id is None
        assert not agy_session._RESUME_IDS
        await agy_session.close_session(11)
        runner = harness.runner(resume_id=done.resume_id)
        for text in ("ordinary", "later"):
            assert [e async for e in runner._run_agy_session(text)][-1].type == "done"
        assert [harness.sent(i, process=1).count(runner.context) for i in (0, 1)] == [1, 0]
    finally:
        await harness.asyncTearDown()
