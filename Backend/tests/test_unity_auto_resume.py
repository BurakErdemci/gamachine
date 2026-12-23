import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks, HTTPException

from remote.ui_dispatch import REMOTE_DEVICE
from routes import mcp_routes as routes
from unity_ai_mcp import unity_mcp_manager as module


@pytest.fixture
def app(monkeypatch, tmp_path):
    workspace = str(tmp_path / "Game")
    values = {}
    store = SimpleNamespace(get_setting=values.get, set_setting=values.__setitem__,
                            get_last_workspace=Mock(return_value=workspace))
    manager = module.UnityMCPManager()
    monkeypatch.delenv("GAMACHINE_NO_UNITY_MCP", raising=False)
    monkeypatch.setattr(manager, "is_running", Mock(return_value=False))
    monkeypatch.setattr(manager, "start_server", Mock(return_value=True))
    monkeypatch.setattr(manager, "stop_server", Mock())
    monkeypatch.setattr(manager, "package_is_current", Mock(return_value=True))
    monkeypatch.setattr(manager, "install_package", Mock(return_value=True))
    monkeypatch.setattr(manager, "_write_autoconnect_settings", Mock())
    monkeypatch.setattr(routes, "_check_token", Mock())
    monkeypatch.setattr(routes, "_settings_store", store)
    monkeypatch.setattr(routes, "unity_mcp_manager", manager)
    monkeypatch.setattr(routes, "_install_lock", asyncio.Lock())
    monkeypatch.setattr(routes, "_cancelled_presses", routes.OrderedDict())
    monkeypatch.setattr(routes, "project_facts", Mock(return_value={"unity_project": True, "package_present": True}))
    monkeypatch.setattr(routes, "editor_state", Mock(return_value={"editor": "closed", "other_projects": []}))
    return SimpleNamespace(workspace=workspace, manager=manager, store=store, values=values)


async def toggle(workspace, enabled, **options):
    req = routes.MCPToggleRequest(workspace_path=workspace, enabled=enabled, **options)
    return await routes.toggle_unity_mcp(req, BackgroundTasks(), "", None)


async def resume(workspace, tasks=None):
    req = routes.MCPAutoResumeRequest(workspace_path=workspace)
    return await routes.auto_resume_unity(req, tasks if tasks is not None else BackgroundTasks(), "")


@pytest.mark.parametrize("forget", [False, True])
def test_next_backend_recovers_only_saved_user_intent(app, monkeypatch, forget):
    assert asyncio.run(toggle(app.workspace, True, wait_for_editor=True, press_id="press"))["status"] == "started"
    if forget:
        asyncio.run(toggle(app.workspace, False))
    manager = module.UnityMCPManager()
    manager.start_server = Mock(return_value=True)
    manager.is_running = Mock(return_value=False)
    manager.package_is_current = Mock(return_value=True)
    monkeypatch.setattr(routes, "unity_mcp_manager", manager)
    tasks = BackgroundTasks()
    assert asyncio.run(resume(app.workspace, tasks))["status"] == ("skipped" if forget else "started")
    if forget:
        manager.start_server.assert_not_called()
    else:
        manager.start_server.assert_called_once_with(reason="auto_resume")
        assert tasks.tasks[0].kwargs["bring_forward"] is False
        routes.editor_state.assert_called_once_with(app.workspace)
        app.manager.install_package.assert_called_once()


@pytest.mark.parametrize("preserve", [False, True])
def test_cancel_changes_only_the_cancelled_projects_memory(app, preserve):
    other = app.workspace + "-other"
    routes._remember_unity_intent(other, True)
    asyncio.run(toggle(app.workspace, True, wait_for_editor=True, press_id="press"))
    asyncio.run(toggle(app.workspace, False, press_id="press", preserve_memory=preserve))
    expected = [routes._workspace_key(other)]
    if preserve:
        expected.insert(0, routes._workspace_key(app.workspace))
    assert routes._remembered_workspaces() == expected


def test_explicit_cancellation_arriving_before_press_prevents_start_and_forgets(app):
    routes._remember_unity_intent(app.workspace, True)
    asyncio.run(toggle(app.workspace, False, press_id="late"))
    assert asyncio.run(toggle(app.workspace, True, wait_for_editor=True, press_id="late")) == {"status": "cancelled"}
    assert routes._remembered_workspaces() == []
    app.manager.start_server.assert_not_called()


def test_recent_workspaces_are_bounded_and_path_aliases_share_one_entry(app):
    for index in range(201):
        routes._remember_unity_intent(app.workspace + str(index), True)
    routes._remember_unity_intent(app.workspace + "1/.", True)
    remembered = routes._remembered_workspaces()
    assert len(remembered) == 200
    assert remembered[0] == routes._workspace_key(app.workspace + "1")
    assert routes._workspace_key(app.workspace + "0") not in remembered


def test_setting_defaults_on_and_does_not_clear_memory(app):
    routes._remember_unity_intent(app.workspace, True)
    assert asyncio.run(routes.get_unity_auto_resume_setting("")) == {"enabled": True}
    assert asyncio.run(routes.set_unity_auto_resume_setting(routes.MCPAutoResumeSetting(enabled=False), "")) == {
        "enabled": False,
    }
    assert asyncio.run(routes.get_unity_auto_resume_setting("")) == {"enabled": False}
    assert asyncio.run(resume(app.workspace)) == {"status": "skipped"}
    assert routes._remembered_workspaces() == [routes._workspace_key(app.workspace)]
    app.manager.start_server.assert_not_called()


@pytest.mark.parametrize("guard", ["isolated", "active", "different-project", "no-memory"])
def test_resume_does_not_prepare_ineligible_workspaces(app, monkeypatch, guard):
    if guard != "no-memory":
        routes._remember_unity_intent(app.workspace, True)
    if guard == "isolated":
        monkeypatch.setenv("GAMACHINE_NO_UNITY_MCP", "1")
    elif guard == "active":
        app.manager.enabled = True
        app.manager.active_workspace = app.workspace + "-other"
    elif guard == "different-project":
        app.store.get_last_workspace.return_value += "-other"
    assert asyncio.run(resume(app.workspace)) == {"status": "skipped"}
    app.manager.package_is_current.assert_not_called()
    app.manager.start_server.assert_not_called()


@pytest.mark.parametrize("device", ["Phone", "Remote web"])
def test_remote_context_cannot_resume(app, device):
    routes._remember_unity_intent(app.workspace, True)
    token = REMOTE_DEVICE.set(device)
    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(resume(app.workspace))
        assert exc.value.status_code == 403
    finally:
        REMOTE_DEVICE.reset(token)
    app.manager.start_server.assert_not_called()


def test_a_refused_start_does_not_retry_or_prepare_the_editor(app):
    routes._remember_unity_intent(app.workspace, True)
    app.manager.start_server.return_value = False
    assert asyncio.run(resume(app.workspace)) == {"status": "skipped"}
    app.manager.start_server.return_value = True
    assert asyncio.run(resume(app.workspace)) == {"status": "skipped"}
    app.manager.start_server.assert_called_once_with(reason="auto_resume")
    app.manager.install_package.assert_not_called()
    routes.editor_state.assert_not_called()
    assert not app.manager.enabled


@pytest.mark.parametrize("during", ["selection", "user-off", "setting-off"])
def test_resume_rechecks_after_waiting_for_the_disk(app, during):
    routes._remember_unity_intent(app.workspace, True)
    checking = threading.Event()
    release = threading.Event()

    def check_package(_):
        checking.set()
        return release.wait(5)

    app.manager.package_is_current.side_effect = check_package

    async def race():
        pending = asyncio.create_task(resume(app.workspace))
        try:
            assert await asyncio.to_thread(checking.wait, 5)
            if during == "selection":
                app.store.get_last_workspace.return_value += "-other"
            elif during == "user-off":
                await toggle(app.workspace, False)
            else:
                await routes.set_unity_auto_resume_setting(routes.MCPAutoResumeSetting(enabled=False), "")
        finally:
            release.set()
        assert await pending == {"status": "skipped"}

    asyncio.run(race())
    app.manager.start_server.assert_not_called()


def test_resume_neglects_a_project_without_the_current_package(app):
    routes._remember_unity_intent(app.workspace, True)
    app.manager.package_is_current.return_value = False
    assert asyncio.run(resume(app.workspace)) == {"status": "skipped"}
    app.manager.start_server.assert_not_called()
    app.manager.install_package.assert_not_called()
    app.manager._write_autoconnect_settings.assert_not_called()


def test_quiet_readiness_arms_the_existing_bootstrap_for_a_later_editor_open(app, monkeypatch):
    workspace = Path(app.workspace)
    for folder in ("Assets", "ProjectSettings"):
        (workspace / folder).mkdir(parents=True)
    manager = app.manager
    writer = module.UnityMCPManager._write_autoconnect_settings.__get__(manager)
    monkeypatch.setattr(manager, "_write_autoconnect_settings", writer)
    monkeypatch.setattr(manager, "_get_uvx", lambda: "uvx")
    monkeypatch.setattr(manager, "mcp_port", 18937)
    monkeypatch.setattr(manager, "check_health", AsyncMock(return_value=True))
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    focus = Mock()
    monkeypatch.setattr(module, "focus_editor", focus)
    monkeypatch.setattr(module, "_bring_editor_forward", focus)

    routes._remember_unity_intent(app.workspace, True)
    tasks = BackgroundTasks()
    assert asyncio.run(resume(app.workspace, tasks))["status"] == "started"
    path = workspace / "UserSettings" / "Gamachine" / "autoconnect.json"
    assert not path.exists()
    manager.is_running.return_value = True
    readiness = tasks.tasks[0]
    assert asyncio.run(manager.write_autoconnect_when_ready(app.workspace, **readiness.kwargs))
    assert json.loads(path.read_text(encoding="utf-8"))["autoStart"] is True
    manager.install_package.assert_not_called()
    routes.editor_state.assert_not_called()
    focus.assert_not_called()


def test_stopping_a_started_resume_forgets_only_its_workspace(app):
    other = app.workspace + "-other"
    routes._remember_unity_intent(other, True)
    routes._remember_unity_intent(app.workspace, True)
    started = asyncio.run(resume(app.workspace))
    assert started["status"] == "started"
    assert asyncio.run(toggle(app.workspace + "/.", False, generation=started["generation"])) == {"status": "stopped"}
    assert routes._remembered_workspaces() == [routes._workspace_key(other)]
    assert asyncio.run(resume(app.workspace)) == {"status": "skipped"}


@pytest.mark.parametrize("package", ["missing", "outdated", "changed", "current"])
def test_current_package_check_is_read_only(tmp_path, package):
    manager = module.UnityMCPManager()
    manager.project_root = str(tmp_path / "app")
    source = tmp_path / "app" / "unity-mcp" / "MCPForUnity"
    source.mkdir(parents=True)
    source_file = source / "package.json"
    source_file.write_text("{}", encoding="utf-8")
    workspace = tmp_path / "Game"
    for folder in ("Assets", "ProjectSettings", "Packages"):
        (workspace / folder).mkdir(parents=True)
    (workspace / "Packages" / "manifest.json").write_text("{}", encoding="utf-8")
    if package != "missing":
        target = workspace.joinpath(*module._PACKAGE_DIR)
        target.mkdir()
        installed = target / "package.json"
        installed.write_bytes(source_file.read_bytes())
        record = {"sourceDigest": module._tree_digest(str(source)), "files": {
            "package.json": module._file_hash(installed),
        }}
        (target / module._FILES_RECORD).write_text(json.dumps(record), encoding="utf-8")
        if package == "outdated":
            source_file.write_text('{"version":"2"}', encoding="utf-8")
        elif package == "changed":
            installed.write_text('{"changed":true}', encoding="utf-8")

    def snapshot():
        return {file.relative_to(workspace): file.read_bytes() for file in workspace.rglob("*") if file.is_file()}

    before = snapshot()
    assert manager.package_is_current(str(workspace)) is (package == "current")
    assert snapshot() == before
