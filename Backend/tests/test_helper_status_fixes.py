"""28 Nov 2026 helper-status fixes: a stale open step is not "now", MCP calls
read `<server>.<tool>`, a starting lane shows its phase, and a lane helper's
uncommitted work is reported and can be committed by lane_merge."""
import asyncio
import os
import shutil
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


def test_pending_helper_work_is_empty_for_a_folder_that_is_not_a_repo():
    import tempfile
    # The system temp folder, not pytest's: a --basetemp inside a checkout is inside its repo.
    with tempfile.TemporaryDirectory() as outside:
        probe = subprocess.run(["git", "-C", outside, "rev-parse", "--git-dir"], capture_output=True)
        if probe.returncode == 0:
            pytest.skip("the system temp folder lies inside a git repository")
        assert ul.pending_helper_work(outside) == []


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
        assert os.path.exists(os.path.join(rec.dir, *noise.split("/")))  # a refusal cleans nothing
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
    assert ul.pending_helper_work(rec.dir) == [] and ul.unmerged_lane_paths(rec.dir) == ["Assets/a.txt"]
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
    assert rec.dir in res["cleanup_error"]  # the result names the folder
    assert not os.path.exists(os.path.join(git_project, ".gamachine", "lanes-cleanup.json"))  # memory only
    ul.create_lane(git_project, "t2-next")  # the next lane operation retries the removal (git's own, no --force)
    assert len(calls) == 1 and not os.path.exists(rec.dir)
    assert _git(git_project, "branch", "--list", "gamachine/t2-clean").strip() == ""
    assert ul.retry_pending_cleanups(git_project) == []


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
def _evidence_base(project, name):
    """Where the evidence of every merge of a lane name goes (one folder per merge below it)."""
    return os.path.join(project, "Library", "GamachineCaptures", "lanes", name)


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
    dest = res["evidence"]["dest"]
    assert os.path.dirname(dest) == _evidence_base(git_project, "t2-ev")
    assert res["evidence"]["kept"] == 3 and res["evidence"]["skipped"] == 0
    assert os.path.isfile(os.path.join(dest, "Temp", "hammer_v2_captures", "a.png"))
    assert os.path.isfile(os.path.join(dest, "Library", "GamachineCaptures", "run1", "f.png"))
    assert os.path.isfile(os.path.join(dest, "Library", "GamachineCaptures", "run1", "f.json"))
    for gone in ("Temp/notes.txt", "Library/Other/skip.png", "Logs/e.log", "Game.csproj"):
        assert not os.path.exists(os.path.join(dest, *gone.split("/")))
    assert not os.path.exists(rec.dir)
    assert "3 evidence file(s)" in res["message"] and dest in res["message"] and "are gone" in res["message"]
    assert ul.lane_note(res["evidence"]) in res["message"]


def test_the_evidence_cap_keeps_the_newest_files_and_counts_the_rest(git_project, monkeypatch):
    monkeypatch.setattr(ul, "EVIDENCE_CAP_BYTES", 25)
    rec = _evidence_lane(git_project, "t2-cap")
    _put(rec.dir, "Temp/old.png", "0123456789", mtime=1_000_000)
    _put(rec.dir, "Temp/mid.png", "0123456789", mtime=2_000_000)
    _put(rec.dir, "Temp/new.png", "0123456789", mtime=3_000_000)
    res = ul.merge_lane(git_project, rec)
    dest = os.path.join(res["evidence"]["dest"], "Temp")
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
        "evidence": {"kept": 4, "skipped": 2, "dest": "D:/p/Library/GamachineCaptures/lanes/x", "error": None,
                     "cleaned": []}})
    res = await subagents.merge_lane(parent, 1, "t2-evtext")
    assert "4 evidence file(s)" in res["text"] and "D:/p/Library/GamachineCaptures/lanes/x" in res["text"]
    assert "their old paths in the lane are gone" in res["text"] and "2 more were skipped" in res["text"]
    assert started["lane"] == "t2-evtext"


# ══ turn 3: fix round after the narrow verification ══════════════════════════
@pytest.fixture
def pending_registry():
    ul._PENDING_CLEANUPS.clear()
    yield ul._PENDING_CLEANUPS
    ul._PENDING_CLEANUPS.clear()
    ul.set_lane_in_use_probe(subagents._lane_in_use)


def _held_after_merge(project, name, monkeypatch):
    """A lane whose merge worked but whose folder could not be removed."""
    rec = ul.create_lane(project, name)
    _put(rec.dir, "Assets/m.txt")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "helper commit")
    real = ul.remove_lane
    monkeypatch.setattr(ul, "remove_lane", lambda *_a, **_k: (_ for _ in ()).throw(ul.LaneError("held")))
    res = ul.merge_lane(project, rec)
    monkeypatch.setattr(ul, "remove_lane", real)
    assert res["result"] == "merged" and "held" in res["cleanup_error"] and rec.dir in res["cleanup_error"]
    assert (os.path.normcase(os.path.realpath(project)), name) in ul._PENDING_CLEANUPS
    return rec


def _branch_exists(project, name):
    return bool(_git(project, "branch", "--list", f"gamachine/{name}").strip())


# 1. the retry removes a finished lane only when that is provably safe
def test_the_retry_removes_the_folder_and_branch_of_a_lane_nothing_else_touched(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-ok", monkeypatch)
    assert ul.retry_pending_cleanups(git_project) == []
    assert not os.path.exists(rec.dir) and not _branch_exists(git_project, "t3-ok")


def test_a_lane_that_got_new_work_after_its_merge_is_never_removed(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-reuse", monkeypatch)
    _put(rec.dir, "Assets/new_work.txt")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "new work")
    ul.create_lane(git_project, "t3-other")  # any later lane operation runs the retry
    assert os.path.isdir(rec.dir) and _branch_exists(git_project, "t3-reuse")
    assert ul.retry_pending_cleanups(git_project) == ["t3-reuse"]


def test_a_branch_that_moved_is_kept_even_when_the_user_merged_it_since(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-moved", monkeypatch)
    _put(rec.dir, "Assets/more.txt")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "more")
    _git(git_project, "merge", "-q", "--no-edit", "gamachine/t3-moved")
    assert ul.retry_pending_cleanups(git_project) == ["t3-moved"]
    assert os.path.isdir(rec.dir) and _branch_exists(git_project, "t3-moved")


def test_a_merged_commit_that_left_the_users_branch_keeps_the_lane(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-gone", monkeypatch)
    _git(git_project, "reset", "-q", "--hard", "HEAD~1")  # the user undid the merge
    assert ul.retry_pending_cleanups(git_project) == ["t3-gone"]
    assert os.path.isdir(rec.dir) and _branch_exists(git_project, "t3-gone")


def test_a_lane_that_is_registered_again_is_skipped(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-live", monkeypatch)
    ul.set_lane_in_use_probe(lambda _p, name: name == "t3-live")
    assert ul.retry_pending_cleanups(git_project) == ["t3-live"]
    assert os.path.isdir(rec.dir)
    ul.set_lane_in_use_probe(None)
    assert ul.retry_pending_cleanups(git_project) == []


def test_helper_work_in_a_pending_folder_is_never_removed(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-work", monkeypatch)
    _put(rec.dir, "Assets/unsaved.txt", "valuable\n")
    assert ul.retry_pending_cleanups(git_project) == ["t3-work"]
    assert open(os.path.join(rec.dir, "Assets", "unsaved.txt")).read() == "valuable\n"


def test_a_folder_that_holds_anything_is_removed_without_force_so_it_stays(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-noise", monkeypatch)
    _put(rec.dir, "Temp/x.tmp")
    assert ul.retry_pending_cleanups(git_project) == ["t3-noise"]
    assert os.path.isfile(os.path.join(rec.dir, "Temp", "x.tmp"))


def test_a_pending_folder_whose_checkout_moved_off_the_branch_is_kept(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t3-head", monkeypatch)
    _git(rec.dir, "checkout", "-q", "--detach", "HEAD~1")
    assert ul.retry_pending_cleanups(git_project) == ["t3-head"]
    assert os.path.isdir(rec.dir)


def test_the_old_cleanup_file_is_deleted_and_never_acted_on(git_project, pending_registry):
    # The file can only come from an earlier version: it is there before the first lane operation
    # of this process, which looks for it (once per project).
    legacy = os.path.join(git_project, ".gamachine", "lanes-cleanup.json")
    os.makedirs(os.path.dirname(legacy), exist_ok=True)
    with open(legacy, "w", encoding="utf-8") as fh:
        fh.write('{"lanes": ["t3-victim"]}')
    rec = ul.create_lane(git_project, "t3-victim")
    _put(rec.dir, "Assets/v.txt")
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "unmerged work")
    ul.create_lane(git_project, "t3-next")
    assert not os.path.exists(legacy)
    assert os.path.isdir(rec.dir) and _branch_exists(git_project, "t3-victim")


def test_a_failed_start_is_removed_only_when_its_branch_holds_nothing_new(git_project, pending_registry):
    base = ul.create_lane(git_project, "t3-fresh")
    worked = ul.create_lane(git_project, "t3-worked")
    _put(worked.dir, "Assets/w.txt")
    _git(worked.dir, "add", "-A")
    _git(worked.dir, "commit", "-qm", "work")
    ul.mark_cleanup_pending(git_project, "t3-fresh", None, True)
    ul.mark_cleanup_pending(git_project, "t3-worked", None, True)
    assert ul.retry_pending_cleanups(git_project) == ["t3-worked"]
    assert not os.path.exists(base.dir) and not _branch_exists(git_project, "t3-fresh")
    assert os.path.isdir(worked.dir) and _branch_exists(git_project, "t3-worked")


def test_a_branch_that_was_there_before_the_lane_is_kept_with_its_folder_gone(git_project, pending_registry):
    rec = ul.create_lane(git_project, "t3-prior")
    ul.mark_cleanup_pending(git_project, "t3-prior", None, False)
    assert ul.retry_pending_cleanups(git_project) == []
    assert not os.path.exists(rec.dir) and _branch_exists(git_project, "t3-prior")


def test_the_sub_agent_layer_tells_the_lane_layer_which_lanes_are_in_use(lanes_env):
    env, state = lanes_env
    assert ul._LANE_IN_USE is subagents._lane_in_use
    real = subagents._real_path(state.proj)
    assert subagents._lane_in_use(state.proj, "t3-use") is False
    with subagents._LOCK:
        subagents._LANES[(1, real, "t3-use")] = ul.LaneRecord(name="t3-use", dir="d", branch="b")
        subagents._CHILD_LANE[77] = (1, real, "t3-mapped")
    assert subagents._lane_in_use(state.proj, "t3-use") is True
    assert subagents._lane_in_use(state.proj, "t3-mapped") is True
    assert subagents._lane_in_use(state.proj, "t3-other") is False


async def test_a_failed_lane_start_whose_folder_stays_is_kept_for_the_retry_and_names_it(lanes_env, monkeypatch, pending_registry):
    env, state = lanes_env
    parent = _main(env)
    state.wait_exc = ul.LaneError("Unity lisansı yok")
    monkeypatch.setattr(ul, "remove_lane", lambda *_a, **_k: (_ for _ in ()).throw(ul.LaneError("held")))
    started = await _start_lane(env, parent, lane="t3-fail")
    await _lanes_idle()
    key = (os.path.normcase(os.path.realpath(state.proj)), "t3-fail")
    assert ul._PENDING_CLEANUPS.get(key) == (None, True)
    text = subagents.result(parent, started["agent_id"])["text"]
    assert ul.lane_dir(state.proj, "t3-fail") in text and "not after a backend restart" in text


# 2. project-file suffixes are noise at the project root only
def test_a_nested_project_file_is_helper_work_never_cleaned(git_project):
    rec = ul.create_lane(git_project, "t3-csproj")
    _put(rec.dir, "Tools/Gen/Gen.csproj")
    _put(rec.dir, "Docs/Player.csproj")
    _put(rec.dir, "Game.csproj")
    assert sorted(ul.pending_helper_work(rec.dir)) == ["Docs/Player.csproj", "Tools/Gen/Gen.csproj"]
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "refused" and sorted(res["files"]) == ["Docs/Player.csproj", "Tools/Gen/Gen.csproj"]
    assert os.path.isfile(os.path.join(rec.dir, "Tools", "Gen", "Gen.csproj"))
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "merged" and "Docs/Player.csproj" in res["files"], res
    assert os.path.isfile(os.path.join(git_project, "Tools", "Gen", "Gen.csproj"))
    assert not os.path.exists(os.path.join(git_project, "Game.csproj"))


# 3. ignored pictures anywhere are evidence
def test_an_ignored_picture_under_assets_is_kept_when_the_lane_goes(git_project):
    with open(os.path.join(git_project, ".git", "info", "exclude"), "a", encoding="utf-8") as fh:
        fh.write("Assets/Shots/" + chr(10))
    rec = _evidence_lane(git_project, "t3-shot")
    _put(rec.dir, "Assets/Shots/s.png", "png")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "merged", res
    dest = res["evidence"]["dest"]
    assert res["evidence"]["kept"] == 1 and os.path.isfile(os.path.join(dest, "Assets", "Shots", "s.png"))


# 4. a refused merge cleans nothing and copies nothing
def test_a_refused_merge_leaves_temp_and_captures_in_place_and_copies_nothing(git_project):
    rec = ul.create_lane(git_project, "t3-refuse")
    _put(rec.dir, "Assets/wip.cs")
    _put(rec.dir, "Temp/shot.png", "png")
    _put(rec.dir, "Library/GamachineCaptures/run1/f0.png", "png")
    _put(rec.dir, "Logs/e.log")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "refused" and res["kind"] == "uncommitted"
    assert "evidence" not in res
    for kept in ("Temp/shot.png", "Library/GamachineCaptures/run1/f0.png", "Logs/e.log", "Assets/wip.cs"):
        assert os.path.isfile(os.path.join(rec.dir, *kept.split("/")))
    assert not os.path.exists(os.path.join(git_project, "Library", "GamachineCaptures"))


def test_a_refusal_after_the_cleaning_says_what_was_cleaned_and_copied(git_project):
    hook = os.path.join(git_project, ".git", "hooks", "pre-commit")
    with open(hook, "w", newline=chr(10)) as fh:
        fh.write("#!/bin/sh" + chr(10) + "exit 1" + chr(10))
    rec = ul.create_lane(git_project, "t3-after")
    _put(rec.dir, "Assets/z.txt")
    _put(rec.dir, "Temp/shot.png", "png")
    _put(rec.dir, "Logs/e.log")
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "refused" and res["kind"] == "commit_failed"
    assert res["evidence"]["kept"] == 1 and res["evidence"]["cleaned"] == ["Logs/e.log", "Temp/shot.png"]
    assert "1 evidence file(s)" in res["message"] and "cleaned first: Logs/e.log, Temp/shot.png" in res["message"]
    assert "cleaned" not in res and "note" not in res


async def test_the_agent_text_of_a_refused_or_conflicting_merge_carries_the_note(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    await _start_lane(env, parent, lane="t3-note")
    await _lanes_idle()
    evidence = {"kept": 1, "skipped": 0, "dest": "D:/x", "error": None, "cleaned": []}
    note = ul.lane_note(evidence)
    assert note.endswith("were kept in D:/x; their old paths in the lane are gone.")
    monkeypatch.setattr(ul, "merge_lane", lambda *_a, **_k: {
        "result": "conflict", "files": ["Assets/a.txt"], "message": "m " + note, "evidence": evidence})
    res = await subagents.merge_lane(parent, 1, "t3-note")
    assert res["text"].endswith(note) and res["text"].count(note) == 1
    monkeypatch.setattr(ul, "merge_lane", lambda *_a, **_k: {
        "result": "refused", "files": [], "message": "no. " + note, "evidence": evidence})
    res = await subagents.merge_lane(parent, 1, "t3-note")
    assert res["text"].count(note) == 1
    monkeypatch.setattr(ul, "merge_lane", lambda *_a, **_k: {
        "result": "merged", "files": [], "message": "m", "cleanup_error": "held (folder: D:/x/lane)"})
    res = await subagents.merge_lane(parent, 1, "t3-note")
    assert "D:/x/lane" in res["text"] and "not after a backend restart" in res["text"]


# 5. the conflict list has real names
def test_the_conflict_list_has_real_names(git_project):
    rec = ul.create_lane(git_project, "t3-uml")
    _put(rec.dir, "Assets/ü.txt", "lane" + chr(10))
    _git(rec.dir, "add", "-A")
    _git(rec.dir, "commit", "-qm", "lane")
    _put(git_project, "Assets/ü.txt", "main" + chr(10))
    _git(git_project, "add", "-A")
    _git(git_project, "commit", "-qm", "main")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "conflict" and res["files"] == ["Assets/ü.txt"]
    assert "Assets/ü.txt" in res["message"] and "303" not in res["message"]


# 6. the turn-end race: a message that arrives while the lane is read wins
async def test_a_message_during_the_lane_read_is_not_overwritten_by_the_stale_result(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    entered, release = threading.Event(), threading.Event()

    def slow(_d):
        entered.set()
        release.wait(10)
        return ["Assets/x.cs"]

    monkeypatch.setattr(ul, "pending_helper_work", slow)
    started = await _start_lane(env, parent, lane="t3-race")
    child, aid = started["chat_id"], started["agent_id"]
    await _until(lambda: entered.is_set(), timeout=10)
    _Runner.scripts[child] = ["hold", DONE]
    subagents.message(parent, aid, "more work")
    await _until(lambda: len(_Runner.of(child)) >= 2, timeout=5)
    release.set()
    await asyncio.sleep(0.5)
    assert env.db.get_subagent(aid)["status"] == "running"
    assert _results(env.db, parent) == []
    _Runner.holds.setdefault(child, asyncio.Event()).set()


# 7. an unknown or repeated result closes no other call
def test_a_result_with_an_unknown_id_closes_no_running_call(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="Task", tool_id="A", arguments={"description": "long"}))
    subagents.note_event(conv, ev("tool_call", tool="Read", tool_id="B", arguments={"path": "x"}))
    subagents.note_event(conv, ev("tool_result", tool="Grep", tool_id="C", success=True))
    assert [s["tool"] for s in subagents._PROGRESS[conv]["open"]] == ["Task", "Read"]


def test_a_repeated_result_closes_no_other_call(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="Task", tool_id="A", arguments={"description": "long"}))
    subagents.note_event(conv, ev("tool_call", tool="Read", tool_id="B", arguments={"path": "x"}))
    subagents.note_event(conv, ev("tool_result", tool="Read", tool_id="B", success=True))
    subagents.note_event(conv, ev("tool_result", tool="Read", tool_id="B", success=True))
    p = subagents.progress(conv)
    assert p["step"] is not None and p["step"]["tool"] == "Task"


def test_an_id_less_result_closes_only_an_id_less_call_of_that_tool(env, clock):
    _, row = _child(env)
    conv = row["child_conv"]
    subagents.note_turn_start(conv)
    subagents.note_event(conv, ev("tool_call", tool="Read", tool_id="A", arguments={"path": "x"}))
    subagents.note_event(conv, ev("tool_call", tool="Read", arguments={"path": "y"}))
    subagents.note_event(conv, ev("tool_result", tool="Read", success=True))
    assert [s["id"] for s in subagents._PROGRESS[conv]["open"]] == ["A"]
    subagents.note_event(conv, ev("tool_result", tool="Other", success=True))
    assert [s["id"] for s in subagents._PROGRESS[conv]["open"]] == ["A"]


# 8. an exception after the pending commit gives the commit back; unmerged paths are never noise
def test_an_error_after_the_pending_commit_gives_the_commit_back(git_project, monkeypatch):
    rec = ul.create_lane(git_project, "t3-boom")
    _put(rec.dir, "Assets/wip.cs")
    before = _head(rec.dir)
    real = ul._git

    def flaky(project, *args, **kw):
        if args and args[0] == "merge":
            raise OSError("disk went away")
        return real(project, *args, **kw)

    monkeypatch.setattr(ul, "_git", flaky)
    with pytest.raises(OSError):
        ul.merge_lane(git_project, rec, commit_pending=True)
    monkeypatch.setattr(ul, "_git", real)
    assert _head(rec.dir) == before
    assert ul.pending_helper_work(rec.dir) == ["Assets/wip.cs"]


def test_a_deleted_by_both_settings_file_is_unmerged_not_noise():
    status = "DD ProjectSettings/x.asset" + chr(0)
    assert ul._classify_lane_status(status) == ([], [], ["ProjectSettings/x.asset"])
    assert ul._unmerged_paths(status) == ["ProjectSettings/x.asset"]


def test_the_refusal_for_an_unfinished_merge_never_advises_commit_pending(git_project):
    rec = ul.create_lane(git_project, "t3-unm")
    _put(rec.dir, "Assets/a.txt", "lane" + chr(10))
    _git(rec.dir, "commit", "-qam", "lane change")
    _put(git_project, "Assets/a.txt", "main" + chr(10))
    _git(git_project, "commit", "-qam", "main change")
    subprocess.run(["git", "-C", rec.dir, "merge", _head(git_project)], capture_output=True, env=GIT_ENV)
    for flag in (False, True):
        res = ul.merge_lane(git_project, rec, commit_pending=flag)
        assert res["result"] == "refused" and res["kind"] == "unmerged", res
        assert "commit_pending" not in res["message"]


# 9. small things
def test_git_names_gives_none_when_git_does_not_answer(git_project, monkeypatch):
    def slow(*_a, **_k):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(ul, "_git", slow)
    assert ul._git_names(git_project, "ls-files") is None


def test_a_git_name_with_umlauts_is_read_as_utf8(git_project):
    _put(git_project, "Assets/ö.txt")
    _git(git_project, "add", "-A")
    assert ul._git_names(git_project, "ls-files", "Assets") == ["Assets/a.txt", "Assets/ö.txt"]


async def test_a_message_queued_during_the_lane_read_also_stops_the_stale_result(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    holder = {}

    def queue_a_message(_d):
        env.db.add_turn_input(holder["child"], "user", "next", "user")
        return ["Assets/x.cs"]

    monkeypatch.setattr(ul, "pending_helper_work", queue_a_message)
    started = await _start_lane(env, parent, lane="t3-queued")
    child = started["chat_id"]
    holder["child"] = child
    await _lanes_idle()
    assert _results(env.db, parent) == []
    assert env.db.get_subagent(started["agent_id"])["status"] == "running"


# ══ turn 4: fix round after the second verification ══════════════════════════
def _commit(cwd, rel, text="x\n", msg="c"):
    _put(cwd, rel, text)
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-qm", msg)


def _snapshot(root):
    out = {}
    for base, dirs, names in os.walk(root):
        if ".git" in dirs:
            dirs.remove(".git")
        for n in names:
            p = os.path.join(base, n)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = fh.read()
    return out


# 1. the user's local changes refuse every merge before the lane is touched
@pytest.mark.parametrize("how", ["tracked", "staged", "untracked"])
def test_a_merge_git_would_refuse_for_the_users_local_edit_changes_nothing(git_project, how):
    rec = ul.create_lane(git_project, "t4-local")
    path = "Assets/new.txt" if how == "untracked" else "Assets/a.txt"
    _commit(rec.dir, path, "lane\n", "lane work")
    _put(rec.dir, "Temp/shot.png", "png")
    _put(rec.dir, "Logs/e.log")
    _put(git_project, path, "local\n")
    if how == "staged":
        _git(git_project, "add", path)
    before, head, main_head = _snapshot(rec.dir), _head(rec.dir), _head(git_project)
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "refused" and res["kind"] == "main_dirty" and res["files"] == [path], res
    assert _snapshot(rec.dir) == before and _head(rec.dir) == head and _head(git_project) == main_head
    assert not os.path.exists(os.path.join(git_project, "Library", "GamachineCaptures"))
    assert "evidence" not in res and "cleaned first" not in res["message"]
    with open(os.path.join(git_project, *path.split("/")), encoding="utf-8") as fh:
        assert fh.read() == "local\n"


def test_commit_pending_also_checks_the_files_the_lane_already_committed(git_project):
    rec = ul.create_lane(git_project, "t4-both")
    _commit(rec.dir, "Assets/a.txt", "lane\n", "lane work")
    _put(rec.dir, "Assets/helper.txt")
    _put(rec.dir, "Temp/shot.png", "png")
    _put(git_project, "Assets/a.txt", "local\n")  # overlaps the commit, not the helper's file
    head = _head(rec.dir)
    res = ul.merge_lane(git_project, rec, commit_pending=True)
    assert res["result"] == "refused" and res["kind"] == "main_dirty" and res["files"] == ["Assets/a.txt"], res
    assert _head(rec.dir) == head and os.path.isfile(os.path.join(rec.dir, "Temp", "shot.png"))
    assert os.path.isfile(os.path.join(rec.dir, "Assets", "helper.txt"))


def test_the_users_edits_to_other_files_do_not_stop_a_merge(git_project):
    rec = ul.create_lane(git_project, "t4-other")
    _commit(rec.dir, "Assets/lane.txt", "lane\n", "lane work")
    _put(git_project, "Assets/a.txt", "unrelated local edit\n")
    assert ul.merge_lane(git_project, rec)["result"] == "merged"


# 2. the retry never forces and never loses a file it did not check
def test_the_retry_removes_with_git_worktree_remove_and_no_force(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t4-nf", monkeypatch)
    calls, real = [], ul._git

    def spy(project, *args, **kw):
        calls.append(args)
        return real(project, *args, **kw)

    monkeypatch.setattr(ul, "_git", spy)
    monkeypatch.setattr(ul, "remove_lane", lambda *_a, **_k: pytest.fail("the retry has one removal route"))
    assert ul.retry_pending_cleanups(git_project) == []
    removals = [a for a in calls if "worktree" in a and "remove" in a]
    assert len(removals) == 1 and "--force" not in removals[0] and "-f" not in removals[0]
    assert not os.path.exists(rec.dir) and not _branch_exists(git_project, "t4-nf")


def test_a_file_that_lands_after_the_status_read_survives_the_retry(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t4-race", monkeypatch)
    real = ul._lane_status

    def status_then_writer(directory):
        res = real(directory)
        _put(directory, "Assets/appeared.txt", "written during the retry\n")
        return res

    monkeypatch.setattr(ul, "_lane_status", status_then_writer)
    assert ul.retry_pending_cleanups(git_project) == ["t4-race"]
    assert os.path.isfile(os.path.join(rec.dir, "Assets", "appeared.txt")) and _branch_exists(git_project, "t4-race")


def test_the_retry_keeps_the_branch_when_it_moved_after_it_was_checked(git_project, pending_registry, monkeypatch):
    rec = _held_after_merge(git_project, "t4-move", monkeypatch)
    real = ul._git

    def moving(project, *args, **kw):
        res = real(project, *args, **kw)
        if "worktree" in args and "remove" in args:  # a new commit lands on the branch right after
            tree = _git(git_project, "rev-parse", "HEAD^{tree}").strip()
            new = _git(git_project, "commit-tree", tree, "-p", _head(git_project), "-m", "late").strip()
            real(project, "update-ref", "refs/heads/gamachine/t4-move", new)
        return res

    monkeypatch.setattr(ul, "_git", moving)
    assert ul.retry_pending_cleanups(git_project) == ["t4-move"]
    assert _branch_exists(git_project, "t4-move")  # deleted only at the checked commit
    assert not os.path.exists(rec.dir)


@pytest.mark.parametrize("how", ["detached", "other_branch"])
def test_the_retry_needs_the_checkout_on_the_lane_branch(git_project, pending_registry, monkeypatch, how):
    rec = _held_after_merge(git_project, "t4-co", monkeypatch)
    _git(rec.dir, "checkout", "-q", *(["--detach", "HEAD"] if how == "detached" else ["-b", "other"]))
    assert ul.retry_pending_cleanups(git_project) == ["t4-co"]
    assert os.path.isdir(rec.dir) and _branch_exists(git_project, "t4-co")


def test_the_retry_keeps_pictures_written_into_the_ignored_part_of_the_folder(git_project, pending_registry, monkeypatch):
    with open(os.path.join(git_project, ".git", "info", "exclude"), "a", encoding="utf-8") as fh:
        fh.write("Library/\nAssets/Shots/\n")
    rec = _held_after_merge(git_project, "t4-ign", monkeypatch)
    _put(rec.dir, "Library/GamachineCaptures/run9/late.png", "png")
    _put(rec.dir, "Assets/Shots/new.png", "png")
    assert ul.retry_pending_cleanups(git_project) == []
    base = _evidence_base(git_project, "t4-ign")
    (dest,) = [os.path.join(base, d) for d in os.listdir(base)]
    assert os.path.isfile(os.path.join(dest, "Library", "GamachineCaptures", "run9", "late.png"))
    assert os.path.isfile(os.path.join(dest, "Assets", "Shots", "new.png"))
    assert not os.path.exists(rec.dir)


def test_the_retry_keeps_the_folder_when_its_pictures_could_not_be_copied(git_project, pending_registry, monkeypatch):
    with open(os.path.join(git_project, ".git", "info", "exclude"), "a", encoding="utf-8") as fh:
        fh.write("Library/\n")
    rec = _held_after_merge(git_project, "t4-nocopy", monkeypatch)
    cap = _put(rec.dir, "Library/GamachineCaptures/run9/late.png", "png")

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(ul.shutil, "copy2", boom)
    assert ul.retry_pending_cleanups(git_project) == ["t4-nocopy"]
    assert os.path.isfile(cap)


def test_a_folder_that_stays_locked_has_its_pictures_copied_once(git_project, pending_registry, monkeypatch):
    monkeypatch.setattr(ul, "_EVIDENCE_KEPT", set())
    _held_after_merge(git_project, "t4-locked", monkeypatch)
    copies, real_keep, real_git = [], ul._keep_evidence, ul._git

    def counting_keep(*a, **kw):
        copies.append(1)
        return real_keep(*a, **kw)

    def locked(project, *args, **kw):
        if "worktree" in args and "remove" in args:  # a process still holds the folder
            return subprocess.CompletedProcess(args, 1, "", "Permission denied")
        return real_git(project, *args, **kw)

    monkeypatch.setattr(ul, "_keep_evidence", counting_keep)
    monkeypatch.setattr(ul, "_git", locked)
    for _ in range(3):
        assert ul.retry_pending_cleanups(git_project) == ["t4-locked"]
    assert len(copies) == 1
    ul.mark_cleanup_pending(git_project, "t4-locked", None)  # a new pending entry copies again
    ul.retry_pending_cleanups(git_project)
    assert len(copies) == 2


def test_the_old_cleanup_file_is_looked_for_once_per_project_and_process(git_project, pending_registry):
    ul.create_lane(git_project, "t4-once")  # the first lane operation of this process for the project
    legacy = os.path.join(git_project, ".gamachine", "lanes-cleanup.json")
    with open(legacy, "w", encoding="utf-8") as fh:
        fh.write("{}")
    ul.create_lane(git_project, "t4-twice")
    assert os.path.exists(legacy)  # no stat or unlink on every lane operation


# 3. a failed lane start whose folder stays is retried
async def test_a_failed_start_whose_folder_stays_is_retried_at_the_next_lane_operation(lanes_env, monkeypatch, pending_registry):
    env, state = lanes_env
    parent = _main(env)
    state.wait_exc = ul.LaneError("Unity lisansı yok")
    real = ul.remove_lane
    monkeypatch.setattr(ul, "remove_lane", lambda *_a, **_k: (_ for _ in ()).throw(ul.LaneError("held")))
    started = await _start_lane(env, parent, lane="t4-fail")
    await _lanes_idle()
    monkeypatch.setattr(ul, "remove_lane", real)
    shutil.rmtree(ul.lane_dir(state.proj, "t4-fail"))  # whatever held the folder let go of it
    key = (os.path.normcase(os.path.realpath(state.proj)), "t4-fail")
    assert key in ul._PENDING_CLEANUPS
    child = started["chat_id"]
    assert child in subagents._LANE_FAILED and child in subagents._CHILD_LANE  # the chat keeps its lane mapping
    assert subagents._lane_in_use(state.proj, "t4-fail") is False
    assert ul.retry_pending_cleanups(state.proj) == [] and key not in ul._PENDING_CLEANUPS
    # a message that starts the lane again makes the name busy again
    with subagents._LOCK:
        subagents._LANE_FAILED.pop(child)
    assert subagents._lane_in_use(state.proj, "t4-fail") is True


# 4. evidence of a later merge of the same lane name never overwrites an earlier one
def test_evidence_of_two_merges_of_the_same_lane_name_is_kept_apart(git_project):
    for round_no, text in enumerate(("first\n", "second\n")):
        rec = _evidence_lane(git_project, "t4-rep") if round_no == 0 else ul.create_lane(git_project, "t4-rep")
        if round_no == 1:
            _commit(rec.dir, "Assets/d.txt", "d\n", "helper commit 2")
        _put(rec.dir, "Temp/shot.png", text)
        res = ul.merge_lane(git_project, rec)
        assert res["result"] == "merged", res
    base = _evidence_base(git_project, "t4-rep")
    stamps = sorted(os.listdir(base))
    assert len(stamps) == 2
    contents = []
    for stamp in stamps:
        with open(os.path.join(base, stamp, "Temp", "shot.png"), encoding="utf-8") as fh:
            contents.append(fh.read())
    assert sorted(contents) == ["first\n", "second\n"]


def test_the_evidence_folder_of_a_merge_never_reuses_an_existing_one(git_project):
    first = ul._evidence_dest(git_project, "t4-uniq")
    os.makedirs(first)
    second = ul._evidence_dest(git_project, "t4-uniq")
    assert second != first and os.path.dirname(second) == os.path.dirname(first)


# 5. what a conflicting merge says, and the turn-end note of an unfinished merge
def test_a_conflict_after_cleaning_does_not_claim_that_nothing_changed(git_project):
    rec = ul.create_lane(git_project, "t4-cf")
    _commit(rec.dir, "Assets/a.txt", "lane\n", "lane")
    _commit(git_project, "Assets/a.txt", "main\n", "main")
    _put(rec.dir, "Temp/shot.png", "png")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "conflict"
    assert "kullanıcının dalında değişiklik yapılmadı" in res["message"]
    assert "cleaned first: Temp/shot.png" in res["message"] and res["evidence"]["cleaned"] == ["Temp/shot.png"]


def test_the_noise_of_a_merge_that_happened_is_not_reported(git_project):
    rec = _evidence_lane(git_project, "t4-quiet")
    _put(rec.dir, "Logs/e.log")
    res = ul.merge_lane(git_project, rec)
    assert res["result"] == "merged" and "cleaned" not in res["message"] and "evidence" not in res


async def test_the_turn_end_note_of_an_unfinished_merge_asks_to_resolve_it(lanes_env, monkeypatch):
    env, state = lanes_env
    parent = _main(env)
    monkeypatch.setattr(ul, "unmerged_lane_paths", lambda _d: ["Assets/a.txt"])
    monkeypatch.setattr(ul, "pending_helper_work", lambda _d: ["Assets/b.cs"])
    await _start_lane(env, parent, lane="t4-unm")
    await _lanes_idle()
    (result,) = _results(env.db, parent)
    assert "unfinished merge" in result and "Assets/a.txt" in result
    assert "commit_pending=true" not in result and "Assets/b.cs" not in result
