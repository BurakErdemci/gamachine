"""The transport may change, the set of tools and the callers' permissions may not."""
import asyncio
import sys

import pytest

import harness_notes
from agentic import mailbox, subagents
from browser_use import registration as browser, server as browser_server
from computer_use import registration as computer, server as computer_server
from providers import claude_sdk_session, codex_session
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
