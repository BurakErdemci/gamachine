import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models import MCPResponse
from services.tools.execute_code import execute_code


@pytest.fixture
def transports(monkeypatch):
    refresh = AsyncMock()
    send = AsyncMock(return_value={"success": True, "message": "Ran.", "data": {"result": 42}})
    monkeypatch.setattr("services.tools.refresh_unity.refresh_unity", refresh)
    monkeypatch.setattr("services.tools.execute_code.get_unity_instance_from_context", AsyncMock(return_value="unity"))
    monkeypatch.setattr("services.tools.execute_code.send_with_unity_instance", send)
    return refresh, send


@pytest.mark.parametrize("verdict", [
    {"verdict": "errors", "errors": [{"code": "CS1002", "file": "Assets/Rink.cs", "line": 12}]},
    {"verdict": "unknown", "note": "compile status unavailable"},
    {"verdict": "stale", "note": "a script changed during compilation"},
])
def test_nonclean_compile_stops_execution_and_preserves_verdict(transports, verdict):
    refresh, send = transports
    refresh.return_value = MCPResponse(success=True, message="Refreshed.", data={"compile": verdict})
    ctx = SimpleNamespace()
    reply = asyncio.run(execute_code(ctx, code="return 42;", refresh=True))
    refresh.assert_awaited_once_with(ctx, compile="request", wait_for_ready=True)
    send.assert_not_awaited()
    assert reply["success"] is False
    assert reply["data"]["compile"] == verdict


@pytest.mark.parametrize(("action", "args"), [("execute", {"code": "return 42;"}), ("replay", {"index": 0})])
def test_clean_compile_precedes_execution(transports, action, args):
    refresh, send = transports
    refresh.return_value = {"success": True, "data": {"compile": {"verdict": "clean"}}}
    def send_after_refresh(*args):
        refresh.assert_awaited_once()
        return send.return_value

    send.side_effect = send_after_refresh
    reply = asyncio.run(execute_code(SimpleNamespace(), action=action, **args, refresh=True))
    assert reply["success"] is True
    assert "compile" in reply["message"].lower()
    assert reply["data"] == {"result": 42}
    params = dict(send.await_args.args[3])
    assert 200 <= params.pop("timeout_seconds") <= 220
    assert params == {"action": action, **args, "safety_checks": True}


@pytest.mark.parametrize("action", ["get_history", "clear_history"])
def test_refresh_only_applies_to_execution(transports, action):
    refresh, send = transports
    reply = asyncio.run(execute_code(SimpleNamespace(), action=action, refresh=True))
    assert reply["success"] is False
    refresh.assert_not_awaited()
    send.assert_not_awaited()



def test_importing_execute_code_leaves_other_tools_unregistered():
    import subprocess
    import sys
    from pathlib import Path

    server = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", "-c",
         "from services.tools.execute_code import execute_code; "
         "from services.registry import get_registered_tools; "
         "assert [tool['name'] for tool in get_registered_tools()] == ['execute_code']"],
        cwd=server / "src", capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
