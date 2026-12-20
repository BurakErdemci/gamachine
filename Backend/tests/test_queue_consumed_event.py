"""Provider handoff, drop and reconnect with in-process transports only."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from claude_agent_sdk import UserMessage

from agentic import agent_runner as ar
from agentic.agent_runner import AgentEvent
from providers import agy_session, claude_sdk_session as claude, cli_base
from routes import conversation_routes as routes
from tests.test_api_loop_core import Client, STREAMS, responses_stream
from tests.test_agy_stream_session import FakeProcess
from tests.test_claude_midturn_inject import (
    H, _assistant, _echo, _open_stream, _result, _session, client, db,  # noqa: F401
)
from tests.test_codex_session_caps import drain, live_session, running_turn


def receipt(log, key="first", cid=7):
    return cli_base.QueueReceipt(cid, key, "attempt-" + key,
                                lambda conv, frame: log.append((conv, frame)))


def frame(key="first", consumed=True):
    return {"type": "queued_consumed" if consumed else "queued_returned",
            "queue_id": key, "client_id": "attempt-" + key}


async def test_agy_exit_after_drain_without_input_step_does_not_consume(monkeypatch):
    monkeypatch.setattr(agy_session, "workspace_state", lambda path: None)
    session = agy_session.AgyStreamSession(7)
    process = FakeProcess(turns=[[{"event": "init"}]], crash=True)
    session._active_process = process
    session._start = AsyncMock(return_value="")
    log = []
    token = cli_base.queued_turn.set(receipt(log))
    try:
        events = [event async for event in session.stream("queued")]
    finally:
        cli_base.queued_turn.reset(token)
    assert process.stdin.lines and process.returncode == 27
    assert any(event["type"] == "error" for event in events)
    assert log == []


async def test_claude_replayed_uuid_handles_rewrites_out_of_order_and_an_unread_duplicate():
    session = _session(7)
    task, events = await _open_stream(session)
    log = []
    try:
        for key in ("first", "second"):
            assert await session.inject("same", "attempt-" + key, receipt(log, key))
        envelopes = [await anext(it) for it in session._client.queries[1:]]
        assert envelopes[0]["uuid"] != envelopes[1]["uuid"]
        await session._on_message(_echo("first"))
        await session._on_message(_assistant("answer to original"))
        await session._on_message(UserMessage(content="same", uuid="unrelated"))
        assert not log
        replay = UserMessage(content="rewritten", uuid=envelopes[1]["uuid"])
        await session._on_message(replay)
        await session._on_message(replay)
        assert log == [(7, frame("second"))]
        await session._on_message(_result())
        await session._on_message(_result())
        await asyncio.wait_for(task, 2)
        assert log == [(7, frame("second")), (7, frame(consumed=False))]
        assert [e for e in events if e["type"].startswith("queued_")] == [e for _, e in log]
        assert not any(e["type"] == "user_injected_dropped" for e in events)
        assert [e["text"] for e in events if e["type"] == "user_injected"] == ["same"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_claude_queued_opening_needs_its_own_uuid_even_for_a_rewritten_echo():
    log = []
    session = _session(7)
    token = cli_base.queued_turn.set(receipt(log))
    try:
        task, _ = await _open_stream(session)
    finally:
        cli_base.queued_turn.reset(token)
    try:
        envelope = await anext(session._client.queries[0])
        assert not log
        await session._on_message(UserMessage(content="edited", uuid=envelope["uuid"]))
        assert log == [(7, frame())]
        await session._on_message(_result())
        await asyncio.wait_for(task, 2)
        assert len(log) == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_previous_claude_result_cannot_return_the_next_opening():
    session = _session(7)
    log = []
    token = cli_base.queued_turn.set(receipt(log))
    try:
        task, events = await _open_stream(session, "next")
    finally:
        cli_base.queued_turn.reset(token)
    try:
        envelope = await anext(session._client.queries[0])
        await session._on_message(_result("previous answer"))
        assert not log and session._turn_active and session._absorbed_result_at > 0
        await session._on_message(UserMessage(content="next", uuid=envelope["uuid"]))
        await session._on_message(_result("new answer"))
        await asyncio.wait_for(task, 2)
        assert log == [(7, frame())]
        assert not any("previous answer" in str(event) for event in events)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_claude_busy_handoff_failure_leaves_the_attempt_for_the_runner_retry():
    session = _session(7)
    session._turn_active = True
    log = []
    attempt = receipt(log)
    token = cli_base.queued_turn.set(attempt)
    try:
        query = session._client.query
        session._client.query = AsyncMock(side_effect=RuntimeError("busy"))
        assert not await session.hand_to_running_turn("next")
        assert not log and not attempt.deferred
        session._client.query = query
        session._turn_active = False
        task, _ = await _open_stream(session, "next")
    finally:
        cli_base.queued_turn.reset(token)
    try:
        envelope = await anext(session._client.queries[0])
        await session._on_message(UserMessage(content="next", uuid=envelope["uuid"]))
        await session._on_message(_result())
        await asyncio.wait_for(task, 2)
        assert log == [(7, frame())]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("echo", [True, False])
async def test_timed_out_steer_waits_for_echo_without_signalling_refusal(echo):
    session, _ = live_session()
    running_turn(session)
    log = []
    session._request = AsyncMock(side_effect=asyncio.TimeoutError())
    assert await session.steer("queued", "attempt-first", receipt(log))
    assert not log
    if echo:
        await session._emit_user_injected("attempt-first")
    await session._emit_terminal({"type": "done"})
    assert not session._steer_pending
    assert log == ([(7, frame())] if echo else [])


@pytest.mark.parametrize("outcome", ["ack", "echo-first", "refused", "closed"])
async def test_codex_steer_has_one_outcome_even_when_notifications_race(outcome):
    session, _ = live_session()
    running_turn(session)
    log = []

    async def request(method, params, **kwargs):
        assert method == "turn/steer" and params["clientUserMessageId"] == "attempt-first"
        assert not log
        if outcome == "echo-first":
            await session._emit_user_injected(params["clientUserMessageId"])
            assert log == [(7, frame())]
        if outcome == "closed":
            await session.close()
        return {"error": {"code": -1}} if outcome == "refused" else {"result": {}}

    session._request = request
    result = await session.steer("hello", "attempt-first", receipt(log))
    await session._emit_user_injected("attempt-first")
    accepted = outcome in ("ack", "echo-first")
    assert result is accepted
    assert log == [(7, frame(consumed=accepted))]
    events = drain(session._out_q)
    assert [e for e in events if e["type"].startswith("queued_")] == [log[0][1]]
    assert sum(e["type"] == "user_injected" for e in events) == int(accepted)


def replay(client, cid):
    response = client.get(f"/conversations/{cid}/turn-events?queue_only=true", headers=H)
    assert response.status_code == 200
    return response.json()["queue_events"]


def test_paired_browser_wake_stream_passes_queue_decisions_but_not_desktop_commands():
    from remote import ui_dispatch

    for event in (frame(), frame(consumed=False), {"type": "remote_message"}):
        data = {**event, "conversation_id": 7}
        output = ui_dispatch._SseFilter().feed(f"data: {json.dumps(data)}\n\n".encode())
        if event["type"] == "remote_message":
            assert not output
        else:
            assert json.loads(output[6:]) == data


async def test_wake_receipt_is_owner_scoped_and_does_not_repeat_the_message(db, monkeypatch):
    from remote import desktop_channel

    mine = db.create_conversation(1, "mine")
    other = db.create_conversation(2, "other")
    router = routes.create_conversation_router(db, {})
    endpoints = {r.path: r.endpoint for r in router.routes}
    connected = asyncio.Event()
    original = desktop_channel.next_frame

    async def waiting(*args):
        connected.set()
        return await original(*args)

    monkeypatch.setattr(desktop_channel, "next_frame", waiting)
    monkeypatch.setattr(claude, "peek_session", lambda _: None)
    response = await endpoints["/wake-stream-all"]("", None, "")
    stream = response.body_iterator
    task = asyncio.create_task(anext(stream))
    try:
        await asyncio.wait_for(connected.wait(), 2)
        desktop_channel.CHANNEL.publish({**frame("other"), "conversation_id": other})
        body = routes.ChatInjectRequest(message="private", client_id="attempt-first", queue_id="first")
        await endpoints["/chat-inject/{conversation_id}"](mine, body, "")
        received = await asyncio.wait_for(task, 2)
        assert json.loads(received[6:]) == {**frame(consumed=False), "conversation_id": mine}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await stream.aclose()


async def test_abandoned_opening_with_attachment_returns_instead_of_carrying_only_text(db, monkeypatch):
    cid = db.create_conversation(1, "mine")
    db.save_ai_config(1, "subscription", "cursor-auto", "")
    delivered = []

    class Runner:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            delivered.append(message)
            cli_base.accept_queued_turn(cid)
            yield AgentEvent("done", {"stop_reason": "complete"})

    monkeypatch.setattr(routes, "AgentRunner", Runner)
    endpoints = {r.name: r.endpoint for r in routes.create_conversation_router(db, {}).routes}
    request = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="read file",
                                       files=[{"name": "queued.txt", "data": "data:text/plain;base64,ZmlsZQ=="}],
                                       queue_id="first", client_id="attempt-first")
    response = await endpoints["chat_stream"](request, "", None)
    response._turn.on_abandon()
    assert not db.pending_turn_input_ids(cid)
    following = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="follow-up")
    response = await endpoints["chat_stream"](following, "", None)
    async for _ in response.body_iterator:
        pass
    assert delivered == ["follow-up"]
    assert (await endpoints["get_turn_events"](cid, 0, True, ""))["queue_events"] == [frame(consumed=False)]


async def test_withdraw_returns_the_attempt_then_deletion_clears_its_history(db, monkeypatch):
    from agentic import shell_jobs
    from providers import codex_session, oneshot_cli

    cid = db.create_conversation(1, "withdraw")
    endpoints = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    request = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="withdraw me",
                                       queue_id="first", client_id="attempt-first")
    response = await endpoints["chat_stream"](request, "", None)
    response._turn.on_abandon()
    row, = db.pending_turn_input_ids(cid)
    assert (await endpoints["withdraw_turn_input"](cid, row, ""))["queue"] == []
    assert await endpoints["get_turn_events"](cid, 0, True, "") == {
        "queue_events": [frame(consumed=False)], "queue_pending": []}
    for provider in (claude, codex_session, agy_session):
        monkeypatch.setattr(provider, "close_session", AsyncMock())
    monkeypatch.setattr(oneshot_cli, "close_conversation_sessions", AsyncMock())
    monkeypatch.setattr(shell_jobs, "stop_conversation", lambda _: None)
    # Simulate immediate ID reuse so the ownership check cannot mask a leak.
    monkeypatch.setattr(db, "delete_conversation_family_and_sides", lambda key: ([key], []))
    await endpoints["delete_conversation"](cid, "")
    assert await endpoints["get_turn_events"](cid, 0, True, "") == {"queue_events": [], "queue_pending": []}


async def test_router_and_ordinary_history_do_not_open_queue_storage(db, monkeypatch):
    cid = db.create_conversation(1, "ordinary")
    db.add_message(cid, "user", "ordinary message")
    storage = Mock()
    storage.connect.side_effect = AssertionError("unexpected queue database access")
    monkeypatch.setattr(routes, "sqlite3", storage)
    endpoints = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    assert await endpoints["get_messages"](cid, "") == db.get_conversation_messages(cid)
    await endpoints["get_turn_events"](cid, 0, False, "")
    storage.connect.assert_not_called()


async def test_restart_hides_a_returned_draft_before_replay(db):
    cid = db.create_conversation(1, "draft after restart")
    endpoints = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    request = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="still a draft",
                                       queue_id="first", client_id="attempt-first", editor_code="code")
    response = await endpoints["chat_stream"](request, "", None)
    response._turn.on_abandon()
    assert not db.pending_turn_input_ids(cid)
    fresh = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    assert await fresh["get_messages"](cid, "") == []
    retry = await fresh["chat_stream"](request.model_copy(update={"client_id": "retry"}), "", None)
    retry._turn.on_abandon()
    assert [m["content"] for m in db.get_conversation_messages(cid)] == ["still a draft"]


async def test_restart_before_withdrawal_returns_the_parked_attempt(db):
    cid = db.create_conversation(1, "withdraw after restart")
    endpoints = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    request = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="withdraw me",
                                       queue_id="first", client_id="attempt-first")
    response = await endpoints["chat_stream"](request, "", None)
    response._turn.on_abandon()
    row, = db.pending_turn_input_ids(cid)
    fresh = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    await fresh["withdraw_turn_input"](cid, row, "")
    assert await fresh["get_turn_events"](cid, 0, True, "") == {
        "queue_events": [frame(consumed=False)], "queue_pending": []}


@pytest.mark.parametrize("replay_first", [True, False])
async def test_router_restart_recovers_parked_attempt_without_duplicating_prompt(db, monkeypatch, replay_first):
    from database import DatabaseManager

    cid = db.create_conversation(1, "restart")
    db.save_ai_config(1, "subscription", "cursor-auto", "")
    delivered = []

    class Runner:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            delivered.append(message)
            cli_base.accept_queued_turn(cid)
            yield AgentEvent("done", {"stop_reason": "complete"})

    monkeypatch.setattr(routes, "AgentRunner", Runner)
    endpoints = {r.name: r.endpoint for r in routes.create_conversation_router(db).routes}
    request = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="unique prompt",
                                       queue_id="first", client_id="attempt-first")
    response = await endpoints["chat_stream"](request, "", None)
    response._turn.on_abandon()
    assert db.pending_turn_input_ids(cid) and not delivered
    fresh = routes.create_conversation_router(DatabaseManager(db.db_path))
    endpoints = {r.name: r.endpoint for r in fresh.routes}
    if replay_first:
        assert (await endpoints["get_turn_events"](cid, 0, True, ""))["queue_pending"] == ["attempt-first"]
    following = routes.StreamChatRequest(conversation_id=cid, user_id=1, message="continue")
    response = await endpoints["chat_stream"](following, "", None)
    async for _ in response.body_iterator:
        pass
    assert delivered == ["continue\n\nunique prompt"]
    assert await endpoints["get_turn_events"](cid, 0, True, "") == {
        "queue_events": [frame()], "queue_pending": []}
    assert not db.pending_turn_input_ids(cid)
    assert [m["content"] for m in await endpoints["get_messages"](cid, "") if m["role"] == "user"] == [
        "unique prompt", "continue"]


async def test_disconnected_waiting_inputs_keep_ids_when_carried_by_one_turn(db, monkeypatch):
    cid = db.create_conversation(1, "mine")
    db.save_ai_config(1, "subscription", "cursor-auto", "")
    delivered = []

    class Runner:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            delivered.append(message)
            cli_base.accept_queued_turn(cid)
            yield AgentEvent("done", {"stop_reason": "complete"})

    monkeypatch.setattr(routes, "AgentRunner", Runner)
    router = routes.create_conversation_router(db, {})
    send = next(r.endpoint for r in router.routes if r.path == "/chat-stream")
    for key in ("first", "second"):
        request = routes.StreamChatRequest(conversation_id=cid, user_id=1, message=key,
                                           queue_id=key, client_id="attempt-" + key)
        response = await send(request, "", None)
        response._turn.on_abandon()
    current = await send(routes.StreamChatRequest(conversation_id=cid, user_id=1, message="third"), "", None)
    events = [json.loads(line[6:]) async for line in current.body_iterator if line.startswith("data: ")]
    assert len(delivered) == 1 and all(s in delivered[0] for s in ("first", "second", "third"))
    assert [e["queue_id"] for e in events if e["type"] == "queued_consumed"] == ["first", "second"]


def test_route_records_only_provider_decisions_and_checks_replay_ownership(db, client, monkeypatch):
    cid = db.create_conversation(1, "mine")
    other = db.create_conversation(2, "other")
    db.save_ai_config(1, "subscription", "claude-opus-5", "")
    session = _session(cid)
    session._turn_active = True
    session._out_q = asyncio.Queue()
    monkeypatch.setattr(claude, "peek_session", lambda conv: session)

    class OriginalAnswer:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            yield AgentEvent("tool_result", {"tool": "Read", "success": True})
            yield AgentEvent("response", {"content": "original answer"})
            yield AgentEvent("done", {"stop_reason": "complete"})

    monkeypatch.setattr(routes, "AgentRunner", OriginalAnswer)
    for key in ("first", "second"):
        res = client.post(f"/chat-inject/{cid}", headers=H,
                          json={"message": "queued", "queue_id": key, "client_id": "attempt-" + key})
        assert res.json()["status"] == "injected"
    result = client.post("/chat-stream", headers=H,
                         json={"conversation_id": cid, "user_id": 1, "message": "original"})
    assert "original answer" in result.text and "queued_consumed" not in result.text
    assert not replay(client, cid)
    pending = client.get(f"/conversations/{cid}/turn-events?queue_only=true", headers=H).json()
    assert sorted(pending["queue_pending"]) == ["attempt-first", "attempt-second"]
    assert all(row["content"] != "queued" for row in db.get_conversation_messages(cid))

    async def settle():
        envelope = await anext(session._client.queries[1])
        await session._on_message(UserMessage(content="changed", uuid=envelope["uuid"]))
        await session._drop_pending_injects()

    asyncio.run(settle())
    assert client.get(f"/conversations/{cid}/turn-events?queue_only=true", headers=H).json()["queue_pending"] == []
    assert replay(client, cid) == [frame("second"), frame(consumed=False)]
    assert replay(client, cid) == [frame("second"), frame(consumed=False)]
    assert client.get(f"/conversations/{other}/turn-events?queue_only=true", headers=H).status_code == 403


def test_refused_opening_is_a_single_draft_outside_provider_history(db, client, monkeypatch):
    cid = db.create_conversation(1, "retry")
    db.save_ai_config(1, "openai", "gpt-5", "")
    seen = []

    class Runner:
        def __init__(self, **kwargs):
            self.history = (kwargs["context"], kwargs["api_history"])

        async def run(self, message):
            seen.append((message, self.history))
            if message == "unrelated":
                yield AgentEvent("done", {"stop_reason": "complete"})
            else:
                yield AgentEvent("error", {"message": "refused"})

    monkeypatch.setattr(routes, "AgentRunner", Runner)
    request = {"conversation_id": cid, "user_id": 1, "message": "private draft", "queue_id": "first"}
    for attempt in ("one", "two"):
        client.post("/chat-stream", headers=H, json={**request, "client_id": attempt})
    assert [event["type"] for event in replay(client, cid)] == ["queued_returned"] * 2
    assert [m["content"] for m in db.get_conversation_messages(cid) if m["role"] == "user"] == ["private draft"]
    assert not client.get(f"/conversations/{cid}/messages", headers=H).json()
    client.post("/chat-stream", headers=H, json={"conversation_id": cid, "user_id": 1, "message": "unrelated"})
    assert [message for message, _ in seen] == ["private draft", "private draft", "unrelated"]
    assert all("private draft" not in repr(history) for _, history in seen)


def test_live_retry_of_returned_opening_spends_the_draft_once(db, client, monkeypatch):
    cid = db.create_conversation(1, "retry")
    db.save_ai_config(1, "subscription", "claude-opus-5", "")

    class Refusal:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            yield AgentEvent("error", {"message": "refused"})

    class Session:
        async def inject(self, text, attempt, receipt):
            receipt.settle(True)
            db.add_message(cid, "user", text)
            return True

    monkeypatch.setattr(routes, "AgentRunner", Refusal)
    request = {"conversation_id": cid, "user_id": 1, "message": "same", "queue_id": "first"}
    client.post("/chat-stream", headers=H, json={**request, "client_id": "opening"})
    assert replay(client, cid)[0]["type"] == "queued_returned"
    monkeypatch.setattr(claude, "peek_session", lambda _: Session())
    retry = {"queue_id": "first", "client_id": "live", "message": "same"}
    assert client.post(f"/chat-inject/{cid}", headers=H, json=retry).json()["status"] == "injected"
    assert client.post(f"/chat-inject/{cid}", headers=H, json=retry).status_code == 409
    assert client.post("/chat-stream", headers=H, json={**request, "client_id": "again"}).status_code == 409
    assert [m["content"] for m in db.get_conversation_messages(cid) if m["role"] == "user"] == ["same"]
    assert [event["type"] for event in replay(client, cid)] == ["queued_returned", "queued_consumed"]


def test_unclaimed_opening_returns_on_done_instead_of_becoming_a_read(db, client, monkeypatch):
    cid = db.create_conversation(1, "idle")
    db.save_ai_config(1, "subscription", "claude-opus-5", "")

    class IdleRunner:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            yield AgentEvent("done", {"stop_reason": "complete"})

    monkeypatch.setattr(routes, "AgentRunner", IdleRunner)
    result = client.post("/chat-stream", headers=H, json={
        "conversation_id": cid, "user_id": 1, "message": "unread",
        "queue_id": "first", "client_id": "attempt-first",
    })
    assert replay(client, cid) == [frame(consumed=False)]
    assert "queued_returned" in result.text and "queued_consumed" not in result.text


@pytest.mark.parametrize("provider", ["google", "anthropic", "openai", "responses"])
@pytest.mark.parametrize("accepted", [False, True])
def test_api_turn_settles_when_sdk_opens_or_refuses_the_request(db, client, monkeypatch, provider, accepted):
    cid = db.create_conversation(1, "test")
    db.save_ai_config(1, "subscription", "claude-opus-5", "")
    observed = []

    def reply():
        attempt = cli_base.queued_turn.get()
        observed.append(attempt.frame)
        if not accepted:
            raise RuntimeError("request refused")
        stream = (responses_stream if provider == "responses" else STREAMS[provider])(["answer"])()
        original = stream._run

        async def events():
            observed.append(attempt.frame)
            async for event in original():
                yield event

        stream._run = events
        return stream

    sdk = Client([reply])
    monkeypatch.setattr(ar.genai, "Client", lambda **kw: sdk)
    monkeypatch.setattr(ar.anthropic, "AsyncAnthropic", lambda **kw: sdk)
    monkeypatch.setattr(ar.openai, "AsyncOpenAI", lambda **kw: sdk)
    monkeypatch.setattr(ar.AgentRunner, "_get_architect_wisdom", lambda self: "")

    class Runner:
        def __init__(self, **kwargs):
            api, model = ("openai", "gpt-6-sol") if provider == "responses" else (provider, "m")
            self.run = ar.AgentRunner(api, "fake", model, None, conversation_id=cid, read_only=True)._run_inner

    monkeypatch.setattr(routes, "AgentRunner", Runner)
    result = client.post("/chat-stream", headers=H, json={
        "conversation_id": cid, "user_id": 1, "message": "queued",
        "queue_id": "first", "client_id": "attempt-first",
    })
    assert observed == ([None, frame()] if accepted else [None]), result.text
    expected = frame(consumed=accepted)
    assert replay(client, cid) == [expected]
    frames = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]
    assert [event for event in frames if event["type"].startswith("queued_")] == [
        {**expected, "conversation_id": cid}]
    kinds = [event["type"] for event in frames]
    assert kinds.index(expected["type"]) < kinds.index("text" if accepted else "error")


@pytest.mark.parametrize("line", [b"", b'{"type":"system","session_id":"init"}\n',
                                 b'{"type":"error","content":"not logged in"}\n'])
async def test_one_shot_refusal_after_spawn_is_not_a_receipt(monkeypatch, line):
    cli = cli_base.BaseCLIProvider("cursor-auto")
    cli._conversation_id = 7
    cli._write_mcp_config = lambda *_: None
    cli._cli_installed = lambda _: True
    cli._resolve_exec = lambda cmd: cmd
    cli._build_cmd = lambda prompt, *a: ["cursor", prompt]
    process = FakeProcess(turns=[])
    process.pid = 1
    process.stdout.feed_data(line)
    process.finish(1)
    monkeypatch.setattr(cli_base.process_tree, "end_tree", AsyncMock())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    log = []
    token = cli_base.queued_turn.set(receipt(log))
    try:
        events = [e async for e in cli.analyze_code("queued")]
    finally:
        cli_base.queued_turn.reset(token)
    assert events and not log


@pytest.mark.parametrize("provider", ["cursor", "copilot", "opencode", "kimi", "agy", "codex"])
@pytest.mark.parametrize("accepted", [False, True])
def test_queued_turn_reports_actual_handoff_or_failure(db, client, monkeypatch, provider, accepted):
    cid = db.create_conversation(1, "test")
    db.save_ai_config(1, "subscription", "claude-opus-5", "")
    monkeypatch.setattr(agy_session, "workspace_state", lambda path: None)
    monkeypatch.setattr(cli_base.process_tree, "end_tree", AsyncMock())
    handoffs = []

    class FakeRunner:
        def __init__(self, **kwargs):
            pass

        async def run(self, message):
            attempt = cli_base.queued_turn.get()
            assert attempt.conversation_id == cid and attempt.frame is None
            if provider == "codex":
                session, _ = live_session()
                session.conversation_id = cid

                async def request(method, params, **kwargs):
                    assert method == "turn/start" and attempt.frame is None
                    if not accepted:
                        return {"error": {"code": -1}}
                    await session._emit_terminal({"type": "done"})
                    return {"result": {"turn": {"id": "turn"}}}

                session._request = request
                stream = session.stream(message)
            elif provider == "agy":
                session = agy_session.AgyStreamSession(cid)
                process = FakeProcess()
                session._active_process = process
                session._start = AsyncMock(return_value="")
                if not accepted:
                    process.stdin.drain = AsyncMock(side_effect=BrokenPipeError())
                stream = session.stream(message)
            else:
                cli = cli_base.BaseCLIProvider(provider + (":test" if provider == "opencode" else "-test"))
                cli._conversation_id = cid
                cli._write_mcp_config = lambda *_: None
                cli._cli_installed = lambda _: True
                cli._resolve_exec = lambda cmd: cmd
                via_stdin = provider in ("opencode", "copilot")

                def build(prompt, *args):
                    if via_stdin:
                        cli._stdin_payload = prompt
                        return [provider]
                    return [provider, prompt]

                async def spawn(*args, **kwargs):
                    assert attempt.frame is None
                    if not via_stdin and not accepted:
                        raise OSError("spawn refused")
                    process = FakeProcess(turns=[])
                    process.pid = 1
                    process.stdout.feed_data(b'{"type":"assistant","message":{"content":[{"type":"text","text":"ok"}]}}\n')
                    process.stdin.wait_closed = AsyncMock(side_effect=None if accepted else BrokenPipeError())
                    if not via_stdin:
                        process.finish(0)
                    return process

                cli._build_cmd = build
                monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
                stream = cli.analyze_code(message)
            events = [event async for event in stream]
            handoffs.append(attempt.frame)
            if not accepted:
                assert any(event["type"] == "error" for event in events)
                yield AgentEvent("error", {"message": "refused"})
            else:
                yield AgentEvent("done", {"stop_reason": "complete"})

    monkeypatch.setattr(routes, "AgentRunner", FakeRunner)
    result = client.post("/chat-stream", headers=H, json={
        "conversation_id": cid, "user_id": 1, "message": "queued",
        "queue_id": "first", "client_id": "attempt-first",
    })
    assert handoffs == [frame() if accepted else None]
    expected = frame(consumed=accepted)
    assert replay(client, cid) == [expected]
    frames = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]
    assert [event for event in frames if event["type"].startswith("queued_")] == [
        {**expected, "conversation_id": cid}]
