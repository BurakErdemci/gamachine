"""The Unity switch's request scope, measured facts and readiness lifetime."""
import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks, HTTPException

from routes import mcp_routes as routes
from remote import ui_dispatch
from unity_ai_mcp import unity_mcp_manager as module
from unity_ai_mcp import unity_project_presence as presence


@pytest.fixture
def lane(monkeypatch, tmp_path):
    project = tmp_path / "Game"
    for directory in ("Assets", "ProjectSettings", "Packages"):
        (project / directory).mkdir(parents=True)
    manager = Mock(generation=0, mcp_lock=asyncio.Lock(), enabled=False,
                   mcp_port=0, active_workspace=None, active_press=None, press_owner=None,
                   active_press_generation=None, press_origin=None, _autoconnect_workspaces=set())
    manager.is_running.return_value = False
    manager.start_server.return_value = True
    manager.install_package.return_value = True
    manager.write_autoconnect_when_ready = AsyncMock()
    monkeypatch.setattr(routes, "unity_mcp_manager", manager)
    monkeypatch.setattr(routes, "unity_mcp_disabled", lambda: False)
    monkeypatch.setattr(routes, "_check_token", Mock())
    monkeypatch.setattr(routes, "require_saved_workspace_when_remote", Mock())
    monkeypatch.setattr(routes, "_read_unity_editors", lambda: [])
    monkeypatch.setattr(presence, "editor_pid", lambda workspace: None)
    return str(project), manager


def request(project, enabled=True, **options):
    return routes.MCPToggleRequest(enabled=enabled, workspace_path=project, wait_for_editor=enabled, **options)


async def call(req, tasks=None):
    return await routes.toggle_unity_mcp(req, tasks or BackgroundTasks(), "test-session")


@pytest.mark.asyncio
async def test_cancel_stops_the_owned_server_before_copy_returns(lane):
    project, manager = lane
    copying, finish = threading.Event(), threading.Event()
    def install(*args, **kwargs):
        copying.set()
        return finish.wait(5)
    manager.install_package.side_effect = install
    tasks = BackgroundTasks()
    preparation = asyncio.create_task(call(request(project, press_id="copy"), tasks))
    try:
        assert await asyncio.to_thread(copying.wait, 2)
        response = await asyncio.wait_for(call(request(project, False, press_id="copy")), 1)
        assert response["status"] == "stopped"
        manager.stop_server.assert_called_once()
        assert not preparation.done()
    finally:
        finish.set()
        result = await preparation
    assert result["status"] == "cancelled"
    assert not tasks.tasks


@pytest.mark.asyncio
async def test_cancel_after_acceptance_uses_the_returned_generation(lane):
    project, manager = lane
    result = await call(request(project, press_id="accepted"))
    assert result["server_started"] is True
    assert result["generation"] == manager.generation
    assert (await call(request(project, False, press_id="accepted", generation=result["generation"])))["status"] == "stopped"
    manager.stop_server.assert_called_once()


@pytest.mark.asyncio
async def test_stale_stop_never_stops_the_new_projects_server(lane, tmp_path):
    project, manager = lane
    old = await call(request(project, press_id="old"))
    other = tmp_path / "Other"
    for directory in ("Assets", "ProjectSettings", "Packages"):
        (other / directory).mkdir(parents=True)
    await call(request(str(other), press_id="new"))
    result = await call(request(project, False, press_id="old", generation=old["generation"]))
    assert result["status"] == "ignored"
    assert manager.active_workspace == str(other)
    manager.stop_server.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_arriving_first_prevents_the_start(lane):
    project, manager = lane
    await call(request(project, False, press_id="first-cancel"))
    result = await call(request(project, press_id="first-cancel"))
    assert result["status"] == "cancelled"
    manager.start_server.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("already_present", [True, False])
async def test_reusing_server_still_prepares_project_and_reports_real_copy(lane, already_present):
    project, manager = lane
    package = Path(project).joinpath(*routes._PACKAGE_DIR)
    if already_present:
        package.mkdir()
    manager.is_running.return_value = True
    manager.install_package.side_effect = lambda *a, **k: package.mkdir(exist_ok=True) is None
    result = await call(request(project, press_id="reused"))
    assert manager.active_workspace == project
    assert result["package_added"] is (not already_present)
    manager.install_package.assert_called_once_with(project, write_autoconnect=False)
    manager.start_server.assert_not_called()
    cancelled = await call(request(project, False, press_id="reused", generation=result["generation"]))
    assert cancelled["status"] == "cancelled"
    assert manager.generation != result["generation"]
    manager.stop_server.assert_not_called()


@pytest.mark.asyncio
async def test_launch_facts_use_new_scan_after_copy_and_wait_for_an_inflight_scan(lane, monkeypatch):
    project, manager = lane
    copied = threading.Event()
    manager.install_package.side_effect = lambda *a, **k: copied.set() is None
    def scan():
        assert copied.is_set()
        return [(f'Unity -projectPath "{project}Elsewhere"', 10)]
    monkeypatch.setattr(routes, "_read_unity_editors", scan)
    monkeypatch.setattr(routes, "_process_table", (0, []))
    with routes._scan_lock:
        preparation = asyncio.create_task(call(request(project)))
        assert await asyncio.to_thread(copied.wait, 2)
        await asyncio.sleep(0.01)
        assert not preparation.done()
    result = await preparation
    assert result["editor"] == "closed"
    assert result["other_projects"] == ["GameElsewhere"]


@pytest.mark.asyncio
async def test_failed_process_scan_cannot_report_closed(lane, monkeypatch):
    project, _ = lane
    monkeypatch.setattr(routes, "_read_unity_editors", Mock(side_effect=OSError("unreadable")))
    assert (await call(request(project)))["editor"] == "unknown"


@pytest.mark.asyncio
async def test_status_reads_the_editor_table_once_for_both_project_facts(lane, monkeypatch, tmp_path):
    project, manager = lane
    manager.get_status = AsyncMock(return_value={"status": "running"})
    editor_rows = Mock(side_effect=[
        [(f'Unity -projectPath "{project}"', 12), (f'Unity -projectPath "{tmp_path / "Other"}"', 40)],
        [],
    ])
    monkeypatch.setattr(routes, "_unity_editors", editor_rows)

    status = await routes.get_unity_mcp_status(project, "test-session")

    editor_rows.assert_called_once_with()
    assert status["editor_loading_s"] == 12
    assert status["other_projects"] == ["Other"]


@pytest.mark.parametrize("instances,connected", [
    (None, False),
    ([{"project": "Game"}], False),
    ([{"project_path": "elsewhere/Game"}], False),
    ([{"project_path": "{current}"}], True),
])
def test_connection_status_needs_identity_even_with_a_matching_name(lane, instances, connected):
    project, _ = lane
    for entry in instances or ():
        if entry.get("project_path") == "{current}":
            entry["project_path"] = project
    assert routes._workspace_connected(project, instances) is connected


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["_check_token", "require_saved_workspace_when_remote"])
async def test_focus_runs_token_and_workspace_checks_before_raising(lane, monkeypatch, guard):
    project, _ = lane
    monkeypatch.setattr(routes, guard, Mock(side_effect=HTTPException(403)))
    raise_window = Mock()
    monkeypatch.setattr(routes, "focus_editor", raise_window)
    with pytest.raises(HTTPException):
        await routes.focus_unity_editor(routes.MCPFocusRequest(workspace_path=project), "test-session")
    raise_window.assert_not_called()
    if guard == "require_saved_workspace_when_remote":
        routes._check_token.assert_called_once_with("test-session")
        routes.require_saved_workspace_when_remote.assert_called_once_with(project, "test-session")


@pytest.mark.parametrize("code,output,front,front_pid,focused", [
    (0, "true", "ASN:0x0-0x123:", 456, True),
    (0, "true", "ASN:0x0-0x123:", 789, False),
    (0, "true", "unavailable", 456, False),
    (0, "false", "ASN:0x0-0x123:", 456, False),
    (1, "true", "ASN:0x0-0x123:", 456, False),
])
def test_macos_focus_raises_and_verifies_the_selected_process(
    lane, monkeypatch, code, output, front, front_pid, focused,
):
    project, _ = lane
    run = Mock(side_effect=[
        SimpleNamespace(returncode=code, stdout=output),
        SimpleNamespace(stdout=front),
        SimpleNamespace(stdout=f'    pid = {front_pid} !cgsConnection !signalled type="Foreground"\n'),
    ])
    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.setattr(presence, "editor_pid", Mock(return_value=456))
    assert module.focus_editor(project) is focused

    commands = [entry.args[0] for entry in run.call_args_list]
    activation = commands[0]
    assert activation[:4] == ["osascript", "-l", "JavaScript", "-e"]
    assert "runningApplicationWithProcessIdentifier(456)" in activation[4]
    assert "activateWithOptions($.NSApplicationActivateAllWindows)" in activation[4]
    if code != 0 or output != "true":
        assert commands == [activation]
    elif not front.startswith("ASN:"):
        assert commands == [activation, ["/usr/bin/lsappinfo", "front"]]
    else:
        assert commands == [
            activation,
            ["/usr/bin/lsappinfo", "front"],
            ["/usr/bin/lsappinfo", "info", "-only", "pid", front],
        ]


@pytest.mark.parametrize("correct_project,foreground,expected", [(True, 10, True), (True, 99, False), (False, 10, False)])
def test_windows_focus_checks_the_projects_pid_and_foreground_window(lane, monkeypatch, correct_project, foreground, expected):
    import ctypes
    project, _ = lane
    monkeypatch.setattr(module.sys, "platform", "win32")
    monkeypatch.setattr(presence, "editor_pid", Mock(return_value=456))
    command_project = project if correct_project else project + "Elsewhere"
    monkeypatch.setattr(module.subprocess, "run", Mock(return_value=SimpleNamespace(
        stdout=f'Unity.exe -projectPath "{command_project}"')))
    def process_for(_window, out):
        out._obj.value = 456
    def enumerate_windows(callback, data):
        callback(10, data)
    api = SimpleNamespace(
        EnumWindows=Mock(side_effect=enumerate_windows), IsWindowVisible=Mock(return_value=True),
        IsIconic=Mock(return_value=False), SetForegroundWindow=Mock(), GetWindow=Mock(return_value=None),
        GetWindowTextLengthW=Mock(return_value=10), GetWindowThreadProcessId=Mock(side_effect=process_for),
        GetLastActivePopup=Mock(return_value=None), ShowWindow=Mock(), GetForegroundWindow=Mock(return_value=foreground),
    )
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=api), raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *types: lambda callback: callback, raising=False)
    assert module.focus_editor(project) is expected
    if correct_project:
        api.SetForegroundWindow.assert_called_once_with(10)
    else:
        api.SetForegroundWindow.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("own_log", [True, False])
async def test_own_compiler_errors_reach_status_but_a_different_project_does_not(lane, tmp_path, monkeypatch, own_log):
    project, _ = lane
    Path(project).joinpath(*routes._PACKAGE_DIR).mkdir()
    log = tmp_path / "Editor.log"
    log_project = project if own_log else project + "Elsewhere"
    log.write_text(f"COMMAND LINE ARGUMENTS\n-projectPath\n{log_project}\n"
                   "Assets/Player.cs(1,2): error CS1002: ; expected\n", encoding="utf-8")
    manager = module.UnityMCPManager()
    manager.active_workspace = project
    monkeypatch.setattr(manager, "is_running", lambda: True)
    monkeypatch.setattr(manager, "check_health", AsyncMock(return_value=True))
    monkeypatch.setattr(manager, "_note_unity_link", Mock())
    monkeypatch.setattr(module, "editor_log_path", lambda: str(log))
    client = AsyncMock()
    client.__aenter__.return_value.get.return_value = Mock(status_code=200, json=lambda: {"instances": []})
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda: client)
    result = await manager.get_status()
    assert result.get("reason_code") == ("project_compile_failed" if own_log else None)
    assert result.get("reason_lines") == (["Player.cs(1,2): error CS1002: ; expected"] if own_log else None)


@pytest.mark.asyncio
async def test_remote_reply_does_not_own_the_wait_for_healthy_server(lane, monkeypatch):
    project, _ = lane
    manager = module.UnityMCPManager()
    manager.active_workspace = project
    healthy, written = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(manager, "is_running", Mock(return_value=True))
    monkeypatch.setattr(manager, "install_package", Mock(return_value=True))
    monkeypatch.setattr(routes, "unity_mcp_manager", manager)
    monkeypatch.setattr(module, "unity_mcp_disabled", lambda: False)
    async def health():
        return healthy.is_set()
    monkeypatch.setattr(manager, "check_health", health)
    monkeypatch.setattr(manager, "_write_autoconnect_settings", lambda *a, **k: written.set())
    monkeypatch.setattr(ui_dispatch, "BACKGROUND_GRACE_S", 0.01)
    async def app(scope, receive, send):
        tasks = BackgroundTasks()
        await routes.toggle_unity_mcp(request(project), tasks, "test-session")
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"{}"})
        await tasks()
    call = ui_dispatch._AsgiCall(app, {"method": "POST", "path": "/mcp/unity/toggle"}, b"")
    assert (await ui_dispatch.UiDispatcher._read_reply(call))[0] == 200
    call.close(finished=True)
    await asyncio.sleep(0.6)
    assert not written.is_set()
    healthy.set()
    await asyncio.wait_for(written.wait(), timeout=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("switch_projects", [False, True])
async def test_latest_press_can_cancel_a_server_the_first_press_started(lane, tmp_path, switch_projects):
    project, manager = lane
    target = project
    if switch_projects:
        other = tmp_path / "Replacement"
        for folder in ("Assets", "ProjectSettings", "Packages"):
            (other / folder).mkdir(parents=True)
        target = str(other)
    await call(request(project, press_id="first"))
    manager.is_running.return_value = True
    current = await call(request(target, press_id="latest"))

    assert current["server_started"] is False
    assert (await call(request(target, False, press_id="latest", generation=current["generation"])))["status"] == "stopped"
    manager.start_server.assert_called_once()
    manager.stop_server.assert_called_once()
    assert manager.enabled is False
    assert manager.active_workspace is None


@pytest.mark.asyncio
async def test_cancel_restores_the_project_that_owned_the_already_running_connection(lane):
    project, manager = lane
    previous = project + "Previous"
    manager.is_running.return_value = True
    manager.enabled = True
    manager.active_workspace = previous

    current = await call(request(project, press_id="temporary"))
    assert (await call(request(project, False, press_id="temporary", generation=current["generation"])))["status"] == "cancelled"

    assert manager.active_workspace == previous
    assert manager.enabled is True
    manager.stop_server.assert_not_called()


@pytest.mark.asyncio
async def test_stale_press_id_cannot_stop_a_retry_in_the_same_project(lane):
    project, manager = lane
    await call(request(project, press_id="superseded"))
    manager.is_running.return_value = True
    await call(request(project, press_id="current"))

    assert (await call(request(project, False, press_id="superseded")))["status"] == "ignored"
    assert manager.active_press == "current"
    manager.stop_server.assert_not_called()


@pytest.mark.asyncio
async def test_copy_refusal_stops_the_server_this_press_started(lane):
    project, manager = lane
    manager.install_package.return_value = False
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as refused:
        await call(request(project, press_id="refused"), tasks)
    assert refused.value.detail == {"reason_code": "package_install_failed"}
    manager.stop_server.assert_called_once()
    assert manager.enabled is False
    assert manager.active_workspace is None
    assert not tasks.tasks


@pytest.mark.asyncio
async def test_copy_refusal_restores_the_prior_press_and_its_cancellation_token(lane, tmp_path, monkeypatch):
    project, manager = lane
    Path(project).joinpath(*routes._PACKAGE_DIR).mkdir()
    readiness = AsyncMock()
    monkeypatch.setattr(routes, "_schedule_readiness", readiness)
    prior = await call(request(project, press_id="prior"))
    manager.is_running.return_value = True
    manager.install_package.return_value = False
    other = tmp_path / "Refused"
    for folder in ("Assets", "ProjectSettings", "Packages"):
        (other / folder).mkdir(parents=True)

    with pytest.raises(HTTPException) as refused:
        await call(request(str(other), press_id="refused"))
    assert refused.value.detail == {"reason_code": "package_install_failed"}
    assert manager.active_workspace == project
    assert manager.active_press == manager.press_owner == "prior"
    assert manager.enabled is True
    manager.stop_server.assert_not_called()
    assert manager.generation > prior["generation"]
    readiness.assert_awaited_once_with(manager, project, generation=manager.generation,
                                       timeout=routes._SERVER_READY_TIMEOUT_S, bring_forward=False)
    assert (await call(request(project, False, press_id="prior", generation=prior["generation"])))["status"] == "stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["generation", "workspace"])
async def test_status_discards_old_connection_if_ownership_changes_during_project_lookup(lane, monkeypatch, changed):
    project, manager = lane
    manager.active_workspace = project
    manager.get_status = AsyncMock(return_value={
        "status": "connected", "instances": [{"project_path": project}], "dialog": {"title": "Old dialog"},
    })
    reading, finish = threading.Event(), threading.Event()
    project_facts = routes.project_facts

    def delayed_facts(workspace):
        reading.set()
        assert finish.wait(5)
        return project_facts(workspace)

    monkeypatch.setattr(routes, "project_facts", delayed_facts)
    monkeypatch.setattr(routes, "_unity_editors", lambda: [])
    from tools import unity_mcp_tools
    loaded = Mock(return_value=[])
    monkeypatch.setattr(unity_mcp_tools, "get_unity_tool_definitions", loaded)
    monkeypatch.setattr(unity_mcp_tools, "load_unity_tools_async", AsyncMock())
    reading_status = asyncio.create_task(routes.get_unity_mcp_status(project, "test-session"))
    try:
        assert await asyncio.to_thread(reading.wait, 2)
        if changed == "generation":
            manager.generation += 1
        else:
            manager.active_workspace = project + "Other"
    finally:
        finish.set()
        answer = await reading_status

    assert answer["status"] == "unknown"
    assert answer["generation"] is None
    assert not answer.get("workspace_connected")
    assert not answer.get("instances")
    assert "dialog" not in answer
    loaded.assert_not_called()


@pytest.mark.asyncio
async def test_status_only_shows_the_active_projects_dialog(lane, monkeypatch):
    project, manager = lane
    manager.active_workspace = project
    dialog = {"title": "Save changes?", "buttons": ["Save"]}
    manager.get_status = AsyncMock(return_value={"status": "running", "dialog": dialog})
    monkeypatch.setattr(routes, "_unity_editors", lambda: [])

    active = await routes.get_unity_mcp_status(project, "test-session")
    assert active["dialog"] == dialog

    other = await routes.get_unity_mcp_status(project + "Other", "test-session")
    assert other["workspace_active"] is False
    assert "dialog" not in other
