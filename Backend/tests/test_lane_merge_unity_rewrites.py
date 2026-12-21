"""Package lock rewrites during editorless apply in real Git repositories."""
import os
from pathlib import Path

import pytest

import unity_lanes as ul
from tests.test_unity_lanes import _run, project  # noqa: F401

LOCK = "Packages/packages-lock.json"
ORIGINAL = b'{"dependencies":{"a":{"version":"1","requires":["x","y"]},"b":{"version":"1"}}}\n'
REORDERED = b'{ "dependencies" : { "b": {"version":"1"}, "a": {"requires":["x","y"],"version":"1"} } }\r\n'
PROPOSED = ORIGINAL.replace(b'"version":"1"', b'"version":"2"', 1)
REORDERED_PROPOSAL = REORDERED.replace(b'"version":"1"} } }', b'"version":"2"} } }')


@pytest.fixture
def setup(project):
    root = Path(project)
    lock = root / LOCK
    lock.write_bytes(ORIGINAL)
    _run(root, "add", "--", LOCK)
    _run(root, "commit", "-qm", "Track package lock")
    lane = ul.create_lane(project, "rewrite", editorless=True)
    (Path(lane.dir) / "Assets/a.txt").write_text("helper")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    return root, lock, lane


def _apply(root, lane, refresh=lambda: {"verdict": "clean"}):
    return ul.merge_lane(str(root), lane, operation_id="rewrite", refresh=refresh)


def _change_proposed_lock(lane):
    (Path(lane.dir) / LOCK).write_bytes(PROPOSED)
    _run(lane.dir, "commit", "-qam", "Update package lock")


@pytest.mark.parametrize("when", ["before", "refresh", "final_check", "publication"])
def test_reordered_lock_stays_in_worktree_after_merge(setup, monkeypatch, when):
    root, lock, lane = setup
    if when == "before":
        lock.write_bytes(REORDERED)
    if when in {"final_check", "publication"}:
        git = ul._git
        boundary = "commit-tree" if when == "final_check" else "update-ref"
        rewrites = []

        def rewrite_at_boundary(project, command, *args, **kwargs):
            if project == str(root) and command == boundary:
                lock.write_bytes(REORDERED)
                rewrites.append(command)
            return git(project, command, *args, **kwargs)

        monkeypatch.setattr(ul, "_git", rewrite_at_boundary)

    def refresh():
        if when == "refresh":
            lock.write_bytes(REORDERED)
        return {"verdict": "clean"}

    result = _apply(root, lane, refresh)
    assert result["result"] == "merged", result
    assert result["files"] == ["Assets/a.txt"]
    if when in {"final_check", "publication"}:
        assert rewrites == [boundary]
    assert lock.read_bytes() == REORDERED
    assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""
    assert ul._git_out(str(root), "status", "--porcelain", "--", LOCK) == f"M {LOCK}"


@pytest.mark.parametrize("rewrite_at", ["before", "refresh"])
@pytest.mark.parametrize("verdict", ["clean", "errors"])
def test_changed_lock_uses_proposed_blob_but_keeps_unity_bytes(setup, rewrite_at, verdict):
    root, lock, lane = setup
    _change_proposed_lock(lane)
    if rewrite_at == "before":
        lock.write_bytes(REORDERED_PROPOSAL)

    original_checkout = []

    def refresh():
        if rewrite_at == "refresh" and not original_checkout:
            original_checkout.append(lock.read_bytes())
            lock.write_bytes(REORDERED_PROPOSAL)
        return {"verdict": verdict}

    result = _apply(root, lane, refresh)
    assert result["result"] == ("merged" if verdict == "clean" else "refused"), result
    if verdict == "errors":
        assert result["kind"] == "apply_failed", result
    if rewrite_at == "refresh":
        assert [data.replace(b"\r\n", b"\n") for data in original_checkout] == [PROPOSED]
    blob = ul._git(str(root), "cat-file", "blob", f"HEAD:{LOCK}", binary=True)
    assert blob.stdout == (PROPOSED if verdict == "clean" else ORIGINAL)
    assert lock.read_bytes() == REORDERED_PROPOSAL
    assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""
    assert not Path(ul._apply_marker(str(root))).exists()


def test_unchanged_lock_bytes_survive_failed_refresh(setup):
    root, lock, lane = setup
    attempts = []

    def refresh():
        if not attempts:
            lock.write_bytes(REORDERED)
        attempts.append(True)
        return {"verdict": "errors"}

    result = _apply(root, lane, refresh)
    assert result["kind"] == "apply_failed", result
    assert len(attempts) == 2
    assert lock.read_bytes() == REORDERED
    assert (root / "Assets/a.txt").read_text() == "x"
    assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("change", ["version", "array", "invalid", "missing", "staged", "link_with_proposal"])
def test_only_equivalent_unstaged_regular_lock_is_accepted(setup, change):
    root, lock, lane = setup
    base = ul._git_out(str(root), "rev-parse", "HEAD")
    contents = {
        "version": PROPOSED, "array": ORIGINAL.replace(b'["x","y"]', b'["y","x"]'),
        "invalid": b'not json', "staged": REORDERED,
    }

    refreshes = []

    def refresh():
        if refreshes:
            return {"verdict": "clean"}
        refreshes.append(True)
        if change in contents:
            lock.write_bytes(contents[change])
        elif lock.exists():
            lock.unlink()
            if change == "link_with_proposal":
                other = root / "equivalent.json"
                other.write_bytes(REORDERED)
                lock.symlink_to(other)
        if change == "staged":
            _run(root, "add", "--", LOCK)
        return {"verdict": "clean"}

    if change == "link_with_proposal":
        try:
            (root / "test-symlink").symlink_to(root / "missing-target")
        except (OSError, NotImplementedError):
            pytest.skip("File symlinks are unavailable")
        (root / "test-symlink").unlink()
        _run(root, "config", "core.symlinks", "true")
        _change_proposed_lock(lane)
    result = _apply(root, lane, refresh)
    assert result["kind"] == "interrupted", result
    assert result["message"].startswith("Main differs from the proposed Unity inputs.")
    expected = "staged" if change == "staged" else "changed"
    assert f'"{LOCK}" ({expected})' in result["message"]
    assert ul._git_out(str(root), "rev-parse", "HEAD") == base
    if change in contents:
        assert lock.read_bytes() == contents[change]
    elif change == "missing":
        assert not os.path.lexists(lock)
    else:
        assert lock.is_symlink()
        assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""
        assert (root / "Assets/a.txt").read_text() == "x"


def test_refusal_reports_path_kinds_and_caps_path_count(setup):
    root, lock, lane = setup
    other = root / "ProjectSettings/ProjectVersion.txt"

    def refresh():
        lock.write_bytes(PROPOSED)
        other.write_text("user-edit")
        _run(root, "add", "--", "ProjectSettings/ProjectVersion.txt")
        for n in range(11):
            (root / f"ProjectSettings/{n:02}.asset").write_text("private input")
        return {"verdict": "clean"}

    result = _apply(root, lane, refresh)
    assert result["kind"] == "interrupted", result
    assert len(result["files"]) == 10
    assert f'"{LOCK}" (changed)' in result["message"]
    assert '"ProjectSettings/00.asset" (untracked)' in result["message"]
    assert '"ProjectSettings/09.asset"' not in result["message"]
    assert "and 3 more" in result["message"]
    assert "private input" not in result["message"]

    # Staging alone is also reported before a subsequent checkout.
    def unexpected_refresh():
        pytest.fail("Checkout continued despite staging")

    result = _apply(root, lane, unexpected_refresh)
    assert '"ProjectSettings/ProjectVersion.txt" (staged)' in result["message"]


@pytest.mark.parametrize("verdict", ["clean", "errors"])
@pytest.mark.parametrize("delete", [False, True])
def test_lane_lock_change_over_reordered_base(setup, verdict, delete):
    root, lock, lane = setup
    if delete:
        _run(lane.dir, "rm", "--", LOCK)
        _run(lane.dir, "commit", "-qm", "Remove lock")
    else:
        _change_proposed_lock(lane)
    lock.write_bytes(REORDERED)
    checked = []

    def refresh():
        if not checked:
            checked.append(True)
            assert lock.exists() is not delete
            if not delete:
                assert lock.read_bytes().replace(b"\r\n", b"\n") == PROPOSED
                lock.write_bytes(REORDERED_PROPOSAL)
        return {"verdict": verdict}

    result = _apply(root, lane, refresh)
    assert checked and result["result"] == ("merged" if verdict == "clean" else "refused"), result
    if verdict == "errors":
        assert lock.read_bytes() == REORDERED
    elif not delete:
        assert lock.read_bytes() == REORDERED_PROPOSAL
    else:
        assert not lock.exists()
    assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""


def test_reordered_lock_at_git_tracked_spelling(project):
    root = Path(project)
    lower = "packages/packages-lock.json"
    lock = root / lower
    intermediate = root / "packages-case-change"
    (root / "Packages").rename(intermediate)
    intermediate.rename(lock.parent)
    lock.write_bytes(ORIGINAL)
    _run(root, "config", "core.ignorecase", "false")
    _run(root, "rm", "--cached", "--", "Packages/manifest.json")
    _run(root, "add", "--", lower, "packages/manifest.json")
    _run(root, "commit", "-qm", "Track lowercase lock")
    assert ul._git_out(str(root), "ls-files", "--", "Packages", "packages").splitlines() == [
        "packages/manifest.json", lower,
    ]
    _run(root, "config", "core.ignorecase", "true")
    lane = ul.create_lane(project, "rewrite", editorless=True)
    (Path(lane.dir) / "Assets/a.txt").write_text("helper")
    _run(lane.dir, "add", "--", "Assets/a.txt")
    _run(lane.dir, "commit", "-qm", "Edit asset")
    lock.write_bytes(REORDERED)
    result = _apply(root, lane)
    assert result["result"] == "merged", result
    assert lock.read_bytes() == REORDERED


def test_numeric_literal_edit_is_not_a_reorder(setup):
    root, lock, lane = setup
    lock.write_bytes(b'{"depth": 1}')
    _run(root, "add", "--", LOCK)
    _run(root, "commit", "-qm", "Track numeric lock value")
    lock.write_bytes(b'{"depth": 1.0}')
    assert not ul._lock_matches_tree(str(root), "HEAD")


@pytest.mark.parametrize("replacement", [None, b"{\"user\": \"save\"}"])
def test_rollback_keeps_a_concurrent_package_lock_edit(setup, replacement):
    root, lock, lane = setup
    _change_proposed_lock(lane)
    lock.write_bytes(REORDERED)
    attempts = []

    def refresh():
        if not attempts:
            if replacement is None:
                lock.unlink()
            else:
                lock.write_bytes(replacement)
        attempts.append(True)
        return {"verdict": "errors"}

    result = _apply(root, lane, refresh)
    assert result.get("kind") == "interrupted" and LOCK in result["message"], result
    assert (lock.read_bytes() if lock.exists() else None) == replacement
    assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""
