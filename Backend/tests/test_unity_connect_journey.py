"""One press connects: the toggle may prepare the project before its editor is open, and the status
poll carries what the connection card says. No editor, server or port is touched."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks, HTTPException

import routes.mcp_routes as mr
from unity_ai_mcp import unity_mcp_manager as module
from unity_ai_mcp import unity_project_presence as presence
from unity_ai_mcp.editor_log import bridge_compile_errors, project_compile_errors


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "Arena"
    for folder in ("Assets", "ProjectSettings", "Packages"):
        (path / folder).mkdir(parents=True)
    return path


@pytest.fixture
def manager(monkeypatch):
    fake = Mock(mcp_port=0, last_error=None, last_install_error=None, generation=0, enabled=False,
                active_workspace=None, active_press=None, press_owner=None,
                active_press_generation=None, press_origin=None)
    fake.mcp_lock = asyncio.Lock()
    fake.is_running.return_value = False
    fake.is_unity_running.return_value = False
    fake.start_server.return_value = True
    def install(workspace, *, write_autoconnect):
        from pathlib import Path
        Path(workspace).joinpath(*mr._PACKAGE_DIR).mkdir(exist_ok=True)
        return True
    fake.install_package.side_effect = install
    monkeypatch.setattr(mr, "unity_mcp_manager", fake)
    monkeypatch.setattr(mr, "unity_mcp_disabled", lambda: False)
    monkeypatch.setattr(mr, "_check_token", lambda token: None)
    monkeypatch.setattr(mr, "refresh_process_table", lambda **kwargs: None)
    monkeypatch.setattr(mr, "_start_scan", lambda: None)
    monkeypatch.setattr(mr, "_process_table", None)
    return fake


def _editors(monkeypatch, *commands):
    monkeypatch.setattr(mr, "_unity_editors", lambda **kwargs: [(command, 7) for command in commands])


def _press(project, **extra):
    tasks = BackgroundTasks()
    request = mr.MCPToggleRequest(enabled=True, workspace_path=str(project), **extra)
    return asyncio.run(mr.toggle_unity_mcp(request, tasks, "")), tasks


def test_a_press_with_the_editor_closed_prepares_the_project(project, manager, monkeypatch):
    _editors(monkeypatch)
    answer, tasks = _press(project, wait_for_editor=True)
    assert answer["status"] == "started" and answer["editor"] == "closed" and answer["package_added"] is True
    manager.install_package.assert_called_once()
    # Raising a window minutes after the press would take the user's focus away.
    assert tasks.tasks[0].kwargs["bring_forward"] is False
    assert tasks.tasks[0].kwargs["timeout"] >= 600


def test_an_editor_already_on_its_way_is_reported_so_no_second_one_starts(project, manager, monkeypatch):
    _editors(monkeypatch, f'"C:/U/Unity.exe" -projectPath "{project}" -useHub')
    (project / "Packages" / "com.coplaydev.unity-mcp").mkdir()
    answer, _ = _press(project, wait_for_editor=True)
    assert answer["editor"] == "opening" and answer["package_added"] is False


def test_an_open_editor_still_comes_forward_on_the_press(project, manager, monkeypatch):
    _editors(monkeypatch)
    monkeypatch.setattr(presence, "editor_pid", lambda path: 4242)
    answer, tasks = _press(project, wait_for_editor=True)
    assert answer["editor"] == "open"
    assert tasks.tasks[0].kwargs["bring_forward"] is True


def test_without_the_flag_a_closed_editor_is_still_refused(project, manager):
    with pytest.raises(HTTPException) as refused:
        _press(project)
    assert refused.value.status_code == 409
    manager.start_server.assert_not_called()


def test_the_status_carries_the_project_facts_and_the_other_projects(project, manager, monkeypatch, tmp_path):
    other = tmp_path / "Orman"
    other.mkdir()
    manager.get_status = AsyncMock(side_effect=lambda: {"status": "off"})
    _editors(monkeypatch, f'"C:/U/Unity.exe" -projectPath "{other}"', f'"C:/U/Unity.exe" -batchmode -projectPath "{tmp_path}"')
    status = asyncio.run(mr.get_unity_mcp_status(workspace=str(project), x_session_token=""))
    assert (status["unity_project"], status["package_present"], status["opened_before"]) == (True, False, False)
    assert status["other_projects"] == ["Orman"]
    _editors(monkeypatch)
    plain = asyncio.run(mr.get_unity_mcp_status(workspace=str(other), x_session_token=""))
    assert plain["unity_project"] is False and "other_projects" not in plain


def test_the_projects_own_errors_are_named_apart_from_ours(tmp_path):
    log = tmp_path / "Editor.log"
    log.write_text("[ScriptCompilation] Requested script compilation because: x\n"
                   "Assets/Scripts/Player.cs(12,8): error CS1002: ; expected\n"
                   "Packages\\com.coplaydev.unity-mcp\\Editor\\A.cs(1,1): error CS0246: no\n", encoding="utf-8")
    assert project_compile_errors(str(log)) == ["Player.cs(12,8): error CS1002: ; expected"]
    assert bridge_compile_errors(str(log)) == ["A.cs(1,1): error CS0246: no"]


def test_project_errors_count_only_until_our_package_is_compiled(project):
    manager = module.UnityMCPManager()
    manager.active_workspace = str(project)
    assert manager._package_waits_for_compile() is False
    (project / "Packages" / "com.coplaydev.unity-mcp").mkdir()
    assert manager._package_waits_for_compile() is True
    built = project / "Library" / "ScriptAssemblies"
    built.mkdir(parents=True)
    (built / "MCPForUnity.Editor.dll").write_bytes(b"")
    assert manager._package_waits_for_compile() is False


def test_focus_reports_false_without_an_open_editor(project, monkeypatch):
    monkeypatch.setattr(module.sys, "platform", "win32")
    assert module.focus_editor(str(project)) is False


def test_legacy_start_does_not_expose_a_second_prepare_entry_point():
    from inspect import signature

    assert "wait_for_editor" not in signature(mr.start_mcp_for).parameters


@pytest.mark.parametrize("command", ['', 'Unity.exe'])
def test_editor_with_no_readable_project_leaves_an_unknown_scan(project, monkeypatch, command):
    _editors(monkeypatch, command)
    monkeypatch.setattr(presence, "editor_pid", lambda workspace: None)
    assert mr.editor_state(str(project)) == {"editor": "unknown", "other_projects": []}


def test_windows_editor_without_cim_details_is_not_reported_closed(project, monkeypatch):
    from types import SimpleNamespace

    rows = Mock(side_effect=[SimpleNamespace(stdout='"Unity.exe","420"'), SimpleNamespace(stdout="")])
    monkeypatch.setattr(mr.sys, "platform", "win32")
    monkeypatch.setattr(mr, "_query", rows)
    monkeypatch.setattr(mr, "_unity_editors", lambda **options: mr._read_unity_editors())
    monkeypatch.setattr(presence, "editor_pid", lambda workspace: None)

    assert mr.editor_state(str(project)) == {"editor": "unknown", "other_projects": []}
    assert [call.args[0][0] for call in rows.call_args_list] == ["tasklist", "powershell"]
