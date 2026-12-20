"""Sign-in probes and their callers, with every CLI process faked."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

import usage_limits
from agentic import chat_titles
from agentic.agent_runner import AgentRunner
from ai_providers import AIProviderManager
from providers import agy_provider, agy_session, cli_auth, oneshot_cli
from routes import config_routes


@pytest.mark.parametrize("metadata", [{"code": "cli_auth_failed", "provider": "kimi"}, {}])
async def test_oneshot_cli_preserves_error_metadata(monkeypatch, metadata):
    class FakeKimiProvider:
        async def analyze_code(self, prompt, **kwargs):
            yield {"type": "error", "content": "Kimi sign-in required", **metadata}

    provider = FakeKimiProvider()
    monkeypatch.setattr(AIProviderManager, "get_provider", lambda config: provider)
    monkeypatch.setattr(oneshot_cli, "_SESSIONS", {})
    runner = AgentRunner("subscription", "", "kimi-k3", "", conversation_id=1)

    events = [event async for event in runner._run_oneshot_cli_session("Hello", "kimi")]

    assert [(event.type, event.data) for event in events] == [
        ("error", {"message": "Kimi sign-in required", **metadata}),
    ]


@pytest.fixture
def probe(monkeypatch, tmp_path):
    spawn = AsyncMock()
    resolve = Mock(side_effect=lambda family: f"fake-{family}")
    monkeypatch.setattr(cli_auth.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(cli_auth, "resolve_general_cli", resolve)
    monkeypatch.setattr(cli_auth.BaseCLIProvider, "_resolve_exec", lambda command: command)
    monkeypatch.setattr(agy_provider.AgyProvider, "_agy_binary", lambda: "agy")
    monkeypatch.setattr(agy_session, "_updater_env", lambda: {"FAKE_UPDATER_DISABLED": "1"})
    monkeypatch.setattr(usage_limits, "_neutral_cwd", lambda: str(tmp_path))
    return spawn, resolve


@pytest.mark.parametrize(("family", "args", "rc", "expected"), [
    ("claude", ("auth", "status"), 0, True),
    ("codex", ("login", "status"), 1, False),
    ("agy", ("login", "--status"), 2, None),
])
async def test_status_command_and_private_output(probe, tmp_path, caplog, capsys, family, args, rc, expected):
    spawn, resolve = probe
    account = b"private-account@example.test"
    diagnostic = b"private-cli-diagnostic"
    spawn.return_value = SimpleNamespace(returncode=rc, communicate=AsyncMock(return_value=(account, diagnostic)))
    caplog.set_level("DEBUG")
    env = {"HOME": str(tmp_path)}
    assert await cli_auth.cli_auth_status(family, env=env) is expected
    resolve.assert_called_once_with(family)
    child_env = {**env, **({"FAKE_UPDATER_DISABLED": "1"} if family == "agy" else {})}
    spawn.assert_awaited_once_with(
        f"fake-{family}", *args, env=child_env, cwd=str(tmp_path),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, creationflags=usage_limits._CREATIONFLAGS,
        start_new_session=usage_limits._NEW_SESSION,
    )
    captured = capsys.readouterr()
    for private in (account, diagnostic):
        assert private.decode() not in (caplog.text + captured.out + captured.err)
    assert env == {"HOME": str(tmp_path)}


@pytest.mark.parametrize("streams", [(b"Unknown command 'status'", b""), (b"", b"unrecognized option")])
async def test_unsupported_status_is_unknown(probe, streams):
    spawn, _ = probe
    spawn.return_value = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=streams))
    assert await cli_auth.cli_auth_status("codex") is None


async def test_timeout_cleans_up_process(monkeypatch, probe):
    spawn, _ = probe
    pending = asyncio.Event()
    proc = SimpleNamespace(returncode=None, communicate=pending.wait)
    spawn.return_value = proc
    kill_tree = AsyncMock(side_effect=lambda child: setattr(child, "returncode", -9))
    monkeypatch.setattr(usage_limits, "_kill_probe", kill_tree)

    assert await cli_auth.cli_auth_status("claude", timeout=0.01) is None
    kill_tree.assert_awaited_once_with(proc)
    assert proc.returncode == -9


async def test_spawn_failure_is_unknown(probe):
    spawn, _ = probe
    spawn.side_effect = FileNotFoundError
    assert await cli_auth.cli_auth_status("codex") is None
    spawn.assert_awaited_once()


async def test_unsupported_family_does_not_spawn_or_resolve(probe):
    spawn, resolve = probe
    assert await cli_auth.cli_auth_status("kimi") is None
    spawn.assert_not_called()
    resolve.assert_not_called()


async def test_doctor_runs_status_probes_together_and_respects_cache(monkeypatch):
    monkeypatch.setenv("LOCAL_APP_TOKEN", "token")
    installed = dict.fromkeys(("claude", "codex", "agy", "cursor", "kimi", "opencode"), True)
    monkeypatch.setattr(config_routes, "installed_clis", lambda resolve: {**installed, "copilot": False})
    monkeypatch.setattr(oneshot_cli, "resolve_cli_cmd", lambda family: ["fake-cursor"])
    monkeypatch.setattr(oneshot_cli, "clear_plan_caps", Mock())
    refresh_path = Mock()
    monkeypatch.setattr(config_routes, "refresh_path_from_registry", refresh_path)
    results = {"claude": True, "codex": False, "agy": None, "cursor": True}
    entered = set()
    all_started = asyncio.Event()

    async def auth_status(family):
        entered.add(family)
        if entered == results.keys():
            all_started.set()
        await all_started.wait()
        return results[family]

    async def cursor_status(command, family, timeout):
        assert command == ["fake-cursor", "status"]
        return "logged in" if await auth_status(family) else "not logged in"

    monkeypatch.setattr(config_routes, "cli_auth_status", auth_status)
    monkeypatch.setattr(config_routes, "_run_cli_capture", cursor_status)
    router = config_routes.create_config_router(MagicMock())
    doctor = next(route.endpoint for route in router.routes if route.path == "/cli-doctor")

    first = await asyncio.wait_for(doctor(refresh=False, x_session_token="token"), timeout=2)
    assert {family: state["loggedIn"] for family, state in first.items()} == {
        **results, "kimi": None, "opencode": True, "copilot": None,
    }
    entered.clear()
    results["agy"] = False
    assert (await doctor(refresh=False, x_session_token="token"))["agy"]["loggedIn"] is None
    assert entered == set()
    assert (await doctor(refresh=True, x_session_token="token"))["agy"]["loggedIn"] is False
    assert entered == results.keys()
    refresh_path.assert_called_once_with()


@pytest.mark.parametrize(("family", "command"), [
    ("claude", "claude auth login"), ("codex", "codex login"), ("agy", "agy login"), ("kimi", "kimi"),
])
def test_login_commands(family, command):
    assert config_routes._WINDOWS_LOGIN_CMDS[family] == command
    assert config_routes._MAC_LOGIN_CMDS[family] == command
    if family in config_routes._MAC_INSTALL_CMDS:
        install, needs_npm = config_routes._MAC_INSTALL_CMDS[family]
        assert command in config_routes._install_terminal_command(family, install, needs_npm, "darwin")


@pytest.fixture
def signed_out_agy(monkeypatch, tmp_path):
    def forbid_spawn(*args, **kwargs):
        pytest.fail(f"signed-out Antigravity spawned a subprocess: {args}")

    async def auth_status(family, env):
        assert family == "agy"
        assert env["HOME"] == env["USERPROFILE"] != str(tmp_path)
        assert Path(env["HOME"]).is_dir()
        assert "GEMINI_CONFIG_DIR" not in env
        return False

    status = AsyncMock(side_effect=auth_status)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("GEMINI_CONFIG_DIR", str(tmp_path / "fake-gemini"))
    monkeypatch.delenv("GAMACHINE_AGY_GLOBAL_MCP", raising=False)
    monkeypatch.setattr(agy_provider, "link_agy_login_files", Mock())
    monkeypatch.setattr(agy_session, "_updater_env", lambda: {})
    monkeypatch.setattr(cli_auth, "cli_auth_status", status)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbid_spawn)
    return status


async def test_agy_usage_signed_out_is_rechecked_only_at_normal_ttl(monkeypatch, signed_out_agy):
    monkeypatch.setattr(usage_limits, "_agy_binary", lambda: "fake-agy")
    now = 1000
    service = usage_limits.UsageService({"agy": usage_limits.fetch_agy_usage}, clock=lambda: now, ttl_s=120)

    def agy_entry():
        return next(entry for entry in service.snapshot(start=False)["families"] if entry["family"] == "agy")

    await service.refresh("agy")
    assert agy_entry() == {
        "family": "agy", "status": "signed_out", "plan": None, "windows": [],
        "measured_at": agy_entry()["measured_at"], "stale": False, "error": None,
    }
    assert agy_entry()["measured_at"] is not None
    assert not Path(signed_out_agy.await_args.kwargs["env"]["HOME"]).exists()
    now += 60
    service.snapshot()
    service.snapshot(force=True)
    await service.refresh("agy")
    await service.wait_for_refreshes()
    assert signed_out_agy.await_count == 1
    now += 60
    service.snapshot()
    await service.wait_for_refreshes()
    assert signed_out_agy.await_count == 2
    assert agy_entry()["status"] == "signed_out"


async def test_agy_title_skips_spawn_and_caches_negative_status(monkeypatch, signed_out_agy):
    now = 1000
    monkeypatch.setattr(chat_titles, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(chat_titles, "_agy_signed_out_until", 0.0)
    monkeypatch.setattr(chat_titles, "_agy_spawn", lambda args: ["fake-agy", *args])
    choice = chat_titles.TitleModel("agy", "gemini-3.6-flash", "low", "")
    ctx = chat_titles.RunContext("subscription", "")

    assert await chat_titles._run_agy(choice, "Prompt", ctx) == ""
    assert not Path(signed_out_agy.await_args.kwargs["env"]["HOME"]).exists()
    now += 599
    assert await chat_titles._run_agy(choice, "Prompt", ctx) == ""
    assert signed_out_agy.await_count == 1
    now += 1
    assert await chat_titles._run_agy(choice, "Prompt", ctx) == ""
    assert signed_out_agy.await_count == 2
