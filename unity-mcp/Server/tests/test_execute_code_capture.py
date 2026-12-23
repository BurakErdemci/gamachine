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
    params = dict(unity.await_args.args[3])
    assert 200 <= params.pop("timeout_seconds") <= 220
    assert (*unity.await_args.args[1:3], params) == (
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


@pytest.mark.parametrize(("action", "options"), [
    ("execute", {"code": "return 42;", "capture": True}),
    ("replay", {"index": 0, "views": ["Main"]}),
])
def test_forwards_capture_resolution_for_execute_and_replay(unity, action, options):
    unity.return_value = {**EXECUTION, "capture": {"views": []}}
    result = asyncio.run(execute_code(CTX, action=action, capture_resolution=[64, 3840], **options))
    assert result["success"] is True
    params = unity.await_args.args[3]
    assert params["capture_resolution"] == [64, 3840]
    assert params["capture_max_size"] == (1280 if "views" in options else 640)


@pytest.mark.parametrize("resolution", [[64], [64, 3841], [False, 64], ["64", 64], [64, 64.0]])
def test_rejects_invalid_capture_resolution_before_executing(unity, resolution):
    reply = asyncio.run(execute_code(CTX, code="return 42;", capture=True, capture_resolution=resolution))
    assert reply == {
        "success": False,
        "message": "capture_resolution must be [width, height] with two integers in 64..3840.",
    }
    unity.assert_not_awaited()


@pytest.mark.parametrize("options", [
    {"code": "return 42;"},
    {"action": "replay", "index": 0},
    {"action": "get_history", "capture": True},
    {"action": "clear_history", "views": ["Main"]},
])
def test_capture_resolution_requires_a_picture(unity, options):
    reply = asyncio.run(execute_code(CTX, capture_resolution=[640, 360], **options))
    assert reply == {"success": False, "message": "capture_resolution requires a picture from execute or replay."}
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
    params = dict(unity.await_args.args[3])
    assert 200 <= params.pop("timeout_seconds") <= 220
    assert params == {"action": "execute", "code": "return 42;", "safety_checks": True}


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




def test_views_capture_sheet_without_capture_flag(unity):
    rows = [{"number": 1, "requested": {"camera": "Main Camera"}}]
    unity.return_value = {**EXECUTION, "capture": {"views": rows, "image_base64": "iVBORsheet"}}
    reply = asyncio.run(execute_code(CTX, code="return 42;", views=["Main Camera"]))
    params = dict(unity.await_args.args[3])
    assert 200 <= params.pop("timeout_seconds") <= 220
    assert params == {
        "action": "execute", "code": "return 42;", "safety_checks": True,
        "capture_max_size": 1280, "views": ["Main Camera"],
    }
    assert json.loads(reply.content[0].text) == {**EXECUTION, "capture": {"views": rows}}
    assert reply.content[1].data == "iVBORsheet"


def test_views_use_play_capture_validation(unity):
    from services.tools.play_capture import play_capture

    invalid = [{"random": 12}, "Main Camera"]
    play = asyncio.run(play_capture(CTX, views=invalid))
    reply = asyncio.run(execute_code(CTX, code="return 42;", views=invalid))
    assert reply == {"success": False, "message": play["error"]}
    unity.assert_not_awaited()


def test_views_cannot_be_combined_with_capture_camera(unity):
    reply = asyncio.run(execute_code(CTX, code="return 42;", views=["Main"], capture_camera="Main"))
    assert reply["success"] is False and "capture_camera" in reply["message"]
    unity.assert_not_awaited()


@pytest.mark.parametrize("old_capture", [{}, {"capture": {"image_base64": "iVBORold"}}])
def test_old_package_preserves_execution_and_explains_missing_views(unity, old_capture):
    unity.return_value = {**EXECUTION, **old_capture}
    reply = asyncio.run(execute_code(CTX, code="return 42;", views=["Main"]))
    assert {key: reply[key] for key in EXECUTION} == EXECUTION
    assert "views" in reply["capture_error"] and "package" in reply["capture_error"]
    assert "capture" not in reply


def test_views_keeps_its_capture_error_and_execution_data(unity):
    unity.return_value = {**EXECUTION, "capture_error": "Camera capture failed."}
    reply = asyncio.run(execute_code(CTX, code="return 42;", views=["Main"]))
    assert reply == unity.return_value
