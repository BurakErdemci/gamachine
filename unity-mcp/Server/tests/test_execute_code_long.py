import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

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
        await asyncio.sleep(0)
        return task

    yield start
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def reply_to(message, **result):
    PluginHub._pending[message["id"]]["future"].set_result({"success": True, **result})


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["Execute", "rEpLaY"])
async def test_later_command_sends_immediately_and_gets_its_own_budget(hub, monkeypatch, start_command, action):
    running = await start_command(PluginHub.send_command("session", "execute_code", {"action": action}))
    first = hub.send_json.await_args.args[0]
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.025)
    waiting = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    assert [call.args[0]["name"] for call in hub.send_json.await_args_list] == ["execute_code", "manage_scene"]
    later = hub.send_json.await_args.args[0]
    await asyncio.sleep(0.055)
    assert not waiting.done()
    reply_to(first)
    assert (await asyncio.wait_for(running, 0.5))["success"]
    reply_to(later)
    assert (await asyncio.wait_for(waiting, 0.5))["success"]


@pytest.mark.asyncio
async def test_later_snippet_gets_its_full_time_after_an_earlier_reply(hub, monkeypatch, start_command):
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.25)
    running = await start_command(PluginHub.send_command("session", "execute_code", {}))
    first = hub.send_json.await_args.args[0]
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.08)
    waiting = await start_command(PluginHub.send_command("session", "execute_code", {"action": "replay"}))
    assert hub.send_json.await_count == 2
    later = hub.send_json.await_args.args[0]
    await asyncio.sleep(0.055)
    reply_to(first)
    await running
    await asyncio.sleep(0.055)
    reply_to(later)
    assert (await asyncio.wait_for(waiting, 0.5))["success"]


@pytest.mark.asyncio
async def test_later_snippet_wait_is_capped_by_total_budget(hub, monkeypatch, start_command):
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.5)
    await start_command(PluginHub.send_command("session", "execute_code", {}))
    monkeypatch.setattr(plugin_hub, "SNIPPET_CALL_BUDGET", 0.04)
    response = await asyncio.wait_for(
        PluginHub.send_command("session", "execute_code", {"action": "replay"}), 0.3,
    )
    assert hub.send_json.await_count == 2
    assert_unknown(response)


@pytest.mark.asyncio
async def test_command_stuck_behind_a_snippet_is_not_offered_as_a_retry(hub, monkeypatch, start_command):
    await start_command(PluginHub.send_command("session", "execute_code", {}))
    monkeypatch.setattr(plugin_hub, "SNIPPET_CALL_BUDGET", 0.04)
    response = await asyncio.wait_for(
        PluginHub.send_command("session", "manage_scene", {"timeout_seconds": 900}), 0.5,
    )
    assert response["data"]["reason"] == "execute_code_busy"
    assert "already queued" in response["error"]
    assert response["hint"] is None


@pytest.mark.asyncio
async def test_command_after_a_snippet_still_names_the_blocking_dialog(hub, monkeypatch, start_command):
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.05)
    await start_command(PluginHub.send_command("session", "execute_code", {}))
    first = hub.send_json.await_args.args[0]
    waiting = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    monkeypatch.setattr(plugin_hub, "_scoped_dialogs", lambda _: [{"title": "Build", "buttons": ["OK"]}])
    reply_to(first)
    response = await asyncio.wait_for(waiting, 1)
    assert response["hint"] == "user_action"
    assert "Build" in response["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["ping", "get_editor_state"])
async def test_quick_read_is_sent_and_uses_short_deadline(hub, monkeypatch, start_command, command):
    monkeypatch.setattr(PluginHub, "FAST_FAIL_TIMEOUT", 0.025)
    owner = await start_command(PluginHub.send_command("session", "execute_code", {}))
    response = await asyncio.wait_for(PluginHub.send_command_for_instance("unity", command, {}), 0.5)
    assert response["data"]["reason"] == "execute_code_busy"
    assert "busy with a snippet" in response["error"]
    assert [call.args[0]["name"] for call in hub.send_json.await_args_list] == ["execute_code", command]
    assert not owner.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["write_error", "disconnect"])
async def test_earlier_snippet_can_no_longer_extend_wait_after_it_ends(hub, monkeypatch, start_command, outcome):
    async def send(message):
        if message["name"] != "execute_code":
            return
        if outcome == "write_error":
            raise OSError("write failed after accepting the frame")

    hub.send_json.side_effect = send
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.05)
    owner = await start_command(PluginHub.send_command("session", "execute_code", {}))
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.035)
    request = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    assert hub.send_json.await_count == 2

    if outcome == "disconnect":
        handler = object.__new__(PluginHub)
        await handler.on_disconnect(hub, 1001)
    assert_unknown(await asyncio.wait_for(owner, 0.3))
    if outcome == "disconnect":
        result = await asyncio.wait_for(request, 0.3)
        assert not result["success"]
        assert "disconnected" in result["error"]
    else:
        with pytest.raises(TimeoutError) as error:
            await asyncio.wait_for(request, 0.3)
        assert not str(error.value)
    assert not PluginHub._pending


@pytest.mark.asyncio
async def test_dialog_leaves_snippet_pending_until_unity_answers(hub, monkeypatch, start_command):
    monkeypatch.setattr(plugin_hub, "_DIALOG_POLL_S", 0.008)
    monkeypatch.setattr(plugin_hub, "_scoped_dialogs", lambda _: [{"title": "Build", "buttons": ["OK"]}])
    owner = await start_command(PluginHub.send_command("session", "execute_code", {}))
    first = hub.send_json.await_args.args[0]
    response = await asyncio.wait_for(owner, 0.5)
    assert_unknown(response)
    assert "unity_dialog" in response["error"]
    assert "waiting in Unity's queue" not in response["error"]
    monkeypatch.setattr(plugin_hub, "_scoped_dialogs", lambda _: [])
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.025)
    next_call = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    later = hub.send_json.await_args.args[0]
    assert later["name"] == "manage_scene"
    await asyncio.sleep(0.055)
    assert not next_call.done()
    handler = object.__new__(PluginHub)
    await handler._handle_command_result(CommandResultMessage(id=first["id"], result={"success": True}))
    reply_to(later)
    assert (await asyncio.wait_for(next_call, 0.5))["success"]
    assert not PluginHub._pending


def assert_unknown(response):
    assert response["success"] is False
    assert response["data"]["reason"] == "execute_code_reply_unknown"
    assert "may still be running in Unity" in response["error"]
    assert "get_history" in response["error"]
    assert "Do not resend" in response["error"]
    assert response.get("hint") != "retry"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["rpc", "batch"])
async def test_reply_timeout_has_same_guidance_on_raw_and_batch_routes(hub, monkeypatch, route):
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.025)
    if route == "rpc":
        response = await PluginHub.send_command("session", "execute_code", {})
    else:
        from transport.unity_transport import send_with_unity_instance
        response = await send_with_unity_instance(None, "unity", "batch_execute", {
            "commands": [{"tool": "execute_code", "params": {"action": "Replay"}}],
        })
    assert_unknown(response)
    hub.send_json.assert_awaited_once()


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
    assert hub.send_json.await_count == 2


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
        FIRST_COMPLETED=asyncio.FIRST_COMPLETED, create_task=asyncio.create_task, gather=asyncio.gather, to_thread=asyncio.to_thread, TimeoutError=asyncio.TimeoutError, CancelledError=asyncio.CancelledError,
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
    monkeypatch.setattr(conn, "connect", lambda: setattr(conn, "sock", socket) or True)
    monkeypatch.setattr("transport.legacy.unity_connection.stdio_port_registry.get_port", lambda _: 1)
    monkeypatch.setattr("transport.legacy.unity_connection.time.sleep", Mock())
    result = conn.send_command("execute_code", {"action": "execute", "code": "return 42;"}, max_attempts=1)
    assert_unknown(result)
    socket.sendall.assert_called_once()
    socket.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [181, 234])
async def test_compile_cannot_dispatch_if_execution_budget_is_too_small(hub, monkeypatch, elapsed):
    clock = 0

    async def refresh(*_, **__):
        nonlocal clock
        clock = elapsed
        return {"success": True, "data": {"compile": {"verdict": "clean"}}}

    monkeypatch.setattr("services.tools.execute_code.monotonic", lambda: clock)
    async def send(message):
        reply_to(message)

    hub.send_json.side_effect = send
    monkeypatch.setattr("services.tools.refresh_unity.refresh_unity", refresh)
    response = await execute_code(SimpleNamespace(), code="return 1;", refresh=True)
    assert response["success"] is False
    assert "Code did not run" in response["message"]
    hub.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_standalone_tool_enforces_total_call_budget(hub, monkeypatch):
    monkeypatch.setattr("services.tools.execute_code._CALL_BUDGET_SECONDS", 0.03)
    hub.send_json.side_effect = lambda message: None
    task = asyncio.create_task(execute_code(SimpleNamespace(), code="return 1;"))
    done, _ = await asyncio.wait({task}, timeout=0.3)
    if not done:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail("execute_code outlived its total call budget")
    result = task.result()
    assert not result["success"]
    assert "may still be running" in result["message"]
    hub.send_json.assert_awaited_once()


@pytest.mark.parametrize("action", ["execute", "Replay"])
def test_legacy_does_not_resend_reply_containing_reload(monkeypatch, action):
    from transport.legacy import unity_connection

    error = "Runtime error: could not reload level data"
    reply = {"success": False, "code": error, "error": error}
    send = Mock(return_value=reply)
    monkeypatch.setattr(unity_connection, "get_unity_connection", lambda _: SimpleNamespace(send_command=send))
    assert unity_connection.send_command_with_retry("execute_code", {"action": action}, max_retries=2) == reply
    send.assert_called_once()


def test_legacy_snippet_status_error_is_returned_without_retry(monkeypatch):
    socket = Mock()
    conn = UnityConnection(port=1, sock=socket)
    monkeypatch.setattr(conn, "_ensure_live_connection", Mock())
    monkeypatch.setattr("transport.legacy.unity_connection.Path.home", Mock())
    response = Mock(return_value=b'{"status":"error","error":"Runtime error"}')
    monkeypatch.setattr(conn, "receive_full_response", response)
    reply = conn.send_command("execute_code", {}, max_attempts=0)
    assert reply == {"success": False, "error": "Runtime error", "data": {"reason": "execute_code_error"}}
    socket.sendall.assert_called_once()
    socket.close.assert_not_called()


def test_legacy_keeps_regular_receive_timeout_after_pre_send_retry(monkeypatch):
    socket = Mock()
    conn = UnityConnection(port=1, sock=socket)
    monkeypatch.setattr(conn, "_ensure_live_connection", Mock(side_effect=[OSError("stale socket"), None]))
    monkeypatch.setattr(conn, "connect", lambda: setattr(conn, "sock", socket) or True)
    monkeypatch.setattr(conn, "receive_full_response", Mock(return_value=b'{"status":"success","result":{"success":true}}'))
    monkeypatch.setattr("transport.legacy.unity_connection.Path.home", Mock())
    monkeypatch.setattr("transport.legacy.unity_connection.time.sleep", Mock())
    assert conn.send_command("execute_code", {}, max_attempts=1)["success"]
    socket.sendall.assert_called_once()
    socket.settimeout.assert_not_called()


@pytest.mark.asyncio
async def test_reply_for_earlier_read_is_not_blocked_by_a_later_snippet(hub, start_command):
    read = await start_command(PluginHub.send_command_for_instance("unity", "read_console", {}))
    probe = hub.send_json.await_args.args[0]
    assert probe["name"] == "ping"
    running = await start_command(PluginHub.send_command("session", "execute_code", {}))
    snippet = hub.send_json.await_args.args[0]
    read_sent = asyncio.Event()

    async def send(message):
        assert message["name"] == "read_console"
        reply_to(message)
        read_sent.set()

    hub.send_json.side_effect = send
    reply_to(probe, status="success", result={"message": "pong"})
    await asyncio.wait_for(read_sent.wait(), 0.5)
    assert (await asyncio.wait_for(read, 0.5))["success"]
    assert not running.done()
    reply_to(snippet)
    assert (await asyncio.wait_for(running, 0.5))["success"]


@pytest.mark.asyncio
async def test_dialog_tracking_expires_without_unitys_reply(hub, monkeypatch):
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.09)
    monkeypatch.setattr(plugin_hub, "SNIPPET_CALL_BUDGET", 0.15)
    monkeypatch.setattr(plugin_hub, "_DIALOG_POLL_S", 0.008)
    monkeypatch.setattr(plugin_hub, "_scoped_dialogs", lambda _: [{"title": "Build", "buttons": ["OK"]}])
    reply = await asyncio.wait_for(PluginHub.send_command("session", "execute_code", {}), 0.5)
    assert reply["hint"] == "user_action"
    entry = next(iter(PluginHub._pending.values()))
    done, _ = await asyncio.wait({entry["future"]}, timeout=0.5)
    assert done and entry["future"].cancelled()
    assert not PluginHub._pending


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["cancel_before", "cancel_after", "timeout"])
async def test_unanswered_snippet_outlives_its_caller(hub, monkeypatch, start_command, caller):
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.045)
    task = await start_command(PluginHub.send_command("session", "execute_code", {}))
    snippet = hub.send_json.await_args.args[0]
    if caller == "cancel_before":
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    follower = await start_command(PluginHub.send_command("session", "manage_scene", {}))
    later = hub.send_json.await_args.args[0]
    if caller == "cancel_after":
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    elif caller == "timeout":
        assert_unknown(await asyncio.wait_for(task, 0.5))

    done, _ = await asyncio.wait({follower}, timeout=0.10)
    assert not done
    handler = object.__new__(PluginHub)
    await handler._handle_command_result(CommandResultMessage(id=snippet["id"], result={"success": True}))
    reply_to(later)
    assert (await asyncio.wait_for(follower, 0.5))["success"]
    assert not PluginHub._pending


@pytest.mark.asyncio
async def test_abandoned_snippet_expires_at_total_budget(hub, monkeypatch):
    monkeypatch.setattr(plugin_hub, "SNIPPET_CALL_BUDGET", 0.11)
    monkeypatch.setattr(PluginHub, "COMMAND_TIMEOUT", 0.025)
    await PluginHub.send_command("session", "execute_code", {})
    assert len(PluginHub._pending) == 1
    monkeypatch.setattr(plugin_hub, "SNIPPET_CALL_BUDGET", 0.035)
    result = await PluginHub.send_command("session", "manage_scene", {})
    assert "already queued" in result["message"]
    assert result["hint"] is None
    pending, = PluginHub._pending.values()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(pending["future"]), 0.5)
    assert not PluginHub._pending


@pytest.mark.asyncio
async def test_hub_converts_timeout_reported_by_unity(hub):
    async def send(message):
        handler = object.__new__(PluginHub)
        await handler._handle_command_result(CommandResultMessage(
            id=message["id"], result={"status": "error", "error": "Command 'execute_code' timed out after 30 seconds"},
        ))

    hub.send_json.side_effect = send
    response = await PluginHub.send_command("session", "execute_code", {})
    assert response.get("success") is False
    assert_unknown(response)
    hub.send_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_stdio_retries_reload_detected_before_writing(hub, monkeypatch):
    from transport.legacy import unity_connection as uc

    monkeypatch.setattr(config, "transport_mode", "stdio")
    socket = Mock()
    conn = UnityConnection(port=1, sock=socket)
    status_file = MagicMock()
    status_file.stem = "status"
    status_file.stat.return_value.st_mtime = 1
    status_file.open.return_value.__enter__.return_value.read.side_effect = [
        '{"reloading": true}', '{"reloading": false}',
    ]
    home = Mock()
    home.joinpath.return_value.glob.return_value = [status_file]
    monkeypatch.setattr(uc.Path, "home", lambda: home)
    monkeypatch.setattr(uc, "get_unity_connection", lambda _: conn)
    monkeypatch.setattr(uc, "get_unity_connection_pool", Mock())
    monkeypatch.setattr(uc.time, "sleep", Mock())
    monkeypatch.setattr(conn, "_ensure_live_connection", Mock())
    monkeypatch.setattr(conn, "receive_full_response", Mock(
        return_value=b'{"status":"success","result":{"success":true,"message":"Ran."}}'
    ))

    result = await execute_code(SimpleNamespace(), code="return 1;")
    assert result["success"], result
    assert result["message"] == "Ran."
    socket.sendall.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error, expected", [("Unable to compile.", "Unable to compile."), (None, "Unity command failed without a reason.")])
async def test_execute_code_failure_with_empty_message_has_reason(monkeypatch, error, expected):
    from models.models import MCPResponse

    monkeypatch.setattr("services.tools.execute_code.get_unity_instance_from_context", AsyncMock(return_value=None))
    monkeypatch.setattr("services.tools.execute_code.send_with_unity_instance", AsyncMock(
        return_value=MCPResponse(success=False, message=None, error=error)
    ))
    response = await execute_code(SimpleNamespace(), code="return 1;")
    assert response == {"success": False, "message": expected, "data": None}


@pytest.mark.asyncio
async def test_execute_code_dict_failure_uses_error_if_message_is_empty(monkeypatch):
    monkeypatch.setattr("services.tools.execute_code.get_unity_instance_from_context", AsyncMock(return_value=None))
    monkeypatch.setattr("services.tools.execute_code.send_with_unity_instance", AsyncMock(
        return_value={"success": False, "message": "", "error": "Syntax error"}
    ))
    response = await execute_code(SimpleNamespace(), code="return 1;")
    assert response["message"] == "Syntax error"
