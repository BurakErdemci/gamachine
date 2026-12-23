"""Contract for background play_run transport, validation and images."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.types import ImageContent, TextContent

import services.tools.play_run as tool


CTX = SimpleNamespace()


@pytest.fixture
def sender(monkeypatch):
    fake = AsyncMock(return_value={"success": True, "data": {"status": "running"}})
    monkeypatch.setattr(tool, "send", fake)
    return fake


@pytest.mark.parametrize("kwargs", [
    {"seconds": 0}, {"seconds": 1801}, {"seconds": True}, {"seconds": float("nan")},
    {"seeds": []}, {"seeds": list(range(51))}, {"seeds": [True]},
    {"seconds": 1800, "seeds": [1, 2, 3]},
    {"until": {"hook": "hp", "op": "contains", "value": 0}},
    {"until": {"hook": "hp", "op": "=="}},
    {"sample_seconds": float("inf")}, {"sample_seconds": True},
    {"capture_every_seconds": 0.5}, {"watch": ["hp"] * 21},
    {"autopilot": 1}, {"stop_on_error": "true"}, {"camera": 1},
    {"input": [{"frame": 0, "do": "invalid", "key": "space"}]},
    {"input": [{"frame": 0, "do": "press", "axis": "leftStick/x", "value": float("inf")}]},
    {"seconds": 10**1000}, {"sample_seconds": 10**1000},
])
def test_invalid_start_never_sends(sender, kwargs):
    result = asyncio.run(tool.play_run(CTX, **kwargs))
    assert result["success"] is False
    sender.assert_not_called()


def test_start_forwards_parameters_once(sender):
    params = dict(seconds=60, seeds=[7, 9], autopilot=False,
                  input=[{"frame": 0, "key": "space", "do": "tap"}],
                  until={"hook": "hp", "op": "<=", "value": 0}, stop_on_error=False,
                  watch=["hp"], sample_seconds=2, camera="Main Camera")
    asyncio.run(tool.play_run(CTX, **params))
    sender.assert_awaited_once_with(CTX, "play_run", {"action": "start", "compact": True, **params})


def test_batch_with_capture_interval_never_sends(sender):
    result = asyncio.run(tool.play_run(CTX, seeds=[1, 2], capture_every_seconds=10))
    assert result["success"] is False
    assert result["error"] == (
        "capture_every_seconds applies to a single run; a batch of seeds captures only each run's final frame. "
        "Remove capture_every_seconds or run one seed."
    )
    sender.assert_not_called()


def test_single_seed_with_capture_interval_is_forwarded(sender):
    asyncio.run(tool.play_run(CTX, seeds=[1], capture_every_seconds=10))
    sender.assert_awaited_once_with(CTX, "play_run", {
        "action": "start", "seconds": 120, "seeds": [1], "autopilot": True,
        "stop_on_error": True, "sample_seconds": 5, "capture_every_seconds": 10, "compact": True,
    })


@pytest.mark.parametrize("full", [False, True])
def test_wait_polls_to_done(sender, monkeypatch, full):
    pending = {"success": True, "_mcp_status": "pending", "data": {"status": "running"}}
    done = {"success": True, "data": {"status": "done", "results": []}}
    sender.side_effect = [pending, pending, done]
    monkeypatch.setattr(tool, "sleep", AsyncMock())
    assert asyncio.run(tool.play_run(CTX, action="wait", full=full)) == done
    assert sender.await_count == 3
    params = {"action": "status"} if full else {"action": "status", "compact": True}
    assert all(c.args == (CTX, "play_run", params) for c in sender.await_args_list)


def test_wait_timeout_keeps_last_status(sender, monkeypatch):
    tick = [0.0]
    monkeypatch.setattr(tool, "monotonic", lambda: tick[0])

    async def advance(seconds):
        tick[0] += seconds

    monkeypatch.setattr(tool, "sleep", advance)
    result = asyncio.run(tool.play_run(CTX, action="wait", timeout_seconds=1))
    assert result["data"]["status"] == "running"
    assert result["message"] == "play_run still running after 1 s; call wait again."


@pytest.mark.parametrize("requested, expected", [(-5, 1), (0, 1), (1000, 200)])
def test_wait_clamps_deadline(sender, monkeypatch, requested, expected):
    tick = [0.0]
    monkeypatch.setattr(tool, "monotonic", lambda: tick[0])

    async def advance(_seconds):
        tick[0] += expected

    monkeypatch.setattr(tool, "sleep", advance)
    result = asyncio.run(tool.play_run(CTX, action="wait", timeout_seconds=requested))
    assert result["message"] == f"play_run still running after {expected} s; call wait again."


def test_done_shapes_both_images_without_base64_in_text(sender):
    sender.return_value = {"success": True, "data": {
        "status": "done", "image_base64": "/9j/sheet", "mime": "image/jpeg",
        "last_frame": {"image_base64": "iVBORframe", "mime": "image/png", "path": "frame.png"},
    }}
    result = asyncio.run(tool.play_run(CTX, action="status", full=True))
    images = [c for c in result.content if isinstance(c, ImageContent)]
    assert [c.data for c in images] == ["/9j/sheet", "iVBORframe"]
    text = next(c.text for c in result.content if isinstance(c, TextContent))
    assert "image_base64" not in text
    assert json.loads(text)["data"]["last_frame"]["path"] == "frame.png"
    assert "image_base64" in sender.return_value["data"]["last_frame"]


@pytest.mark.parametrize("options", [{"headless": True}, {"action": "play_bench"}])
def test_headless_start_reuses_the_same_job_and_validation(sender, options):
    asyncio.run(tool.play_run(CTX, seeds=[3, 7], **options))
    params = sender.await_args.args[2]
    assert params["headless"] is True and params["action"] == "start"
    assert params["compact"] is True
    assert params["seeds"] == [3, 7]
    sender.reset_mock()
    for conflict in ({"camera": "Main"}, {"capture_every_seconds": 5}):
        assert asyncio.run(tool.play_run(CTX, **options, **conflict))["success"] is False
    sender.assert_not_called()


def _batch():
    rows = []
    for i in range(8):
        timeline = [{"t": t, "frame": 60 * t, "values": {
            "hp": 100 - t // 2, "score": t * 8 + i, "wave": t // 30,
            "coins": t // 3, "enemies": 12 - t // 12, "won": t == 120,
            "position": {"x": t / 2, "y": 0, "z": i}}} for t in range(0, 121, 5)]
        rows.append({"index": i, "seed": 100 + i, "timeline": timeline,
                     "frames": 7200, "game_seconds": 120, "wall_seconds": 32.1, "speed_x": 3.74,
                     "final_state": timeline[-1]["values"], "stopped_by": "until",
                     "errors": 0, "warnings": 1, "first_errors": [],
                     "captures": [{"frame": 7200, "why": "end", "t": 120,
                                   "path": f"Library/GamachineCaptures/run{i}_end.png"}]})
    return {"success": True, "data": {"job_id": "abc", "status": "done", "runs": 8,
            "summary": {"runs": 8, "by_stopped_by": {"until": 8}, "errors_total": 0},
            "results": rows, "image_base64": "/9j/sheet", "mime": "image/jpeg",
            "sheet_order": [r["captures"][0] for r in rows],
            "last_frame": {"image_base64": "/9j/end", "mime": "image/jpeg", "path": "end.png"}}}


@pytest.mark.parametrize("action", ["wait", "status", "stop"])
def test_compact_batch_keeps_verdict_and_one_preview_with_full_available(sender, action):
    sender.return_value = _batch()
    brief = asyncio.run(tool.play_run(CTX, action=action))
    full = asyncio.run(tool.play_run(CTX, action="status", full=True))
    text, preview = brief.content
    assert preview.data == "/9j/end" and "image_base64" not in text.text
    sizes = len(full.content[0].text.encode()), len(text.text.encode())
    assert sizes[1] < sizes[0] // 5
    data = json.loads(text.text)["data"]
    assert data["summary"] == sender.return_value["data"]["summary"]
    assert data["results"][-1]["seed"] == 107
    assert data["results"][0]["final_state"]["won"]
    assert "timeline" not in data["results"][0]
    assert len(json.loads(full.content[0].text)["data"]["results"][0]["timeline"]) == 25
    assert len(full.content) == 3


def test_compact_status_keeps_last_frame_diagnosis(sender):
    sender.return_value = _batch()
    data = sender.return_value["data"]
    data["results"][0]["captures"][0]["blank_reason"] = ["Different seed."]
    diagnosis = {
        "blank": True, "blank_reason": ["Camera 'Main' has culling mask 0."],
        "shader_errors": ["Material 'Broken' has a shader error."], "ui_panels": 1,
        "hud_note": "UI Toolkit omitted 1 panel: 'Missing'.",
    }
    data["last_frame"].update(diagnosis)
    text, image = asyncio.run(tool.play_run(CTX, action="status")).content

    compact = json.loads(text.text)["data"]
    assert compact["last_frame"] == {
        "path": "end.png", "mime": "image/jpeg", **diagnosis,
    }
    assert image.data == "/9j/end"
    assert "captures" not in compact["results"][-1]


def test_in_progress_and_failed_runs_keep_diagnostics(sender):
    row = {"stopped_by": "error", "errors": 1, "first_errors": [{"message": "missing player"}],
           "captures": [{"error": "camera lost"}], "stop_reason": "exception"}
    sender.return_value = {"success": True, "data": {"status": "running", "completed_results": [row]}}
    result = asyncio.run(tool.play_run(CTX, action="status"))["data"]["completed_results"][0]
    assert result["first_errors"] == row["first_errors"] and result["stop_reason"] == "exception"
    assert result["capture_errors"] == row["captures"]


def test_running_batch_summary_keeps_the_completed_seed_final_capture(sender):
    final = {"why": "end", "path": "Library/GamachineCaptures/run0_end.png", "frame": 120}
    interval = {"why": "interval", "path": "Library/GamachineCaptures/run0_interval.png"}
    failed = {"why": "interval", "error": "camera lost"}
    row = {"index": 0, "seed": 3, "captures": [interval, failed, final]}
    sender.return_value = {"success": True, "data": {"status": "running", "completed_results": [row]}}

    brief = asyncio.run(tool.play_run(CTX, action="status"))["data"]["completed_results"][0]
    assert brief["captures"] == [final]
    assert brief["capture_count"] == 3
    assert brief["capture_errors"] == [failed]
    full = asyncio.run(tool.play_run(CTX, action="status", full=True))
    assert full["data"]["completed_results"] == [row]


@pytest.mark.parametrize("package_compacted", [False, True])
def test_compact_preserves_counts_and_diagnostics_for_both_package_shapes(sender, package_compacted):
    error = {"why": "interval", "error": "camera lost " + "e" * 600 + " at Camera.cs:42"}
    fault = {"why": "fault", "path": "fault.png"}
    final = {"why": "end", "path": "end.png"}
    captures = [{"why": "interval", "path": f"interval{i}.png"} for i in range(37)]
    expected = {"capture_count": 40, "capture_errors": [error], "captures": [fault, final]}
    row = deepcopy(expected) if package_compacted else {"captures": [*captures, error, fault, final]}
    sender.return_value = {"success": True, "data": {"status": "running", "completed_results": [row]}}

    result = asyncio.run(tool.play_run(CTX, action="status"))

    assert result["data"]["completed_results"] == [expected]


def test_description_mentions_completed_results():
    from services.registry import get_registered_tools
    description = next(t["description"] for t in get_registered_tools() if t["name"] == "play_run")
    assert "completed_results" in description


@pytest.mark.parametrize("action", ["stop", "status"])
@pytest.mark.parametrize("full", [False, True])
def test_single_send_actions(sender, action, full):
    asyncio.run(tool.play_run(CTX, action=action, full=full))
    params = {"action": action} if full else {"action": action, "compact": True}
    sender.assert_awaited_once_with(CTX, "play_run", params)
