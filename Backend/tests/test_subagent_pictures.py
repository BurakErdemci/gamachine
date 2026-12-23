"""The pictures a helper is remembered by (agentic/subagents.py note_event / row_pictures, game_pictures.py)."""
import asyncio
import json
import time
from pathlib import Path

import pytest

import game_pictures
from agentic import subagents
from tests.test_subagent_progress import _child, ev
from providers.codex_session import CodexSession
from tests.test_subagents import _ep, env, network_guard  # noqa: F401

SHOTS = "C:\\Game\\Library\\GamachineCaptures\\lanes\\boss\\"


def _step(conv, tool_name, output="", ok=True, tid="t", **args):
    subagents.note_event(conv, ev("tool_call", tool=tool_name, tool_id=tid, arguments=args))
    subagents.note_event(conv, ev("tool_result", tool=tool_name, tool_id=tid, success=ok, output=output))


def _reply(*names, **more):
    return json.dumps({"success": True, "data": {"captures": [{"frame": 1, "path": f"{SHOTS}{n}.png"} for n in names], **more}})


@pytest.fixture
def helper(env):  # noqa: F811
    _, row = _child(env)
    subagents.note_turn_start(row["child_conv"])
    return row


def seen(row):
    return [(p["path"].rsplit("\\", 1)[-1], p["kind"]) for p in subagents.row_pictures(row)]


def test_captures_and_opened_pictures_newest_last_and_bounded(helper):
    conv = helper["child_conv"]
    _step(conv, "mcp__unityMCP__play_step", _reply("a", "b"))
    _step(conv, "Read", file_path="C:\\Game\\sheet.png")
    _step(conv, "mcp__gamachineScript__run_script",
          "run_script finished in 2 s\nResult:\n" + json.dumps([{"path": f"{SHOTS}a.png"}]))
    assert seen(helper) == [("b.png", "game"), ("sheet.png", "look"), ("a.png", "game")]
    _step(conv, "mcp__unityMCP__play_step", _reply(*"cdefghij"))
    assert [name for name, _ in seen(helper)] == ["e.png", "f.png", "g.png", "h.png", "i.png", "j.png"]
    subagents.note_turn_end(conv)
    assert len(subagents.row_pictures({**helper, "status": "done"})) == 6
    subagents.note_turn_start(conv)
    assert subagents.row_pictures(helper) == []


def test_what_is_not_a_look_at_the_game_is_left_out(helper):
    conv = helper["child_conv"]
    _step(conv, "Bash", _reply("a"), command="cat reply.json")
    _step(conv, "mcp__unityMCP__play_step", _reply("a"), ok=False)
    _step(conv, "Read", file_path="Library/relative.png")
    _step(conv, "Read", file_path="C:\\Game\\notes.md")
    _step(conv, "Read", ok=False, file_path="C:\\Game\\gone.png")
    _step(conv, "Read", file_path="C:\\" + "x" * 700 + ".png")
    _step(conv, "mcp__unityMCP__execute_code", json.dumps({"data": {"result": "C:\\Game\\Assets\\logo.png"}}))
    _step(conv, "mcp__unityMCP__play_step", 7)
    assert subagents.row_pictures(helper) == []


def test_replies_of_the_other_agents_and_cut_ones(helper):
    conv = helper["child_conv"]
    codex = json.dumps({"content": [{"type": "text", "text": _reply("codex")}]})
    subagents.note_event(conv, ev("tool_call", tool="mcpToolCall", tool_id="1",
                                  arguments={"server": "unityMCP", "tool": "play_step", "arguments": "{}"}))
    subagents.note_event(conv, ev("tool_result", tool="mcpToolCall", tool_id="1", success=True, output=codex))
    _step(conv, "mcp_unityMCP_play_capture", _reply("cut", "lost")[:-40])
    assert [name for name, _ in seen(helper)] == ["codex.png", "cut.png"]


def test_a_running_program_shows_its_captures_before_it_ends(helper):
    conv = helper["child_conv"]
    subagents.note_event(conv, ev("tool_call", tool="mcp__gamachineScript__run_script", tool_id="s", arguments={}))
    subagents.note_event(conv, ev("script_progress", tool_id="s", shots=[
        {"path": f"{SHOTS}a.png", "frame": 60}, {"path": "C:\\secret.png"}, None, {"path": 3}]))
    subagents.note_event(conv, ev("script_progress", tool_id="s", shots="x"))
    assert seen(helper) == [("a.png", "game")]
    assert subagents.progress(conv)["phase"] == "running_tool"


def test_paths_are_plain_text_of_a_bounded_length():
    assert game_pictures.is_capture("/g/Library/GamachineCaptures/a.jpg")
    assert not game_pictures.is_capture("/g/Library/GamachineCaptures/a\n.jpg")
    assert game_pictures.captures_in_text("\"" + "\\\\" * 100_000) == []
    deep = f"{SHOTS}a.png"
    for _ in range(30):
        deep = [deep]
    assert game_pictures.captures_in(deep) == []


_SHARED = Path(__file__).resolve().parents[2] / "Frontend/frontend/__tests__/fixtures/capture-paths.json"


@pytest.mark.parametrize("case", json.loads(_SHARED.read_text(encoding="utf-8")), ids=lambda c: c["name"])
def test_the_list_shared_with_the_window(case):
    assert game_pictures.captures_in(case["value"]) == case["shots"]


def test_a_wide_reply_is_read_only_as_far_as_the_budget():
    class Counted(list):
        read = 0

        def __iter__(self):
            for item in super().__iter__():
                Counted.read += 1
                yield item

    path = f"{SHOTS}a.png"
    assert game_pictures.captures_in(Counted([path] + [0] * 50_000)) == [{"path": path}]
    assert Counted.read <= 4001
    assert game_pictures.captures_in({"a": path, **{str(i): 0 for i in range(50_000)}}) == [{"path": path}]
    started = time.monotonic()
    assert game_pictures.captures_in_text('\\"' * 100_000) == []
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("tool, args", [
    ("call_mcp_tool", {"ServerName": "s", "ToolName": "view_image", "Arguments": {"file_path": "C:\\Game\\a.png"}}),
    ("mcpToolCall", {"server": "s", "tool": "read_file", "arguments": '{"path": "C:\\\\Game\\\\a.png"}'}),
])
def test_a_look_inside_a_wrapper_call(helper, tool, args):
    _step(helper["child_conv"], tool, **args)
    assert seen(helper) == [("a.png", "look")]


def test_a_new_turn_on_its_way_does_not_show_the_last_ones_pictures(helper):
    conv = helper["child_conv"]
    _step(conv, "mcp__unityMCP__play_step", _reply("a"))
    subagents.note_turn_end(conv)
    assert subagents.row_pictures({**helper, "status": "running"}) == []
    assert len(subagents.row_pictures({**helper, "status": "done"})) == 1


def test_a_long_reply_is_known_by_its_newest_pictures(helper):
    conv = helper["child_conv"]
    names = [f"f{i:03}" for i in range(100)]
    whole = _reply(*names)
    subagents.note_event(conv, ev("tool_result", tool="mcp__unityMCP__play_step", success=True, output=whole[:3000],
                                  captures=[*game_pictures.captures_in_text(whole), "C:\\secret.png", 7][-6:]))
    assert [name for name, _ in seen(helper)] == ["f096.png", "f097.png", "f098.png", "f099.png"]
    assert game_pictures.captures_in_text("x" * 300_000 + _reply("late")) == [f"{SHOTS}late.png"]


async def test_the_codex_event_carries_them_past_its_cut():
    session = CodexSession(conversation_id=1, cwd=".")
    session._out_q = asyncio.Queue()
    names = [f"f{i:03}" for i in range(100)]
    item = {"id": "1", "type": "mcpToolCall", "server": "unityMCP", "tool": "play_step", "status": "completed",
            "result": {"content": [{"type": "text", "text": _reply(*names)}]}}
    await session._handle_notification({"method": "item/completed", "params": {"item": item}})
    event = session._out_q.get_nowait()
    assert len(event["output"]) < 3100
    assert event["captures"][-1] == f"{SHOTS}f099.png"
    await session._handle_notification({"method": "item/completed", "params": {"item": {**item, "tool": "read_file"}}})
    assert "captures" not in session._out_q.get_nowait()


async def test_the_list_the_window_polls_has_them(env, helper):  # noqa: F811
    _step(helper["child_conv"], "mcp__unityMCP__play_step", _reply("a"))
    listed = await _ep(env.srouter, "/subagents/list")(conversation_id=helper["parent_conv"], x_session_token="")
    assert listed["agents"][0]["pictures"] == [{"path": f"{SHOTS}a.png", "kind": "game"}]


async def test_the_claude_event_carries_them_past_its_cut_and_a_program_is_known_by_its_step(tmp_path):
    from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage
    from providers.claude_sdk_session import ClaudeSDKSession
    from unity_ai_mcp.script_server import CLAUDE_TOOL_NAME
    session = ClaudeSDKSession(conversation_id=7, cwd=str(tmp_path))
    session._out_q = asyncio.Queue()

    async def step(tid, name, args, output):
        await session._on_message(AssistantMessage(model="m", content=[ToolUseBlock(id=tid, name=name, input=args)]))
        scripts = dict(session._open_scripts)
        await session._on_message(UserMessage(content=[ToolResultBlock(tool_use_id=tid, content=output)]))
        events = [session._out_q.get_nowait() for _ in range(session._out_q.qsize())]
        return scripts, next(e for e in events if e["type"] == "tool_result")

    whole = _reply(*[f"f{i:03}" for i in range(100)])
    _, event = await step("a", "mcp__unityMCP__play_step", {}, whole)
    assert event["captures"][-1] == f"{SHOTS}f099.png"
    _, event = await step("b", "Bash", {}, whole)
    assert "captures" not in event
    scripts, _ = await step("c", CLAUDE_TOOL_NAME, {"code": "x"}, "done")
    assert scripts == {"c": "x"} and session._open_scripts == {}
