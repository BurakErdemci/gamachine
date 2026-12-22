import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from starlette.websockets import WebSocketState

from core.config import config
from services.tools.execute_code import execute_code
from transport import plugin_hub
from transport.legacy.unity_connection import UnityConnection
from transport.models import CommandResultMessage, PongMessage
from transport.plugin_hub import PluginHub


@pytest.fixture
def hub(monkeypatch):
    socket = SimpleNamespace(
        client_state=WebSocketState.CONNECTED,
        application_state=WebSocketState.CONNECTED,
        send_json=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(config, "transport_mode", "http")
    monkeypatch.setattr(config, "http_remote_hosted", False)
    monkeypatch.setattr(PluginHub, "_lock", asyncio.Lock())
    monkeypatch.setattr(PluginHub, "_registry", None)
    monkeypatch.setattr(PluginHub, "_connections", {"session": socket})
    monkeypatch.setattr(PluginHub, "_pending", {})
    monkeypatch.setattr(PluginHub, "_send_queues", {})
    monkeypatch.setattr(PluginHub, "_resolve_session_id", AsyncMock(return_value="session"))
    monkeypatch.setattr("transport.plugin_hub._scoped_dialogs", lambda _: [])
    monkeypatch.setattr("services.tools.execute_code.get_unity_instance_from_context", AsyncMock(return_value="unity"))
    return socket


@pytest_asyncio.fixture
async def start_command():
    tasks = []

    async def start(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        await asyncio.sleep(0)
        return task

    yield start
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def reply_to(message, **result):
    PluginHub._pending[message["id"]]["future"].set_result({"success": True, **result})


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "args"), [("execute", {"code": "return 42;"}), ("replay", {"index": 0})])
async def test_long_command_and_short_overlap(hub, start_command, action, args):
    async def send(message):
        if message["name"] != "execute_code":
            reply_to(message)

    hub.send_json.side_effect = send
    running = await start_command(execute_code(SimpleNamespace(), action=action, **args))
    envelope = hub.send_json.await_args.args[0]
    assert 200 <= envelope["timeout"] <= 220

    waiting = await start_command(PluginHub.send_command_for_instance("unity", "get_editor_state", {}))
    assert not waiting.done()
    hub.send_json.assert_awaited_once()

    reply_to(envelope, data=42)
    assert (await asyncio.wait_for(running, 1))["data"] == 42
    assert (await asyncio.wait_for(waiting, 1))["success"]
    assert [call.args[0]["name"] for call in hub.send_json.await_args_list] == [
        "execute_code", "get_editor_state",
    ]
    assert not PluginHub._pending


@pytest.mark.asyncio
async def test_waiters_keep_arrival_order_across_snippets(hub, start_command):
    calls = []
    replay_sent = asyncio.Event()

    async def send(message):
        if message["name"] != "execute_code":
            # Yield before recording the send so a concurrent send can overtake it.
            await asyncio.sleep(0)
            reply_to(message)
        calls.append(message)
        if message["params"].get("action") == "replay":
            replay_sent.set()

    hub.send_json.side_effect = send
    running = await start_command(PluginHub.send_command("session", "execute_code", {}))
    first = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    second = await start_command(PluginHub.send_command("session", "execute_code", {"action": "replay"}))
    cancelled = await start_command(PluginHub.send_command("session", "manage_material", {}))
    third = await start_command(PluginHub.send_command("session", "manage_camera", {}))
    assert all(not waiter.done() for waiter in (first, second, cancelled, third))
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled

    reply_to(calls[0])
    assert (await asyncio.wait_for(running, 1))["success"]
    assert (await asyncio.wait_for(first, 1))["success"]
    await asyncio.wait_for(replay_sent.wait(), 1)
    assert not third.done()
    assert [message["name"] for message in calls] == ["execute_code", "manage_scene", "execute_code"]
    reply_to(calls[2])
    assert (await asyncio.wait_for(second, 1))["success"]
    assert (await asyncio.wait_for(third, 1))["success"]
    assert calls[-1]["name"] == "manage_camera"
    assert not PluginHub._pending
    assert not PluginHub._send_queues


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["ping", "get_editor_state", "manage_scene"])
async def test_overlap_expires_at_command_budget_without_sending(hub, monkeypatch, start_command, command):
    async def send(message):
        if message["name"] != "execute_code":
            reply_to(message)

    hub.send_json.side_effect = send
    running = await start_command(PluginHub.send_command("session", "execute_code", {}))
    envelope = hub.send_json.await_args.args[0]
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.08)
    monkeypatch.setattr(PluginHub, "FAST_FAIL_TIMEOUT", 0.02)
    waiting = await start_command(PluginHub.send_command_for_instance("unity", command, {}))
    assert not waiting.done()

    result = await asyncio.wait_for(waiting, 0.5)
    assert not result["success"]
    assert result["data"]["reason"] == "execute_code_busy"
    assert "still running" in result["error"]
    hub.send_json.assert_awaited_once()

    reply_to(envelope)
    assert (await asyncio.wait_for(running, 1))["success"]
    assert (await PluginHub.send_command("session", "manage_scene", {}))["success"]
    assert hub.send_json.await_count == 2


@pytest.mark.asyncio
async def test_fast_waiter_expires_while_ordinary_waiter_stays_queued(hub, monkeypatch, start_command):
    async def send(message):
        if message["name"] != "execute_code":
            reply_to(message)

    hub.send_json.side_effect = send
    running = await start_command(PluginHub.send_command("session", "execute_code", {}))
    envelope = hub.send_json.await_args.args[0]
    monkeypatch.setattr(PluginHub, "FAST_FAIL_TIMEOUT", 0.02)
    ordinary = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    ping = await start_command(PluginHub.send_command("session", "ping", {}))

    result = await asyncio.wait_for(ping, 0.5)
    assert result["data"]["reason"] == "execute_code_busy"
    assert not ordinary.done()
    hub.send_json.assert_awaited_once()

    reply_to(envelope)
    assert (await asyncio.wait_for(running, 1))["success"]
    assert (await asyncio.wait_for(ordinary, 1))["success"]
    assert not PluginHub._send_queues


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_outcome", ["timeout", "cancelled", "send_error", "disconnect", "eviction"])
async def test_lost_snippet_releases_waiters(hub, monkeypatch, start_command, owner_outcome):
    fail_send = asyncio.Event()

    async def send(message):
        if message["name"] != "execute_code":
            reply_to(message)
        elif owner_outcome == "send_error":
            await fail_send.wait()
            raise OSError("send failed")

    hub.send_json.side_effect = send
    if owner_outcome == "timeout":
        monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.07)
    running = await start_command(PluginHub.send_command("session", "execute_code", {}))
    envelope = hub.send_json.await_args.args[0]
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 2)
    waiters = [
        await start_command(PluginHub.send_command("session", command, {}))
        for command in ("manage_scene", "manage_material")
    ]
    assert all(not waiter.done() for waiter in waiters)

    if owner_outcome == "cancelled":
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    elif owner_outcome == "send_error":
        fail_send.set()
        with pytest.raises(OSError, match="send failed"):
            await asyncio.wait_for(running, 1)
    else:
        if owner_outcome == "disconnect":
            handler = PluginHub({"type": "websocket"}, AsyncMock(), AsyncMock())
            await handler.on_disconnect(hub, 1001)
        elif owner_outcome == "eviction":
            await PluginHub._evict_connection("session", "test eviction")
        result = await asyncio.wait_for(running, 1)
        assert result["data"]["reason"] == "execute_code_reply_unknown"

    results = await asyncio.wait_for(asyncio.gather(*waiters), 1)
    if owner_outcome in ("disconnect", "eviction"):
        assert all(not result["success"] for result in results)
        hub.send_json.assert_awaited_once()
        PluginHub._connections["session"] = hub
    else:
        assert all(result["success"] for result in results)

    assert not PluginHub._pending
    assert not PluginHub._send_queues
    handler = PluginHub({"type": "websocket"}, AsyncMock(), AsyncMock())
    await handler._handle_command_result(CommandResultMessage(id=envelope["id"], result={"success": True}))
    assert (await PluginHub.send_command("session", "manage_scene", {}))["success"]


@pytest.mark.asyncio
async def test_other_editor_is_independent(hub, start_command):
    async def send_other(message):
        reply_to(message)

    other = SimpleNamespace(send_json=AsyncMock(side_effect=send_other))
    PluginHub._connections["other"] = other
    await start_command(PluginHub.send_command("session", "execute_code", {}))
    waiter = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    assert not waiter.done()

    result = await asyncio.wait_for(PluginHub.send_command("other", "manage_scene", {}), 1)
    assert result["success"]
    other.send_json.assert_awaited_once()
    hub.send_json.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    {"status": "error", "error": "Command 'execute_code' timed out after 210 seconds"},
    {"success": False, "error": "TimeoutError"},
    {"success": False, "error": "No reply", "data": {"reason": "execute_code_reply_unknown"}},
])
async def test_timeout_tells_caller_how_to_check(hub, monkeypatch, response):
    monkeypatch.setattr(PluginHub, "_lock", asyncio.Lock())

    async def send(message):
        PluginHub._pending[message["id"]]["future"].set_result(response)

    hub.send_json.side_effect = send
    result = await execute_code(SimpleNamespace(), code="return 42;")
    assert not result["success"]
    assert "may still be running in Unity" in result["message"]
    assert "get_history" in result["message"]
    assert "Do not resend" in result["message"]


@pytest.mark.asyncio
async def test_refresh_spends_part_of_the_execution_budget(hub, monkeypatch):
    monkeypatch.setattr(PluginHub, "_lock", asyncio.Lock())
    clock = 0
    monkeypatch.setattr("services.tools.execute_code.monotonic", lambda: clock)

    async def refresh(*_, **__):
        nonlocal clock
        clock += 60
        return {"success": True, "data": {"compile": {"verdict": "clean"}}}

    async def send(message):
        assert message["timeout"] == 150
        PluginHub._pending[message["id"]]["future"].set_result({"success": True, "message": "Ran."})

    monkeypatch.setattr("services.tools.refresh_unity.refresh_unity", refresh)
    hub.send_json.side_effect = send
    result = await execute_code(SimpleNamespace(), code="return 42;", refresh=True)
    assert result["success"]
    assert result["message"] == "Project compile clean. Ran."


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [45, 100])
async def test_background_pongs_keep_blocked_editor_connected(hub, monkeypatch, seconds):
    monkeypatch.setattr(PluginHub, "_lock", asyncio.Lock())
    registry = SimpleNamespace(get_session=AsyncMock(return_value=None), touch=AsyncMock())
    monkeypatch.setattr(PluginHub, "_registry", registry)
    monkeypatch.setattr(PluginHub, "_last_pong", {"session": 0})
    handler = PluginHub({"type": "websocket"}, AsyncMock(), AsyncMock())
    clock = 0
    envelope = None
    pings = []
    sent = asyncio.Event()

    async def send(message):
        nonlocal envelope
        if message["type"] == "ping":
            pings.append(clock)
        else:
            envelope = message
            sent.set()

    async def advance(interval):
        nonlocal clock
        # Model the Unity receive loop blocked on a command while the independent
        # keep-alive loop sends unsolicited pongs every 15 seconds.
        for _ in range(interval):
            clock += 1
            if clock % PluginHub.KEEP_ALIVE_INTERVAL == 0:
                await handler._handle_pong(PongMessage(session_id="session"))
            if clock == seconds:
                await handler._handle_command_result(CommandResultMessage(
                    id=envelope["id"], result={"success": True, "data": seconds}
                ))
                PluginHub._connections.pop("session")
                break
        await asyncio.sleep(0)

    monkeypatch.setattr(plugin_hub, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(plugin_hub, "asyncio", SimpleNamespace(
        sleep=advance, get_running_loop=asyncio.get_running_loop, wait=asyncio.wait,
        to_thread=asyncio.to_thread, TimeoutError=asyncio.TimeoutError, CancelledError=asyncio.CancelledError,
    ))
    hub.send_json.side_effect = send
    result = asyncio.create_task(execute_code(SimpleNamespace(), code=f"return {seconds};"))
    await asyncio.wait_for(sent.wait(), 1)
    await PluginHub._ping_loop("session", hub)
    assert (await asyncio.wait_for(result, 1))["data"] == seconds
    assert envelope["timeout"] > seconds
    assert pings == list(range(PluginHub.PING_INTERVAL, seconds, PluginHub.PING_INTERVAL))
    assert registry.touch.await_count == seconds // PluginHub.KEEP_ALIVE_INTERVAL
    hub.close.assert_not_awaited()


def test_legacy_transport_does_not_resend_code_after_receive_timeout(monkeypatch):
    socket = Mock()
    conn = UnityConnection(port=1, sock=socket)
    monkeypatch.setattr(conn, "_ensure_live_connection", Mock())
    monkeypatch.setattr(conn, "receive_full_response", Mock(side_effect=TimeoutError("Unity reply timed out")))
    monkeypatch.setattr("transport.legacy.unity_connection.Path.home", Mock())
    result = conn.send_command("execute_code", {"action": "execute", "code": "return 42;"})
    assert result["data"]["reason"] == "execute_code_reply_unknown"
    socket.sendall.assert_called_once()
    socket.close.assert_called_once()
