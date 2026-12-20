import asyncio
import os
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

import cli_path


@pytest.fixture
def registry(monkeypatch):
    machine_key = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
    winreg = SimpleNamespace(
        HKEY_CURRENT_USER="HKCU",
        HKEY_LOCAL_MACHINE="HKLM",
        REG_SZ=1,
        REG_EXPAND_SZ=2,
        OpenKey=Mock(side_effect=lambda hive, subkey: nullcontext((hive, subkey))),
        QueryValueEx=Mock(),
        ExpandEnvironmentStrings=Mock(side_effect=lambda value: value.replace("%TOOLS%", os.environ["TOOLS"])),
    )

    values = {
        ("HKCU", "Environment"): (r"c:\FIRST\;C:\Tools\User;C:\Second", winreg.REG_SZ),
        ("HKLM", machine_key): (r"%TOOLS%\Node;C:/tools/user/;%TOOLS%\Other", winreg.REG_EXPAND_SZ),
    }

    def query_value(key, name):
        assert name == "Path"
        return values[key]

    winreg.QueryValueEx.side_effect = query_value
    monkeypatch.setattr(cli_path, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    monkeypatch.setenv("TOOLS", r"C:\Tools")
    return winreg


def test_appends_user_and_machine_paths_once_in_order(monkeypatch, registry):
    original = r"C:\First;C:\Second"
    monkeypatch.setenv("PATH", original)

    cli_path.refresh_path_from_registry()
    cli_path.refresh_path_from_registry()

    assert os.environ["PATH"] == original + r";C:\Tools\User;C:\Tools\Node;C:\Tools\Other"
    assert registry.ExpandEnvironmentStrings.call_count == 2


def test_registry_errors_are_logged_and_leave_path_intact(monkeypatch, registry, caplog):
    monkeypatch.setenv("PATH", r"C:\Existing")
    registry.OpenKey.side_effect = PermissionError("registry denied")

    cli_path.refresh_path_from_registry()

    assert os.environ["PATH"] == r"C:\Existing"
    assert "Could not read Windows PATH" in caplog.text


def test_missing_user_path_does_not_hide_machine_path(monkeypatch, registry):
    monkeypatch.delenv("PATH", raising=False)
    registry.QueryValueEx.side_effect = [FileNotFoundError(), (r"C:\Machine", registry.REG_SZ)]

    cli_path.refresh_path_from_registry()

    assert os.environ["PATH"] == r"C:\Machine"


def test_registry_refresh_does_nothing_outside_windows(monkeypatch, registry):
    monkeypatch.setattr(cli_path, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    cli_path.refresh_path_from_registry()

    assert os.environ["PATH"] == "/usr/bin:/bin"
    registry.OpenKey.assert_not_called()


def test_windows_startup_keeps_existing_order_and_adds_both_agy_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(cli_path, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    local = tmp_path / "Local"
    roaming = tmp_path / "Roaming"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    install_paths = [
        roaming / "npm",
        tmp_path / ".local" / "bin",
        local / "Microsoft" / "WindowsApps",
        local / "Programs",
        local / "agy" / "bin",
        tmp_path / ".gemini" / "bin",
    ]
    existing = [tmp_path / "existing", roaming / "npm"]
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, existing)))

    cli_path.add_startup_paths()

    assert os.environ["PATH"].split(os.pathsep) == list(map(str, existing + install_paths[1:]))


def test_windows_startup_never_puts_stale_agy_ahead_of_the_one_on_path(monkeypatch, tmp_path):
    monkeypatch.setattr(cli_path, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    current_agy = str(tmp_path / "Local" / "agy" / "bin")
    stale_agy = str(tmp_path / ".gemini" / "bin")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "system"), current_agy]))

    cli_path.add_startup_paths()

    paths = os.environ["PATH"].split(os.pathsep)
    assert paths.index(current_agy) < paths.index(stale_agy)


@pytest.mark.parametrize("install_dir", [("Local", "agy", "bin"), (".gemini", "bin")])
def test_agy_falls_back_to_each_windows_install_dir(monkeypatch, tmp_path, install_dir):
    from providers import agy_provider

    monkeypatch.setattr(agy_provider, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(agy_provider.shutil, "which", lambda name: None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    executable = str(tmp_path.joinpath(*install_dir, "agy.exe"))
    monkeypatch.setattr(agy_provider.os.path, "exists", lambda path: path == executable)

    assert agy_provider.AgyProvider._agy_binary() == executable


def test_cli_doctor_refreshes_path_before_checking_installation(monkeypatch):
    from providers import oneshot_cli
    from routes import config_routes

    monkeypatch.setenv("LOCAL_APP_TOKEN", "test-token")
    monkeypatch.setattr(oneshot_cli, "clear_plan_caps", Mock())
    refresh_path = Mock()
    monkeypatch.setattr(config_routes, "refresh_path_from_registry", refresh_path)
    monkeypatch.setattr(config_routes, "cli_auth_status", AsyncMock(return_value=None))
    installed = dict.fromkeys(("agy", "cursor", "copilot", "opencode"), False)

    def installed_clis(_resolve):
        return {**installed, "agy": refresh_path.called}

    monkeypatch.setattr(config_routes, "installed_clis", installed_clis)
    router = config_routes.create_config_router(MagicMock())
    doctor = next(route.endpoint for route in router.routes if route.path == "/cli-doctor")

    assert not asyncio.run(doctor(refresh=False, x_session_token="test-token"))["agy"]["installed"]
    assert asyncio.run(doctor(refresh=True, x_session_token="test-token"))["agy"]["installed"]
    refresh_path.assert_called_once_with()


def test_cli_install_refreshes_path_after_launch(monkeypatch):
    from routes import config_routes

    monkeypatch.setenv("LOCAL_APP_TOKEN", "test-token")
    actions = Mock()
    monkeypatch.setattr(config_routes, "_open_visible_terminal", actions.launch)
    monkeypatch.setattr(config_routes, "refresh_path_from_registry", actions.refresh)
    router = config_routes.create_config_router(MagicMock())
    install = next(route.endpoint for route in router.routes if route.path == "/cli-install/{cli}")

    result = asyncio.run(install("agy", x_session_token="test-token", x_ui_lang=None))

    assert result["status"] == "started"
    assert [call[0] for call in actions.mock_calls] == ["launch", "refresh"]


def test_registry_refresh_keeps_bundled_node_after_new_system_paths(monkeypatch, registry, tmp_path):
    prefix = tmp_path / "prefix"
    node_dir = tmp_path / "bundled-node"
    prefix.mkdir()
    node_dir.mkdir()
    monkeypatch.setenv("GAMACHINE_CLI_PREFIX", str(prefix))
    monkeypatch.setenv("GAMACHINE_NODE_DIR", str(node_dir))
    monkeypatch.setenv("PATH", f"{prefix};C:\\First;{node_dir}")

    cli_path.refresh_path_from_registry()

    paths = os.environ["PATH"].split(";")
    assert paths[0] == str(prefix)
    assert paths[-2:] == [r"C:\Tools\Other", str(node_dir)]
