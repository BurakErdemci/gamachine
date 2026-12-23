"""Turn-local normalization of one-shot CLI tool steps."""

import json
import re
from typing import Any


_TOOL_NAMES = {
    "view": "Read",
    "read": "Read",
    "write": "Write",
    "edit": "Edit",
    "apply_patch": "Edit",
    "glob": "Glob",
    "grep": "Grep",
    "bash": "Bash",
    "powershell": "Bash",
    "shell": "Bash",
}
_UNITYAI_FILE_TOOLS = {
    "save_file": "Write",
    "read_file": "Read",
    "list_directory": "list_directory",
    "delete_file": "delete_file",
    "run_terminal_command": "Bash",
}
_PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.MULTILINE)


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _string(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _arguments(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            patch = value.strip()
            if patch.startswith("*** Begin Patch"):
                match = _PATCH_FILE.search(patch)
                return {"file_path": match[1].strip() if match else "", "patch": patch}
            return {}
    args = dict(_object(value))
    for alias in ("path", "filePath"):
        if alias in args:
            args.setdefault("file_path", args.pop(alias))
    return args


def _tool_name(name: Any, server: Any = None, tool: Any = None) -> str:
    name, server, tool = _string(name), _string(server), _string(tool)
    if not (server and tool) and name.startswith("mcp__"):
        server, _, tool = name.removeprefix("mcp__").partition("__")
    if server and tool:
        if server == "unityai" and tool in _UNITYAI_FILE_TOOLS:
            return _UNITYAI_FILE_TOOLS[tool]
        return f"mcp__{server}__{tool}"
    return _TOOL_NAMES.get(name.lower(), name)


def _output_text(value: Any) -> str:
    # Cursor MCP wraps text as [{"text": {"text": "..."}}]. Untie these
    # envelopes so multiline output and capture paths keep their original form.
    from .cli_base import _cli_value_to_text

    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return _cli_value_to_text(value)


class CLIToolEvents:
    """Keep tool names for matching completions to calls within one turn."""

    def __init__(self, cli: str | None):
        self.cli = cli
        self._names: dict[str, str] = {}

    def parse(self, event: Any) -> list[dict] | None:
        if not isinstance(event, dict):
            return None
        kind = event.get("type")
        if self.cli == "copilot" and kind in ("tool.execution_start", "tool.execution_complete"):
            return self._copilot(kind, _object(event.get("data")))
        if self.cli == "cursor" and kind == "tool_call":
            return self._cursor(event)
        if self.cli == "opencode" and kind == "tool_use":
            return self._opencode(_object(event.get("part")))
        if self.cli == "kimi":
            if event.get("role") == "assistant" and "tool_calls" in event:
                return self._kimi_calls(event["tool_calls"])
            if event.get("role") == "tool":
                return self._result(event.get("tool_call_id"), event.get("content"), True)
        return None

    def _call(self, tool_id: Any, name: str, arguments: Any) -> list[dict]:
        if not isinstance(tool_id, str) or not tool_id or not name or tool_id in self._names:
            return []
        # Claude imports cli_base for queued turns. Resolve its formatters
        # only once the provider modules have finished importing.
        from .claude_sdk_session import _describe_tool, _trim_args

        args = _arguments(arguments)
        # Claude's Read/Bash/Glob/Grep summaries expect a string target.
        detail = dict(args)
        for key in ("file_path", "pattern", "command"):
            if key in detail and not isinstance(detail[key], str):
                detail[key] = _output_text(detail[key])
        if name in ("Glob", "Grep") and "file_path" in detail:
            detail["path"] = detail["file_path"]
        summary = _describe_tool(name, detail)
        self._names[tool_id] = name
        return [{"type": "tool_call", "tool": name, "tool_id": tool_id,
                 "arguments": _trim_args(args), "summary": summary}]

    def _result(self, tool_id: Any, value: Any, success: bool, name: str = "") -> list[dict]:
        if not isinstance(tool_id, str) or not tool_id:
            return []
        name = self._names.pop(tool_id, name)
        if not name:
            return []
        from .claude_sdk_session import _tool_result_event

        return [_tool_result_event(name, tool_id, success, _output_text(value))]

    def _copilot(self, kind: str, data: dict) -> list[dict]:
        tool_id = data.get("toolCallId")
        if kind == "tool.execution_start":
            name = _tool_name(data.get("toolName"), data.get("mcpServerName"), data.get("mcpToolName"))
            if name == "report_intent":
                return []
            return self._call(tool_id, name, data.get("arguments"))
        result = data.get("result", data.get("error"))
        return self._result(tool_id, _object(result).get("content", result),
                            data.get("success") is True)

    def _cursor(self, event: dict) -> list[dict]:
        envelope = _object(event.get("tool_call"))
        tool_id = event.get("call_id") or envelope.get("toolCallId")
        kind, payload = next(((k, v) for k, v in envelope.items()
                              if k.endswith("ToolCall") and isinstance(v, dict)), ("", {}))
        if not kind or kind == "getMcpToolsToolCall":
            return []
        args = payload.get("args")
        name = _tool_name(kind.removesuffix("ToolCall"))
        if kind == "mcpToolCall":
            mcp = _object(args)
            name = _tool_name(mcp.get("name") or mcp.get("toolName"),
                              mcp.get("providerIdentifier") or mcp.get("serverIdentifier"),
                              mcp.get("toolName"))
            args = mcp.get("args")
        if event.get("subtype") == "started":
            return self._call(tool_id, name, args)
        if event.get("subtype") == "completed":
            result = _object(payload.get("result"))
            output = result.get("success")
            success = isinstance(output, dict) and not output.get("isError")
            if not isinstance(output, dict):
                output = result or None
            return self._result(tool_id, _object(output).get("content", output), success, name)
        return []

    def _opencode(self, part: dict) -> list[dict]:
        # OpenCode uses a single underscore for the MCP server separator.
        from .opencode_provider import _GAMACHINE_SERVERS

        name = _string(part.get("tool"))
        for server in _GAMACHINE_SERVERS:
            prefix = f"{server}_"
            if name.startswith(prefix) and len(name) > len(prefix):
                name = _tool_name(name, server, name[len(prefix):])
                break
        else:
            name = _tool_name(name)
        tool_id = part.get("callID")
        state = _object(part.get("state"))
        if state.get("status") not in ("completed", "error"):
            return []
        call = self._call(tool_id, name, state.get("input"))
        if not call:
            return []
        output = state.get("output")
        if output is None:
            output = state.get("error")
        return call + self._result(tool_id, output, state["status"] == "completed")

    def _kimi_calls(self, calls: Any) -> list[dict]:
        if not isinstance(calls, list):
            return []
        events = []
        for value in calls:
            call = _object(value)
            function = _object(call.get("function"))
            events.extend(self._call(call.get("id"), _tool_name(function.get("name")),
                                     function.get("arguments")))
        return events
