"""Capture options and reply shaping for execute_code."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.types import ImageContent

from services.tools.execute_code import execute_code


CTX = SimpleNamespace()
EXECUTION = {"success": True, "message": "Code executed successfully.", "data": {"result": 42}}


@pytest.fixture
def unity(monkeypatch):
    send = AsyncMock(return_value=EXECUTION)
    monkeypatch.setattr("services.tools.execute_code.get_unity_instance_from_context", AsyncMock(return_value="unity"))
    monkeypatch.setattr("services.tools.execute_code.send_with_unity_instance", send)
    return send


@pytest.mark.parametrize(("action", "options"), [
    ("execute", {"code": "return 42;"}),
    ("replay", {"index": 0}),
])
def test_capture_parameters_are_forwarded(unity, action, options):
    asyncio.run(execute_code(
        CTX, action=action, **options, capture=True, capture_camera=" Main Camera ", capture_max_size=1280,
    ))
    assert unity.await_args.args[1:] == (
        "unity", "execute_code",
        {"action": action, **options, "safety_checks": True, "capture": True,
         "capture_camera": "Main Camera", "capture_max_size": 1280},
    )


def test_capture_defaults(unity):
    asyncio.run(execute_code(CTX, action="execute", code="return 42;", capture=True))
    params = unity.await_args.args[3]
    assert params["capture_max_size"] == 640
    assert "capture_camera" not in params


@pytest.mark.parametrize(("options", "parameter"), [
    ({"capture_camera": ""}, "capture_camera"),
    ({"capture_camera": 123}, "capture_camera"),
    ({"capture_max_size": True}, "capture_max_size"),
    ({"capture_max_size": 15}, "capture_max_size"),
    ({"capture_max_size": 1281}, "capture_max_size"),
    ({"capture_max_size": 20.0}, "capture_max_size"),
])
def test_invalid_capture_parameters_do_not_execute(unity, options, parameter):
    reply = asyncio.run(execute_code(CTX, action="execute", code="return 42;", capture=True, **options))
    assert reply["success"] is False
    assert parameter in reply["message"]
    unity.assert_not_awaited()


def test_capture_flag_requires_boolean(unity):
    reply = asyncio.run(execute_code(CTX, action="execute", code="return 42;", capture="yes"))
    assert reply == {"success": False, "message": "capture must be a boolean."}
    unity.assert_not_awaited()


def test_capture_shares_content_with_execution_data(unity):
    fields = {"mime": "image/png", "ui_panels": 1, "blank": True, "blank_reason": ["Example reason."]}
    unity.return_value = {**EXECUTION, "capture": {**fields, "image_base64": "aGVsbG8="}}
    result = asyncio.run(execute_code(CTX, action="execute", code="return 42;", capture=True))
    text, image = result.content
    assert json.loads(text.text) == {**EXECUTION, "capture": fields}
    assert isinstance(image, ImageContent)
    assert image.data == "aGVsbG8="
    assert image.mimeType == "image/png"


def test_no_capture_preserves_reply_and_wire_parameters(unity):
    unity.return_value = {**EXECUTION, "capture": {"image_base64": "aGVsbG8="}, "capture_error": "ignored"}
    reply = asyncio.run(execute_code(CTX, action="execute", code="return 42;"))
    assert json.dumps(reply) == json.dumps(EXECUTION)
    assert unity.await_args.args[3] == {"action": "execute", "code": "return 42;", "safety_checks": True}


def test_capture_error_preserves_success_and_execution_data(unity):
    unity.return_value = {**EXECUTION, "capture_error": "no enabled camera in the scene"}
    reply = asyncio.run(execute_code(CTX, action="execute", code="return 42;", capture=True))
    assert reply == unity.return_value


def test_code_error_has_no_picture(unity):
    unity.return_value = {"success": False, "error": "Compilation failed", "capture": {"image_base64": "aGVsbG8="}}
    reply = asyncio.run(execute_code(CTX, action="execute", code="bad", capture=True))
    assert reply == {"success": False, "message": "Compilation failed", "data": None}


@pytest.mark.parametrize("action", ["get_history", "clear_history"])
def test_history_actions_ignore_capture_even_when_unity_returns_an_image(unity, action):
    unity.return_value = {**EXECUTION, "capture": {"image_base64": "aGVsbG8="}, "capture_error": "ignored"}
    reply = asyncio.run(execute_code(
        CTX, action=action, capture=True, capture_camera="", capture_max_size=1281,
    ))
    assert reply == EXECUTION
    assert unity.await_args.args[3] == ({"action": action, "limit": 10} if action == "get_history" else {"action": action})
