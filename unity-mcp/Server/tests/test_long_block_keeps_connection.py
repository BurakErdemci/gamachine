import asyncio
from contextlib import suppress
from copy import copy
import socket
import sys
import time
from unittest.mock import AsyncMock, Mock

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect

from transport.plugin_hub import PluginHub


def http_websocket_options(monkeypatch, tmp_path):
    monkeypatch.setenv("UNITY_MCP_LOG_DIR", str(tmp_path))
    import main

    monkeypatch.setattr(main, "config", copy(main.config))
    monkeypatch.setattr(main, "install_secret_redaction", Mock())
    mcp = Mock()
    monkeypatch.setattr(main, "create_mcp_server", Mock(return_value=mcp))
    monkeypatch.setattr(sys, "argv", ["main.py", "--transport", "http", "--http-port", "18001"])
    monkeypatch.setenv("UNITY_MCP_LOCAL_API_TOKEN", "test-token")
    monkeypatch.setenv("UNITY_MCP_HTTP_REMOTE_HOSTED", "0")
    monkeypatch.setenv("UNITY_MCP_HTTP_HOST", "127.0.0.1")
    monkeypatch.setenv("UNITY_MCP_HTTP_PORT", "18001")
    main.main()
    return mcp.run.call_args.kwargs.get("uvicorn_config", {}).copy()


@pytest.mark.asyncio
async def test_http_websocket_accepts_result_after_reader_stalls(monkeypatch, tmp_path):
    options = http_websocket_options(monkeypatch, tmp_path)
    # Accelerate an enabled protocol keepalive so the test crosses its deadline.
    if options.get("ws_ping_interval", 20.0) is not None:
        options["ws_ping_interval"] = 0.1
    options.setdefault("ws_ping_timeout", 0.1)

    async def plugin(websocket):
        await websocket.accept()
        await websocket.send_text("execute")
        with suppress(WebSocketDisconnect):
            await websocket.send_text(await websocket.receive_text())

    app = Starlette(routes=[WebSocketRoute("/plugin", plugin)])
    config = uvicorn.Config(app, ws="websockets-sansio", log_level="warning", **options)
    server = uvicorn.Server(config)
    async def wait_until_started():
        while not server.started:
            await asyncio.sleep(0.01)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await asyncio.wait_for(wait_until_started(), 3)
            async with connect(f"ws://127.0.0.1:{port}/plugin", proxy=None, ping_interval=None) as client:
                assert await asyncio.wait_for(client.recv(), 2) == "execute"
                client.transport.pause_reading()
                try:
                    await asyncio.sleep(0.35)
                    await client.send("command_result")
                finally:
                    client.transport.resume_reading()
                assert await asyncio.wait_for(client.recv(), 2) == "command_result"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 3)


@pytest.mark.asyncio
async def test_hub_still_closes_editor_whose_application_pongs_stop(monkeypatch):
    websocket = AsyncMock()
    monkeypatch.setattr(PluginHub, "_lock", asyncio.Lock())
    monkeypatch.setattr(PluginHub, "_connections", {"editor": websocket})
    monkeypatch.setattr(PluginHub, "_last_pong", {"editor": time.monotonic() - PluginHub.PING_TIMEOUT - 1})
    monkeypatch.setattr(PluginHub, "PING_INTERVAL", 0)

    await asyncio.wait_for(PluginHub._ping_loop("editor", websocket), 1)

    websocket.close.assert_awaited_once_with(code=1001)

