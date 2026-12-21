import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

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
def test_startup_path_prioritizes_cli_prefix_and_falls_back_to_bundled_node(platform, install_layout, monkeypatch):
    node, _, _, cli_bin = install_layout(platform)
    simulated = type("Platform", (), {"platform": platform})
    monkeypatch.setattr(cli_path, "sys", simulated)
    monkeypatch.setattr(managed_node, "sys", simulated)
    system = str(cli_bin.parent / "system-tools")
    monkeypatch.setenv("PATH", os.pathsep.join([system, str(cli_bin), str(node.parent)]))
    cli_path.add_startup_paths()
    once = os.environ["PATH"]
    cli_path.add_startup_paths()
    paths = os.environ["PATH"].split(os.pathsep)
    assert paths[0] == str(cli_bin)
    assert paths[-1] == str(node.parent)
    # Windows keeps the inherited PATH ahead of the added install dirs; macOS puts them first.
    assert paths[1 if platform == "win32" else -2] == system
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
    assert shlex.quote(str(cli_bin)) in command
    assert shlex.quote(str(node.parent)) in command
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


def test_child_path_applies_managed_order_after_overrides(install_layout, monkeypatch):
    node, _, _, cli_bin = install_layout(sys.platform)
    system = "system-tools"
    path = os.pathsep.join([str(node.parent), system, str(cli_bin)])
    env = spawn_env.build_spawn_env("codex", overrides={"PATH": path})
    assert env["PATH"].split(os.pathsep) == [str(cli_bin), system, str(node.parent)]


@pytest.mark.parametrize("system_installed", [True, False])
def test_windows_opencode_prefers_managed_shim(
    system_installed, install_layout, monkeypatch, tmp_path,
):
    node, _, prefix, _ = install_layout("win32")
    monkeypatch.setattr(oneshot_cli, "sys", type("Platform", (), {"platform": "win32"}))
    roaming = tmp_path / "Roaming"
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setattr(shutil, "which", lambda _: None)
    _file(prefix / "opencode.cmd")
    package = prefix / "node_modules/opencode-ai"
    entry = _file(package / "bin/opencode")
    (package / "package.json").write_text('{"bin": {"opencode": "./bin/opencode"}}', encoding="utf-8")
    if system_installed:
        _file(roaming / "npm/node_modules/opencode-ai/bin/opencode.exe")

    assert oneshot_cli.resolve_opencode_cmd() == [str(node), str(entry)]


def test_windows_managed_codex_mcp_registration_without_shim(install_layout, monkeypatch):
    from providers.codex_provider import CodexProvider
    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

    node, _, prefix, _ = install_layout("win32")
    entry = _file(prefix / "node_modules/@openai/codex/bin/codex.js")
    monkeypatch.setattr(codex_session, "sys", type("Platform", (), {"platform": "win32"}))
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(CodexProvider, "_cli_installed", lambda *_: False)
    monkeypatch.setattr(unity_mcp_manager, "mcp_url", lambda **_: None)
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **_: seen.append(argv))
    provider = CodexProvider.__new__(CodexProvider)
    provider.binary_name = "codex"

    provider._register_mcp("launcher", "workspace", "http://127.0.0.1:1")

    assert len(seen) == 4
    assert all(argv[:2] == [str(node), str(entry)] for argv in seen)
    assert seen[-1][2:5] == ["mcp", "add", "unityai"]


@pytest.mark.parametrize("installer,success", [
    (". { exit 0 }", True),
    (". { exit 3 }", False),
    ("function Get-FixtureInstaller { \"Write-Error 'Installer warning'; Write-Output 'Continued'\" }; Get-FixtureInstaller | iex", True),
    ("function Get-FixtureInstaller { \"Write-Output 'Started'; Write-Error 'Installer failed'\" }; Get-FixtureInstaller | iex", False),
    ("function Get-FixtureInstaller { Write-Error 'Download failed' }; Get-FixtureInstaller | iex", False),
])
def test_windows_native_installer_reports_its_result(installer, success):
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell is required")
    command = config_routes._install_terminal_command("claude", installer, False, "win32")
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert ("Kurulum basarisiz" in result.stdout) != success, (result.stdout, result.stderr)
    assert ("=== Bitti." in result.stdout) == success
    if "Continued" in installer:
        assert "Continued" in result.stdout


@pytest.mark.parametrize("download_status, installer_status", [(0, 0), (22, 0), (0, 3)])
def test_mac_native_installer_checks_both_pipeline_stages(download_status, installer_status):
    shell = _posix_shell()
    if not shell:
        pytest.skip("No shell for macOS command")
    install_cmd, needs_npm = config_routes._MAC_INSTALL_CMDS["claude"]
    command = config_routes._install_terminal_command("claude", install_cmd, needs_npm, "darwin")
    stubs = (
        f"curl() {{ return {download_status}; }}; "
        f"bash() {{ cat >/dev/null; return {installer_status}; }}; "
        "claude() { printf 'LOGIN_STARTED\\n'; }; "
    )
    result = subprocess.run([shell, "-c", stubs + command], capture_output=True, text=True, timeout=15)
    success = download_status == installer_status == 0
    assert ("LOGIN_STARTED" in result.stdout) == success, result.stdout
    assert ("=== Kurulum tamamlandi." in result.stdout) == success, result.stdout
    assert ("Kurulum basarisiz" in result.stdout) != success, result.stdout


def test_windows_install_preserves_all_powershell_single_quotes(install_layout, monkeypatch):
    _, _, prefix, _ = install_layout("win32")
    quoted_prefix = prefix.with_name("O'Brien\u2019\u2018\u201a\u201b prefix")
    monkeypatch.setenv("GAMACHINE_CLI_PREFIX", str(quoted_prefix))
    command = config_routes._install_terminal_command("codex", *config_routes._WINDOWS_INSTALL_CMDS["codex"], "win32")
    assert str(quoted_prefix.parent / "O''Brien\u2019\u2019\u2018\u2018\u201a\u201a\u201b\u201b prefix") in command
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell and sys.platform == "win32":
        monkeypatch.setattr(managed_node, "managed_npm_install_cmd", lambda *_: [
            sys.executable, "-B", "-c", "import sys; print(ascii(sys.argv[1]))", str(quoted_prefix),
        ])
        command = config_routes._install_terminal_command("codex", *config_routes._WINDOWS_INSTALL_CMDS["codex"], "win32")
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert ascii(str(quoted_prefix)) in result.stdout, (result.stdout, result.stderr)
        assert "=== Bitti." in result.stdout


def test_mac_login_route_exports_managed_cli_first_and_node_last(monkeypatch):
    import asyncio
    from unittest.mock import Mock

    class ShellPath(PurePosixPath):
        def is_dir(self):
            return True

    node_dir = ShellPath("/test resources/node/bin")
    cli_bin = ShellPath("/test user data/cli/prefix/bin")
    monkeypatch.setattr(managed_node, "node_dir", lambda: node_dir)
    monkeypatch.setattr(managed_node, "cli_bin_dir", lambda _: cli_bin)
    monkeypatch.setattr(config_routes, "sys", type("Platform", (), {"platform": "darwin"}))
    monkeypatch.setattr(config_routes, "bind_settings_store", Mock())
    monkeypatch.setattr(config_routes, "_check_token", Mock())
    terminal = Mock()
    monkeypatch.setattr(config_routes, "_open_visible_terminal", terminal)
    login = next(
        route.endpoint for route in config_routes.create_config_router(Mock()).routes
        if route.path == "/cli-login/{cli}"
    )
    asyncio.run(login("codex", x_session_token="", x_ui_lang=None))
    command = terminal.call_args.args[0]
    shell = _posix_shell()
    if not shell:
        pytest.skip("No shell for macOS command")
    command = "codex() { printf 'LOGIN_PATH=%s\\n' \"$PATH\"; }; " + command
    env = dict(os.environ, PATH=f"{node_dir}:/system-node:{cli_bin}")
    result = subprocess.run([shell, "-c", command], env=env, capture_output=True, text=True, timeout=15)
    line = next(line for line in result.stdout.splitlines() if line.startswith("LOGIN_PATH="))
    login_path = line.removeprefix("LOGIN_PATH=")
    assert login_path.startswith(cli_bin.as_posix() + ":")
    assert login_path.endswith(f":/system-node:{node_dir}")
    assert login_path.count(str(cli_bin)) == login_path.count(str(node_dir)) == 1


@pytest.mark.parametrize("name, license_text", [("Node.js", "MIT"), ("npm", "Artistic-2.0")])
def test_bundled_runtime_notices(name, license_text):
    path = Path(__file__).resolve().parents[2] / "THIRD-PARTY-NOTICES.md"
    sections = path.read_text(encoding="utf-8").split("\n### ")
    section = next(part for part in sections if part.startswith(f"{name} — **[bundled]**"))
    assert license_text in section


def test_mac_install_keeps_runtime_last_even_with_a_path_alias(install_layout, monkeypatch, tmp_path):
    shell = _posix_shell()
    if not shell:
        pytest.skip("No shell for macOS command")
    node, _, _, cli_bin = install_layout("darwin")
    system = tmp_path / "system-node"
    system.mkdir()

    def shell_path(path):
        if path.drive:
            return PurePosixPath("/" + path.drive[0].lower(), *path.parts[1:]).as_posix()
        return path.as_posix()

    runtime, prefix, system_path = map(shell_path, (node.parent, cli_bin, system))
    monkeypatch.setattr(config_routes, "_MAC_CLI_PATH", 'export PATH="$PATH"')
    monkeypatch.setattr(managed_node, "path_dirs", lambda _: (prefix, runtime))
    monkeypatch.setattr(managed_node, "managed_npm_install_cmd", lambda *_: ["capture_install"])
    monkeypatch.setitem(config_routes._MAC_LOGIN_CMDS, "codex", "printf 'LOGIN_PATH=%s\\n' \"$PATH\"")
    command = config_routes._install_terminal_command("codex", *config_routes._MAC_INSTALL_CMDS["codex"], "darwin")
    # Git sh may add its own directories to PATH at startup.
    initial_path = shlex.quote(f"{runtime}/.:{system_path}:{prefix}/")
    stubs = (
        f"export PATH={initial_path}; "
        "capture_install() { printf 'INSTALL_PATH=%s\\n' \"$PATH\"; }; "
    )
    result = subprocess.run([shell, "-c", stubs + command], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    expected_path = f"{prefix}:{system_path}:{runtime}"
    output = result.stdout.splitlines()
    assert f"INSTALL_PATH={expected_path}" in output
    assert f"LOGIN_PATH={expected_path}" in output


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_codex_availability_and_doctor_find_managed_entry_without_shim(platform, install_layout, monkeypatch):
    import asyncio
    from unittest.mock import Mock

    from providers.agy_provider import AgyProvider

    node, _, prefix, _ = install_layout(platform)
    modules = prefix if platform == "win32" else prefix / "lib"
    entry = _file(modules / "node_modules/@openai/codex/bin/codex.js")
    simulated = type("Platform", (), {"platform": platform})
    monkeypatch.setattr(codex_session, "sys", simulated)
    monkeypatch.setattr(oneshot_cli, "sys", simulated)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(oneshot_cli, "resolve_posix_cli", lambda *_, **__: None)
    monkeypatch.setattr(AgyProvider, "_agy_binary", lambda: "agy")
    monkeypatch.setattr(config_routes, "bind_settings_store", Mock())
    monkeypatch.setattr(config_routes, "_check_token", Mock())
    router = config_routes.create_config_router(Mock())
    endpoints = {route.path: route.endpoint for route in router.routes}

    assert codex_session._resolve_codex_appserver_cmd() == [str(node), str(entry), "app-server"]
    assert oneshot_cli.installed_clis()["codex"]
    assert asyncio.run(endpoints["/cli-availability"](x_session_token=""))["codex"]
    assert asyncio.run(endpoints["/cli-doctor"](x_session_token=""))["codex"]["installed"]


@pytest.mark.parametrize("missing", ["node", "entry"])
def test_broken_codex_managed_shim_cannot_hide_user_install(missing, install_layout, monkeypatch, tmp_path):
    node, _, prefix, _ = install_layout("win32")
    simulated = type("Platform", (), {"platform": "win32"})
    monkeypatch.setattr(codex_session, "sys", simulated)
    monkeypatch.setattr(oneshot_cli, "sys", simulated)
    if missing == "node":
        node.rename(node.with_name("missing-node.exe"))
        _file(prefix / "node_modules/@openai/codex/bin/codex.js")
    managed_shim = _file(prefix / "codex.cmd")
    system = tmp_path / "system"
    user_shim = _file(system / "codex.exe")
    system_node = _file(system / "node.exe")
    monkeypatch.setenv("PATH", os.pathsep.join([str(prefix), str(system)]))

    def which(name, path=None):
        if name == "node":
            return str(system_node)
        if name == "codex":
            return str(managed_shim if path is None or str(prefix) in path.split(os.pathsep) else user_shim)
        return None

    monkeypatch.setattr(shutil, "which", which)
    assert codex_session._resolve_codex_appserver_cmd() == [str(user_shim), "app-server"]


@pytest.mark.parametrize("cli, entry", [
    ("copilot", "node_modules/@github/copilot/npm-loader.js"),
    ("opencode", "node_modules/opencode-ai/bin/opencode"),
])
def test_managed_javascript_cli_without_bundled_node_uses_user_install(
    cli, entry, install_layout, monkeypatch, tmp_path,
):
    node, _, prefix, _ = install_layout("win32")
    node.rename(node.with_name("missing-node.exe"))
    _file(prefix / f"{cli}.cmd")
    _file(prefix / entry)
    if cli == "opencode":
        (prefix / "node_modules/opencode-ai/package.json").write_text('{"bin": "./bin/opencode"}', encoding="utf-8")
    system = tmp_path / "Roaming"
    monkeypatch.setenv("APPDATA", str(system))
    monkeypatch.setattr(oneshot_cli, "sys", type("Platform", (), {"platform": "win32"}))
    system_node = str(_file(tmp_path / "system" / "node.exe"))
    monkeypatch.setattr(shutil, "which", {"node": system_node}.get)
    if cli == "copilot":
        expected = [system_node, str(_file(system / "npm" / entry))]
    else:
        expected = [str(_file(system / "npm/node_modules/opencode-ai/bin/opencode.exe"))]
    assert oneshot_cli.resolve_cli_cmd(cli) == expected


def test_windows_opencode_manifest_resolves_a_native_entry_without_node(install_layout, monkeypatch, tmp_path):
    node, _, prefix, _ = install_layout("win32")
    node.rename(node.with_name("missing-node.exe"))
    monkeypatch.setattr(oneshot_cli, "sys", type("Platform", (), {"platform": "win32"}))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setattr(shutil, "which", lambda _: None)
    _file(prefix / "opencode.cmd")
    package = prefix / "node_modules/opencode-ai"
    entry = _file(package / "bin/opencode-native.EXE")
    (package / "package.json").write_text('{"bin": "./bin/opencode-native.EXE"}', encoding="utf-8")

    assert oneshot_cli.resolve_opencode_cmd() == [str(entry)]


@pytest.mark.parametrize("command_is_executable", [True, False])
def test_posix_opencode_prefers_only_a_runnable_managed_shim(
    command_is_executable, install_layout, monkeypatch, tmp_path,
):
    _, _, _, cli_bin = install_layout("darwin")
    monkeypatch.setattr(oneshot_cli, "sys", type("Platform", (), {"platform": "darwin"}))
    system = tmp_path / "user-bin"
    user = _file(system / "opencode")
    shim = _file(cli_bin / "opencode")
    monkeypatch.setenv("PATH", os.pathsep.join([str(cli_bin), str(system)]))
    monkeypatch.setattr(os, "access", lambda path, _: path == shim and command_is_executable)

    def which(name, path=None):
        if name == "opencode":
            return str(shim if path is None or str(cli_bin) in path.split(os.pathsep) else user)
        return None

    monkeypatch.setattr(shutil, "which", which)
    assert oneshot_cli.resolve_opencode_cmd() == [str(shim if command_is_executable else user)]


@pytest.mark.skipif(os.name != "nt", reason="the command and its path separators are Windows-only")
def test_winget_fallback_restores_managed_paths_before_running_npm(install_layout):
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell is required")
    node, npm, _, cli_bin = install_layout("win32")
    npm.parent.rename(npm.parent.with_name("missing-bin"))
    command = config_routes._install_terminal_command(
        "codex", *config_routes._WINDOWS_INSTALL_CMDS["codex"], "win32",
    )
    # Substitute only the registry reads in the generated shell command.
    machine_path = f'"{cli_bin}\\";system-node'
    user_path = f'{node.parent}\\;user-tools'
    command = command.replace(
        "[Environment]::GetEnvironmentVariable('Path', 'Machine')", config_routes._ps_literal(machine_path),
    ).replace(
        "[Environment]::GetEnvironmentVariable('Path', 'User')", config_routes._ps_literal(user_path),
    )
    stubs = (
        "$installed = $false; "
        "function Get-Command { param($Name, $ErrorAction) if ($Name -eq 'winget' -or $installed) { $true } }; "
        "function winget { $script:installed = $true }; "
        "function npm { Write-Output ('NPM_PATH=' + $env:Path) }; "
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", stubs + command],
        capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr
    assert f"NPM_PATH={cli_bin};system-node;user-tools;{node.parent}" in result.stdout
    assert "=== Bitti." in result.stdout
