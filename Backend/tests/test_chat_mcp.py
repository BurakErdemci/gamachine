"""The transport may change, the set of tools and the callers' permissions may not."""
import asyncio
import json
from pathlib import Path
import sys

import pytest

import harness_notes
from agentic import mailbox, subagents
from browser_use import registration as browser, server as browser_server
from computer_use import registration as computer, server as computer_server
from providers import agy_provider, claude_sdk_session, codex_session
from spawn_env import CONVERSATION_ENV, READ_ONLY_ENV, SCRIPT_TOOL_ENV
from unity_ai_mcp import agent_tools_server, chat_tools, harness_server, mail_server, server
from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager


def catalog(mcp):
    return {tool.name: tool.model_dump() for tool in asyncio.run(mcp.list_tools())}


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(computer.settings, "enabled_now", lambda: True)
    monkeypatch.setattr(browser.settings, "enabled_now", lambda: True)
    monkeypatch.setattr(unity_mcp_manager, "mcp_url", lambda **kw: None)
    monkeypatch.setattr(subagents, "may_start", lambda cid: cid == 41)


def claude_entries(cid):
    return {key: entry for key, entry in (
        (harness_notes.CLAUDE_SERVER_NAME, harness_notes.claude_server_entry(cid)),
        (mailbox.CLAUDE_SERVER_NAME, mailbox.claude_server_entry(cid)),
        (subagents.CLAUDE_SERVER_NAME, subagents.claude_server_entry(cid)),
        (computer.SERVER_NAME, computer.claude_server_entry(cid)),
        (browser.SERVER_NAME, browser.claude_server_entry(cid)),
    ) if entry}


@pytest.mark.parametrize("cid", [41, 42])
@pytest.mark.parametrize("frozen", [False, True])
def test_claude_one_child_exact_catalog_and_owner(desktop, monkeypatch, cid, frozen):
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr("agent_guide.script_tool_enabled", lambda: False)
    original = claude_entries(cid)
    unity = {"type": "http", "url": "http://localhost:1"}
    config = chat_tools.claude_servers({**original, "unityMCP": unity})
    assert set(config) == {"unityMCP", "gamachine"}
    assert config["unityMCP"] is unity
    entry = config["gamachine"]
    assert entry["env"][CONVERSATION_ENV] == str(cid)
    assert entry["env"][SCRIPT_TOOL_ENV] == "0"
    assert entry["args"][-3:-1] == ["mcp-server", "--chat-tools"]
    assert (len(entry["args"]) == 3) is frozen
    assert entry["command"] == sys.executable
    actual = catalog(chat_tools.create_claude_server(entry["args"][-1]))
    expected = {}
    for family, factory in (
        ("gamachineHarness", harness_server.create_server),
        ("gamachineMail", mail_server.create_server),
        ("gamachineAgents", agent_tools_server.create_server),
        ("gamachineComputer", computer_server.create_server),
        ("gamachineBrowser", browser_server.create_server),
    ):
        if family in original:
            tools = catalog(factory())
            assert expected.keys().isdisjoint(tools)
            for tool in tools:
                assert chat_tools.family_tool("mcp__gamachine__" + tool) == f"mcp__{family}__{tool}"
            expected.update(tools)
    assert actual == expected
    assert ("agent_start" in actual) is (cid == 41)
    assert not {"save_file", "bash", "run_script"} & actual.keys()


def test_claude_rejects_mixed_owners_and_keeps_side_chat_narrow(desktop):
    entries = claude_entries(41)
    side = {"gamachineHarness": entries["gamachineHarness"]}
    assert chat_tools.claude_servers(side) == side
    entries["gamachineMail"] = mailbox.claude_server_entry(42)
    with pytest.raises(ValueError):
        chat_tools.claude_servers(entries)
    with pytest.raises(ValueError):
        chat_tools.create_claude_server("gamachineHarness,unityai")


@pytest.mark.parametrize("read_only", [False, True])
def test_claude_approval_parity(tmp_path, read_only):
    session = claude_sdk_session.ClaudeSDKSession(41, cwd=str(tmp_path), read_only=read_only)
    names = catalog(chat_tools.create_claude_server(",".join(chat_tools.FAMILIES)))

    async def check():
        for tool in names:
            result = await session._can_use_tool("mcp__gamachine__" + tool, {}, None)
            allowed = not read_only or tool in harness_notes.HARNESS_TOOLS
            assert type(result).__name__ == ("PermissionResultAllow" if allowed else "PermissionResultDeny")

    asyncio.run(check())


@pytest.mark.parametrize("computer_on,browser_on", [(False, True), (True, False), (True, True)])
def test_codex_preserves_catalog_and_script_boundary(monkeypatch, computer_on, browser_on):
    monkeypatch.setattr(codex_session, "_configured_codex_mcp_names", lambda: {"unityai"})
    monkeypatch.setattr(computer.settings, "enabled_now", lambda: computer_on)
    monkeypatch.setattr(browser.settings, "enabled_now", lambda: browser_on)
    monkeypatch.delenv(chat_tools.DESKTOP_ENV, raising=False)
    monkeypatch.delenv(SCRIPT_TOOL_ENV, raising=False)
    config = codex_session._trusted_mcp_config([CONVERSATION_ENV])["mcp_servers"]
    assert set(config) == {"unityai"}
    assert config["unityai"]["env_vars"] == [CONVERSATION_ENV]
    assert config["unityai"]["default_tools_approval_mode"] == "approve"
    side = codex_session._trusted_mcp_config([CONVERSATION_ENV], read_only=True)["mcp_servers"]
    assert "env" not in side["unityai"]
    expected = catalog(server.create_server())
    if computer_on:
        expected.update(catalog(computer_server.create_server()))
    if browser_on:
        expected.update(catalog(browser_server.create_server()))
    monkeypatch.setenv(chat_tools.DESKTOP_ENV, config["unityai"]["env"][chat_tools.DESKTOP_ENV])
    combined = server.create_server()
    assert catalog(combined) == expected
    monkeypatch.setenv(CONVERSATION_ENV, "41")
    monkeypatch.setenv(READ_ONLY_ENV, "1")
    for name in ("browser_tabs", "computer_list_apps"):
        if name in expected:
            args = {"args": {}} if name.startswith("computer_") else {}
            result = asyncio.run(combined.call_tool(name, args))
            assert result.is_error and "Read-only" in result.content[0].text


@pytest.mark.parametrize("computer_on,browser_on", [(True, False), (False, True), (True, True)])
def test_codex_disabled_unityai_keeps_standalone_desktop(monkeypatch, tmp_path, computer_on, browser_on):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        '[mcp_servers.unityai]\ncommand = "unused"\nenabled = false\n', encoding="utf-8",
    )
    monkeypatch.setattr(computer.settings, "enabled_now", lambda: computer_on)
    monkeypatch.setattr(browser.settings, "enabled_now", lambda: browser_on)
    monkeypatch.setattr(codex_session.connectors_registration, "codex_thread_entry", lambda env: None)

    config = codex_session._trusted_mcp_config([CONVERSATION_ENV])["mcp_servers"]

    expected = {name for enabled, name in ((computer_on, computer.SERVER_NAME),
                                           (browser_on, browser.SERVER_NAME)) if enabled}
    assert set(config) == expected
    for entry in config.values():
        assert entry["command"]
        assert entry["env_vars"] == [CONVERSATION_ENV]


@pytest.fixture
def agy_home(monkeypatch, tmp_path, desktop):
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.delenv("GAMACHINE_AGY_GLOBAL_MCP", raising=False)
    paths = [tmp_path / ".gemini" / d / "mcp_config.json" for d in ("config", "antigravity-cli")]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text('{"mcpServers":{"foreign":{"command":"other"}}}', encoding="utf-8")
    return paths


def test_agy_private_home_owns_only_product_entries(agy_home, tmp_path):
    original = [path.read_bytes() for path in agy_home]
    homes = []
    for workspace in ("one", "two", "one"):
        provider = agy_provider.AgyProvider()
        cwd = str(tmp_path / workspace)
        provider.configure_chat_home(cwd)
        provider._register_mcp("launcher", cwd, "http://127.0.0.1:1")
        provider._register_agy_workspace(cwd)
        env = provider.chat_env({"GEMINI_CONFIG_DIR": "unrelated", CONVERSATION_ENV: "41"})
        assert env[CONVERSATION_ENV] == "41" and "GEMINI_CONFIG_DIR" not in env
        assert env["HOME"] == env["USERPROFILE"] != str(tmp_path)
        homes.append(env["HOME"])
        for path in agy_home:
            private = Path(env["HOME"]) / path.relative_to(tmp_path)
            servers = json.loads(private.read_text(encoding="utf-8"))["mcpServers"]
            assert set(servers) == {"unityai"}
            entry = servers["unityai"]
            assert entry["env"]["WORKSPACE"] == cwd
            assert entry["env"][chat_tools.DESKTOP_ENV] == "gamachineComputer,gamachineBrowser"
            assert entry["env"]["HOME"] == str(tmp_path)
            assert CONVERSATION_ENV not in entry["env"]
            assert "LOCAL_APP_TOKEN" not in entry["env"]
            assert not any(entry["env"][key] for key in agy_provider.AGY_CHILD_SECRET_BLANKS)
    assert homes[0] == homes[2] != homes[1]
    assert original == [path.read_bytes() for path in agy_home]


def test_agy_global_mcp_requires_opt_in(agy_home, tmp_path, monkeypatch):
    monkeypatch.setenv("GAMACHINE_AGY_GLOBAL_MCP", "1")
    provider = agy_provider.AgyProvider()
    provider.configure_chat_home(str(tmp_path))
    provider._register_mcp("launcher", str(tmp_path), "http://127.0.0.1:1")
    assert provider.chat_env({"HOME": str(tmp_path)}) == {"HOME": str(tmp_path)}
    for path in agy_home:
        assert "foreign" in json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


def test_agy_does_not_fall_back_on_write_error(agy_home, tmp_path, monkeypatch):
    provider = agy_provider.AgyProvider()
    provider.configure_chat_home(str(tmp_path))
    monkeypatch.setattr(agy_provider, "_write_json_config", lambda *args: False)
    with pytest.raises(RuntimeError, match="isolated MCP"):
        provider._register_mcp("launcher", str(tmp_path), "http://127.0.0.1:1")
