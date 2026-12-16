"""Pack the enabled chat tools at the CLI boundary, after session policy selection."""

SERVER = "gamachine"
PREFIX = f"mcp__{SERVER}__"
DESKTOP_ENV = "GAMACHINE_DESKTOP_TOOLS"
COMPUTER = "gamachineComputer"
BROWSER = "gamachineBrowser"
FAMILIES = ("gamachineHarness", "gamachineMail", "gamachineAgents", COMPUTER, BROWSER)


def claude_servers(entries: dict) -> dict:
    """Keep the original entries for session comparison and run_script's restricted groups."""
    from harness_notes import mcp_server_argv

    servers = dict(entries)
    selected = [name for name in FAMILIES if name in entries]
    # A read-only session already starts a single harness process.
    if not selected or selected == ["gamachineHarness"]:
        return servers
    env = {}
    for name in selected:
        entry = servers.pop(name)
        for key, value in entry["env"].items():
            if key in env and env[key] != value:
                raise ValueError(f"Inconsistent chat MCP environment: {key}")
            env[key] = value
    argv = mcp_server_argv()
    servers[SERVER] = {
        "type": "stdio", "command": argv[0],
        "args": [*argv[1:], "--chat-tools", ",".join(selected)], "env": env,
    }
    return servers


def family_tool(name: str) -> str:
    """Restore the existing names for Claude approval checks and tool events."""
    if not name.startswith(PREFIX):
        return name
    from agentic import mailbox, subagents
    import harness_notes

    tool = name[len(PREFIX):]
    for family in (harness_notes, mailbox, subagents):
        original = f"mcp__{family.CLAUDE_SERVER_NAME}__{tool}"
        if original in family.CLAUDE_TOOL_NAMES:
            return original
    if tool.startswith("computer_"):
        return f"mcp__{COMPUTER}__{tool}"
    if tool.startswith("browser_"):
        return f"mcp__{BROWSER}__{tool}"
    return name


def pack_desktop(servers: dict) -> None:
    """Fold switched-on desktop tools into unityai, retaining standalone fallback without it."""
    if "unityai" not in servers:
        return
    enabled = [name for name in (COMPUTER, BROWSER) if name in servers]
    if enabled:
        servers["unityai"].setdefault("env", {})[DESKTOP_ENV] = ",".join(enabled)
        for name in enabled:
            del servers[name]


def desktop_server(name: str, instructions: str, selected):
    """Use the computer server's lifespan so the driver still closes on stdio EOF."""
    from mcp.server.mcpserver import MCPServer

    if BROWSER in selected:
        from browser_use import server as browser
        instructions += "\n\n" + browser.INSTRUCTIONS
    if COMPUTER in selected:
        from computer_use import server as computer
        mcp = computer.create_server(name=name, instructions_extra=instructions, require_chat=True)
    else:
        mcp = MCPServer(name=name, instructions=instructions)
    if BROWSER in selected:
        browser.register_browser_tools(mcp)
    return mcp


def create_claude_server(families: str):
    """Explicit subset only. Never register unityai's file, shell or script tools here."""
    from unity_ai_mcp import agent_tools_server, harness_server, mail_server
    from unity_ai_mcp.tools.agent_tools import register_agent_tools
    from unity_ai_mcp.tools.mailbox_tools import register_mailbox_tools
    from unity_ai_mcp.tools.team_tools import register_team_tools
    from unity_ai_mcp.tools.show_tools import register_show_tools

    selected = set(families.split(","))
    if not selected.issubset(FAMILIES):
        raise ValueError("Invalid chat MCP tool selection")
    groups = (
        ("gamachineHarness", harness_server.INSTRUCTIONS, (harness_server.register_tools,)),
        ("gamachineMail", mail_server.INSTRUCTIONS,
         (register_mailbox_tools, register_team_tools, register_show_tools)),
        ("gamachineAgents", agent_tools_server.INSTRUCTIONS, (register_agent_tools,)),
    )
    instructions = "\n\n".join(note for key, note, _ in groups if key in selected)
    mcp = desktop_server(SERVER, instructions, selected)
    for key, _, registrations in groups:
        if key in selected:
            for register in registrations:
                register(mcp)
    return mcp
