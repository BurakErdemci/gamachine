"""Replay captured JSONL through the one-shot providers and their consumers."""

import asyncio
import json
import sys
from itertools import groupby
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentic.agent_runner import AgentRunner
from game_pictures import is_play_tool
from providers.copilot_provider import CopilotProvider
from providers.cursor_provider import CursorProvider
from providers.kimi_provider import KimiProvider
from providers.opencode_provider import OpenCodeProvider


_FIXTURES = Path(__file__).parent / "fixtures" / "cli_steps"
_PROVIDERS = {
    "copilot": (CopilotProvider, "copilot-auto"),
    "cursor": (CursorProvider, "cursor-auto"),
    "opencode": (OpenCodeProvider, "opencode:opencode/big-pickle"),
    "kimi": (KimiProvider, "kimi-k3"),
}


@pytest.fixture
def provider_stream(monkeypatch):
    def stream(cli, lines):
        cls, name = _PROVIDERS[cli]
        provider = cls(binary_name=name)

        async def finished():
            return 0

        async def spawn(executable, *args, **kwargs):
            assert executable == sys.executable and not args
            stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
            stdout.feed_data("".join(f"{line}\n" for line in lines).encode("utf-8"))
            stdout.feed_eof()
            stderr.feed_eof()
            return SimpleNamespace(pid=None, stdout=stdout, stderr=stderr,
                                   returncode=0, wait=finished)

        if cli == "opencode":
            monkeypatch.setattr("providers.opencode_provider.opencode_context_window", lambda model: 200_000)
        monkeypatch.setattr(provider, "_build_cmd", lambda *args: [sys.executable])
        monkeypatch.setattr(provider, "_write_mcp_config", lambda cwd: "")
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        return provider

    return stream


async def _collect(provider, workspace):
    return [event async for event in provider.analyze_code("Read a.txt", cwd=str(workspace))]


def _order(events):
    """Keep text blocks in order, independent of their number of wire deltas."""
    result = []
    for kind, group in groupby(events, lambda event: event["type"]):
        group = list(group)
        if kind in ("delta", "thinking"):
            result.append((kind, "".join(event["text"] for event in group)))
        else:
            result.extend((kind, event["tool"]) if "tool" in event else kind for event in group)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("cli,expected", [
    ("copilot", [
        ("tool_call", "Read"), ("tool_call", "Glob"), ("tool_result", "Read"),
        ("tool_result", "Glob"), ("tool_call", "Edit"), ("tool_result", "Edit"),
        ("tool_call", "Read"), ("tool_result", "Read"),
        ("tool_call", "mcp__probe__play_step"), ("tool_result", "mcp__probe__play_step"),
        ("delta", "done"), "session_meta", "final",
    ]),
    ("cursor", [
        "session_meta", ("thinking", "The"),
        ("delta", "I'll create `a.txt`, read it back, then call `play_step` with `frames=1`."),
        ("tool_call", "Edit"), ("tool_result", "Edit"), ("thinking", "Good,"),
        ("tool_call", "Read"), ("tool_result", "Read"),
        ("tool_call", "mcp__probe__play_step"), ("tool_result", "mcp__probe__play_step"),
        ("thinking", "All steps completed successfully."), ("delta", "\n\ndone"), "final",
    ]),
    ("opencode", [
        "session_meta", ("tool_call", "Write"), ("tool_result", "Write"),
        ("tool_call", "Read"), ("tool_result", "Read"),
        ("tool_call", "probe_play_step"), ("tool_result", "probe_play_step"),
        ("delta", "done"), "final",
    ]),
])
async def test_recorded_tool_steps(cli, expected, provider_stream, tmp_path):
    lines = (_FIXTURES / f"{cli}.jsonl").read_text(encoding="utf-8").splitlines()
    provider = provider_stream(cli, lines)
    events = await _collect(provider, tmp_path)
    assert _order(events) == expected
    calls = {event["tool_id"]: event for event in events if event["type"] == "tool_call"}
    results = {event["tool_id"]: event for event in events if event["type"] == "tool_result"}
    assert calls and calls.keys() == results.keys()
    for tool_id, call in calls.items():
        assert isinstance(call["arguments"], dict) and call["summary"]
        assert results[tool_id]["tool"] == call["tool"]
        assert results[tool_id]["success"] is True
    assert not any(event["text"].startswith(("🔧", "↩"))
                   for event in events if event["type"] == "thinking")
    assert events[-1]["text"] == "".join(event["text"] for event in events if event["type"] == "delta")
    if cli == "copilot":
        patch = next(call for call in calls.values() if call["tool"] == "Edit")
        assert patch["arguments"]["file_path"] == r"<scratch>\cp\a.txt"
        assert patch["arguments"]["patch"].endswith("+hi\n*** End Patch")
    elif cli == "opencode":
        read = next(call for call in calls.values() if call["tool"] == "Read")
        assert read["arguments"] == {"file_path": r"<scratch>\oc\a.txt"}
        assert provider.context_reading["used"] == 25932


def _cursor_text(text, **metadata):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, **metadata}


def _cursor_tool(subtype, tool_id, kind, **payload):
    return {"type": "tool_call", "subtype": subtype, "call_id": tool_id,
            "tool_call": {"hookAdditionalContexts": [], "toolCallId": tool_id,
                          f"{kind}ToolCall": payload}}


@pytest.mark.asyncio
async def test_cursor_keeps_repeated_words_and_survives_unfinished_tools(provider_stream, tmp_path):
    events = [
        _cursor_text("go", timestamp_ms=1),
        _cursor_text(" go", timestamp_ms=2),
        _cursor_text("go go", timestamp_ms=3, model_call_id="m1"),
        _cursor_tool("started", "shell", "shell", args={"command": "pwd"}),
        _cursor_tool("completed", "shell", "shell", result={"failure": {"message": "failed"}}),
        _cursor_text("go go", timestamp_ms=4),
        _cursor_text("go go", timestamp_ms=5, model_call_id="m2"),
        _cursor_tool("started", "grep", "grep", args={"pattern": "a"}),
        _cursor_tool("completed", "grep", "grep", result={"success": None}),
        _cursor_tool("started", "delete", "delete", args={"filePath": "a.txt"}),
        {"type": "tool_call", "subtype": "completed", "call_id": [], "tool_call": []},
        _cursor_text("go", timestamp_ms=6),
        _cursor_text("go", timestamp_ms=7),
        _cursor_text("gogo"),
    ]
    provider = provider_stream("cursor", map(json.dumps, events))
    events = await _collect(provider, tmp_path)
    assert _order(events) == [
        ("delta", "go go"), ("tool_call", "Bash"), ("tool_result", "Bash"),
        ("delta", "\n\ngo go"), ("tool_call", "Grep"), ("tool_result", "Grep"),
        ("tool_call", "delete"), ("delta", "\n\ngogo"), "final",
    ]
    assert events[3]["success"] is False and "failed" in events[3]["output"]
    assert next(event for event in events if event["type"] == "tool_result"
                and event["tool_id"] == "grep")["success"] is False
    assert events[-1]["text"] == "go go\n\ngo go\n\ngogo"


@pytest.mark.asyncio
async def test_kimi_ignores_malformed_calls_and_completions(provider_stream, tmp_path):
    lines = [
        {"role": "assistant", "tool_calls": {"unexpected": 1}},
        {"role": "assistant", "tool_calls": [None, {"id": [], "function": {"name": "bad"}},
                                             {"id": "c", "function": {"name": "mcp__unityai__save_file",
                                                                      "arguments": "[]"}}]},
        {"role": "tool", "tool_call_id": []},
        {"role": "tool", "tool_call_id": "c", "content": "saved"},
        {"role": "assistant", "content": "done"},
    ]
    provider = provider_stream("kimi", map(json.dumps, lines))
    events = await _collect(provider, tmp_path)
    assert _order(events) == [("tool_call", "Write"), ("tool_result", "Write"),
                              ("delta", "done"), "final"]
    assert events[0]["arguments"] == {}
    assert events[1]["output"] == "saved"


@pytest.mark.asyncio
async def test_chat_stream_forwards_tool_data_and_play_captures(provider_stream, tmp_path, monkeypatch):
    from ai_providers import AIProviderManager
    from providers.oneshot_cli import _SESSIONS
    from routes.conversation_routes import _TurnReply, _sse_event

    capture = "C:/Unity/GamachineCaptures/frame1.png"
    output = json.dumps({"log": "x" * 3600, "capture": capture})
    cursor_args = {"providerIdentifier": "unityMCP", "toolName": "play_step", "args": {"frames": 1}}
    lines = [
        _cursor_text("Before"),
        _cursor_tool("started", "play", "mcp", args=cursor_args),
        _cursor_tool("completed", "play", "mcp", result={
            "success": {"isError": False, "content": [{"text": {"text": output}}]}}),
        _cursor_text("After"),
    ]
    provider = provider_stream("cursor", map(json.dumps, lines))
    monkeypatch.setattr(AIProviderManager, "get_provider", lambda config: provider)
    # Keep the real runner dispatch and CLI stream, without workspace or editor discovery.
    async def no_guide(self):
        pass

    monkeypatch.setattr(AgentRunner, "_prepare_agent_guide", no_guide)
    conv = 72519
    runner = AgentRunner(provider_type="subscription", api_key="", model_name="cursor-auto",
                         workspace_path=str(tmp_path), context="", conversation_id=conv)
    runner.read_only = True
    reply = _TurnReply()
    try:
        events = []
        async for event in runner.run("Play one frame"):
            frame = _sse_event(event.to_sse())
            assert frame is not None
            reply.add(frame)
            events.append(frame)
    finally:
        _SESSIONS.pop(("cursor", conv), None)

    assert [event.type for event in events] == ["text", "tool_call", "tool_result", "text", "response", "done"]
    before, call, result, after, response, _ = events
    assert before.data["content"] == "Before" and after.data["content"] == "\n\nAfter"
    assert response.data["content"] == "Before\n\nAfter" and reply.value() == "After"
    assert call.data["tool"] == "mcp__unityMCP__play_step" and is_play_tool(call.data["tool"])
    assert call.data["tool_id"] == result.data["tool_id"] == "play"
    assert call.data["arguments"] == {"frames": 1}
    assert result.data["success"] and result.data["captures"] == [capture]
    assert capture not in result.data["output"] and result.data["output"].startswith(output[:3000])


@pytest.mark.asyncio
async def test_helper_progress_shows_step_name_and_file(provider_stream, tmp_path):
    from agentic import subagents
    from agentic.agent_runner import AgentEvent

    path = "Assets/Player.cs"
    lines = [
        {"type": "tool.execution_start", "data": {"toolCallId": "hidden", "toolName": "report_intent"}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "hidden", "success": True}},
        {"type": "tool.execution_start", "data": {"toolCallId": "read", "toolName": "view",
                                                 "arguments": {"filePath": path}}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "read", "success": False,
                                                    "result": {"content": "Missing"}}},
    ]
    provider = provider_stream("copilot", map(json.dumps, lines))
    events = await _collect(provider, tmp_path)
    assert _order(events) == [("tool_call", "Read"), ("tool_result", "Read"), "final"]
    conv = 72520
    subagents.note_turn_start(conv)
    try:
        for payload in events[:2]:
            event = AgentEvent(payload["type"], {k: v for k, v in payload.items() if k != "type"})
            subagents.note_event(conv, event)
            view = subagents.progress(conv)
            if event.type == "tool_call":
                assert (view["phase"], view["step"]["tool"], view["step"]["target"]) == (
                    "running_tool", "Read", path)
        assert view["steps_failed"] == view["steps_done"] == 1
        assert view["last_steps"][0]["target"] == path
    finally:
        subagents.forget_progress(conv)


@pytest.mark.asyncio
async def test_bidi_in_call_summary_and_cursor_mcp_error(provider_stream, tmp_path):
    args = {"providerIdentifier": "unityai", "toolName": "read_file",
            "args": json.dumps({"path": "Assets/A\u202e.cs"})}
    lines = [
        _cursor_tool("started", "read", "mcp", args=args),
        _cursor_tool("completed", "read", "mcp", result={
            "success": {"isError": True, "content": [{"text": {"text": "Access denied"}}]}}),
    ]
    provider = provider_stream("cursor", map(json.dumps, lines))
    call, result, _ = await _collect(provider, tmp_path)
    assert call["tool"] == "Read" and call["summary"] == r"Assets/A\u202E.cs"
    assert call["arguments"] == {"file_path": "Assets/A\u202e.cs"}
    assert result["success"] is False and result["output"] == "Access denied"
