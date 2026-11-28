"""28 Nov 2026 helper-status fixes: a stale open step is not "now", MCP calls
read `<server>.<tool>`, a starting lane shows its phase, and a lane helper's
uncommitted work is reported and can be committed by lane_merge."""
import asyncio
import json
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
        calls.append({k: v for k, v in kw.items() if k != "before_remove"})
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
        "result": "refused", "files": ["Assets/x.unity"], "kind": "uncommitted", "message": "dirty"})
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


# ══ turn 2: fix round after the blind audit ══════════════════════════════════
def _put(base, rel, text="x\n", mtime=None):
    path = os.path.join(base, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _head(cwd):
    return _git(cwd, "rev-parse", "HEAD").strip()


# 1. only Unity/IDE-generated untracked content is noise
def test_a_top_level_helper_file_is_kept_reported_and_committed_never_cleaned(git_project):
    rec = ul.create_lane(git_project, "t2-top")
    _put(rec.dir, "Docs/notes.md")
    _put(rec.dir, "Assets/n.txt")
    for noise in ("Logs/editor.log", "Temp/x.tmp", "Game.csproj", "Game.sln", "UserSettings/u.asset"):
        _put(rec.dir, noise)
    assert sorted(ul.pending_helper_work(rec.dir)) == ["Assets/n.txt", "Docs/notes.md"]
    res = ul.merge_lane(git_project, rec)  # the default refusal
    assert res["result"] == "refused" and sorted(res["files"]) == ["Assets/n.txt", "Docs/notes.md"]
    assert os.path.isfile(os.path.join(rec.dir, "Docs", "notes.md"))  # a refusal deletes no helper file
    for noise in ("Logs/editor.log", "Temp/x.tmp", "Game.csproj", "Game.sln", "UserSettings/u.asset"):
        assert not os.path.exists(os.path.join(rec.dir, *noise.split("/")))
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged", res
    assert os.path.isfile(os.path.join(git_project, "Docs", "notes.md"))


def test_staged_unity_settings_are_noise_in_every_state():
    states = ["M  ProjectSettings/a", "MM ProjectSettings/b", "A  ProjectSettings/c",
              "AM ProjectSettings/d", "D  ProjectSettings/e", " M ProjectSettings/f",
              " D ProjectSettings/g"]
    tracked, untracked, dirty = ul._classify_lane_status("\0".join(states) + "\0")
    assert [p for p in tracked] == [f"ProjectSettings/{c}" for c in "abcdefg"]
    assert untracked == [] and dirty == []
    # an unmerged settings file is never noise
    assert ul._classify_lane_status("UU ProjectSettings/h\0")[2] == ["ProjectSettings/h"]


def test_staged_noise_is_not_reported_not_committed_and_not_merged(git_project):
    rec = ul.create_lane(git_project, "t2-staged")
    _put(rec.dir, "ProjectSettings/Noise.asset", "staged noise\n")
    _git(rec.dir, "add", "ProjectSettings/Noise.asset")
    _put(rec.dir, "Assets/h.txt", "h\n")
    assert ul.pending_helper_work(rec.dir) == ["Assets/h.txt"]
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged" and res["files"] == ["Assets/h.txt"], res
    assert open(os.path.join(git_project, "ProjectSettings", "Noise.asset")).read() == "a\n"


# 2. unfinished merge in the lane
def test_commit_pending_refuses_a_lane_with_unmerged_paths_and_commits_nothing(git_project):
    rec = ul.create_lane(git_project, "t2-unmerged")
    _put(rec.dir, "Assets/a.txt", "lane\n")
    _git(rec.dir, "commit", "-qam", "lane change")
    _put(git_project, "Assets/a.txt", "main\n")
    _git(git_project, "commit", "-qam", "main change")
    subprocess.run(["git", "-C", rec.dir, "merge", _head(git_project)], capture_output=True, env=GIT_ENV)
    before = _head(rec.dir)
    assert ul.pending_helper_work(rec.dir) == ["Assets/a.txt"]
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "refused" and res["kind"] == "unmerged" and res["files"] == ["Assets/a.txt"]
    assert _head(rec.dir) == before  # nothing committed
    assert "<<<<<<<" not in open(os.path.join(git_project, "Assets", "a.txt")).read()
    assert open(os.path.join(git_project, "Assets", "a.txt")).read() == "main\n"


# 3 + 4. refusals that need no commit come before it
def test_a_refusal_for_the_users_local_edit_leaves_no_lane_commit(git_project):
    rec = ul.create_lane(git_project, "t2-maindirty")
    _put(rec.dir, "Assets/a.txt", "lane edit\n")
    _put(git_project, "Assets/a.txt", "user local edit\n")
    before = _head(rec.dir)
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "refused" and res["kind"] == "main_dirty" and res["files"] == ["Assets/a.txt"]
    assert _head(rec.dir) == before
    assert open(os.path.join(rec.dir, "Assets", "a.txt")).read() == "lane edit\n"
    assert open(os.path.join(git_project, "Assets", "a.txt")).read() == "user local edit\n"


def test_a_merge_that_conflicts_after_the_commit_gives_the_commit_back(git_project):
    rec = ul.create_lane(git_project, "t2-conflict")
    _put(rec.dir, "Assets/a.txt", "lane edit\n")  # uncommitted
    _put(git_project, "Assets/a.txt", "main edit\n")
    _git(git_project, "commit", "-qam", "main change")
    before = _head(rec.dir)
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "conflict", res
    assert _head(rec.dir) == before  # no commit stays on the lane
    assert open(os.path.join(rec.dir, "Assets", "a.txt")).read() == "lane edit\n"


# 5. non-ASCII names
def test_a_non_ascii_file_name_is_listed_readably_and_committed(git_project):
    rec = ul.create_lane(git_project, "t2-unicode")
    _put(rec.dir, "Assets/ğüş.txt")
    assert ul.pending_helper_work(rec.dir) == ["Assets/ğüş.txt"]
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged" and res["files"] == ["Assets/ğüş.txt"], res
    assert os.path.isfile(os.path.join(git_project, "Assets", "ğüş.txt"))


def test_git_quoted_paths_are_decoded():
    assert ul._unquote_git_path('"Assets/\\304\\237\\303\\274\\305\\237.txt"') == "Assets/ğüş.txt"
    assert ul._unquote_git_path('"a\\"b\\\\c"') == 'a"b\\c'
    assert ul._unquote_git_path("plain.txt") == "plain.txt"


# 6. a failing commit keeps git's error and gives no loop advice
def test_a_failing_commit_keeps_gits_error_and_does_not_advise_commit_pending(git_project):
    hook = os.path.join(git_project, ".git", "hooks", "pre-commit")
    with open(hook, "w", newline="\n") as fh:
        fh.write("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n")
    rec = ul.create_lane(git_project, "t2-hook")
    _put(rec.dir, "Assets/z.txt")
    before = _head(rec.dir)
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "refused" and res["kind"] == "commit_failed"
    assert "hook says no" in res["message"] and "commit_pending" not in res["message"]
    assert _head(rec.dir) == before


def test_the_refusal_text_for_a_failed_commit_is_git_s_not_the_uncommitted_advice(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    os.makedirs(ul.lane_dir(state.proj, "t2-text"))
    with open(os.path.join(ul.lane_dir(state.proj, "t2-text"), ".git"), "w") as fh:
        fh.write("gitdir: x\n")
    monkeypatch.setattr(ul, "merge_lane", lambda *_a, **_k: {
        "result": "refused", "files": ["Assets/z.txt"], "kind": "commit_failed",
        "message": "hook says no"})
    res = asyncio.run(subagents.merge_lane(parent, 1, "t2-text", commit_pending=True))
    assert "hook says no" in res["text"] and "commit_pending=true" not in res["text"]


def test_commit_pending_stages_every_chunk_of_a_large_lane(git_project):
    rec = ul.create_lane(git_project, "t2-many")
    names = [f"Assets/f{i:03d}.txt" for i in range(250)] + ["Assets/my file.txt", "Assets/a[1].txt"]
    for n in names:
        _put(rec.dir, n)
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged" and len(res["files"]) == len(names), res


# 7. the note survives the result cut
def test_the_pending_note_is_never_cut_off_a_long_report():
    row = {"id": 7, "name": "h", "model_name": "m", "status": "done"}
    note = "\n\n[Lane \"x\" holds uncommitted file(s): " + "p" * 2500 + "]"
    text = subagents.format_result(row, "r" * 9000, note)
    assert text.endswith(note) and "[... cut at" in text
    assert len(text) <= subagents.RESULT_MAX_CHARS + 600
    assert subagents.format_result(row, "short", note).endswith("short" + note)


async def test_a_long_helper_report_still_carries_the_lane_note(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    monkeypatch.setattr(ul, "pending_helper_work", lambda _d: ["Assets/" + "d" * 300 + f"{i}.cs" for i in range(25)])
    started = await _start_lane(env, parent, lane="t2-long")
    _Runner.replies[started["chat_id"]] = "x" * 9000
    await _lanes_idle()
    (result,) = _results(env.db, parent)
    assert 'Lane "t2-long" holds 25 uncommitted file(s)' in result and "commit_pending=true" in result
    assert "(+5 more)" in result
    note = result[result.index("\n\n[Lane"):]
    assert len(note) < 3500  # the note stays bounded: 20 paths of at most 120 characters
    assert len(result) < subagents.RESULT_MAX_CHARS + 600


async def test_no_note_is_attached_while_the_helper_keeps_running(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    row = env.db.create_subagent(parent, 1, "h", "subscription", CODEX, "high", "running")
    child = row["child_conv"]
    rec = ul.LaneRecord(name="t2-run", dir=ul.lane_dir(state.proj, "t2-run"), branch="gamachine/t2-run")
    key = (1, "k", "t2-run")
    with subagents._LOCK:
        subagents._LANES[key] = rec
        subagents._CHILD_LANE[child] = key
    reads = []
    monkeypatch.setattr(ul, "pending_helper_work", lambda _d: reads.append(1) or ["Assets/x.cs"])
    env.db.add_turn_input(child, "user", "next", "user")  # a queued message: the next turn starts now
    subagents.child_turn_ended(child, "partial", None, False, 0)
    await asyncio.sleep(0.05)
    assert reads == []
    assert "uncommitted" not in (env.db.get_subagent(row["id"])["last_result"] or "")
    assert env.db.get_subagent(row["id"])["status"] == "running"


# B. the status read leaves the event loop alone
async def test_the_turn_end_status_read_runs_off_the_event_loop(lanes_env, monkeypatch):
    import threading
    import time
    env, state = lanes_env
    parent = _main(env)
    threads = []

    def slow(_d):
        threads.append(threading.get_ident())
        time.sleep(0.5)
        return ["Assets/slow.cs"]

    monkeypatch.setattr(ul, "pending_helper_work", slow)
    started = await _start_lane(env, parent, lane="t2-off")
    _Runner.replies[started["chat_id"]] = "klar"
    gaps, stop = [], False

    async def ticker():
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    await _until(lambda: bool(threads), timeout=10)
    await _lanes_idle()
    stop = True
    await task
    assert threads and threads[0] != threading.get_ident()
    assert max(gaps) < 0.3  # a 0.5 s read on the loop would show as one 0.5 s gap
    (result,) = _results(env.db, parent)
    assert "klar" in result and "Assets/slow.cs" in result


# C. a failed lane start says why in the result and the list
async def test_a_failed_lane_start_states_the_reason_in_agent_result_and_list(lanes_env):
    env, state = lanes_env
    parent = _main(env)
    state.wait_exc = ul.LaneError("Unity lisansı yok")
    started = await _start_lane(env, parent, lane="t2-fail")
    await _lanes_idle()
    res = subagents.result(parent, started["agent_id"])
    assert res["status"] == "error" and "lane not started (Unity lisansı yok)" in res["text"]
    assert "lane not started (Unity lisansı yok)" in subagents.list_text(parent)


# 8. only the generic wrappers are renamed
def test_a_named_mcp_tool_keeps_its_name_whatever_its_arguments_hold(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="mcp__vercel__create_project",
                                  input={"name": "mysite", "server": "eu-1"}))
    assert subagents.progress(conv)["step"]["tool"] == "mcp__vercel__create_project"


def test_the_other_generic_wrapper_is_renamed_and_ambiguous_names_are_not(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="mcp_tool", arguments={"server": "unityMCP", "tool": "read_console"}))
    assert subagents.progress(conv)["step"]["tool"] == "unityMCP.read_console"
    subagents.note_event(conv, ev("tool_call", tool="call_mcp_tool",
                                  arguments={"server": "a", "ServerName": "b", "tool": "t"}))
    assert subagents.progress(conv)["step"]["tool"] == "call_mcp_tool"


def test_the_mcp_key_sets_are_the_gates_own():
    import agy_step_gate
    assert subagents._MCP_SERVER_KEYS is agy_step_gate._MCP_SERVER_KEYS
    assert subagents._MCP_TOOL_KEYS is agy_step_gate._MCP_TOOL_KEYS
    assert subagents._one_arg is agy_step_gate._one_arg
    assert agy_step_gate.MCP_CALL_TOOL in subagents._MCP_WRAPPERS


# 9. parallel calls
def test_a_running_parallel_call_with_an_id_stays_now_until_its_result(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="Task", tool_id="A", arguments={"description": "long"}))
    clock[0] += 1
    subagents.note_event(conv, ev("tool_call", tool="Read", tool_id="B", arguments={"path": "x"}))
    clock[0] += 1
    subagents.note_event(conv, ev("tool_result", tool="Read", tool_id="B", success=True))
    clock[0] += 300
    p = subagents.progress(conv)
    assert p["step"]["tool"] == "Task" and p["phase"] == "running_tool" and p["unreported"] == []
    subagents.note_event(conv, ev("tool_result", tool="Task", tool_id="A", success=True))
    assert subagents.progress(conv)["step"] is None


def test_id_less_results_close_the_oldest_open_call_of_that_tool(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    for tool in ("slow_tool", "fast_tool"):
        subagents.note_event(conv, ev("tool_call", tool="call_mcp_tool",
                                      arguments={"ServerName": "u", "ToolName": tool}))
    subagents.note_event(conv, ev("tool_result", tool="call_mcp_tool", success=True))
    p = subagents.progress(conv)
    assert [s["tool"] for s in p["last_steps"]] == ["u.slow_tool"]  # first in, first out
    assert p["step"]["tool"] == "u.fast_tool"
    subagents.note_event(conv, ev("tool_result", tool="call_mcp_tool", success=True))
    assert [s["tool"] for s in subagents.progress(conv)["last_steps"]] == ["u.slow_tool", "u.fast_tool"]


# 10. _lane_view builds its own view
def test_lane_view_is_a_complete_progress_object(lanes_env, clock):
    env, state = lanes_env
    parent = _main(env)
    rec = ul.LaneRecord(name="t2-view", dir=ul.lane_dir(state.proj, "t2-view"),
                        branch="gamachine/t2-view", state="starting")
    key = (1, "k", "t2-view")
    with subagents._LOCK:
        subagents._LANES[key] = rec
        subagents._CHILD_LANE[991] = key
        subagents._LANE_STARTED[991] = clock[0] - 240
    p = subagents.progress(991)
    assert set(p) == {"phase", "step", "unreported", "lane", "steps_done", "steps_failed",
                      "elapsed_s", "last_said", "idle_s", "card", "last_steps"}
    assert p["phase"] == "lane_starting" and p["lane"]["elapsed_s"] == 240 and p["steps_done"] == 0


# E. the finished helper's session is closed before its merged lane's folder goes
def test_the_lane_folder_is_removed_after_the_callback_and_a_failed_removal_is_retried(git_project, monkeypatch):
    rec = ul.create_lane(git_project, "t2-clean")
    _put(rec.dir, "Assets/c.txt")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "helper commit")
    seen = []
    real_remove, calls = ul.remove_lane, []

    def flaky(project, record, delete_branch=False):
        calls.append(os.path.isdir(record.dir))
        if len(calls) == 1:
            raise ul.LaneError("Şerit silinemedi: [WinError 32] başka bir işlem kullanıyor")
        return real_remove(project, record, delete_branch=delete_branch)

    monkeypatch.setattr(ul, "remove_lane", flaky)
    res = ul.merge_lane(git_project, rec, before_remove=lambda: seen.append(os.path.isdir(rec.dir)))
    assert res["result"] == "merged" and "WinError 32" in res["cleanup_error"]
    assert seen == [True]  # the session is closed while the folder still stands
    assert rec.state == "cleanup_pending" and os.path.isdir(rec.dir)
    with open(os.path.join(git_project, ".gamachine", "lanes-cleanup.json"), encoding="utf-8") as fh:
        assert json.load(fh) == {"lanes": ["t2-clean"]}
    ul.create_lane(git_project, "t2-next")  # the next lane operation retries the removal
    assert len(calls) == 2 and not os.path.exists(rec.dir)
    assert not os.path.exists(os.path.join(git_project, ".gamachine", "lanes-cleanup.json"))


async def test_the_merge_closes_the_helpers_session_before_removing_its_lane(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    started = await _start_lane(env, parent, lane="t2-sess")
    await _lanes_idle()
    stopped = []

    async def fake_stop(child):
        stopped.append(child)

    seen = []

    def fake_merge(project, rec, **kw):
        kw["before_remove"]()
        seen.append(list(stopped))
        return {"result": "merged", "files": [], "message": "m"}

    monkeypatch.setattr(subagents, "_STOP_CHILD", fake_stop)
    monkeypatch.setattr(ul, "merge_lane", fake_merge)
    res = await subagents.merge_lane(parent, 1, "t2-sess")
    assert res["result"] == "merged"
    assert seen == [[started["chat_id"]]]


# F. a lane's evidence outlives its folder
def _evidence_lane(project, name):
    rec = ul.create_lane(project, name)
    _put(rec.dir, "Assets/c.txt")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "helper commit")
    return rec


def test_captures_and_pictures_survive_the_lane_removal_and_noise_is_still_cleaned(git_project):
    rec = _evidence_lane(git_project, "t2-ev")
    _put(rec.dir, "Temp/hammer_v2_captures/a.png", "png")
    _put(rec.dir, "Temp/notes.txt")
    _put(rec.dir, "Library/GamachineCaptures/run1/f.png", "png")
    _put(rec.dir, "Library/GamachineCaptures/run1/f.json", "{}")
    _put(rec.dir, "Library/Other/skip.png", "png")
    _put(rec.dir, "Logs/e.log")
    _put(rec.dir, "Game.csproj")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "merged", res
    dest = os.path.join(git_project, "Library", "GamachineCaptures", "lanes", "t2-ev")
    assert res["evidence"]["kept"] == 3 and res["evidence"]["dest"] == dest and res["evidence"]["skipped"] == 0
    assert os.path.isfile(os.path.join(dest, "Temp", "hammer_v2_captures", "a.png"))
    assert os.path.isfile(os.path.join(dest, "Library", "GamachineCaptures", "run1", "f.png"))
    assert os.path.isfile(os.path.join(dest, "Library", "GamachineCaptures", "run1", "f.json"))
    for gone in ("Temp/notes.txt", "Library/Other/skip.png", "Logs/e.log", "Game.csproj"):
        assert not os.path.exists(os.path.join(dest, *gone.split("/")))
    assert not os.path.exists(rec.dir)
    assert "3 kanıt dosyası" in res["message"] and dest in res["message"] and "artık yok" in res["message"]


def test_the_evidence_cap_keeps_the_newest_files_and_counts_the_rest(git_project, monkeypatch):
    monkeypatch.setattr(ul, "EVIDENCE_CAP_BYTES", 25)
    rec = _evidence_lane(git_project, "t2-cap")
    _put(rec.dir, "Temp/old.png", "0123456789", mtime=1_000_000)
    _put(rec.dir, "Temp/mid.png", "0123456789", mtime=2_000_000)
    _put(rec.dir, "Temp/new.png", "0123456789", mtime=3_000_000)
    res = ul.merge_lane(git_project, rec)
    dest = os.path.join(git_project, "Library", "GamachineCaptures", "lanes", "t2-cap", "Temp")
    assert res["evidence"]["kept"] == 2 and res["evidence"]["skipped"] == 1
    assert sorted(os.listdir(dest)) == ["mid.png", "new.png"]
    assert "1 dosya" in res["message"]


def test_evidence_that_cannot_be_kept_never_fails_the_merge(git_project, monkeypatch):
    rec = _evidence_lane(git_project, "t2-evfail")
    _put(rec.dir, "Temp/a.png", "png")

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(ul.shutil, "copy2", boom)
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "merged" and res["evidence"]["error"] == "disk full"
    assert res["evidence"]["kept"] == 0 and "disk full" in res["message"]


async def test_the_merge_text_says_where_the_evidence_went(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    started = await _start_lane(env, parent, lane="t2-evtext")
    await _lanes_idle()
    monkeypatch.setattr(ul, "merge_lane", lambda *_a, **_k: {
        "result": "merged", "files": [], "message": "m",
        "evidence": {"kept": 4, "skipped": 2, "dest": "D:/p/Library/GamachineCaptures/lanes/x", "error": None}})
    res = await subagents.merge_lane(parent, 1, "t2-evtext")
    assert "4 evidence file(s)" in res["text"] and "D:/p/Library/GamachineCaptures/lanes/x" in res["text"]
    assert "their old paths in the lane are gone" in res["text"] and "2 more were skipped" in res["text"]
    assert started["lane"] == "t2-evtext"
