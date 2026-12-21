"""Provider ignore entries in real repositories and linked lane worktrees."""

import subprocess

import pytest

import unity_lanes
from git_exclude import append_git_excludes
from providers.agy_provider import AgyProvider, STEP_GATE_HOOKS_FILE
from providers.workspace_config import BLOCK_BEGIN, ensure_gitignored


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    project = tmp_path / "Project"
    project.mkdir()
    _git(project, "init", "-q")
    (project / ".gitignore").write_text("*.log\n", encoding="utf-8")
    _git(project, "add", ".gitignore")
    _git(
        project, "-c", "user.name=Lane Test", "-c", "user.email=lane@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "Add user ignore",
    )
    return project


@pytest.fixture
def lane(repo):
    worktree = repo / ".gamachine" / "lanes" / "helper"
    worktree.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", "--detach", str(worktree), "HEAD")
    return worktree


def test_provider_ignore_keeps_lane_clean_and_preserves_user_excludes(repo, lane):
    exclude = repo / ".git" / "info" / "exclude"
    user_content = b"# user excludes\r\n*.private"
    exclude.write_bytes(user_content)
    original_gitignore = (lane / ".gitignore").read_bytes()

    assert AgyProvider()._write_step_gate(str(lane), "balanced")

    assert (lane / STEP_GATE_HOOKS_FILE).is_file()
    assert (lane / ".gitignore").read_bytes() == original_gitignore
    assert _git(lane, "check-ignore", STEP_GATE_HOOKS_FILE) == STEP_GATE_HOOKS_FILE
    assert _git(lane, "status", "--porcelain", "--untracked-files=all") == ""
    assert unity_lanes.pending_helper_work(str(lane), editorless=True) == []
    first = exclude.read_bytes()
    assert first.startswith(user_content + b"\n")
    assert first.splitlines().count(f"/{STEP_GATE_HOOKS_FILE}".encode("utf-8")) == 1
    assert not (repo / ".git" / "worktrees" / lane.name / "info" / "exclude").exists()

    ensure_gitignored(str(lane), [STEP_GATE_HOOKS_FILE])

    assert exclude.read_bytes() == first


def test_helper_gitignore_edit_is_pending(lane):
    ensure_gitignored(str(lane), [STEP_GATE_HOOKS_FILE])
    with (lane / ".gitignore").open("a", encoding="utf-8") as output:
        output.write("helper-generated/\n")

    assert _git(lane, "status", "--porcelain") == "M .gitignore"
    assert unity_lanes.pending_helper_work(str(lane), editorless=True) == [".gitignore"]


def test_normal_workspace_still_updates_gitignore(repo):
    exclude = repo / ".git" / "info" / "exclude"
    original_exclude = exclude.read_bytes()
    ensure_gitignored(str(repo), [STEP_GATE_HOOKS_FILE])

    gitignore = (repo / ".gitignore").read_text(encoding="utf-8")
    assert BLOCK_BEGIN in gitignore
    assert STEP_GATE_HOOKS_FILE in gitignore.splitlines()
    assert "*.log" in gitignore.splitlines()
    assert _git(repo, "check-ignore", STEP_GATE_HOOKS_FILE) == STEP_GATE_HOOKS_FILE
    assert exclude.read_bytes() == original_exclude


def test_creates_missing_info_directory(repo, lane):
    info = repo / ".git" / "info"
    info.rename(info.with_name("info-before-test"))

    ensure_gitignored(str(lane), [STEP_GATE_HOOKS_FILE])

    assert (info / "exclude").is_file()
    assert _git(lane, "check-ignore", STEP_GATE_HOOKS_FILE) == STEP_GATE_HOOKS_FILE


def test_failed_exclude_write_leaves_gitignore_and_still_warns_for_tracked_file(repo, lane, caplog):
    exclude = repo / ".git" / "info" / "exclude"
    lock = exclude.with_suffix(".lock")
    lock.write_bytes(b"another writer")
    original_gitignore = (lane / ".gitignore").read_bytes()
    (lane / ".agents").mkdir()
    (lane / STEP_GATE_HOOKS_FILE).write_text("{}", encoding="utf-8")
    _git(lane, "add", "-f", STEP_GATE_HOOKS_FILE)

    ensure_gitignored(str(lane), [STEP_GATE_HOOKS_FILE])

    assert (lane / ".gitignore").read_bytes() == original_gitignore
    assert lock.read_bytes() == b"another writer"
    assert "Could not update" in caplog.text and "exclude" in caplog.text
    assert "ZATEN takip ediliyor" in caplog.text


def _replace_git_pointer(lane, other_lane):
    # Git for Windows creates a hidden file. Open it without create/truncate
    # flags, then truncate through the already open handle.
    with (lane / ".git").open("r+b") as pointer:
        pointer.write((other_lane / ".git").read_bytes())
        pointer.truncate()


def test_lane_pointer_to_another_repository_is_refused(repo, lane, tmp_path, caplog):
    other = tmp_path / "Other"
    _git(tmp_path, "init", "-q", str(other))
    _git(
        other, "-c", "user.name=Lane Test", "-c", "user.email=lane@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Initial commit",
    )
    other_lane = tmp_path / "OtherWorktree"
    _git(other, "worktree", "add", "--detach", str(other_lane), "HEAD")
    _replace_git_pointer(lane, other_lane)
    paths = [
        lane / ".gitignore", other / ".git" / "info" / "exclude", repo / ".git" / "info" / "exclude",
    ]
    originals = [path.read_bytes() for path in paths]

    ensure_gitignored(str(lane), [STEP_GATE_HOOKS_FILE])

    assert [path.read_bytes() for path in paths] == originals
    assert "outside the project's worktrees directory" in caplog.text


def test_lane_pointer_to_another_worktree_of_same_repository_is_refused(repo, lane, tmp_path, caplog):
    other_lane = tmp_path / "OtherWorktree"
    _git(repo, "worktree", "add", "--detach", str(other_lane), "HEAD")
    _replace_git_pointer(lane, other_lane)
    exclude = repo / ".git" / "info" / "exclude"
    original_exclude = exclude.read_bytes()
    original_ignore = (lane / ".gitignore").read_bytes()

    ensure_gitignored(str(lane), [STEP_GATE_HOOKS_FILE])

    assert exclude.read_bytes() == original_exclude
    assert (lane / ".gitignore").read_bytes() == original_ignore
    assert "back-pointer does not name this lane" in caplog.text


def test_existing_local_patterns_need_no_write_lock(repo):
    exclude = repo / ".git" / "info" / "exclude"
    existing = b"# user entry\n/.agents/hooks.json\n"
    exclude.write_bytes(existing)
    lock = exclude.with_suffix(".lock")
    lock.write_bytes(b"another writer")

    append_git_excludes(str(exclude), ["/.agents/hooks.json"])

    assert exclude.read_bytes() == existing
    assert lock.read_bytes() == b"another writer"


def test_reclaims_abandoned_exclude_lock(repo):
    import os
    import time

    exclude = repo / ".git" / "info" / "exclude"
    lock = exclude.with_suffix(".lock")
    lock.write_bytes(b"old writer")
    old = time.time() - 61
    os.utime(lock, (old, old))
    append_git_excludes(str(exclude), ["/.mcp.json"])
    assert b"/.mcp.json" in exclude.read_bytes()
    assert not lock.exists()


def test_waits_for_live_exclude_writer(repo, monkeypatch):
    import git_exclude

    exclude = repo / ".git" / "info" / "exclude"
    lock = exclude.with_suffix(".lock")
    lock.write_bytes(b"/from-other-writer\n")
    waited = []

    def finish_writer(delay):
        waited.append(delay)
        lock.replace(exclude)

    monkeypatch.setattr(git_exclude.time, "sleep", finish_writer)
    append_git_excludes(str(exclude), ["/from-this-writer"])
    assert waited and exclude.read_bytes().startswith(b"/from-other-writer\n")
    assert b"/from-this-writer" in exclude.read_bytes()


def test_install_even_when_excludes_are_unwritable(repo, monkeypatch, caplog):
    from tests.test_unity_out_of_git import project_at
    from unity_ai_mcp import unity_mcp_manager as module

    project = project_at(repo / "Unity")
    package = module.UnityMCPManager()
    monkeypatch.setattr(package, "_ensure_writable_resources", lambda: None)
    monkeypatch.setattr(package, "_ensure_package_copy", lambda workspace: None)

    def unwritable(*args):
        raise OSError("exclude is read-only")

    monkeypatch.setattr(module, "append_git_excludes", unwritable)
    assert package.install_package(str(project), write_autoconnect=False), package.last_install_error
    assert "exclude is read-only" in caplog.text
