"""Helper release through the real routes with fake CLI and MCP processes."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import process_tree
import unity_lanes
from agentic import agent_runner, command_gates, subagents, turn_runner
from providers import agy_session as agy, cli_base, codex_session as cx, manager
from providers import claude_sdk_session as claude
from providers.agy_provider import AgyProvider
from providers.codex_provider import CodexProvider
from tests.test_agy_stream_session import FakeProcess, SESSION_ID
from tests.test_codex_wiring import FakeAppServer
from tests.test_subagents import (  # noqa: F401
    _Runner, _idle, _main, _post, _start, _until, env, network_guard,
)

pytestmark = pytest.mark.asyncio


class Tree:
    """Node -> app-server -> two MCP servers, plus an unrelated process."""
    pid = 10
    returncode = None
    stdin = None

    def __init__(self):
        self.parents = {10: 1, 11: 10, 12: 11, 13: 11, 20: 1}
        self.stubborn = set()
        self.events = []

    def kill(self):
        self.events.append("kill")
        if self.pid not in self.stubborn:
            self.parents.pop(self.pid, None)
            self.returncode = 1

    async def wait(self):
        self.events.append("wait")
        if self.returncode is None:
            raise asyncio.TimeoutError
        return self.returncode

    async def kill_pids(self, pids):
        self.events.append(set(pids))
        for pid in pids:
            if pid not in self.stubborn:
                self.parents.pop(pid, None)


@pytest.fixture
def tree(monkeypatch):
    tree = Tree()
    monkeypatch.setattr(cx, "_SESSIONS", {})
    monkeypatch.setattr(cx, "_RESUME_IDS", {})
    monkeypatch.setattr(cli_base, "UNREAPED", {})
    monkeypatch.setattr(claude, "_SESSIONS", {})
    monkeypatch.setattr(claude, "_CLOSE_TASKS", {})
    monkeypatch.setattr(agy, "_SESSIONS", {})
    monkeypatch.setattr(agy, "_RESUME_IDS", {})
    monkeypatch.setattr(agy, "_GATED_CHILDREN", {})
    monkeypatch.setattr(process_tree, "has_running_shell_work", lambda pid: False)
    monkeypatch.setattr(process_tree, "note_kill", lambda *args: None)
    monkeypatch.setattr(process_tree, "process_table", tree.parents.copy)
    monkeypatch.setattr(process_tree, "creation_time", lambda pid: pid if pid in tree.parents else None)
    monkeypatch.setattr(process_tree, "kill_pids", tree.kill_pids)
    monkeypatch.setattr(process_tree, "KILL_WAIT_S", 0.05)
    return tree


async def _finished(env, tree):
    parent = _main(env)
    kid = await _start(env, parent, brief="Find the violet key.")
    child = kid["chat_id"]
    await _idle(parent, child)
    sess = cx.get_session(child)
    sess._proc = tree
    sess._started = sess._ctx_injected = True
    sess.thread_id = "old"
    return parent, kid["agent_id"], sess


async def _close(env, parent, agent):
    return await _post(env, "/subagents/close", conversation_id=parent, agent_id=agent)


@pytest.mark.parametrize("free,age", [(None, 300), (2 * unity_lanes.GB, 300), (unity_lanes.GB, 0)])
async def test_sweep_only_releases_idle_helpers(env, tree, monkeypatch, free, age):
    parent, _, sess = await _finished(env, tree)
    child = sess.conversation_id
    ordinary = cx.get_session(parent)
    ordinary._started = True
    ordinary._proc = tree
    ordinary._last_cli_msg_at = time.time() - 600
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: free)
    if age:
        sess._last_cli_msg_at = time.time() - 290
        await subagents.sweep_once()
        assert cx.peek_session(child) is sess
    sess._last_cli_msg_at = time.time() - age
    await subagents.sweep_once()
    assert child not in cx._SESSIONS
    await _until(lambda: child in subagents._RELEASED)
    assert tree.parents == {20: 1}
    assert cx.peek_session(parent) is ordinary


@pytest.mark.parametrize("busy", [
    "turn", "lock", "runner", "commandExecution", "mcpToolCall", "dynamicToolCall",
    "fileChange", "approval", "gate", "request", "queued", "server_turn",
])
async def test_close_and_low_memory_sweep_preserve_busy_session(env, tree, monkeypatch, busy):
    parent, agent, sess = await _finished(env, tree)
    child = sess.conversation_id
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 0)
    if busy == "turn":
        sess._out_q = asyncio.Queue()
    elif busy == "server_turn":
        await sess._dispatch({"method": "turn/started", "params": {"turn": {"id": "t1"}}})
    elif busy == "lock":
        await sess._turn_lock.acquire()
    elif busy == "runner":
        monkeypatch.setattr(turn_runner, "busy", lambda cid: cid == child)
    elif busy == "approval":
        sess._active_gate_ids.add("approval")
    elif busy == "gate":
        monkeypatch.setitem(command_gates.APPROVAL_GATES, "card", asyncio.Event())
        monkeypatch.setitem(command_gates.GATE_OWNERS, "card", child)
    elif busy == "request":
        sess._pending[1] = asyncio.get_running_loop().create_future()
    elif busy == "queued":
        mid = env.db.add_message(child, "user", "later")
        env.db.queue_turn_input(child, mid, "user")
    else:
        await sess._dispatch({"method": "item/started", "params": {"item": {"type": busy, "id": "a"}}})
    await subagents.sweep_once()
    assert cx.peek_session(child) is sess
    assert not (await _close(env, parent, agent))["released"]
    assert cx.peek_session(child) is sess and not tree.events
    assert child not in subagents._RELEASED


@pytest.mark.parametrize("survivor", [10, 11, 13])
async def test_close_confirms_exit_and_retries_survivors(env, tree, survivor):
    parent, agent, sess = await _finished(env, tree)
    tree.stubborn.add(survivor)
    assert not (await _close(env, parent, agent))["released"]
    assert tree.parents == {survivor: tree.parents[survivor], 20: 1}
    assert sess.conversation_id not in subagents._RELEASED
    tree.stubborn.clear()
    assert (await _close(env, parent, agent))["released"]
    assert tree.parents == {20: 1}


async def test_retry_never_kills_a_reused_pid(env, tree, monkeypatch):
    parent, agent, _ = await _finished(env, tree)
    tree.stubborn.add(13)
    assert not (await _close(env, parent, agent))["released"]
    tree.stubborn.clear()
    tree.parents[13] = 20
    monkeypatch.setattr(process_tree, "creation_time", lambda pid: 1000 + pid)
    assert (await _close(env, parent, agent))["released"]
    assert tree.parents == {13: 20, 20: 1}


async def test_stale_parent_id_does_not_claim_an_older_branch(env, tree, monkeypatch):
    parent, agent, _ = await _finished(env, tree)
    tree.parents.update({31: 10, 32: 31})
    monkeypatch.setattr(process_tree, "creation_time", lambda pid: 1 if pid == 31 else pid)
    assert (await _close(env, parent, agent))["released"]
    assert tree.parents == {20: 1, 31: 10, 32: 31}


@pytest.mark.parametrize("family", ["codex", "agy", "direct"])
async def test_pid_reused_during_first_close_is_never_targeted(env, tree, monkeypatch, family):
    if family == "agy":
        parent, agent, _ = _agy_helper(env, tree)
    else:
        parent, agent, session = await _finished(env, tree)
    stamps = {pid: pid for pid in tree.parents}
    monkeypatch.setattr(process_tree, "creation_time", stamps.get)
    wait = tree.wait

    async def reuse_pid():
        stamps[13] = 99
        tree.parents[13] = 20
        return await wait()

    tree.wait = reuse_pid
    if family == "direct":
        await session.close()
    else:
        assert (await _close(env, parent, agent))["released"]
    assert tree.parents == {13: 20, 20: 1}
    assert tree.events == ["kill", "wait", {11, 12}]


async def test_queue_arriving_during_tree_snapshot_blocks_close(env, tree, monkeypatch):
    parent, agent, session = await _finished(env, tree)
    cid = session.conversation_id
    loop = asyncio.get_running_loop()

    queued = threading.Event()

    def enqueue():
        mid = env.db.add_message(cid, "user", "arrived during snapshot")
        env.db.queue_turn_input(cid, mid, "user")
        queued.set()

    def snapshot():
        loop.call_soon_threadsafe(enqueue)
        # A snapshot that finishes first lets the close decide before the message arrives.
        assert queued.wait(5)
        return tree.parents.copy()

    monkeypatch.setattr(process_tree, "process_table", snapshot)
    assert not (await _close(env, parent, agent))["released"]
    assert env.db.count_turn_inputs(cid) == 1
    assert cx.peek_session(cid) is session and not tree.events


@pytest.mark.parametrize("refused", [False, True])
async def test_close_resumes_thread_or_falls_back_with_history(env, tree, monkeypatch, refused):
    parent, agent, old = await _finished(env, tree)
    child = old.conversation_id
    assert "session open" in subagents.list_text(parent)
    assert (await _close(env, parent, agent))["released"]
    assert tree.parents == {20: 1}
    assert "wait" in tree.events and {11, 12, 13} in tree.events
    assert child not in cx._SESSIONS
    assert (await _close(env, parent, agent))["already_released"]

    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(CodexProvider, "_write_mcp_config", lambda *args: None)
    servers = []

    def reply(thread):
        return {"result": {"thread": {"id": thread}, "approvalsReviewer": "user"}}

    async def request(session, method, params, timeout=60):
        if not servers:
            servers.append(FakeAppServer(session, {
                "thread/resume": {"error": {"message": "missing thread"}} if refused else reply("old"),
                "thread/start": reply("fresh"),
            }))
        return await servers[0].request(method, params, timeout)

    original = _Runner.run

    async def run(self, message):
        if self.kw["conversation_id"] == child:
            stream = agent_runner.AgentRunner(**self.kw)._run_codex_session(message)
        else:
            stream = original(self, message)
        async for event in stream:
            yield event

    monkeypatch.setattr(cx, "_resolve_codex_appserver_cmd", lambda: ["fake-codex"])
    monkeypatch.setattr(cx, "_trusted_mcp_config", lambda **kwargs: {"mcp_servers": {}})
    monkeypatch.setattr(cx.CodexSession, "_request", request)
    for method in ("_notify", "_read_loop", "_wait_for_unity_mcp"):
        monkeypatch.setattr(cx.CodexSession, method, AsyncMock())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=Tree()))
    monkeypatch.setattr(_Runner, "run", run)
    await _post(env, "/subagents/message", conversation_id=parent, agent_id=agent, text="Continue here.")
    await _idle(parent, child)
    assert child not in subagents._RELEASED
    assert len(servers) == 1 and servers[0].session is not old
    assert servers[0].methods() == (["initialize", "thread/resume"]
                                    + (["thread/start"] if refused else []) + ["turn/start"])
    resume = servers[0].calls[1][1]
    assert resume["threadId"] == "old" and resume["approvalsReviewer"] == "user"
    method, params = servers[0].calls[-1]
    assert method == "turn/start" and params["threadId"] == ("fresh" if refused else "old")
    message = params["input"][0]["text"]
    assert "Find the violet key." in message and f"RAPOR {child}" in message
    assert message.count("Continue here.") == 1


async def test_explicit_close_forgets_released_thread(tree):
    cid = 17
    session = cx.get_session(cid)
    session._proc = tree
    session._started = True
    session.thread_id = "old"
    assert await (await cx.release_idle_session(cid))
    await cx.close_session(cid)
    assert cx.get_session(cid).thread_id is None


def _agy_helper(env, tree):
    parent = _main(env)
    row = env.db.create_subagent(parent, 1, "agy", "subscription", "gemini-helium",
                                 "high", subagents.DONE)
    session = agy.get_session(row["child_conv"])
    session._active_process = tree
    session._remember_id(SESSION_ID)
    return parent, row["id"], session


def _claude_helper(env, tree, *, mcp=True):
    parent = _main(env)
    row = env.db.create_subagent(parent, 1, "claude", "subscription", "claude-sonnet-5",
                                 "high", subagents.DONE)
    session = claude.get_session(row["child_conv"])

    class Client:
        _transport = SimpleNamespace(_process=tree)

        async def __aexit__(self, *args):
            tree.kill()

    session._client = Client()
    session._started = session._resumable = True
    session.session_id = "claude-resume"
    if mcp:
        session.mcp_servers = {"unity": {"command": "fake-bridge"}}
    return parent, row["id"], session


async def test_claude_without_stdio_servers_leaves_untracked_work(env, tree):
    parent, agent, _ = _claude_helper(env, tree, mcp=False)
    tree.parents[30] = 10
    assert (await _close(env, parent, agent))["released"]
    assert 30 in tree.parents and tree.events == ["kill"]


async def test_claude_skips_unreadable_branch_but_releases_known_mcp(env, tree, monkeypatch):
    parent, agent, _ = _claude_helper(env, tree)
    tree.parents.update({30: 10, 31: 30})
    monkeypatch.setattr(process_tree, "creation_time", lambda pid: None if pid == 30 else pid)
    assert (await _close(env, parent, agent))["released"]
    assert tree.parents == {20: 1, 30: 10, 31: 30}
    assert tree.events == ["kill", {11, 12, 13}]


@pytest.mark.parametrize("helper", [_claude_helper, _finished, _agy_helper])
async def test_shell_work_defers_close_for_each_provider(env, tree, monkeypatch, helper):
    result = helper(env, tree)
    parent, agent, session = await result if asyncio.iscoroutine(result) else result
    monkeypatch.setattr(process_tree, "has_running_shell_work", lambda pid: True)
    assert not (await _close(env, parent, agent))["released"]
    assert session.is_live and not tree.events


@pytest.mark.parametrize("family", ["claude", "agy"])
async def test_sweep_retries_detached_mcp_after_provider_root_exited(env, tree, monkeypatch, family):
    if family == "agy":
        parent, agent, session = _agy_helper(env, tree)
    else:
        parent, agent, session = _claude_helper(env, tree)
    cid = session.conversation_id
    tree.stubborn.add(12)
    assert not (await _close(env, parent, agent))["released"]
    assert tree.parents == {12: 11, 20: 1}
    assert cid in manager.live_session_ids() and cid not in subagents._RELEASED
    tree.stubborn.clear()
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 0)
    await subagents.sweep_once()
    await _until(lambda: cid in subagents._RELEASED)
    assert tree.parents == {20: 1}


@pytest.mark.parametrize("mode", ["idle", "low", "close"])
async def test_agy_releases_tree_and_respawns_with_same_history(env, tree, monkeypatch, mode):
    parent, agent, session = _agy_helper(env, tree)
    cid = session.conversation_id
    assert "session open" in subagents.list_text(parent)
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 2 * unity_lanes.GB)
    session._last_used = time.monotonic() - 290
    await subagents.sweep_once()
    assert not tree.events
    if mode == "close":
        assert (await _close(env, parent, agent))["released"]
    else:
        if mode == "low":
            monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 1)
        else:
            session._last_used = time.monotonic() - 300
        await subagents.sweep_once()
        await _until(lambda: cid in subagents._RELEASED)
    assert tree.parents == {20: 1} and "wait" in tree.events
    assert not session.is_live
    assert agy._RESUME_IDS[session._resume_key] == SESSION_ID

    commands = []
    fresh = FakeProcess()

    async def spawn(*args, **kwargs):
        commands.append(args)
        return fresh

    monkeypatch.setattr(agy, "workspace_state", lambda *args: {})
    monkeypatch.setattr(agy, "_global_auto_mode", lambda: True)
    monkeypatch.setattr(AgyProvider, "_agy_binary", lambda *args: "fake-agy")
    monkeypatch.setattr(AgyProvider, "_resolve_exec", lambda self, cmd: cmd)
    for method in ("_register_agy_workspace", "_write_mcp_config", "_write_step_gate",
                   "_stream_instructions"):
        monkeypatch.setattr(AgyProvider, method, lambda *args, **kwargs: "")
    monkeypatch.setattr("providers.agy_provider.write_gate_state", lambda **kwargs: None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    resumed = agy.get_session(cid)
    try:
        events = [event async for event in resumed.stream("follow-up")]
        assert events[-1]["type"] == "done", events
        [argv] = commands
        assert argv[argv.index("--conversation") + 1] == SESSION_ID
        assert b"follow-up" in fresh.stdin.lines[0]
    finally:
        await resumed._stop_process(force=True)


@pytest.mark.parametrize("busy", ["shell", "unknown", "lock", "tool", "gate", "queued"])
async def test_agy_busy_survives_both_sweeps_and_close(env, tree, monkeypatch, busy):
    parent, agent, session = _agy_helper(env, tree)
    cid = session.conversation_id
    session._last_used -= 1000
    if busy in ("shell", "unknown"):
        monkeypatch.setattr(process_tree, "has_running_shell_work",
                            lambda pid: True if busy == "shell" else None)
    elif busy == "lock":
        monkeypatch.setitem(agy._TURN_LOCKS, cid, [asyncio.Lock(), 1])
    elif busy == "tool":
        session._open_tools.add((1, "background"))
    elif busy == "gate":
        monkeypatch.setitem(command_gates.QUESTION_GATES, "question", asyncio.Event())
        monkeypatch.setitem(command_gates.GATE_OWNERS, "question", cid)
    else:
        mid = env.db.add_message(cid, "user", "later")
        env.db.queue_turn_input(cid, mid, "user")
    monkeypatch.setattr(unity_lanes, "free_memory_bytes", lambda: 0)
    await subagents.sweep_once()
    await agy.stop_idle_children()
    assert not (await _close(env, parent, agent))["released"]
    assert session.is_live and not tree.events and cid not in subagents._RELEASED


@pytest.mark.parametrize("provider,model", [
    (manager.CursorProvider, "cursor-auto"), (manager.CopilotProvider, "copilot-auto"),
    (manager.OpenCodeProvider, "opencode:auto"), (manager.KimiProvider, "kimi-code/k3"),
])
@pytest.mark.parametrize("mode", ["normal", "retry", "background", "fast", "late"])
async def test_one_shot_normal_exit_leaves_no_mcp_children(env, tree, monkeypatch, provider, model, mode):
    parent = _main(env)
    row = env.db.create_subagent(parent, 1, "one-shot", "subscription", model, "high", subagents.DONE)
    cid = row["child_conv"]
    cli = provider(binary_name=model)
    cli._conversation_id = cid
    if mode == "background":
        monkeypatch.setattr(process_tree, "has_running_shell_work", lambda pid: True)
        monkeypatch.setattr(cli_base, "cli_job", lambda proc: SimpleNamespace(
            close=lambda: tree.events.append("job closed")))
    elif mode == "retry":
        tree.stubborn.add(12)
    tree.stdout = asyncio.StreamReader()
    tree.stderr = asyncio.StreamReader()
    tree.stdout.feed_data(b"hello\n")
    if mode == "late":
        tree.stdout.feed_data(b"second\n")
    tree.stdout.feed_eof()
    tree.stderr.feed_eof()

    async def spawn(*args, **kwargs):
        return tree

    async def exit_normally():
        tree.events.append("wait")
        if tree.returncode is not None:
            return tree.returncode
        tree.parents.pop(tree.pid)
        tree.parents[11] = 1  # no longer discoverable after exit
        tree.returncode = 0
        return 0

    if mode in ("fast", "late"):
        monkeypatch.setattr(cli_base, "cli_job", lambda proc: None)
        read = tree.stdout.readline
        if mode == "late":
            tree.parents.clear()
            tree.parents.update({10: 1, 20: 1})

        async def read_at_exit():
            if mode == "late":
                line = await read()
                if line == b"second\n":
                    tree.parents[11] = 10
                    await asyncio.sleep(0.3)
                if line:
                    return line
            if tree.returncode is None:
                await exit_normally()
            return await read()

        tree.stdout.readline = read_at_exit

    monkeypatch.setattr(cli, "_write_mcp_config", lambda *args: "")
    monkeypatch.setattr(cli, "_build_cmd", lambda *args: ["fake-cli"])
    monkeypatch.setattr(cli, "_cli_installed", lambda name: True)
    monkeypatch.setattr(cli, "_resolve_exec", lambda cmd: cmd)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    tree.wait = exit_normally
    events = [event async for event in cli.analyze_code("hello")]
    assert events[-1]["type"] == "final", events
    assert tree.returncode == 0 and cli._active_process is None
    if mode == "background":
        assert tree.events == ["wait"] and 11 in tree.parents
        assert not (await _close(env, parent, row["id"]))["released"]
        assert tree.events == ["wait"]
        tree.parents.clear()
        tree.parents[20] = 1
        assert (await _close(env, parent, row["id"]))["released"]
        assert "job closed" in tree.events
    elif mode == "retry":
        assert tree.parents == {12: 11, 20: 1}
        assert cid in manager.live_session_ids()
        tree.stubborn.clear()
        assert (await _close(env, parent, row["id"]))["released"]
    assert cid not in manager.live_session_ids()
    assert tree.parents == {20: 1} and "wait" in tree.events
