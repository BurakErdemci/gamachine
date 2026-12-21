"""Gamachine's embedded package can be present only in the main worktree."""
import json
import os
from pathlib import Path

import pytest

from tests.test_unity_compile_check import _make_lane_pair, _ok_runner, _patch_fake_hub
from tests.test_unity_lanes import _run, project  # noqa: F401

import unity_compile_check as ucc
import unity_lanes as ul
from package_lock import MCP_PACKAGE_NAME, PACKAGE_LOCK, package_locks_equal


FIXTURES = Path(__file__).parent / "fixtures" / "package_locks"
COMMITTED = (FIXTURES / "lock-committed.json").read_bytes()
INSTALLED = (FIXTURES / "lock-with-gamachine.json").read_bytes()
NEWTONSOFT = "com.unity.nuget.newtonsoft-json"
INPUT_SYSTEM = "com.unity.inputsystem"


def _lock_bytes(lock):
    return json.dumps(lock, indent=2).encode() + b"\n"


def test_real_locks_match_in_both_directions():
    assert package_locks_equal(COMMITTED, INSTALLED)
    assert package_locks_equal(INSTALLED, COMMITTED)


@pytest.mark.parametrize("change", ["add", "remove", "version", "registry", "git"])
def test_user_package_changes_count(change):
    lock = json.loads(INSTALLED)
    entries = lock["dependencies"]
    if change == "add":
        entries["com.example.user"] = entries[INPUT_SYSTEM].copy()
    elif change == "remove":
        del entries[INPUT_SYSTEM]
    elif change == "version":
        entries[INPUT_SYSTEM]["version"] = "2.0.0"
    else:
        entries[MCP_PACKAGE_NAME]["source"] = change
    changed = _lock_bytes(lock)
    assert not package_locks_equal(COMMITTED, changed)
    assert not package_locks_equal(changed, COMMITTED)


@pytest.mark.parametrize("required_by", ["manifest", "package"])
def test_shared_dependency_survives_and_only_its_depth_can_differ(required_by):
    before = json.loads(COMMITTED)
    after = json.loads(INSTALLED)
    for lock in (before, after):
        entries = lock["dependencies"]
        entries[NEWTONSOFT] = after["dependencies"][NEWTONSOFT].copy()
        if required_by == "manifest":
            entries[NEWTONSOFT]["depth"] = 0
        else:
            entries[INPUT_SYSTEM]["dependencies"][NEWTONSOFT] = "3.2.1"
    if required_by == "package":
        before["dependencies"][NEWTONSOFT]["depth"] = 2

    unchanged = _lock_bytes(after)
    assert not package_locks_equal(COMMITTED, unchanged)
    assert package_locks_equal(_lock_bytes(before), unchanged)
    assert package_locks_equal(unchanged, _lock_bytes(before))
    for key, value in (("version", "4.0.0"), ("source", "git"),
                       ("url", "other-registry"), ("hash", "different")):
        changed = json.loads(unchanged)
        changed["dependencies"][NEWTONSOFT][key] = value
        assert not package_locks_equal(_lock_bytes(before), _lock_bytes(changed))


def test_only_unreferenced_packages_in_the_mcp_closure_are_removed():
    after = json.loads(INSTALLED)
    entries = after["dependencies"]
    transitive = "com.example.transitive"
    entries[NEWTONSOFT]["dependencies"][transitive] = "1.0.0"
    entries[transitive] = {"version": "1.0.0", "depth": 2, "source": "registry", "dependencies": {}}
    assert package_locks_equal(COMMITTED, _lock_bytes(after))

    entries["com.example.unrelated"] = entries[transitive].copy()
    assert not package_locks_equal(COMMITTED, _lock_bytes(after))


@pytest.mark.parametrize("malformation", ["no-depth", "no-dependencies", "no-entry-object", "float-depth"])
def test_surprising_shapes_use_strict_comparison(malformation):
    lock = json.loads(INSTALLED)
    entries = lock["dependencies"]
    if malformation == "no-depth":
        del entries[NEWTONSOFT]["depth"]
    elif malformation == "no-dependencies":
        del entries[MCP_PACKAGE_NAME]["dependencies"]
    elif malformation == "no-entry-object":
        entries[NEWTONSOFT] = "3.2.1"
    else:
        entries[NEWTONSOFT]["depth"] = 1.0
    malformed = _lock_bytes(lock)
    assert not package_locks_equal(COMMITTED, malformed)
    assert not package_locks_equal(malformed, COMMITTED)
    assert package_locks_equal(malformed, json.dumps(lock, sort_keys=True).encode())


def _commit_lock(root, content):
    (Path(root) / PACKAGE_LOCK).write_bytes(content)
    _run(root, "add", "--", PACKAGE_LOCK)
    _run(root, "commit", "-qm", "Track package lock")


def _head_lock(root):
    blob = ul._git(root, "cat-file", "blob", f"HEAD:{PACKAGE_LOCK}", binary=True)
    assert blob.returncode == 0, blob.stderr
    return blob.stdout


def _assert_lock_unstaged(root):
    assert ul._git_out(root, "diff", "--cached", "--name-only") == ""
    assert ul._git_out(root, "diff", "--name-only") == PACKAGE_LOCK


def test_real_git_merge_leaves_the_footprint_uncommitted(project):
    _commit_lock(project, COMMITTED)
    committed_blob = _head_lock(project)
    lane = ul.create_lane(project, "own-package", editorless=True)
    (Path(lane.dir) / "Assets/a.txt").write_text("helper", encoding="utf-8")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    lock = Path(project) / PACKAGE_LOCK
    lock.write_bytes(INSTALLED)

    result = ul.merge_lane(project, lane, operation_id="own-package", refresh=lambda: {"verdict": "clean"})

    assert result["result"] == "merged", result
    assert lock.read_bytes() == INSTALLED
    assert _head_lock(project) == committed_blob
    _assert_lock_unstaged(project)


@pytest.mark.parametrize("verdict", ["clean", "errors"])
@pytest.mark.parametrize("mcp_committed_on_main", [False, True])
def test_lane_lock_change_survives_unity_rewrite_or_restores_exact_bytes(project, verdict, mcp_committed_on_main):
    _commit_lock(project, INSTALLED if mcp_committed_on_main else COMMITTED)
    baseline = _head_lock(project)
    lane = ul.create_lane(project, "own-package", editorless=True)
    proposed = COMMITTED.replace(b'"1.13.1"', b'"1.13.2"')
    _commit_lock(lane.dir, proposed)
    lane_blob = _head_lock(lane.dir)
    rewritten = INSTALLED.replace(b'"1.13.1"', b'"1.13.2"')
    lock = Path(project) / PACKAGE_LOCK
    if not mcp_committed_on_main:
        lock.write_bytes(INSTALLED)
    original_bytes = lock.read_bytes()
    initial_checkout = []

    def refresh():
        if not initial_checkout:
            initial_checkout.append(lock.read_bytes().replace(b"\r\n", b"\n"))
            lock.write_bytes(rewritten)
        return {"verdict": verdict}

    result = ul.merge_lane(project, lane, operation_id="own-package", refresh=refresh)

    assert initial_checkout == [lane_blob.replace(b"\r\n", b"\n")]
    if verdict == "clean":
        assert result["result"] == "merged", result
        assert _head_lock(project) == lane_blob
        assert lock.read_bytes() == rewritten
        _assert_lock_unstaged(project)
    else:
        assert result["kind"] == "apply_failed", result
        assert _head_lock(project) == baseline
        assert lock.read_bytes() == original_bytes
        assert ul._git_out(project, "diff", "--cached", "--name-only") == ""


def test_compile_check_reuses_bee_with_the_bridge_only_in_reference(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    (lane / PACKAGE_LOCK).write_bytes(COMMITTED)
    ref_lock = ref / PACKAGE_LOCK
    ref_lock.write_bytes(COMMITTED)
    _run(ref, "init", "-q")
    _run(ref, "add", "--", PACKAGE_LOCK)
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2023-01-01T00:00:00+00:00")
    _run(ref, "commit", "-qm", "Track package lock")
    ref_lock.write_bytes(INSTALLED)
    rel = f"Packages/{MCP_PACKAGE_NAME}"
    package = ref / rel
    package.mkdir()
    (package / "package.json").write_text(json.dumps({"name": MCP_PACKAGE_NAME}), encoding="utf-8")
    (package / "Bridge.cs").write_text("class Bridge {}", encoding="utf-8")

    for dag in (ref / "Library/Bee/artifacts").iterdir():
        assembly = "MCPForUnity.Runtime"
        target = dag / f"{assembly}.ref.dll"
        target.write_bytes(b"compiled bridge")
        (dag / f"{assembly}.rsp").write_text(f'"{rel}/Bridge.cs"\n', encoding="utf-8")
        with (dag / "Assembly-CSharp.rsp").open("a", encoding="utf-8") as stream:
            stream.write(f'-r:"{target.relative_to(ref).as_posix()}"\n')

    for path in ref.rglob("*"):
        if path.is_file() and ".git" not in path.relative_to(ref).parts:
            stamp = (1.72e9 if path == ref_lock or path.parent == package else
                     1.71e9 if path.suffix == ".rsp" else 1.70e9)
            os.utime(path, (stamp, stamp))

    calls = []
    result = ucc.compile_check(str(lane), runner=_ok_runner(calls))
    assert result.verdict == "no_errors_found", result.format_text()
    assert result.targets_checked == ["editor", "player"]
    assert {assembly for _, assembly, _ in calls} == {"Assembly-CSharp", "Assembly-CSharp-Editor"}
    assert all("MCPForUnity.Runtime.ref.dll" in rsp for _, name, rsp in calls if name == "Assembly-CSharp")

    other = ref / (rel + ".user")
    other.mkdir()
    (other / "package.json").write_text("{}", encoding="utf-8")
    refused = ucc.compile_check(str(lane), runner=_ok_runner())
    assert refused.verdict == "unity_needed"
    assert f"{rel}.user/package.json" in refused.reason
