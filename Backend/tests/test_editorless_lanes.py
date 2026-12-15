"""Real Git and backend routes. No running Unity, MCP server or provider required."""
import asyncio
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

import unity_lanes as ul
from agentic import subagents
from tests.test_lane_audit_fixes import _git, _lanes_idle, lane_env  # noqa: F401
from tests.test_subagents import CODEX, _Runner, _main, _post, env, network_guard  # noqa: F401
from tests.test_unity_lanes import project  # noqa: F401


async def start(env, parent, lane, **options):
    return await _post(env, "/subagents/start", conversation_id=parent, model=CODEX, effort="high",
                       brief="Write the script.", lane=lane, **options)


async def apply(env, parent, lane, op):
    return await _post(env, "/subagents/lane-merge", conversation_id=parent, lane=lane,
                       operation_id=op, commit_pending=True)


async def test_editorless_compile_uses_lane_in_packed_claude_and_unityai(project, monkeypatch):
    import unity_compile_check as compiler
    from unity_ai_mcp import chat_tools, harness_server, server

    rec = ul.create_lane(project, "code", editorless=True)
    monkeypatch.setenv("GAMACHINE_COMPILE_LANE", rec.dir)
    monkeypatch.setattr(server, "_workspace_path", project)
    seen = []
    def check(source, reference, *, caller_root, **kwargs):
        seen.append((Path(source), Path(reference), Path(caller_root)))
        return compiler.CompileCheckResult(verdict=compiler.VERDICT_NO_ERRORS)
    monkeypatch.setattr(compiler, "compile_check", check)
    packed = chat_tools.create_claude_server("gamachineHarness,gamachineMail")
    for mcp in (packed, server.create_server(), harness_server.create_server()):
        names = [tool.name for tool in await mcp.list_tools()]
        assert names.count("compile_check") == 1
        result = await mcp.call_tool("compile_check", {})
        assert "no_errors_found" in result.content[0].text
    assert seen == [(Path(rec.dir), Path(project), Path(rec.dir))] * 3
    mail = chat_tools.create_claude_server("gamachineMail")
    assert "compile_check" not in {tool.name for tool in await mail.list_tools()}


async def test_editorless_close_dismiss_and_resume_keep_the_same_claims(lane_env, monkeypatch):
    env, state = lane_env
    parent = _main(env)
    helper = await start(env, parent, "lifecycle", claimed_files=["Assets/a.txt"])
    await _lanes_idle()
    child = helper["chat_id"]
    calls = []

    async def release(chat, idle_s):
        calls.append((chat, idle_s))
        return True

    monkeypatch.setattr(subagents, "_RELEASE_CHILD", release)
    args = dict(conversation_id=parent, agent_id=helper["agent_id"])
    assert (await _post(env, "/subagents/close", **args))["released"]
    assert calls == [(child, 0.0)]
    assert (await _post(env, "/subagents/dismiss", conversation_id=parent))["dismissed"] == 1
    assert env.db.get_subagent(helper["agent_id"])["dismissed"]
    assert env.db.lane_operation(child)["claims"] == ["Assets/a.txt"]
    resumed = await _post(env, "/subagents/message", **args, text="Continue")
    await _lanes_idle()
    assert resumed["operation_id"] == helper["operation_id"]
    assert not env.db.get_subagent(helper["agent_id"])["dismissed"]
    assert child not in subagents._RELEASED and state.popen_calls == 0
    assert (await apply(env, parent, "lifecycle", helper["operation_id"]))["result"] == "empty"


async def test_missing_precheck_does_not_break_either_tool_server(monkeypatch, tmp_path):
    from unity_ai_mcp import chat_tools, harness_server, server
    monkeypatch.setenv("GAMACHINE_COMPILE_LANE", str(tmp_path))
    monkeypatch.setitem(sys.modules, "unity_ai_mcp.tools.compile_check_tools", None)
    for create in (server.create_server, harness_server.create_server,
                   lambda: chat_tools.create_claude_server("gamachineHarness,gamachineMail")):
        mcp = create()
        names = [t.name for t in await mcp.list_tools()]
        assert names.count("compile_check") == 1 and "harness_read" in names
        reply = await mcp.call_tool("compile_check", {})
        assert "verdict: unity_needed" in reply.content[0].text


def test_timeout_committing_provisional_merge_rolls_back(project, monkeypatch):
    rec = ul.create_lane(project, "timeout", editorless=True)
    src = Path(rec.dir) / "Assets/a.txt"
    src.write_text("helper")
    original = ul._git
    def stall(path, command, *args, **kwargs):
        if path == project and command == "commit-tree":
            raise subprocess.TimeoutExpired(command, 1)
        return original(path, command, *args, **kwargs)
    monkeypatch.setattr(ul, "_git", stall)
    res = ul.merge_lane(project, rec, commit_pending=True, operation_id="slow",
                        refresh=lambda: {"verdict": "clean"})
    assert res["kind"] == "apply_failed" and res["rollback_unity"]["verdict"] == "clean"
    assert src.read_text() == "helper" and (Path(project) / "Assets/a.txt").read_text() == "x"
    assert ul._git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD") is None


def test_worktree_copies_excluded_bridge_without_install_or_launch(project):
    package = Path("Packages/com.coplaydev.unity-mcp")
    (Path(project) / package).mkdir()
    (Path(project) / package / "package.json").write_text("{}")
    with (Path(project) / ".git/info/exclude").open("a") as f:
        f.write("\nPackages/com.coplaydev.unity-mcp/\n")
    lane = ul.create_lane(project, "code", editorless=True)
    assert ul._calls == []
    assert (Path(lane.dir) / package / "package.json").read_text() == "{}"
    assert not (Path(lane.dir) / "Library").exists()
    assert not ul.pending_helper_work(lane.dir)
    assert ul.wait_ready(lane, lambda: pytest.fail("polled Unity")).state == "ready"
    assert lane.pid is None
    with pytest.raises(ul.LaneError):
        ul.start_editor(lane)


async def test_default_start_restart_claims_apply_and_replay(lane_env, monkeypatch):
    env, state = lane_env
    state.free = 0
    main = Path(state.proj)
    parent = _main(env)
    a = await start(env, parent, "a", claimed_files=["Assets/A.cs"])
    op, child = a["operation_id"], a["chat_id"]
    assert a["lane_mode"] == "editorless" and op in a["text"]
    await _lanes_idle()
    assert state.popen_calls == 0 and "compile_check" in _Runner.of(child)[0]
    lane = Path(ul.lane_dir(state.proj, "a"))
    assert subagents.editorless_workspace(child) == str(lane)
    subagents.configure(env.db)
    with pytest.raises(HTTPException) as err:
        await start(env, parent, "b", claimed_files=["assets\\a.cs.meta"])
    assert err.value.status_code == 409 and "owns" in str(err.value.detail)
    with pytest.raises(HTTPException):
        await start(env, parent, "b", claimed_files=["../x"])
    await _post(env, "/subagents/message", conversation_id=parent, agent_id=a["agent_id"], text="continue")
    await _lanes_idle()
    assert state.popen_calls == 0
    (lane / "Assets/A.cs").write_text("class A {}")
    before = ul._git_out(state.proj, "rev-parse", "HEAD")
    seen = []

    def refresh(path, chat):
        seen.append((path, chat, (main / "Assets/A.cs").read_text(), ul._git_out(path, "rev-parse", "HEAD")))
        return {"verdict": "clean"}

    monkeypatch.setattr(subagents, "_refresh_main", refresh)
    with pytest.raises(HTTPException) as missing:
        await apply(env, parent, "a", None)
    assert missing.value.status_code == 409
    with pytest.raises(HTTPException):
        await apply(env, parent, "a", "stale")
    subagents.configure(env.db)
    result = await apply(env, parent, "a", op)
    assert result["result"] == "merged", result
    assert result["unity"]["verdict"] == "clean" and "clean" in result["text"]
    assert seen == [(state.proj, parent, "class A {}", before)]
    assert not lane.exists() and not env.db.lane_operations(subagents._real_path(state.proj))
    assert op in ul._git_out(state.proj, "log", "-1", "--format=%B")
    b = await start(env, parent, "a", claimed_files=["Assets/A.cs"])
    await _lanes_idle()
    assert b["operation_id"] != op
    assert await apply(env, parent, "a", op) == result
    assert len(seen) == 1 and lane.exists()


async def test_recover_after_commit_before_receipt_and_resume(lane_env, monkeypatch):
    env, state = lane_env
    parent = _main(env)
    a = await start(env, parent, "recover")
    await _lanes_idle()
    lane = Path(ul.lane_dir(state.proj, "recover"))
    (lane / "Assets/Test.cs").write_text("class Test {}")
    calls = []
    def refresh(*args):
        calls.append(args)
        return {"verdict": "clean"}
    monkeypatch.setattr(subagents, "_refresh_main", refresh)
    with monkeypatch.context() as m:
        m.setattr(env.db, "finish_lane_operation", lambda *args: None)
        first = await apply(env, parent, "recover", a["operation_id"])
        assert first["result"] == "merged"
    head = ul._git_out(state.proj, "rev-parse", "HEAD")
    subagents.configure(env.db)
    recovered = await apply(env, parent, "recover", a["operation_id"])
    assert recovered["result"] == "merged" and recovered["files"] == ["Assets/Test.cs"]
    assert len(calls) == 1 and ul._git_out(state.proj, "rev-parse", "HEAD") == head
    resumed = await _post(env, "/subagents/message", conversation_id=parent,
                          agent_id=a["agent_id"], text="continue")
    await _lanes_idle()
    assert resumed["operation_id"] != a["operation_id"]
    assert resumed["operation_id"] in resumed["text"]
    assert resumed["operation_id"] in subagents.result(parent, a["agent_id"])["text"]
    assert lane.exists() and state.popen_calls == 0
    assert (await apply(env, parent, "recover", resumed["operation_id"]))["result"] == "empty"


async def test_fifo_spans_refresh_and_rejects_unannounced_write_to_reserved_file(lane_env, monkeypatch):
    env, state = lane_env
    parent = _main(env)
    a = await start(env, parent, "first", claimed_files=["Assets/First.cs"])
    b = await start(env, parent, "second")
    await _lanes_idle()
    first = Path(ul.lane_dir(state.proj, "first")) / "Assets/First.cs"
    second = Path(ul.lane_dir(state.proj, "second")) / "Assets/Second.cs"
    first.write_text("first")
    intruder = second.with_name("First.cs")
    intruder.write_text("second")
    result = await apply(env, parent, "second", b["operation_id"])
    assert result["kind"] == "file_owned" and "first" in result["text"]
    intruder.unlink()
    first.with_name("Extra.txt").write_text("unreserved")
    second.write_text("second")
    inside, release = threading.Event(), threading.Event()
    seen = []

    def refresh(path, chat):
        seen.append(sorted(p.name for p in (Path(path) / "Assets").glob("*.cs")))
        inside.set()
        assert release.wait(15)
        return {"verdict": "clean"}

    monkeypatch.setattr(subagents, "_refresh_main", refresh)
    one = asyncio.create_task(apply(env, parent, "first", a["operation_id"]))
    assert await asyncio.to_thread(inside.wait, 15)
    try:
        with pytest.raises(HTTPException) as busy:
            await start(env, parent, "late", claimed_files=["Assets/Extra.txt.meta"])
        assert busy.value.status_code == 409 and "applying" in str(busy.value.detail)
        two = asyncio.create_task(apply(env, parent, "second", b["operation_id"]))
        await asyncio.sleep(.1)
        assert not two.done()
    finally:
        release.set()
    results = await asyncio.gather(one, two)
    assert [r["result"] for r in results] == ["merged", "merged"], results
    assert seen == [["First.cs"], ["First.cs", "Second.cs"]]


@pytest.mark.parametrize("verdict", ["errors", "unknown", "stale", "timeout"])
def test_failed_unity_restores_main_and_keeps_pending_work(project, verdict):
    rec = ul.create_lane(project, "bad", editorless=True)
    src = Path(rec.dir) / "Assets/Bad.cs"
    src.write_text("bad")
    dst = Path(project) / "Assets/Bad.cs"
    head = ul._git_out(project, "rev-parse", "HEAD")
    seen = []
    def refresh():
        seen.append(dst.exists())
        return {"verdict": verdict if dst.exists() else "clean", "errors": ["CS1234"]}
    result = ul.merge_lane(project, rec, commit_pending=True, operation_id="bad", refresh=refresh)
    assert result["kind"] == "apply_failed" and "CS1234" in result["message"]
    assert seen == [True, False]
    assert result["rollback_unity"]["verdict"] == "clean"
    assert src.read_text() == "bad" and not dst.exists()
    assert ul._git_out(project, "rev-parse", "HEAD") == head
    assert ul._git_out(rec.dir, "rev-parse", "HEAD") == head
    assert ul._git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD") is None


def test_intervening_user_edit_is_never_reset(project):
    rec = ul.create_lane(project, "race", editorless=True)
    (Path(rec.dir) / "Assets/a.txt").write_text("helper")
    (Path(rec.dir) / "Assets/b.txt").write_text("new")
    dst = Path(project) / "Assets/a.txt"
    def refresh():
        dst.write_text("user")
        return {"verdict": "clean"}
    result = ul.merge_lane(project, rec, commit_pending=True, operation_id="race", refresh=refresh)
    assert result["kind"] == "interrupted"
    assert dst.read_text() == "user" and Path(rec.dir).is_dir()
    assert not (Path(project) / "Assets/b.txt").exists()
    assert not (Path(project) / ".git/MERGE_HEAD").exists()
    assert _git(project, "status", "--porcelain").stdout.splitlines() == [" M Assets/a.txt"]
    retry = ul.merge_lane(project, rec, commit_pending=True, operation_id="race",
                          refresh=lambda: pytest.fail("must reconcile the user edit first"))
    assert retry["files"] == ["Assets/a.txt"] and dst.read_text() == "user"
    _git(project, "restore", "Assets/a.txt")
    retry = ul.merge_lane(project, rec, commit_pending=True, operation_id="race",
                          refresh=lambda: {"verdict": "clean"})
    assert retry["result"] == "merged"


def test_ownership_even_when_git_would_merge_separate_lines(project):
    dst = Path(project) / "Assets/a.txt"
    dst.write_text("a\nb\nc\nd\n")
    _git(project, "commit", "-am", "Prepare lines")
    rec = ul.create_lane(project, "second", editorless=True)
    dst.write_text("new\nb\nc\nd\n")
    _git(project, "commit", "-am", "Change first line")
    (Path(rec.dir) / "Assets/a.txt").write_text("a\nb\nc\nlast\n")
    _git(rec.dir, "commit", "-am", "Change last line")
    result = ul.merge_lane(project, rec, operation_id="second", refresh=lambda: pytest.fail("refuse first"))
    assert result["kind"] == "ownership_conflict" and result["files"] == ["Assets/a.txt"]
    assert dst.read_text() == "new\nb\nc\nd\n"


def test_refresh_targets_only_main_and_requires_its_own_verdict(project, monkeypatch):
    from tools import unity_mcp_tools
    h = ul.expected_instance_hash(project)
    instances = [{"hash": "other", "project": "Other"}]
    monkeypatch.setattr(subagents, "_list_instances", lambda: instances)
    calls = []
    reply = {"success": True, "result": "{}"}
    def call(name, params, conversation_id):
        calls.append((name, params, conversation_id))
        return reply
    monkeypatch.setattr(unity_mcp_tools, "call_unity_tool", call)
    assert subagents._refresh_main(project, 9)["verdict"] == "unknown" and not calls
    instances.append({"hash": h, "project": "Main"})
    assert subagents._refresh_main(project, 9)["verdict"] == "unknown"
    reply["result"] = json.dumps({"success": True, "data": {"compile": {"verdict": "clean"}}})
    assert subagents._refresh_main(project, 9)["verdict"] == "clean"
    assert calls[-1] == ("refresh_unity", {"unity_instance": f"Main@{h}", "mode": "force",
                         "scope": "all", "compile": "request", "wait_for_ready": True}, 9)
    reply["success"] = False
    assert subagents._refresh_main(project, 9)["verdict"] == "unknown"


async def test_chat_deletion_preserves_surviving_lane_and_claims(lane_env, monkeypatch):
    env, state = lane_env
    origin, replacement = _main(env), _main(env)
    a = await start(env, origin, "orphan", claimed_files=["Assets/a.txt"])
    await _lanes_idle()
    lane = Path(ul.lane_dir(state.proj, "orphan"))
    (lane / "Assets/a.txt").write_text("helper")
    _git(lane, "commit", "-am", "Helper work")
    env.db.delete_conversation_family_and_sides(origin)
    subagents.configure(env.db)
    monkeypatch.setattr(subagents, "_refresh_main", lambda *_: {"verdict": "errors"})
    with pytest.raises(HTTPException) as refused:
        await apply(env, replacement, "orphan", None)
    assert refused.value.status_code == 409
    assert env.db.lane_operation(a["chat_id"], a["operation_id"])["claims"] == ["Assets/a.txt"]
    with pytest.raises(HTTPException) as conflict:
        await start(env, replacement, "other", claimed_files=["Assets/a.txt.meta"])
    assert conflict.value.status_code == 409
    assert lane.exists() and (Path(state.proj) / "Assets/a.txt").read_text().strip() == "x"


async def test_empty_cleanup_survives_receipt_failure(lane_env, monkeypatch):
    env, state = lane_env
    parent = _main(env)
    a = await start(env, parent, "empty")
    await _lanes_idle()
    def fail(*args):
        raise OSError("receipt failed")
    with monkeypatch.context() as m:
        m.setattr(env.db, "finish_lane_operation", fail)
        with pytest.raises(OSError, match="receipt failed"):
            await apply(env, parent, "empty", a["operation_id"])
    assert not Path(ul.lane_dir(state.proj, "empty")).exists()
    subagents.configure(env.db)
    result = await apply(env, parent, "empty", a["operation_id"])
    assert result["result"] == "empty"
    assert await apply(env, parent, "empty", a["operation_id"]) == result
    assert not env.db.lane_operations(subagents._real_path(state.proj))


def link_folder(link, target):
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, check=True, timeout=10)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_linked_noise_survives_cleanup_and_removal(project, tmp_path):
    rec = ul.create_lane(project, "noise", editorless=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    for name in ("important.txt", "picture.png"):
        (outside / name).write_bytes(b"precious")
    link_folder(Path(rec.dir) / "Logs", outside)
    _, noise, _ = ul._classify_lane_status(ul._lane_status(rec.dir).stdout, editorless=True)
    ul._clean_lane_noise(rec, [], noise)
    assert (outside / "important.txt").read_bytes() == b"precious"
    assert (outside / "picture.png").read_bytes() == b"precious"
    with pytest.raises(ul.LaneError, match="linked"):
        ul.remove_lane(project, rec)
    assert (outside / "important.txt").read_bytes() == b"precious"


@pytest.mark.parametrize("delete", [False, True])
def test_apply_refuses_linked_destination(project, tmp_path, delete):
    sub = Path(project) / "Assets/Sub"
    sub.mkdir()
    (sub / "keep").write_text("original")
    _git(project, "add", "Assets")
    _git(project, "commit", "-m", "Track subfolder")
    rec = ul.create_lane(project, "links", editorless=True)
    lane_sub = Path(rec.dir) / "Assets/Sub"
    if delete:
        (lane_sub / "keep").unlink()
    else:
        (lane_sub / "new").write_text("helper")
    outside = tmp_path / "outside"
    sub.rename(outside)
    link_folder(sub, outside)
    result = ul.merge_lane(project, rec, commit_pending=True, operation_id="link",
                           refresh=lambda: {"verdict": "clean"})
    assert result["result"] == "refused" and "linked" in result["message"]
    assert (outside / "keep").read_text() == "original"
    assert not (outside / "new").exists()


def test_linked_library_cannot_receive_lane_evidence(project, tmp_path):
    rec = ul.create_lane(project, "capture", editorless=True)
    shot = Path(rec.dir) / "Library/GamachineCaptures/shot.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"capture")
    outside = tmp_path / "outside"
    outside.mkdir()
    link_folder(Path(project) / "Library", outside)
    result = ul.merge_lane(project, rec, operation_id="capture", refresh=lambda: {"verdict": "clean"})
    assert result["result"] == "refused" and "linked" in result["message"]
    assert not list(outside.iterdir()) and shot.read_bytes() == b"capture"


def test_formatter_cannot_change_the_verified_merge_tree(project):
    rec = ul.create_lane(project, "format", editorless=True)
    (Path(rec.dir) / "Assets/a.txt").write_text("helper")
    _git(rec.dir, "commit", "-am", "Helper change")
    hook = Path(project) / ".git/hooks/pre-commit"
    hook.write_bytes(b"#!/bin/sh\necho formatted > Assets/a.txt\ngit add Assets/a.txt\n")
    hook.chmod(0o755)
    trees = []
    def refresh():
        trees.append(ul._git_out(project, "write-tree"))
        return {"verdict": "clean"}
    result = ul.merge_lane(project, rec, operation_id="format", refresh=refresh)
    assert result["result"] == "merged"
    assert trees == [ul._git_out(project, "rev-parse", "HEAD^{tree}")]
    assert (Path(project) / "Assets/a.txt").read_text() == "helper"


@pytest.mark.parametrize("abrupt", [False, True])
def test_interrupt_restores_main_and_retry_is_safe(project, tmp_path, abrupt):
    rec = ul.create_lane(project, "interrupt", editorless=True)
    (Path(rec.dir) / "Assets/a.txt").write_text("helper")
    (Path(rec.dir) / "Assets/b.txt").write_text("new")
    _git(rec.dir, "add", "Assets")
    _git(rec.dir, "commit", "-m", "Lane changes")
    before = ul._git_out(project, "rev-parse", "HEAD")
    if abrupt:
        # One disposable process. os._exit skips the backend's finally blocks.
        worker = tmp_path / "interrupt.py"
        worker.write_text("""import os, sys
sys.path.insert(0, sys.argv[1])
import unity_lanes as ul
project = sys.argv[2]
rec = ul.LaneRecord("interrupt", ul.lane_dir(project, "interrupt"), "gamachine/interrupt", editorless=True)
def stop():
    assert os.path.isfile(os.path.join(project, "Assets", "b.txt"))
    os._exit(27)
ul.merge_lane(project, rec, operation_id="stop", refresh=stop)
""")
        proc = subprocess.run([sys.executable, worker, Path(ul.__file__).parent, project], timeout=30)
        assert proc.returncode == 27
    else:
        def interrupt():
            assert (Path(project) / "Assets/b.txt").exists()
            raise KeyboardInterrupt()
        with pytest.raises(KeyboardInterrupt):
            ul.merge_lane(project, rec, operation_id="stop", refresh=interrupt)
        assert not ul._git_out(project, "status", "--porcelain")
    retry = ul.merge_lane(project, rec, operation_id="stop", refresh=lambda: {"verdict": "errors"})
    assert retry["kind"] == "apply_failed"
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    assert not ul._git_out(project, "status", "--porcelain")
    assert not (Path(project) / "Assets/b.txt").exists()
    assert (Path(project) / "Assets/a.txt").read_text() == "x"
    assert not (Path(project) / ".git/MERGE_HEAD").exists()
    assert (Path(rec.dir) / "Assets/b.txt").read_text() == "new"


def test_recreated_user_file_survives_a_lane_deletion(project):
    rec = ul.create_lane(project, "recreate", editorless=True)
    (Path(rec.dir) / "Assets/a.txt").unlink()
    (Path(rec.dir) / "Assets/b.txt").write_text("helper")
    dst = Path(project) / "Assets/a.txt"
    def refresh():
        if not dst.exists():
            dst.write_text("user")
        return {"verdict": "clean"}
    result = ul.merge_lane(project, rec, commit_pending=True, operation_id="recreate", refresh=refresh)
    assert result.get("kind") == "interrupted"
    assert dst.read_text() == "user"
    assert not (Path(project) / "Assets/b.txt").exists()
    assert _git(project, "status", "--porcelain").stdout.splitlines() == [" M Assets/a.txt"]


@pytest.mark.parametrize("layout", ["separate", "linked"])
def test_pointer_project_keeps_lane_files_local(project, tmp_path, layout):
    root = Path(project)
    if layout == "linked":
        root = tmp_path / "linked"
        _git(project, "worktree", "add", "-b", "linked", str(root))
        exclude = Path(project) / ".git/info/exclude"
    else:
        _git(project, "init", "--separate-git-dir", str(root / ".git-data"))
        (root / ".gitignore").write_text("/.git-data/\n")
        _git(root, "add", ".gitignore")
        _git(root, "commit", "-m", "Ignore private metadata")
        exclude = root / ".git-data/info/exclude"
    assert (root / ".git").is_file()
    before = exclude.read_bytes()
    rec = ul.create_lane(str(root), "layout", editorless=True)
    (Path(rec.dir) / "Assets/new.txt").write_text("new")
    seen = []
    def refresh():
        seen.append((root / "Assets/new.txt").read_text())
        return {"verdict": "clean"}
    result = ul.merge_lane(str(root), rec, operation_id="layout", commit_pending=True, refresh=refresh)
    assert result["result"] == "merged" and seen == ["new"]
    assert not Path(rec.dir).exists() and not Path(ul._apply_marker(str(root))).exists()
    assert not _git(root, "status", "--porcelain").stdout
    assert exclude.read_bytes() == before


@pytest.mark.parametrize("verdict", ["clean", "errors"])
def test_replace_file_with_directory(project, verdict):
    rec = ul.create_lane(project, "bucket", editorless=True)
    target = Path(rec.dir) / "Assets/a.txt"
    target.unlink()
    target.mkdir()
    (target / "item.txt").write_text("helper")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-m", "Replace file with directory")
    main = Path(project) / "Assets/a.txt"
    seen = []
    def refresh():
        seen.append((main / "item.txt").read_text() if main.is_dir() else main.read_text())
        return {"verdict": verdict if main.is_dir() else "clean"}
    result = ul.merge_lane(project, rec, operation_id="bucket", refresh=refresh)
    if verdict == "clean":
        assert result["result"] == "merged" and seen == ["helper"]
        assert (main / "item.txt").read_text() == "helper"
    else:
        assert result["kind"] == "apply_failed" and seen == ["helper", "x"]
        assert main.read_text() == "x" and (target / "item.txt").read_text() == "helper"
    assert not _git(project, "status", "--porcelain").stdout
    assert not Path(ul._apply_marker(project)).exists()


@pytest.mark.parametrize("action", ["commit", "stage"])
def test_independent_user_git_change_during_refresh(project, action):
    rec = ul.create_lane(project, "concurrent", editorless=True)
    (Path(rec.dir) / "Assets/a.txt").write_text("helper")
    _git(rec.dir, "commit", "-am", "Change asset")
    note = Path(project) / "User.txt"
    user_head = []
    def refresh():
        if not user_head:
            note.write_text("mine")
            _git(project, "add", "User.txt")
            if action == "commit":
                _git(project, "commit", "--only", "-m", "Save my notes", "--", "User.txt")
            user_head.append(ul._git_out(project, "rev-parse", "HEAD"))
        return {"verdict": "clean"}
    result = ul.merge_lane(project, rec, operation_id="concurrent", refresh=refresh)
    assert not Path(ul._apply_marker(project)).exists()
    if action == "commit":
        assert result.get("kind") == "interrupted"
        assert not _git(project, "status", "--porcelain").stdout
        assert (Path(project) / "Assets/a.txt").read_text() == "x"
        result = ul.merge_lane(project, rec, operation_id="concurrent", refresh=refresh)
        assert _git(project, "show", "HEAD:User.txt").stdout == "mine"
        assert not _git(project, "status", "--porcelain").stdout
    else:
        assert _git(project, "status", "--porcelain").stdout.splitlines() == ["A  User.txt"]
        assert "User.txt" not in _git(project, "ls-tree", "--name-only", "HEAD").stdout
    assert result["result"] == "merged"
    assert ul._git_out(project, "rev-parse", "HEAD^1") == user_head[0]
    assert _git(project, "show", "HEAD:Assets/a.txt").stdout == "helper"
    assert note.read_text() == "mine"


async def test_deleted_chat_owner_can_finish_and_replay_reserved_lane(lane_env, monkeypatch):
    env, state = lane_env
    origin, other = _main(env), _main(env)
    started = await start(env, origin, "survivor", claimed_files=["Assets/a.txt"])
    await _lanes_idle()
    lane = Path(ul.lane_dir(state.proj, "survivor"))
    (lane / "Assets/a.txt").write_text("helper")
    op = started["operation_id"]
    seen = []
    def refresh(project, parent):
        seen.append(parent)
        return {"verdict": "clean"}
    monkeypatch.setattr(subagents, "_refresh_main", refresh)
    with pytest.raises(HTTPException):
        await apply(env, other, "survivor", op)
    env.db.delete_conversation_family_and_sides(origin)
    subagents.configure(env.db)
    env.db.save_workspace(2, state.proj)
    stranger = env.db.create_conversation(2, "Other account")
    with pytest.raises(subagents.SubagentError):
        await subagents.merge_lane(stranger, 2, "survivor", operation_id=op, commit_pending=True)
    with pytest.raises(HTTPException):
        await apply(env, other, "survivor", "wrong")
    with pytest.raises(HTTPException) as missing:
        await apply(env, other, "survivor", None)
    assert missing.value.status_code == 409 and not seen
    result = await apply(env, other, "survivor", op)
    assert result["result"] == "merged" and not lane.exists()
    assert op in str(missing.value.detail)
    assert await apply(env, other, "survivor", op) == result
    assert seen == [other] and not env.db.lane_operations(subagents._real_path(state.proj))
    subagents._check_claims((1, subagents._real_path(state.proj), "another"), ["Assets/a.txt.meta"])


@pytest.mark.parametrize("name,stage", [
    ("Provider.cs", True), ("Provider.cs", False), ("a.txt.meta", True), ("New.cs", False),
])
def test_refresh_rejects_a_local_unity_dependency(project, name, stage):
    root = Path(project)
    dependency = root / "Assets" / name
    if name != "New.cs":
        dependency.write_text("original")
        _git(project, "add", "Assets")
        _git(project, "commit", "-m", "Track provider")
    base = ul._git_out(project, "rev-parse", "HEAD")
    rec = ul.create_lane(project, "consumer", editorless=True)
    (Path(rec.dir) / "Assets/a.txt").write_text("needs local dependency")
    def refresh():
        dependency.write_text("user")
        if stage:
            _git(project, "add", "--", f"Assets/{name}")
        return {"verdict": "clean"}
    result = ul.merge_lane(project, rec, commit_pending=True, operation_id="dependency", refresh=refresh)
    assert result.get("kind") == "interrupted", result
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert (root / "Assets/a.txt").read_text() == "x" and Path(rec.dir).exists()
    assert dependency.read_text() == "user"
    assert _git(project, "diff", "--cached", "--name-only").stdout.splitlines() == (
        [f"Assets/{name}"] if stage else [])
    assert not Path(ul._apply_marker(project)).exists()


@pytest.mark.parametrize("stage", [False, True])
@pytest.mark.parametrize("verdict", ["clean", "errors"])
def test_user_child_survives_failed_replacement(project, stage, verdict):
    rec = ul.create_lane(project, "subtree", editorless=True)
    bucket = Path(rec.dir) / "Assets/a.txt"
    bucket.unlink()
    bucket.mkdir()
    (bucket / "helper.txt").write_text("helper")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-m", "Replace file with a tree")
    base = ul._git_out(project, "rev-parse", "HEAD")
    folder = Path(project) / "Assets/a.txt"
    user = folder / "user.txt"
    def refresh():
        if not user.exists():
            user.write_text("user")
            if stage:
                _git(project, "add", "Assets/a.txt/user.txt")
        return {"verdict": verdict}
    result = ul.merge_lane(project, rec, operation_id="subtree", refresh=refresh)
    assert result["result"] == "refused"
    assert not (folder / "helper.txt").exists()
    assert user.read_text() == "user" and (bucket / "helper.txt").read_text() == "helper"
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert "helper.txt" not in _git(project, "status", "--porcelain", "-uall").stdout
    assert "Assets/a.txt" in result["message"]
    if stage:
        # Git cannot stage a child without replacing the file at its parent.
        assert _git(project, "show", ":Assets/a.txt/user.txt").stdout == "user"
    else:
        assert not _git(project, "diff", "--cached", "--name-only").stdout
    assert not Path(ul._apply_marker(project)).exists()


async def test_deleted_legacy_helper_releases_files_without_transferring_its_lane(lane_env):
    import sqlite3
    from contextlib import closing
    from database import DatabaseManager

    env, state = lane_env
    origin, recovery = _main(env), _main(env)
    a = await start(env, origin, "legacy", claimed_files=["Assets/a.txt"])
    await _lanes_idle()
    env.db.delete_conversation_family_and_sides(origin)
    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("ALTER TABLE lane_operations DROP COLUMN owner_user")
    upgraded = DatabaseManager(env.db.db_path)
    subagents.configure(upgraded)
    key = subagents._real_path(state.proj)
    subagents._check_claims((1, key, "other"), ["Assets/a.txt.meta"])
    assert upgraded.lane_operation(a["chat_id"])["claims"] == []
    for operation in (None, a["operation_id"]):
        with pytest.raises(subagents.SubagentError) as refused:
            await subagents.merge_lane(recovery, 1, "legacy", operation_id=operation)
        assert refused.value.status == 409
    assert Path(ul.lane_dir(state.proj, "legacy")).exists()


async def test_delete_running_helper_then_recover_in_same_process(lane_env, monkeypatch):
    from tests.test_subagents import _ep, _until

    env, state = lane_env
    origin, recovery = _main(env), _main(env)
    a = await start(env, origin, "live", claimed_files=["Assets/a.txt"])
    child = a["chat_id"]
    _Runner.scripts[child] = ["hold"]
    await _until(lambda: child in _Runner.holds)
    lane = Path(ul.lane_dir(state.proj, "live"))
    (lane / "Assets/a.txt").write_text("helper")
    seen = []
    def refresh(project, parent):
        seen.append(parent)
        return {"verdict": "clean"}
    monkeypatch.setattr(subagents, "_refresh_main", refresh)
    deleted = await _ep(env.router, "/conversations/{conv_id}", "DELETE")(conv_id=origin, x_session_token="")
    await _lanes_idle()
    assert child in deleted["deleted_ids"]
    with pytest.raises(HTTPException) as missing:
        await apply(env, recovery, "live", None)
    assert missing.value.status_code == 409 and a["operation_id"] in str(missing.value.detail)
    result = await apply(env, recovery, "live", a["operation_id"])
    assert result["result"] == "merged" and seen == [recovery]
    assert not env.db.lane_operations(subagents._real_path(state.proj))
    assert not lane.exists() and state.popen_calls == 0
