"""Provider configuration stays out of automatic lane commits and merge history."""
from pathlib import Path

import pytest

import unity_lanes as ul
from providers.workspace_config import PROVIDER_LOCAL_PATHS
from tests.test_unity_lanes import _run, project  # noqa: F401


def _write(root, name):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"example":"fixture"}', encoding="utf-8")


def _apply(project, lane, **kwargs):
    return ul.merge_lane(project, lane, operation_id="provider",
                         refresh=lambda: {"verdict": "clean"}, **kwargs)


def test_exposed_provider_files_are_skipped_while_pending_helper_edit_merges(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    names = (".agents/hooks.json", ".mcp.json", ".cursor/mcp.json", ".cursor/cli.json",
             "opencode.json", ".mcp.json.gamachine-backup", "opencode.json.gamachine-backup-20")
    assert set(names) <= PROVIDER_LOCAL_PATHS
    for name in names:
        _write(lane.dir, name)
    assert ".agents/hooks.json" in ul._git_out(lane.dir, "status", "--porcelain", "-uall")
    assert ul.pending_helper_work(lane.dir, editorless=True) == []
    assert ul.pending_helper_work(lane.dir) == []
    script = "Assets/Helper.cs"
    (Path(lane.dir) / script).write_text("class Helper {}")
    sidecar = script + ".meta"
    (Path(lane.dir) / sidecar).write_text("fileFormatVersion: 2\nguid: " + "a" * 32 + "\n")

    assert ul.pending_helper_work(lane.dir, editorless=True) == [script, sidecar]
    result = _apply(project, lane, commit_pending=True)
    assert result["result"] == "merged", result
    assert result["files"] == [script, sidecar]
    assert (Path(project) / script).read_text() == "class Helper {}"
    assert ul._git_out(project, "log", "--all", "--format=%h", "--", *names) == ""


@pytest.mark.parametrize("removed_later", [False, True])
def test_helper_commit_adding_provider_config_is_refused(project, removed_later):
    lane = ul.create_lane(project, "provider", editorless=True)
    _write(lane.dir, ".mcp.json")
    _run(lane.dir, "add", "-f", ".mcp.json")
    _run(lane.dir, "commit", "-qm", "Add provider file")
    if removed_later:
        _run(lane.dir, "rm", ".mcp.json")
        _run(lane.dir, "commit", "-qm", "Remove provider file")
    (Path(lane.dir) / "Assets/a.txt").write_text("uncommitted helper work")
    base = ul._git_out(project, "rev-parse", "HEAD")

    result = _apply(project, lane)
    assert result["kind"] == "provider_config", result
    assert result["files"] == [".mcp.json"]
    assert ".mcp.json" in result["message"]
    assert ul._git_out(project, "rev-parse", "HEAD") == base


@pytest.mark.parametrize("stage", [False, True])
def test_automatic_commit_refuses_tracked_provider_edit(project, stage):
    _write(project, "opencode.json")
    _run(project, "add", "opencode.json")
    _run(project, "commit", "-qm", "Track user provider configuration")
    lane = ul.create_lane(project, "provider", editorless=True)
    updated = Path(lane.dir) / "opencode.json"
    updated.write_text('{"example":"updated"}', encoding="utf-8")
    if stage:
        _run(lane.dir, "add", "opencode.json")
    (Path(lane.dir) / "Assets/a.txt").write_text("helper")
    base = ul._git_out(lane.dir, "rev-parse", "HEAD")

    assert set(ul.pending_helper_work(lane.dir, editorless=True)) == {"Assets/a.txt", "opencode.json"}
    result = _apply(project, lane, commit_pending=True)
    assert result["kind"] == "provider_config", result
    assert result["files"] == ["opencode.json"]
    assert "opencode.json" in result["message"]
    assert ul._git_out(lane.dir, "rev-parse", "HEAD") == base
    assert ul._git_out(lane.dir, "diff", "--cached", "--name-only") == ("opencode.json" if stage else "")

    _run(lane.dir, "commit", "-qam", "Helper edits user configuration and asset")
    result = _apply(project, lane)
    assert result["result"] == "merged", result
    assert (Path(project) / "opencode.json").read_text() == '{"example":"updated"}'


def test_pending_commit_does_not_capture_provider_file_below_replaced_path(project):
    _write(project, ".cursor")
    _run(project, "add", ".cursor")
    _run(project, "commit", "-qm", "Track path before replacement")
    lane = ul.create_lane(project, "provider", editorless=True)
    (Path(lane.dir) / ".cursor").unlink()
    _write(lane.dir, ".cursor/mcp.json")

    assert ul.pending_helper_work(lane.dir, editorless=True) == [".cursor"]
    result = _apply(project, lane, commit_pending=True)
    assert result["result"] == "merged", result
    assert result["files"] == [".cursor"]
    assert ul._git_out(project, "log", "--all", "--format=%h", "--", ".cursor/mcp.json") == ""


def test_staged_new_provider_config_is_reported_and_kept_out_of_pending_commit(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    _write(lane.dir, ".cursor/cli.json")
    _run(lane.dir, "add", "-f", ".cursor/cli.json")
    (Path(lane.dir) / "Assets/a.txt").write_text("helper")
    result = _apply(project, lane, commit_pending=True)
    assert result["kind"] == "provider_config", result
    assert result["files"] == [".cursor/cli.json"]
    assert ul._git_out(lane.dir, "diff", "--cached", "--name-only") == ".cursor/cli.json"


@pytest.mark.parametrize("location", ["OpenCode.json", "Sub/OpenCode.json", "Sub/.Cursor/MCP.json"])
def test_casefolded_provider_paths_are_ignored_and_blocked_in_history(project, location):
    lane = ul.create_lane(project, "provider", editorless=True)
    _write(lane.dir, location)
    _write(lane.dir, "Assets/a [1].txt")
    _write(lane.dir, "Assets/a 1.txt")
    assert ul.pending_helper_work(lane.dir, editorless=True) == ["Assets/a 1.txt", "Assets/a [1].txt"]
    _run(lane.dir, "add", "-f", "--", location)
    _run(lane.dir, "commit", "-qm", "Add local configuration")
    _run(lane.dir, "rm", "--", location)
    _run(lane.dir, "commit", "-qm", "Remove local configuration")
    result = _apply(project, lane, commit_pending=True)
    assert result.get("kind") == "provider_config" and result["files"] == [location], result


def test_pending_commit_uses_literal_paths_and_keeps_nested_provider_file_out(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    _write(lane.dir, "Sub/OpenCode.json")
    _write(lane.dir, "Assets/a [1].txt")
    _write(lane.dir, "Assets/a 1.txt")
    result = _apply(project, lane, commit_pending=True)
    assert result["result"] == "merged", result
    assert result["files"] == ["Assets/a 1.txt", "Assets/a [1].txt"]
    assert not (Path(project) / "Sub/OpenCode.json").exists()


def test_pending_commit_refuses_unexpected_staged_file(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    _write(lane.dir, "Assets/intended.txt")
    _write(lane.dir, "Assets/other.txt")
    _run(lane.dir, "add", "--", "Assets/other.txt")
    head = ul._git_out(lane.dir, "rev-parse", "HEAD")
    error = ul._commit_pending(lane, ["Assets/intended.txt"])
    assert error and "Assets/other.txt" in error
    assert ul._git_out(lane.dir, "rev-parse", "HEAD") == head


def test_history_allows_readding_base_tracked_provider_file(project):
    location = "opencode.json"
    _write(project, location)
    _run(project, "add", "--", location)
    _run(project, "commit", "-qm", "Track user provider configuration")
    lane = ul.create_lane(project, "provider", editorless=True)
    _run(lane.dir, "rm", "--", location)
    _run(lane.dir, "commit", "-qm", "Temporarily remove user configuration")
    _write(lane.dir, location)
    _write(lane.dir, "Assets/a.txt")
    _run(lane.dir, "add", "--", location, "Assets/a.txt")
    _run(lane.dir, "commit", "-qm", "Restore user configuration and edit asset")
    result = _apply(project, lane)
    assert result["result"] == "merged", result


@pytest.mark.parametrize("written,tracked", [("Assets/hook.txt", False), ("Sub/OpenCode.json", False),
                                             ("Sub/OpenCode.json", True)])
def test_pending_commit_runs_hook_against_lane_index(project, written, tracked):
    if tracked:
        _write(project, written)
        _run(project, "add", "--", written)
        _run(project, "commit", "-qm", "Track provider settings")
    lane = ul.create_lane(project, "provider", editorless=True)
    hook = Path(project, ".git", "hooks", "pre-commit")
    hook.write_bytes((
        f"#!/bin/sh\nmkdir -p {written.rpartition('/')[0]}\n"
        f"echo test > {written}\ngit add -- {written}\n"
    ).encode())
    hook.chmod(0o755)
    _write(lane.dir, "Assets/a.txt")
    states = []
    result = _apply(
        project, lane, commit_pending=True,
        before_remove=lambda: states.append(ul._git_out(lane.dir, "status", "--porcelain")),
    )
    if written.startswith("Assets/"):
        assert result["result"] == "merged" and not Path(lane.dir).exists(), result
        assert states == [""]
        assert (Path(project) / written).read_text().strip() == "test"
    else:
        assert result.get("kind") == "provider_config" and result["files"] == [written], result
        if tracked:
            assert (Path(project) / written).read_text() == '{"example":"fixture"}'
        else:
            assert not (Path(project) / written).exists()


def test_provider_history_supports_old_git_for_editor_lane(project, monkeypatch):
    import subprocess

    lane = ul.create_lane(project, "provider", editorless=True)
    lane.editorless = False
    _write(lane.dir, "Assets/a.txt")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    git = ul._git

    def old_git(cwd, *args, **kwargs):
        if "--diff-merges=first-parent" in args:
            return subprocess.CompletedProcess(args, 129, "", "unknown option")
        return git(cwd, *args, **kwargs)

    monkeypatch.setattr(ul, "_git", old_git)
    result = ul.merge_lane(project, lane)
    assert result["result"] == "merged", result


def test_pending_provider_response_has_specific_advice(project):
    from agentic.subagents import _merge_response

    name = "opencode.json"
    _write(project, name)
    _run(project, "add", "--", name)
    _run(project, "commit", "-qm", "Track user configuration")
    lane = ul.create_lane(project, "provider", editorless=True)
    (Path(lane.dir) / name).write_text("{}")
    result = _apply(project, lane)
    response = _merge_response(lane.name, None, result)["text"]
    assert name in response and "provider configuration" in response
    assert "commit_pending=true" not in response


def test_pending_commit_uses_literal_pathspec(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    literal = "Assets/a [1].txt"
    glob_match = "Assets/a 1.txt"
    _write(lane.dir, literal)
    _write(lane.dir, glob_match)
    assert ul._commit_pending(lane, [literal]) is None
    assert ul._git_out(lane.dir, "diff", "--name-only", "HEAD^", "HEAD") == literal
    assert ul.pending_helper_work(lane.dir, editorless=True) == [glob_match]


def test_incoming_merge_history_checks_provider_on_side_branch(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    base = ul._git_out(project, "rev-parse", "HEAD")
    name = "Sub/OpenCode.json"
    _write(lane.dir, "Assets/a.txt")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    first = ul._git_out(lane.dir, "rev-parse", "HEAD")
    tree = ul._git_out(lane.dir, "rev-parse", "HEAD^{tree}")
    _write(lane.dir, name)
    _run(lane.dir, "add", "--", name)
    side_tree = ul._git_out(lane.dir, "write-tree")
    added = ul._git_out(lane.dir, "commit-tree", side_tree, "-p", base, "-m", "Add provider file")
    side = ul._git_out(lane.dir, "commit-tree", tree, "-p", added, "-m", "Remove provider file")
    merged = ul._git_out(lane.dir, "commit-tree", tree, "-p", first, "-p", side, "-m", "Merge side")
    assert added and side and merged

    result = ul._provider_history_refusal(project, base, merged)
    assert result.get("kind") == "provider_config" and result["files"] == [name], result


def test_provider_file_introduced_only_by_merge_is_refused(project):
    lane = ul.create_lane(project, "provider", editorless=True)
    base = ul._git_out(project, "rev-parse", "HEAD")
    name = "Sub/OpenCode.json"
    _run(lane.dir, "branch", "side")
    _write(lane.dir, "Assets/a.txt")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    _run(lane.dir, "checkout", "-q", "side")
    _write(lane.dir, "Assets/side.txt")
    _run(lane.dir, "add", "--", "Assets/side.txt")
    _run(lane.dir, "commit", "-qm", "Add side asset")
    _run(lane.dir, "checkout", "-q", lane.branch)
    _run(lane.dir, "merge", "--no-ff", "--no-commit", "side")
    _write(lane.dir, name)
    _run(lane.dir, "add", "--", name)
    _run(lane.dir, "commit", "-qm", "Merge side and add provider file")
    for revision in ("HEAD^1", "HEAD^2"):
        assert ul._git_names(lane.dir, "ls-tree", "-r", "--name-only", revision, "--", name) == []
    assert ul._git_names(lane.dir, "ls-tree", "-r", "--name-only", "HEAD", "--", name) == [name]

    result = _apply(project, lane)

    assert result.get("kind") == "provider_config" and result["files"] == [name], result
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert not (Path(project) / name).exists()


@pytest.mark.parametrize("provider", [False, True])
def test_history_failure_refuses_only_listed_provider_path(project, monkeypatch, provider):
    lane = ul.create_lane(project, "provider", editorless=True)
    name = "Sub/OpenCode.json" if provider else "Assets/a.txt"
    _write(lane.dir, name)
    _run(lane.dir, "add", "--", name)
    _run(lane.dir, "commit", "-qm", "Add incoming file")
    names = ul._git_names

    def unsupported(cwd, command, *args):
        if command == "log" and "--diff-filter=A" in args:
            return None
        return names(cwd, command, *args)

    monkeypatch.setattr(ul, "_git_names", unsupported)
    result = _apply(project, lane)
    if provider:
        assert result.get("kind") == "provider_config" and result["files"] == [name], result
    else:
        assert result["result"] == "merged", result


def test_unreadable_history_refuses_the_merge(project, monkeypatch):
    lane = ul.create_lane(project, "unreadable", editorless=True)
    _write(lane.dir, "Assets/a.txt")
    _run(lane.dir, "add", "--", "Assets/a.txt")
    _run(lane.dir, "commit", "-qm", "Add incoming file")
    names = ul._git_names
    monkeypatch.setattr(ul, "_git_names",
                        lambda cwd, command, *args: None if command == "log" else names(cwd, command, *args))

    result = _apply(project, lane)
    assert result["result"] == "refused" and result.get("kind") == "provider_config", result
