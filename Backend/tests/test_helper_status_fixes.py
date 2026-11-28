"""28 Nov 2026 helper-status fixes: a stale open step is not "now", MCP calls
read `<server>.<tool>`, a starting lane shows its phase, and a lane helper's
uncommitted work is reported and can be committed by lane_merge."""
import asyncio
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

import unity_lanes as ul
from agentic import subagents
from tests.test_subagent_lanes import _lanes_idle, _start_lane, lanes_env  # noqa: F401
from tests.test_subagents import (CODEX, DONE, _Runner, _main, _post, _results, _until,  # noqa: F401
                                  env, network_guard)
from unity_ai_mcp.tools import agent_tools


def ev(kind, **data):
    return SimpleNamespace(type=kind, data=data)


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(subagents, "_now", lambda: now[0])
    return now


def _child(env):
    parent = _main(env)
    row = env.db.create_subagent(parent, 1, "yardımcı", "subscription", CODEX, "high", "running")
    return parent, row


# ── 1. a step whose result never came is not "now" ───────────────────────────
def test_an_open_step_outlived_by_a_closed_later_step_is_not_the_current_one(env, clock):
    parent, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="read_resource", arguments={"path": "a"}))
    for i in range(3):
        clock[0] += 5
        subagents.note_event(conv, ev("tool_call", tool="edit_file", arguments={"file_path": f"f{i}"}))
        clock[0] += 1
        subagents.note_event(conv, ev("tool_result", tool="edit_file", success=True))
    clock[0] += 600
    p = subagents.progress(conv)
    # the result of read_resource never came; the three edits did
    assert p["step"] is None
    assert p["phase"] == "thinking"
    assert [s["tool"] for s in p["unreported"]] == ["read_resource"]
    assert [s["tool"] for s in p["last_steps"]] == ["edit_file"] * 3
    line = subagents.progress_line(p)
    assert "running_tool" not in line and "read_resource (" not in line.split("no result")[0]
    assert "no result reported: read_resource" in line
    text = subagents.result(parent, row["id"])["text"]
    assert "No result reported: read_resource" in text and "Now: thinking" in text
    # a later call is the current step again
    subagents.note_event(conv, ev("tool_call", tool="Bash", arguments={"command": "ls"}))
    p = subagents.progress(conv)
    assert p["step"]["tool"] == "Bash" and p["phase"] == "running_tool"
    assert [s["tool"] for s in p["unreported"]] == ["read_resource"]


def test_an_open_step_with_nothing_closed_after_it_stays_the_current_one(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="Read", arguments={"path": "a"}))
    subagents.note_event(conv, ev("tool_call", tool="Grep", arguments={"pattern": "x"}))
    clock[0] += 3
    p = subagents.progress(conv)
    assert p["step"]["tool"] == "Grep" and p["unreported"] == []


def test_open_steps_stay_bounded(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    for i in range(subagents._OPEN_MAX * 3):
        subagents.note_event(conv, ev("tool_call", tool=f"t{i}"))
    assert len(subagents._PROGRESS[conv]["open"]) == subagents._OPEN_MAX


# ── 2. MCP calls read <server>.<tool> ────────────────────────────────────────
@pytest.mark.parametrize("arguments", [
    {"ServerName": "unityMCP", "ToolName": "refresh_unity", "Arguments": {"compile": "request"}},
    {"server_name": "unityMCP", "tool_name": "refresh_unity", "arguments": {}},
    '{"server": "unityMCP", "tool": "refresh_unity"}',
])
def test_call_mcp_tool_shows_server_and_tool(env, clock, arguments):
    parent, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="call_mcp_tool", arguments=arguments))
    p = subagents.progress(conv)
    assert p["step"]["tool"] == "unityMCP.refresh_unity"
    assert "unityMCP.refresh_unity" in subagents.progress_line(p)
    # agy's result names only the wrapper; it still closes that step
    clock[0] += 2
    subagents.note_event(conv, ev("tool_result", tool="call_mcp_tool", success=True))
    p = subagents.progress(conv)
    assert p["step"] is None and p["unreported"] == []
    assert p["last_steps"][0]["tool"] == "unityMCP.refresh_unity"
    assert "- unityMCP.refresh_unity" in subagents.result(parent, row["id"])["text"]


def test_mcp_name_is_cut_at_40_chars_and_other_tools_are_untouched(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="call_mcp_tool",
                                  arguments={"ServerName": "s" * 30, "ToolName": "t" * 30}))
    assert len(subagents.progress(conv)["step"]["tool"]) == 40
    subagents.note_event(conv, ev("tool_call", tool="Read", arguments={"path": "a", "name": "x"}))
    assert subagents.progress(conv)["step"]["tool"] == "Read"
    # a wrapper without a named server and tool keeps its own name
    subagents.note_event(conv, ev("tool_call", tool="call_mcp_tool", arguments={"ServerName": "unityMCP"}))
    assert subagents.progress(conv)["step"]["tool"] == "call_mcp_tool"


# ── 3. the lane's startup phase ──────────────────────────────────────────────
async def test_a_starting_lane_reads_lane_starting_and_a_failed_one_lane_failed(lanes_env, clock):
    env, state = lanes_env
    parent = _main(env)
    gate = threading.Event()
    state.wait_gate = gate
    started = await _start_lane(env, parent, lane="phase-a")
    child = started["chat_id"]
    await _until(lambda: len(state.waited) == 1)
    clock[0] += 240
    p = subagents.progress(child)
    assert p["phase"] == "lane_starting"
    assert p["lane"] == {"name": "phase-a", "state": "starting", "elapsed_s": 240, "reason": None}
    assert (p["steps_done"], p["step"]) == (0, None)
    line = subagents.list_text(parent)
    assert "lane starting (Unity opening/importing), 4 min" in line
    assert "lane starting (Unity opening/importing), 4 min" in subagents.result(parent, started["agent_id"])["text"]
    gate.set()
    await _lanes_idle()
    assert (subagents.progress(child) or {}).get("phase") != "lane_starting"

    state.wait_gate = None
    state.wait_exc = ul.LaneError("Unity lisansı bulunamadı")
    failed = await _start_lane(env, parent, lane="phase-b")
    await _lanes_idle()
    p = subagents.progress(failed["chat_id"])
    assert p["phase"] == "lane_failed" and p["lane"]["reason"] == "Unity lisansı bulunamadı"
    assert subagents._doing(p) == "lane failed: Unity lisansı bulunamadı"


# ── 4. uncommitted lane work ─────────────────────────────────────────────────
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=GIT_ENV)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.fixture
def git_project(tmp_path, monkeypatch):
    monkeypatch.setattr(ul, "_install_package", lambda _d: True)
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    proj = tmp_path / "GitProj"
    for d in ("Assets", "ProjectSettings", "Packages"):
        (proj / d).mkdir(parents=True)
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.1.2f1\n")
    (proj / "ProjectSettings" / "Noise.asset").write_text("a\n")
    (proj / "Assets" / "a.txt").write_text("x\n")
    _git(proj, "init", "-q")
    _git(proj, "config", "user.name", "t")
    _git(proj, "config", "user.email", "t@t")
    _git(proj, "config", "core.autocrlf", "false")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-q", "-m", "init")
    return str(proj)


def _dirty_lane(project, name, count=2):
    rec = ul.create_lane(project, name)
    for i in range(count):
        with open(os.path.join(rec.dir, "Assets", f"new{i:02d}.txt"), "w") as fh:
            fh.write(f"{i}\n")
    with open(os.path.join(rec.dir, "ProjectSettings", "Noise.asset"), "w") as fh:
        fh.write("changed by the editor\n")
    return rec


def test_lane_merge_refuses_pending_work_by_default_and_names_commit_pending(git_project):
    rec = _dirty_lane(git_project, "pend-a")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "refused"
    assert sorted(res["files"]) == ["Assets/new00.txt", "Assets/new01.txt"]
    assert "commit_pending" in res["message"]
    assert os.path.isdir(rec.dir)  # nothing merged, nothing removed
    assert not os.path.exists(os.path.join(git_project, "Assets", "new00.txt"))


def test_commit_pending_commits_only_helper_files_and_merges(git_project):
    rec = _dirty_lane(git_project, "pend-b")
    assert sorted(ul.pending_helper_work(rec.dir)) == ["Assets/new00.txt", "Assets/new01.txt"]
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged", res
    assert sorted(res["files"]) == ["Assets/new00.txt", "Assets/new01.txt"]
    assert os.path.isfile(os.path.join(git_project, "Assets", "new01.txt"))
    # Unity's settings noise was discarded, not committed
    assert open(os.path.join(git_project, "ProjectSettings", "Noise.asset")).read() == "a\n"
    assert "Commit pending helper work in lane pend-b" in _git(git_project, "log", "--format=%s")
    assert _git(git_project, "status", "--porcelain").strip() == ""


def test_commit_pending_on_a_clean_lane_changes_nothing_extra(git_project):
    rec = ul.create_lane(git_project, "pend-c")
    with open(os.path.join(rec.dir, "Assets", "c.txt"), "w") as fh:
        fh.write("c\n")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "helper commit")
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged"
    assert "Commit pending" not in _git(git_project, "log", "--format=%s")


async def test_merge_lane_passes_commit_pending_only_when_asked(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    first = await _start_lane(env, parent, lane="cp-a")
    await _lanes_idle()
    calls = []

    def fake_merge(project, rec, **kw):
        calls.append(kw)
        return {"result": "conflict", "files": ["Assets/x.unity"], "message": "conflict"}

    monkeypatch.setattr(ul, "merge_lane", fake_merge)
    await _post(env, "/subagents/lane-merge", conversation_id=parent, lane="cp-a")
    assert calls == [{}]
    await subagents.merge_lane(parent, 1, "cp-a", commit_pending=True)
    assert calls == [{}, {"commit_pending": True}]
    await _post(env, "/subagents/lane-merge", conversation_id=parent, lane="cp-a", commit_pending=True)
    assert calls[-1] == {"commit_pending": True}
    assert first["lane"] == "cp-a"


def test_refusal_text_in_subagents_mentions_commit_pending(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    lane_dir = ul.lane_dir(state.proj, "cp-b")
    os.makedirs(lane_dir)
    with open(os.path.join(lane_dir, ".git"), "w") as fh:
        fh.write("gitdir: x\n")
    monkeypatch.setattr(ul, "merge_lane", lambda *_a, **_k: {
        "result": "refused", "files": ["Assets/x.unity"], "message": "dirty"})
    res = asyncio.run(subagents.merge_lane(parent, 1, "cp-b"))
    assert res["result"] == "refused" and "commit_pending=true" in res["text"]


async def test_lane_helper_result_says_it_holds_uncommitted_work_and_lists_20_paths(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    paths = [f"Assets/f{i:02d}.cs" for i in range(25)]
    monkeypatch.setattr(ul, "pending_helper_work", lambda _d: list(paths))
    _Runner.replies = {}
    started = await _start_lane(env, parent, lane="cp-c")
    _Runner.replies[started["chat_id"]] = "Bitti."
    await _lanes_idle()
    (result,) = _results(env.db, parent)
    assert "Bitti." in result
    assert 'Lane "cp-c" holds 25 uncommitted file(s)' in result
    assert "Assets/f19.cs" in result and "Assets/f20.cs" not in result
    assert "(+5 more)" in result and "commit_pending=true" in result
    row = env.db.get_subagent(started["agent_id"])
    assert "uncommitted file(s)" in row["last_result"]


async def test_a_lane_helper_with_a_clean_lane_gets_no_note(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    monkeypatch.setattr(ul, "pending_helper_work", lambda _d: [])
    started = await _start_lane(env, parent, lane="cp-d")
    _Runner.replies[started["chat_id"]] = "Bitti."
    await _lanes_idle()
    (result,) = _results(env.db, parent)
    assert "uncommitted" not in result


def test_pending_helper_work_is_empty_for_a_folder_that_is_not_a_repo(tmp_path):
    assert ul.pending_helper_work(str(tmp_path)) == []


# ── the tool and route carry commit_pending ──────────────────────────────────
def test_lane_merge_tool_sends_commit_pending_only_when_true(monkeypatch):
    sent = []

    async def fake_call(method, path, **kw):
        sent.append((path, kw.get("body")))
        return "ok"

    monkeypatch.setattr(agent_tools, "_call", fake_call)
    monkeypatch.setattr(agent_tools, "read_only_refusal", lambda: None)
    asyncio.run(agent_tools.lane_merge("scene-a"))
    asyncio.run(agent_tools.lane_merge("scene-a", True))
    assert sent == [("/subagents/lane-merge", {"lane": "scene-a"}),
                    ("/subagents/lane-merge", {"lane": "scene-a", "commit_pending": True})]
