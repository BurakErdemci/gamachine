import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import cli_path
import managed_node
import spawn_env
from providers import codex_session, oneshot_cli
from routes import config_routes


def _file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


@pytest.fixture(autouse=True)
def _clear_managed_env(monkeypatch):
    monkeypatch.delenv("GAMACHINE_NODE_DIR", raising=False)
    monkeypatch.delenv("GAMACHINE_CLI_PREFIX", raising=False)


@pytest.fixture
def install_layout(tmp_path, monkeypatch):
    def configure(platform):
        runtime = tmp_path / "Node Runtime's Files"
        prefix = tmp_path / "User Data" / "cli" / "prefix"
        windows = platform == "win32"
        node_dir = runtime if windows else runtime / "bin"
        node = _file(node_dir / ("node.exe" if windows else "node"))
        modules = runtime if windows else runtime / "lib"
        npm = _file(modules / "node_modules/npm/bin/npm-cli.js")
        cli_bin = prefix if windows else prefix / "bin"
        cli_bin.mkdir(parents=True)
        monkeypatch.setenv("GAMACHINE_NODE_DIR", str(node_dir))
        monkeypatch.setenv("GAMACHINE_CLI_PREFIX", str(prefix))
        return node, npm, prefix, cli_bin

    return configure


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_managed_layout(platform, install_layout, monkeypatch):
    node, npm, prefix, cli_bin = install_layout(platform)
    monkeypatch.setattr(managed_node, "sys", type("Platform", (), {"platform": platform}))
    assert managed_node.node_dir() == node.parent
    assert managed_node.node_executable() == node
    assert managed_node.cli_prefix() == prefix
    assert managed_node.cli_bin_dir() == cli_bin
    assert managed_node.npm_cli_js() == npm
    assert managed_node.is_available()
    assert managed_node.managed_npm_install_cmd("@openai/codex") == [
        str(node), str(npm), "install", "--global", "--prefix", str(prefix),
        "--cache", str(prefix.parent / "npm-cache"), "@openai/codex",
    ]


def test_missing_environment_has_no_managed_paths():
    assert managed_node.node_dir() is None
    assert managed_node.cli_prefix() is None
    assert managed_node.cli_bin_dir() is None
    assert managed_node.npm_cli_js() is None
    assert not managed_node.is_available()
    assert managed_node.managed_npm_install_cmd("opencode-ai") is None


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_startup_path_moves_managed_paths_ahead_of_fallbacks(platform, install_layout, monkeypatch):
    node, _, _, cli_bin = install_layout(platform)
    monkeypatch.setattr(cli_path, "sys", type("Platform", (), {"platform": platform}))
    system = str(cli_bin.parent / "system-tools")
    monkeypatch.setenv("PATH", os.pathsep.join([system, str(cli_bin), str(node.parent)]))
    cli_path.add_startup_paths()
    once = os.environ["PATH"]
    cli_path.add_startup_paths()
    paths = os.environ["PATH"].split(os.pathsep)
    assert paths[:2] == [str(node.parent), str(cli_bin)]
    assert paths[-1] == system
    assert paths.count(str(cli_bin)) == paths.count(str(node.parent)) == 1
    assert os.environ["PATH"] == once
    assert spawn_env.build_spawn_env("codex")["PATH"] == once


def test_path_ignores_missing_managed_directories(tmp_path, monkeypatch):
    missing = str(tmp_path / "does not exist")
    monkeypatch.setenv("GAMACHINE_NODE_DIR", missing)
    monkeypatch.setenv("GAMACHINE_CLI_PREFIX", missing)
    monkeypatch.setenv("PATH", str(tmp_path))
    cli_path.add_startup_paths()
    assert all(not path.startswith(missing) for path in os.environ["PATH"].split(os.pathsep))


@pytest.mark.parametrize("platform", ["win32", "darwin"])
@pytest.mark.parametrize("has_managed_codex", [True, False])
def test_codex_managed_entry_and_system_fallback(
    platform, has_managed_codex, install_layout, monkeypatch, tmp_path,
):
    node, _, prefix, _ = install_layout(platform)
    monkeypatch.setattr(codex_session, "sys", type("Platform", (), {"platform": platform}))
    system = tmp_path / "system"
    system_node = str(system / "node")
    system_codex = str(system / "codex")
    system_entry = _file(system / "node_modules/@openai/codex/bin/codex.js")
    monkeypatch.setattr(shutil, "which", {"node": system_node, "codex": system_codex}.get)
    if has_managed_codex:
        modules = prefix if platform == "win32" else prefix / "lib"
        entry = _file(modules / "node_modules/@openai/codex/bin/codex.js")
        expected = [str(node), str(entry), "app-server"]
    else:
        expected = [system_node, str(system_entry), "app-server"]
    assert codex_session._resolve_codex_appserver_cmd() == expected


@pytest.mark.parametrize("cli, entry, uses_node", [
    ("copilot", "node_modules/@github/copilot/npm-loader.js", True),
    ("opencode", "node_modules/opencode-ai/bin/opencode.exe", False),
])
@pytest.mark.parametrize("managed_installed", [True, False])
def test_oneshot_managed_entry_and_system_fallback(
    cli, entry, uses_node, managed_installed, install_layout, monkeypatch, tmp_path,
):
    node, _, prefix, _ = install_layout("win32")
    monkeypatch.setattr(oneshot_cli, "sys", type("Platform", (), {"platform": "win32"}))
    roaming = tmp_path / "Roaming"
    monkeypatch.setenv("APPDATA", str(roaming))
    system_node = str(tmp_path / "system" / "node.exe")
    monkeypatch.setattr(shutil, "which", {"node": system_node}.get)
    system_entry = _file(roaming / "npm" / entry)
    if managed_installed:
        resolved = _file(prefix / entry)
        node_path = str(node)
    else:
        resolved = system_entry
        node_path = system_node
    expected = [node_path, str(resolved)] if uses_node else [str(resolved)]
    assert oneshot_cli.resolve_cli_cmd(cli) == expected


@pytest.mark.parametrize("cli,package", [
    ("codex", "@openai/codex"), ("copilot", "@github/copilot"), ("opencode", "opencode-ai"),
])
def test_windows_install_uses_quoted_managed_runtime(cli, package, install_layout):
    node, npm, prefix, _ = install_layout("win32")
    command = config_routes._install_terminal_command(cli, *config_routes._WINDOWS_INSTALL_CMDS[cli], "win32")

    def quote(path):
        return "'" + str(path).replace("'", "''") + "'"

    assert (
        f"& {quote(node)} {quote(npm)} 'install' '--global' '--prefix' {quote(prefix)} "
        f"'--cache' {quote(prefix.parent / 'npm-cache')} '{package}'"
    ) in command
    assert "winget" not in command
    assert "Get-Command npm" not in command


def test_mac_install_uses_quoted_managed_runtime_and_finds_it_for_login(install_layout):
    node, npm, prefix, cli_bin = install_layout("darwin")
    command = config_routes._install_terminal_command("codex", *config_routes._MAC_INSTALL_CMDS["codex"], "darwin")
    assert shlex.join([
        str(node), str(npm), "install", "--global", "--prefix", str(prefix),
        "--cache", str(prefix.parent / "npm-cache"), "@openai/codex",
    ]) in command
    assert shlex.quote(f"{node.parent}:{cli_bin}") in command
    assert "command -v npm" not in command
    assert "codex login" in command


@pytest.mark.parametrize("platform,installers,guard", [
    ("win32", config_routes._WINDOWS_INSTALL_CMDS, "winget install -e --id OpenJS.NodeJS.LTS"),
    ("darwin", config_routes._MAC_INSTALL_CMDS, "command -v npm"),
])
def test_unavailable_runtime_retains_system_npm(platform, installers, guard, install_layout):
    _, npm, _, _ = install_layout(platform)
    missing_npm_dir = npm.parent.with_name("missing-bin")
    npm.parent.rename(missing_npm_dir)
    command = config_routes._install_terminal_command("codex", *installers["codex"], platform)
    assert guard in command
    assert "npm install -g @openai/codex" in command
    assert "--prefix" not in command


def _posix_shell():
    shell = shutil.which("sh")
    if not shell and sys.platform == "win32":
        git = shutil.which("git")
        if git:
            candidate = Path(git).parent.parent / "bin/sh.exe"
            if candidate.is_file():
                shell = str(candidate)
    return shell


@pytest.mark.parametrize("exit_code", [0, 3])
@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_terminal_reports_success_only_on_exit_zero(platform, exit_code, monkeypatch):
    windows = platform == "win32"
    shell = shutil.which("powershell") if windows else _posix_shell()
    if not shell:
        pytest.skip(f"No shell for {platform} command")
    if windows:
        fake_install = [sys.executable, "-B", "-c", f"raise SystemExit({exit_code})"]
        shell_args = ["-NoProfile", "-NonInteractive", "-Command"]
        success = "=== Bitti."
    else:
        fake_install = ["sh", "-c", f"exit {exit_code}"]
        shell_args = ["-c"]
        success = "=== Kurulum tamamlandi. Uygulamada"
        monkeypatch.setitem(config_routes._MAC_LOGIN_CMDS, "codex", "printf 'LOGIN_STARTED\\n'")
    monkeypatch.setattr(managed_node, "managed_npm_install_cmd", lambda *args: fake_install)
    command = config_routes._install_terminal_command("codex", "npm install -g @openai/codex", True, platform)
    result = subprocess.run(
        [shell, *shell_args, command], capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr
    assert (success in result.stdout) == (exit_code == 0), result.stdout
    assert ("Kurulum basarisiz" in result.stdout) == (exit_code != 0), result.stdout
    if not windows:
        assert ("LOGIN_STARTED" in result.stdout) == (exit_code == 0)
