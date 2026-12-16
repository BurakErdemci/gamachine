"""Offline regressions for the terminal commands used to install CLIs."""

import asyncio
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from routes import config_routes as config


@pytest.mark.parametrize(
    ("platform", "installers", "native_command"),
    [
        ("win32", config._WINDOWS_INSTALL_CMDS, "irm https://claude.ai/install.ps1 | iex"),
        ("darwin", config._MAC_INSTALL_CMDS, "curl -fsSL https://claude.ai/install.sh | bash"),
    ],
)
def test_claude_uses_the_native_installer(platform, installers, native_command):
    install_cmd, needs_npm = installers["claude"]
    assert install_cmd == native_command
    assert needs_npm is False
    command = config._install_terminal_command("claude", install_cmd, needs_npm, platform)
    assert native_command in command
    assert "npm" not in command


def test_windows_install_route_opens_terminal_without_npm(monkeypatch):
    monkeypatch.setattr(config, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(config, "bind_settings_store", Mock())
    monkeypatch.setattr(shutil, "which", lambda _: None)
    terminal = Mock()
    monkeypatch.setattr(config, "_open_visible_terminal", terminal)
    router = config.create_config_router(Mock())
    install = next(route.endpoint for route in router.routes if route.path == "/cli-install/{cli}")

    result = asyncio.run(install("codex", x_session_token="", x_ui_lang="tr"))

    assert result["status"] == "started"
    install_cmd, needs_npm = config._WINDOWS_INSTALL_CMDS["codex"]
    terminal.assert_called_once_with(config._install_terminal_command("codex", install_cmd, needs_npm, "win32"))


def test_windows_codex_install_refreshes_path_after_winget():
    install_cmd, needs_npm = config._WINDOWS_INSTALL_CMDS["codex"]
    assert needs_npm is True
    command = config._install_terminal_command("codex", install_cmd, needs_npm, "win32")

    steps = [
        "Get-Command npm",
        "Get-Command winget",
        "winget install -e --id OpenJS.NodeJS.LTS --accept-source-agreements --accept-package-agreements",
        "$env:Path =",
        "[Environment]::GetEnvironmentVariable('Path', 'Machine')",
        "[Environment]::GetEnvironmentVariable('Path', 'User')",
        "npm install -g @openai/codex",
    ]
    positions = [command.index(step) for step in steps]
    assert positions == sorted(positions)


def test_windows_install_skips_npm_and_prints_guidance_without_winget():
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        pytest.skip("PowerShell is required to exercise the generated command")

    install_cmd, needs_npm = config._WINDOWS_INSTALL_CMDS["codex"]
    command = config._install_terminal_command("codex", install_cmd, needs_npm, "win32")
    # Shadow all three commands so the test cannot discover or run real installers.
    script = (
        "function Get-Command { param($Name, $ErrorAction) }; "
        "function winget { throw 'Unexpected winget invocation' }; "
        "function npm { throw 'Unexpected npm invocation' }; "
        f"{command}\n"
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", "-"],
        input=script,
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert "Node.js/npm bulunamadi. https://nodejs.org adresinden Node.js kurun." in result.stdout
