"""Capture shaping preserves Unity's compact, optional diagnosis."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.registry import get_registered_tools
import services.tools._playtest_common as common
import services.tools.execute_code as execute
import services.tools.play_capture as capture
import services.tools.play_run as run
import services.tools.play_step as step


CTX = SimpleNamespace()
NOTE = "Material 'Wall' has a normal map with _NORMALMAP off; enable _NORMALMAP."
IMAGE = {"image_base64": "aGVsbG8=", "mime": "image/png"}


def test_capture_description_names_no_effect():
    entry = next(t for t in get_registered_tools() if t["name"] == "play_capture")
    assert "no_effect" in entry["description"]


@pytest.mark.parametrize("tool", ["capture", "views", "step", "run", "execute"])
@pytest.mark.parametrize("has_fault", [False, True])
def test_optional_no_effect_survives_capture_shaping(monkeypatch, tool, has_fault):
    fields = {**IMAGE, **({"no_effect": [NOTE]} if has_fault else {})}
    reply = {"success": True}
    if tool in {"capture", "views"}:
        if tool == "views":
            fields["views"] = [{"path": "first.png"}, {"path": "second.png"}]
        reply["data"] = fields
        monkeypatch.setattr(capture, "send", AsyncMock(return_value=reply))
        result = asyncio.run(capture.play_capture(
            CTX, **({"views": [{"camera": "Main"}, {"camera": "Side"}]} if tool == "views" else {}),
        ))
        key_path = ("data",)
    elif tool == "step":
        reply["data"] = {"image": fields}
        monkeypatch.setattr(common, "send_with_unity_instance", AsyncMock(return_value=reply))
        monkeypatch.setattr(common, "get_unity_instance_from_context", AsyncMock(return_value="unity"))
        result = asyncio.run(step.play_step(CTX, frames=1, capture="end"))
        key_path = ("data", "image")
    elif tool == "run":
        reply["data"] = {"status": "done", "last_frame": fields}
        monkeypatch.setattr(run, "send", AsyncMock(return_value=reply))
        result = asyncio.run(run.play_run(CTX, action="status"))
        key_path = ("data", "last_frame")
    else:
        reply["capture"] = fields
        monkeypatch.setattr(execute, "get_unity_instance_from_context", AsyncMock(return_value="unity"))
        monkeypatch.setattr(execute, "send_with_unity_instance", AsyncMock(return_value=reply))
        result = asyncio.run(execute.execute_code(CTX, action="execute", code="return 1;", capture=True))
        key_path = ("capture",)

    text, image = result.content
    assert image.data == IMAGE["image_base64"]
    data = json.loads(text.text)
    for key in key_path:
        data = data[key]
    assert data.get("no_effect") == ([NOTE] if has_fault else None)
    assert text.text.count('"no_effect"') == int(has_fault)
