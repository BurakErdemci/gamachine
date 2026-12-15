"""Tests for warning summarization and include_warnings opt-in on compile_status and refresh_unity."""
from __future__ import annotations

import json
import pytest

import services.tools.compile_status as cs
from services.tools.refresh_unity import refresh_unity

from .test_helpers import DummyContext


def _make_warning(index: int) -> dict[str, object]:
    line = 10 + index
    file_path = f"Assets/Scripts/Gameplay/WarningHost{index:02d}.cs"
    return {
        "code": "CS0618",
        "file": file_path,
        "line": line,
        "column": 13,
        "message": (
            f"{file_path}({line},13): warning CS0618: "
            "'UnityEngine.Object.FindObjectOfType<T>()' is obsolete: "
            "'Object.FindObjectOfType has been deprecated. Use Object.FindFirstObjectByType instead.'"
        ),
        "assembly": "Assembly-CSharp",
    }


def _make_error(index: int) -> dict[str, object]:
    line = 20 + index
    file_path = f"Assets/Scripts/Errors/Broken{index:02d}.cs"
    return {
        "code": "CS0246",
        "file": file_path,
        "line": line,
        "column": 9,
        "message": (
            f"{file_path}({line},9): error CS0246: "
            f"The type or namespace name 'MissingType{index}' could not be found"
        ),
        "assembly": "Assembly-CSharp",
    }


def _status(
    epoch: int,
    *,
    finished: int | None = None,
    compiling: bool = False,
    failed: bool = False,
    errors: list[dict[str, object]] | None = None,
    warnings: list[dict[str, object]] | None = None,
    warning_count: int | None = None,
    reloaded: bool = True,
    changed: int = 0,
) -> dict[str, object]:
    err_list = list(errors or [])
    warn_list = list(warnings or [])
    return {
        "is_compiling": compiling,
        "is_updating": False,
        "compilation_failed_now": failed,
        "epoch": epoch,
        "finished_epoch": epoch if finished is None else finished,
        "last_failed": failed,
        "error_count": len(err_list),
        "warning_count": len(warn_list) if warning_count is None else warning_count,
        "errors": err_list,
        "warnings": warn_list,
        "started_at": 1765791950000,
        "finished_at": 1765791951200,
        "reloaded_at": 1765791952000,
        "reload_done_after_finish": reloaded,
        "now": 1765791952500,
        "scripts_changed_since_compile": {"count": changed, "paths": [], "scan_ms": 1.25},
    }


class _FakeEditor:
    def __init__(self, statuses: list[dict[str, object]]):
        self.statuses = statuses
        self.index = 0

    def _next_status(self) -> dict[str, object]:
        st = self.statuses[min(self.index, len(self.statuses) - 1)]
        self.index += 1
        return st

    async def send(self, command_type: str, params: dict | None = None, **_kwargs):
        if command_type == "get_compile_status":
            return {"success": True, "message": "Retrieved compile status.", "data": dict(self._next_status())}
        if command_type == "refresh_unity":
            return {
                "success": True,
                "message": "Refresh requested.",
                "data": {
                    "refresh_triggered": True,
                    "compile_requested": (params or {}).get("compile") == "request",
                    "resulting_state": "compiling",
                },
            }
        if command_type == "get_editor_state":
            return {
                "success": True,
                "data": {"advice": {"ready_for_tools": True, "blocking_reasons": []}},
            }
        raise AssertionError(f"unexpected command {command_type}")


@pytest.fixture
def fake_editor(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from core.config import config
    import transport.legacy.unity_connection as legacy
    import services.resources.editor_state as editor_state

    monkeypatch.setattr(config, "transport_mode", "stdio")
    monkeypatch.setattr(cs, "POLL_S", 0.002)
    monkeypatch.setattr(cs, "RETRY_DELAY_S", 0.002)
    monkeypatch.setattr(cs, "START_WINDOW_S", 0.15)
    monkeypatch.setattr(cs, "MAX_WAIT_S", 1.5)

    def make(statuses: list[dict[str, object]]) -> _FakeEditor:
        editor = _FakeEditor(statuses)
        monkeypatch.setattr(legacy, "async_send_command_with_retry", editor.send)
        monkeypatch.setattr(editor_state, "async_send_command_with_retry", editor.send)
        return editor

    return make


@pytest.mark.asyncio
async def test_compile_status_12_warnings_returns_first_5_count_and_hint(fake_editor):
    twelve = [_make_warning(i) for i in range(12)]
    raw_status = _status(6, warnings=twelve)
    fake_editor([raw_status])

    resp = await cs.compile_status(DummyContext())
    data = resp["data"]

    assert resp["success"] is True
    assert data["verdict"] == "clean"
    assert data["warning_count"] == 12
    assert data["warnings"] == twelve[:5]
    assert "include_warnings=true" in data["warnings_hint"]
    assert "\n" not in data["warnings_hint"]
    assert "warnings" not in data["status"]

    # Confirm measurable payload reduction vs dumping all 12 warnings inside status.
    before_like = {
        "success": True,
        "message": "compile verdict: clean",
        "data": {
            "verdict": "clean",
            "epoch": raw_status["epoch"],
            "finished_epoch": raw_status["finished_epoch"],
            "scripts_changed_since_compile": raw_status["scripts_changed_since_compile"],
            "error_count": 0,
            "warning_count": 12,
            "status": raw_status,
        },
    }
    before_bytes = len(json.dumps(before_like).encode("utf-8"))
    after_bytes = len(json.dumps(resp).encode("utf-8"))
    assert after_bytes < before_bytes


@pytest.mark.asyncio
async def test_compile_status_include_warnings_true_returns_all_12(fake_editor):
    twelve = [_make_warning(i) for i in range(12)]
    fake_editor([_status(6, warnings=twelve)])

    resp = await cs.compile_status(DummyContext(), include_warnings=True)
    data = resp["data"]

    assert data["verdict"] == "clean"
    assert data["warning_count"] == 12
    assert data["warnings"] == twelve
    assert "warnings_hint" not in data
    assert "warnings" not in data["status"]


@pytest.mark.asyncio
async def test_compile_status_errors_never_truncated_while_warnings_trimmed(fake_editor):
    thirty_errors = [_make_error(i) for i in range(30)]
    twelve_warnings = [_make_warning(i) for i in range(12)]
    fake_editor([_status(6, failed=True, errors=thirty_errors, warnings=twelve_warnings, reloaded=False)])

    resp = await cs.compile_status(DummyContext())
    data = resp["data"]

    assert data["verdict"] == "errors"
    assert data["error_count"] == 30
    assert data["errors"] == thirty_errors
    assert data["warning_count"] == 12
    assert data["warnings"] == twelve_warnings[:5]
    assert "include_warnings=true" in data["warnings_hint"]


@pytest.mark.asyncio
async def test_compile_status_clean_without_warnings_unchanged(fake_editor):
    fake_editor([_status(6, warnings=[])])

    resp = await cs.compile_status(DummyContext())
    data = resp["data"]

    assert data["verdict"] == "clean"
    assert data["error_count"] == 0
    assert data["warning_count"] == 0
    assert "warnings" not in data
    assert "warnings_hint" not in data
    assert data["status"]["warnings"] == []


@pytest.mark.asyncio
async def test_compile_status_5_or_fewer_warnings_has_no_truncation_hint(fake_editor):
    three = [_make_warning(i) for i in range(3)]
    fake_editor([_status(6, warnings=three)])

    resp = await cs.compile_status(DummyContext())
    data = resp["data"]

    assert data["verdict"] == "clean"
    assert data["warning_count"] == 3
    assert data["warnings"] == three
    assert "warnings_hint" not in data


@pytest.mark.asyncio
async def test_refresh_unity_12_warnings_returns_first_5_count_and_hint(fake_editor):
    twelve = [_make_warning(i) for i in range(12)]
    fake_editor([
        _status(5),
        _status(6, finished=5, compiling=True),
        _status(6, warnings=twelve, reloaded=True),
    ])

    resp = await refresh_unity(DummyContext(), compile="request")
    payload = resp.model_dump() if hasattr(resp, "model_dump") else resp
    compile_data = payload["data"]["compile"]

    assert payload["success"] is True
    assert compile_data["verdict"] == "clean"
    assert compile_data["warning_count"] == 12
    assert compile_data["warnings"] == twelve[:5]
    assert "include_warnings=true" in compile_data["warnings_hint"]
    assert "\n" not in compile_data["warnings_hint"]


@pytest.mark.asyncio
async def test_refresh_unity_include_warnings_true_returns_all_12(fake_editor):
    twelve = [_make_warning(i) for i in range(12)]
    fake_editor([
        _status(5),
        _status(6, finished=5, compiling=True),
        _status(6, warnings=twelve, reloaded=True),
    ])

    resp = await refresh_unity(DummyContext(), compile="request", include_warnings=True)
    payload = resp.model_dump() if hasattr(resp, "model_dump") else resp
    compile_data = payload["data"]["compile"]

    assert compile_data["verdict"] == "clean"
    assert compile_data["warning_count"] == 12
    assert compile_data["warnings"] == twelve
    assert "warnings_hint" not in compile_data


@pytest.mark.asyncio
async def test_refresh_unity_errors_never_truncated_while_warnings_trimmed(fake_editor):
    thirty_errors = [_make_error(i) for i in range(30)]
    twelve_warnings = [_make_warning(i) for i in range(12)]
    fake_editor([
        _status(5),
        _status(6, finished=5, compiling=True),
        _status(6, failed=True, errors=thirty_errors, warnings=twelve_warnings, reloaded=False),
    ])

    resp = await refresh_unity(DummyContext(), compile="request")
    payload = resp.model_dump() if hasattr(resp, "model_dump") else resp
    compile_data = payload["data"]["compile"]

    assert compile_data["verdict"] == "errors"
    assert compile_data["error_count"] == 30
    assert compile_data["errors"] == thirty_errors
    assert compile_data["warning_count"] == 12
    assert compile_data["warnings"] == twelve_warnings[:5]
    assert "include_warnings=true" in compile_data["warnings_hint"]


@pytest.mark.asyncio
async def test_refresh_unity_clean_without_warnings_unchanged(fake_editor):
    fake_editor([
        _status(5),
        _status(6, finished=5, compiling=True),
        _status(6, warnings=[], reloaded=True),
    ])

    resp = await refresh_unity(DummyContext(), compile="request")
    payload = resp.model_dump() if hasattr(resp, "model_dump") else resp
    compile_data = payload["data"]["compile"]

    assert compile_data["verdict"] == "clean"
    assert compile_data["error_count"] == 0
    assert compile_data["warning_count"] == 0
    assert "warnings" not in compile_data
    assert "warnings_hint" not in compile_data
