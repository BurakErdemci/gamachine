"""Ensure captures in Unity's batch replies become ordered MCP images."""
import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from mcp.types import ImageContent, TextContent

import services.tools.batch_execute as tool


CONTEXT = SimpleNamespace()


def _send(monkeypatch, response, commands):
    sender = AsyncMock(return_value=response)
    monkeypatch.setattr(tool, "send_with_unity_instance", sender)
    monkeypatch.setattr(tool, "get_unity_instance_from_context", AsyncMock(return_value=None))
    monkeypatch.setattr(tool, "_get_max_commands_from_editor_state", AsyncMock(return_value=25))
    result = asyncio.run(tool.batch_execute(CONTEXT, commands=commands))
    assert sender.await_args.args[2:] == ("batch_execute", {"commands": commands})
    return result


def test_batch_emits_images_in_result_order_even_when_a_command_fails(monkeypatch):
    reply = {"success": False, "error": "One or more commands failed.", "data": {
        "results": [
            {"tool": "play_step", "callSucceeded": True, "result": {"success": True, "data": {
                "image": {"path": "step.png", "image_base64": "iVBORstep", "ui_panels": 1},
                "captures": [{"path": "step.png", "why": "end"}],
            }}},
            {"tool": "play_capture", "callSucceeded": False, "error": "camera not found"},
            {"tool": "execute_code", "callSucceeded": True, "result": {"success": True, "data": {
                "result": 42,
            }, "capture": {"path": "code.jpg", "image_base64": "/9j/code", "mime": "image/jpeg",
                           "blank": True, "blank_reason": ["No visible renderers."]}}},
            {"tool": "play_capture", "callSucceeded": True, "result": {"success": True, "data": {
                "path": "capture.png", "image_base64": "iVBORcapture", "mime": "image/png", "play_mode": False,
            }}},
            {"tool": "manage_sprite", "callSucceeded": True, "result": {
                "success": True, "path": "Assets/Sprite.png", "image_base64": "data:image/png;base64,iVBORsprite",
            }},
            {"tool": "play_run", "callSucceeded": True, "result": {"success": True, "data": {
                "image_base64": "/9j/sheet",
                "last_frame": {"image_base64": "/9j/frame", "ui_panels": 1},
            }}},
        ],
        "callSuccessCount": 5, "callFailureCount": 1, "parallelApplied": False,
    }}
    expected = copy.deepcopy(reply)
    rows = expected["data"]["results"]
    del rows[0]["result"]["data"]["image"]["image_base64"]
    del rows[2]["result"]["capture"]["image_base64"]
    del rows[3]["result"]["data"]["image_base64"]
    del rows[4]["result"]["image_base64"]
    del rows[5]["result"]["data"]["image_base64"]
    del rows[5]["result"]["data"]["last_frame"]["image_base64"]

    commands = [{"tool": row["tool"], "params": {}} for row in rows]
    text, *images = _send(monkeypatch, reply, commands).content

    assert isinstance(text, TextContent)
    assert json.loads(text.text) == expected
    assert all(isinstance(image, ImageContent) for image in images)
    assert [(image.data, image.mimeType) for image in images] == [
        ("iVBORstep", "image/png"), ("/9j/code", "image/jpeg"), ("iVBORcapture", "image/png"),
        ("iVBORsprite", "image/png"), ("/9j/sheet", "image/jpeg"), ("/9j/frame", "image/jpeg"),
    ]
    assert reply["data"]["results"][2]["result"]["capture"]["image_base64"] == "/9j/code"


def test_batch_without_images_returns_the_original_response(monkeypatch):
    reply = {"success": True, "data": {"results": [
        {"tool": "execute_code", "callSucceeded": True, "result": {
            "success": True, "data": {"result": 42}, "capture_error": "camera not found",
        }},
    ], "callSuccessCount": 1}}
    result = _send(monkeypatch, reply, [{"tool": "execute_code", "params": {}}])

    assert result is reply


def test_batch_failure_rows_keep_counts_and_receive_messages(monkeypatch):
    from transport import unity_transport

    captured = {"path": "retained.png"}
    reply = {"success": False, "error": "Batch failed.", "data": {
        "callSuccessCount": 0, "callFailureCount": 2,
        "results": [
            {"tool": "play_step", "callSucceeded": False, "error": " "},
            {"tool": "play_step", "callSucceeded": False, "result": {
                "success": False, "code": "stalled", "data": {"captures": [captured]},
            }},
        ],
    }}
    monkeypatch.setattr(unity_transport, "_is_http_transport", lambda: False)
    monkeypatch.setattr(tool, "async_send_command_with_retry", AsyncMock(return_value=reply))
    monkeypatch.setattr(tool, "get_unity_instance_from_context", AsyncMock(return_value=None))
    monkeypatch.setattr(tool, "_get_max_commands_from_editor_state", AsyncMock(return_value=25))
    commands = [{"tool": "play_step", "params": {"frames": 1}}] * 2
    result = asyncio.run(tool.batch_execute(CONTEXT, commands=commands))

    assert result["success"] is False
    assert result["data"]["callFailureCount"] == 2
    rows = result["data"]["results"]
    assert rows[0]["message"] == "play_step failed without a reason."
    assert rows[1]["result"]["message"] == "play_step failed without a reason (stalled)."
    assert rows[1]["result"]["data"]["captures"] == [captured]
