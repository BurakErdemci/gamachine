"""Action metadata survives the transport wrapper on image replies."""
import asyncio
import json

from fastmcp.tools import ToolResult
from mcp.types import ImageContent, TextContent

from services.tools._playtest_common import image_result
from transport.unity_transport import _record_action_meta, carry_action_meta


def test_image_reply_preserves_action_meta_with_dict_merge_rules():
    undo = {"action_id": "captured-action", "undoable": "partial"}
    images = [
        ImageContent(type="image", data="aGVsbG8=", mimeType="image/png"),
        ImageContent(type="image", data="d29ybGQ=", mimeType="image/png"),
    ]

    @carry_action_meta
    async def capture(text):
        _record_action_meta({"undo": undo, "warnings": ["already shown", "from Unity"]})
        return image_result(text, images)

    reply = asyncio.run(capture({"success": True, "data": {"frame": 12}}))
    text, *returned_images = reply.content
    assert json.loads(text.text) == {
        "success": True, "data": {"frame": 12}, "undo": undo,
        "warnings": ["already shown", "from Unity"],
    }
    assert returned_images == images

    local_undo = {"action_id": "existing"}
    text = {"undo": local_undo, "warnings": ["already shown", "from tool"]}
    reply = asyncio.run(capture(text))
    assert json.loads(reply.content[0].text) == {
        "undo": local_undo, "warnings": ["already shown", "from tool", "from Unity"],
    }
    assert text["warnings"] == ["already shown", "from tool"]


def test_non_json_text_and_non_object_json_remain_intact():
    image = ImageContent(type="image", data="aGVsbG8=", mimeType="image/png")
    content = [
        TextContent(type="text", text="caption"),
        TextContent(type="text", text="[1,2]"),
        image,
    ]

    @carry_action_meta
    async def capture():
        _record_action_meta({"undo": {"action_id": "capture"}})
        return ToolResult(content=content)

    assert asyncio.run(capture()).content == content
