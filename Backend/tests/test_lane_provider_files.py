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
