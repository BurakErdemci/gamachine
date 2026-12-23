import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.types import ImageContent

import services.tools.play_capture as tool


CTX = SimpleNamespace()
EYE = [1, 2, 3]


@pytest.fixture
def send(monkeypatch):
    sender = AsyncMock(return_value={"success": True, "data": {"views": []}})
    monkeypatch.setattr(tool, "send", sender)
    return sender


@pytest.mark.parametrize("views", [
    [],
    [" "],
    [{"camera": " "}],
    [{"camera": "Main", "extra": 0}],
    [{"eye": EYE, "look": EYE}],
    [{"eye": EYE, "look": [0, 0]}],
    [{"eye": EYE, "look": [0, 0, 0], "fov": 180}],
    [{"eye": EYE, "yaw": 90}],
    [{"eye": [1, 2, True], "yaw": 90, "pitch": 0}],
    [{"eye": EYE, "yaw": float("inf"), "pitch": 0}],
    [{"random": True}],
    [{"random": 0}],
    [{"random": 2, "seed": 1.5}],
    [{"random": 12}, {"camera": "Main"}],
    [{"camera": "Main"}] * 13,
])
def test_rejects_bad_views(send, views):
    result = asyncio.run(tool.play_capture(CTX, views=views))
    assert result["success"] is False
    assert "views" in result["error"]
    send.assert_not_awaited()


def test_unknown_keys_list_valid_forms(send):
    result = asyncio.run(tool.play_capture(CTX, views=[{"imaginary": 1}]))
    assert all(key in result["error"] for key in ("camera", "eye", "look", "yaw", "pitch", "random"))


def test_views_and_camera_are_exclusive(send):
    result = asyncio.run(tool.play_capture(CTX, camera="Main", views=[{"random": 1}]))
    assert result["success"] is False
    send.assert_not_awaited()


def test_forwards_all_view_forms_and_shapes_one_image(send):
    views = [
        {"camera": "Main"},
        {"eye": EYE, "look": [0, 0, 0], "fov": 60},
        {"eye": EYE, "yaw": 90, "pitch": 0},
        {"random": 6, "seed": 1},
    ]
    rows = [{"number": 1, "error": "gone"}, {"number": 2, "path": "full.png"}]
    send.return_value = {"success": True, "data": {
        "views": rows, "image_base64": "iVBORsheet", "mime": "image/png",
    }}
    result = asyncio.run(tool.play_capture(CTX, views=views, format="png"))
    send.assert_awaited_once_with(CTX, "play_capture",
                                  {"views": views, "format": "png", "max_size": 1280})
    reply, image = result.content
    assert json.loads(reply.text) == {"success": True, "data": {"views": rows, "mime": "image/png"}}
    assert isinstance(image, ImageContent) and image.data == "iVBORsheet"
    assert send.return_value["data"]["image_base64"] == image.data


def test_single_capture_without_views_keeps_legacy_reply(send):
    send.return_value = {"success": True, "data": {"path": "full.png", "width": 640}}
    assert asyncio.run(tool.play_capture(CTX)) is send.return_value
    send.assert_awaited_once_with(CTX, "play_capture", {"format": "jpeg", "max_size": 640})


@pytest.mark.parametrize("resolution", [[], [64], [64, 64, 64], [63, 64], [64, 3841],
                                         [True, 64], [64.0, 64], ["64", 64], (64, 64), "64x64"])
def test_resolution_requires_two_in_range_integers(send, resolution):
    result = asyncio.run(tool.play_capture(CTX, resolution=resolution))
    assert result["success"] is False
    assert result["error"] == "resolution must be [width, height] with two integers in 64..3840."
    send.assert_not_awaited()


@pytest.mark.parametrize(("view_params", "max_size"), [({"camera": "Main"}, 640), ({"views": ["Main"]}, 1280)])
def test_forwards_resolution_independently_of_preview_size(send, view_params, max_size):
    resolution = [3840, 64]
    result = asyncio.run(tool.play_capture(CTX, resolution=resolution, **view_params))
    assert result["success"] is True
    send.assert_awaited_once_with(
        CTX, "play_capture", {**view_params, "format": "jpeg", "max_size": max_size, "resolution": resolution},
    )


def test_views_on_older_package_refuses_single_image(send):
    send.return_value = {"success": True, "data": {"path": "full.png", "image_base64": "iVBORold"}}
    result = asyncio.run(tool.play_capture(CTX, views=[{"random": 1}], max_size=640))
    assert result["success"] is False
    assert "views" in result["error"] and "package" in result["error"]
    assert send.await_args.args[2]["max_size"] == 640


def test_views_preserve_unity_errors(send):
    send.return_value = {"success": False, "error": "Capture failed."}
    assert asyncio.run(tool.play_capture(CTX, views=[{"random": 1}])) is send.return_value




def test_camera_name_string_is_forwarded(send):
    result = asyncio.run(tool.play_capture(CTX, views=["Main"]))
    assert result["success"] is True
    send.assert_awaited_once_with(CTX, "play_capture", {"format": "jpeg", "max_size": 1280, "views": ["Main"]})
