"""Check the scene visit wire contract with a fake editor."""
import asyncio
import json
from types import SimpleNamespace

from mcp.types import ImageContent
import pytest

from services.registry.tool_actions import READ, WRITE, classify, is_critical
from services.protection_rules import user_only_refusal
from services.tools import _playtest_common as common
from services.tools.scene_visit import scene_visit

SCENE = "Assets/Scenes/Level.unity"
STEPS = [{"tool": "manage_gameobject", "params": {"action": "create", "name": "Cube"}}]
IMAGE = "iVBORw0KGgo="


@pytest.fixture
def unity(monkeypatch):
    calls, replies = [], []

    async def get_instance(ctx):
        return "Editor@123"

    async def send(sender, instance, tool, params):
        calls.append((sender, instance, tool, params))
        return replies.pop(0)

    monkeypatch.setattr(common, "get_unity_instance_from_context", get_instance)
    monkeypatch.setattr(common, "send_with_unity_instance", send)
    return calls, replies


def test_edit_payload_and_inline_picture(unity):
    calls, replies = unity
    replies.append({"success": True, "data": {"saved": True, "imageBase64": IMAGE}})
    result = asyncio.run(scene_visit(SimpleNamespace(), "edit", SCENE, steps=STEPS, max_resolution=512))
    assert len(calls) == 1
    sender, instance, tool, payload = calls[0]
    assert sender.keywords == {"retry_on_reload": False}
    assert (instance, tool) == ("Editor@123", "scene_visit")
    request_id = payload["requestId"]
    assert len(request_id) == 32
    assert payload == {
        "action": "edit", "target": SCENE, "steps": STEPS, "capture": True,
        "maxResolution": 512, "requestId": request_id,
    }
    assert json.loads(result.content[0].text)["data"] == {"requestId": request_id, "saved": True}
    picture = result.content[1]
    assert isinstance(picture, ImageContent)
    assert (picture.mimeType, picture.data) == ("image/png", IMAGE)


def test_failed_picture_keeps_the_saved_edit_reply(unity):
    calls, replies = unity
    data = {"saved": True, "capture_error": "No picture: the graphics card did not draw the frame."}
    replies.append({"success": True, "data": data.copy()})
    assert asyncio.run(scene_visit(SimpleNamespace(), "edit", SCENE, request_id="visit_123")) == {
        "success": True, "data": {**data, "requestId": "visit_123"},
    }
    assert len(calls) == 1


def test_lost_reply_queries_status_without_resending(unity):
    calls, replies = unity
    stored = {"success": True, "data": {"saved": True, "requestId": "visit_123"}}
    replies.extend([
        {"success": False, "hint": "retry"},
        {"success": True, "data": {"status": "finished", "reply": stored}},
    ])
    assert asyncio.run(scene_visit(SimpleNamespace(), "edit", SCENE, request_id="visit_123")) == stored
    assert [(tool, params["action"]) for _, _, tool, params in calls] == [
        ("scene_visit", "edit"), ("scene_visit", "status"),
    ]
    assert calls[1][3] == {"action": "status", "requestId": "visit_123"}


@pytest.mark.parametrize("kwargs", [
    {"steps": STEPS * 61}, {"steps": [{"tool": "", "params": {}}]},
    {"steps": [{"tool": "manage_gameobject", "params": []}]},
    {"request_id": "short"}, {"max_resolution": 0},
    {"steps": [{"tool": "manage_gameobject", "params": {"unity_instance": "Other"}}]},
])
def test_invalid_shape_is_rejected_before_dispatch(unity, kwargs):
    calls, _ = unity
    reply = asyncio.run(scene_visit(SimpleNamespace(), "edit", SCENE, **kwargs))
    assert reply["success"] is False
    assert calls == []


def test_ledger_and_fixed_rules_see_scene_steps():
    assert classify("scene_visit", {"action": "status"}) == READ
    for action in ("edit", "copy", "publish", "discard"):
        assert classify("scene_visit", {"action": action, "steps": STEPS}) == WRITE
    assert not is_critical("scene_visit", {"action": "edit", "steps": STEPS})
    for tool in ("delete_script", "unregistered_tool"):
        assert is_critical("scene_visit", {"action": "edit", "steps": [{"tool": tool, "params": {}}]})
    assert user_only_refusal("scene_visit", {"action": "edit", "steps": [{"tool": "gm_editor_select"}]})
