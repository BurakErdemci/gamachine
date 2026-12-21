"""Editorless lane verification with unrelated local changes on main."""
import subprocess
import sys
from pathlib import Path

import pytest

import unity_lanes as ul
from agentic.subagents import _merge_response
from tests.test_unity_lanes import _run, project  # noqa: F401


ASSET = "Assets/Mine.cs"
META = ASSET + ".meta"
TRACKED = "Assets/settings.asset"
LOCAL_BYTES = b"class Mine {}\r\n"
META_BYTES = b"fileFormatVersion: 2\nguid: " + b"a" * 32 + b"\n"


@pytest.fixture
def lane_with_settings(project):
    root = Path(project)
    (root / TRACKED).write_bytes(b"base settings\n")
    _run(root, "add", "--", TRACKED)
    _run(root, "commit", "-qm", "Track settings")
    lane = ul.create_lane(project, "baseline", editorless=True)
    (Path(lane.dir) / "Assets/a.txt").write_text("helper", encoding="utf-8")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    return lane


def _apply(project, lane, refresh=lambda: {"verdict": "clean"}):
    return ul.merge_lane(project, lane, operation_id="baseline", refresh=refresh)


@pytest.mark.parametrize("verdict", ["clean", "errors"])
def test_existing_local_inputs_survive_apply(project, lane_with_settings, verdict):
    root = Path(project)
    originals = {ASSET: LOCAL_BYTES, META: META_BYTES, TRACKED: b"local settings\r\n"}
    for path, data in originals.items():
        (root / path).write_bytes(data)
    base = ul._git_out(project, "rev-parse", "HEAD")

    result = _apply(project, lane_with_settings, lambda: {"verdict": verdict})

    if verdict == "clean":
        assert result["result"] == "merged", result
        assert result["local_changes"] == {"paths": sorted(originals), "remaining": 0}
        assert ul._git_out(project, "diff", "--name-only", base, "HEAD") == "Assets/a.txt"
        assert (root / "Assets/a.txt").read_text(encoding="utf-8") == "helper"
        response = _merge_response(lane_with_settings.name, {"operation_id": "baseline"}, result)
        assert ul.local_changes_note(result["local_changes"]) in response["text"]
    else:
        assert result.get("kind") == "apply_failed", result
        assert ul._git_out(project, "rev-parse", "HEAD") == base
        assert (root / "Assets/a.txt").read_text(encoding="utf-8") == "x"
    assert all(path in result["message"] for path in originals)
    assert "were not committed" in result["message"]
    assert {path: (root / path).read_bytes() for path in originals} == originals
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""
    assert ul._git_names(project, "diff", "--name-only") == [TRACKED]
    assert ul._git_names(project, "ls-files", "--others", "--exclude-standard") == [ASSET, META]


@pytest.mark.parametrize("action", ["edit", "stage", "delete", "restore"])
def test_baseline_changes_during_refresh_are_refused(project, lane_with_settings, action):
    root = Path(project)
    path = TRACKED if action == "restore" else ASSET
    local = root / path
    local.write_bytes(LOCAL_BYTES)
    base = ul._git_out(project, "rev-parse", "HEAD")
    calls = []

    def refresh():
        calls.append(True)
        if len(calls) == 1:
            if action == "edit":
                local.write_bytes(b"class Later {}\r\n")
            elif action == "stage":
                _run(root, "add", "--", path)
            elif action == "delete":
                local.unlink()
            else:
                local.write_bytes(b"base settings\n")
        return {"verdict": "clean"}

    result = _apply(project, lane_with_settings, refresh)

    assert result.get("kind") == "interrupted", result
    assert result["files"] == [path]
    label = {"edit": "untracked", "stage": "staged", "delete": "changed", "restore": "changed"}[action]
    assert f'"{path}" ({label})' in result["message"]
    assert len(calls) == 2
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert (root / "Assets/a.txt").read_text(encoding="utf-8") == "x"
    if action == "delete":
        assert not local.exists()
    else:
        expected = {"edit": b"class Later {}\r\n", "stage": LOCAL_BYTES, "restore": b"base settings\n"}
        assert local.read_bytes() == expected[action]
    assert ul._git_names(project, "diff", "--cached", "--name-only") == ([path] if action == "stage" else [])


@pytest.mark.parametrize("verdict", ["clean", "errors"])
def test_unity_sidecars_for_local_asset_and_folder_stay_untracked(project, lane_with_settings, verdict):
    root = Path(project)
    folder = "Assets/Local"
    local = folder + "/Mine.cs"
    (root / folder).mkdir()
    (root / local).write_bytes(LOCAL_BYTES)
    metas = {local + ".meta": META_BYTES, folder + ".meta": META_BYTES + b"folderAsset: yes\n"}

    def refresh():
        for name, data in metas.items():
            if not (root / name).exists():
                (root / name).write_bytes(data)
        return {"verdict": verdict}

    result = _apply(project, lane_with_settings, refresh)

    assert result["result"] == ("merged" if verdict == "clean" else "refused"), result
    if verdict == "clean":
        assert result["local_changes"] == {"paths": [local], "remaining": 0}
        assert result["files"] == ["Assets/a.txt"]
    else:
        assert result.get("kind") == "apply_failed", result
    assert (root / local).read_bytes() == LOCAL_BYTES
    assert {name: (root / name).read_bytes() for name in metas} == metas
    assert ul._git_names(project, "ls-files", "--others", "--exclude-standard") == sorted([local, *metas])
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""


def test_edited_local_sidecar_stays_after_rollback(project, lane_with_settings, monkeypatch):
    root = Path(project)
    (root / ASSET).write_bytes(LOCAL_BYTES)
    meta = root / META
    edited = META_BYTES + b"MonoImporter:\n  executionOrder: 5\n"
    git = ul._git

    def edit_after_verification(directory, *args, **kwargs):
        if directory == project and args[0] == "commit-tree":
            meta.write_bytes(edited)
        return git(directory, *args, **kwargs)

    def refresh():
        if not meta.exists():
            meta.write_bytes(META_BYTES)
        return {"verdict": "clean"}

    monkeypatch.setattr(ul, "_git", edit_after_verification)
    result = _apply(project, lane_with_settings, refresh)

    assert result.get("kind") == "interrupted", result
    assert result["files"] == [META]
    assert meta.read_bytes() == edited
    assert (root / ASSET).read_bytes() == LOCAL_BYTES


def test_baseline_tracked_deletion_stays_deleted(project, lane_with_settings):
    local = Path(project) / TRACKED
    local.unlink()

    result = _apply(project, lane_with_settings)

    assert result["result"] == "merged", result
    assert result["local_changes"] == {"paths": [TRACKED], "remaining": 0}
    assert not local.exists()
    assert ul._git_names(project, "diff", "--name-only") == [TRACKED]
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("junction", [False, True])
def test_baseline_link_does_not_read_target(project, lane_with_settings, tmp_path, junction):
    root = Path(project)
    if junction and sys.platform != "win32":
        pytest.skip("junctions require Windows")
    target = tmp_path / "target"
    target.mkdir()
    (target / "child.txt").write_bytes(b"outside the project")
    link = root / "Assets/link"
    if junction:
        command = ["cmd", "/c", "mklink", "/J", str(link), str(target)]
        if subprocess.run(command, capture_output=True).returncode:
            pytest.skip("junctions are unavailable")
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlinks are unavailable: {exc}")

    destination = link.readlink()
    assert Path(str(destination).removeprefix("\\\\?\\")) == target

    def refresh():
        (target / "child.txt").write_bytes(b"target edited independently")
        return {"verdict": "clean"}

    result = _apply(project, lane_with_settings, refresh)

    assert result["result"] == "merged", result
    assert result["local_changes"] == {"paths": ["Assets/link"], "remaining": 0}
    assert link.readlink() == destination
    assert (target / "child.txt").read_bytes() == b"target edited independently"


def test_local_paths_are_sorted_and_bounded(project, lane_with_settings):
    paths = [f"Assets/item-{i:02}.txt" for i in range(12)]
    for path in reversed(paths):
        (Path(project) / path).touch()

    result = _apply(project, lane_with_settings)

    assert result["result"] == "merged", result
    assert result["local_changes"] == {"paths": paths[:10], "remaining": 2}
    assert "and 2 more." in result["message"]
    assert paths[-1] not in result["message"]


def test_clean_main_keeps_original_result(project, lane_with_settings):
    result = _apply(project, lane_with_settings)

    assert result == {
        "result": "merged", "files": ["Assets/a.txt"],
        "message": "'baseline' \u015feridi birle\u015ftirildi ve kald\u0131r\u0131ld\u0131 (1 dosya).",
        "operation_id": "baseline", "unity": {"verdict": "clean"},
    }


def test_editor_lane_discards_lowercase_tracked_package_lock_resave(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _: None)
    root = Path(project)
    _run(root, "mv", "Packages", "packages-moved")
    _run(root, "mv", "packages-moved", "packages")
    lock = "packages/packages-lock.json"
    (root / lock).write_bytes(b'{"dependencies":{}}')
    _run(root, "add", "--", lock)
    _run(root, "commit", "-qm", "Track lowercase packages folder and lock")
    _run(root, "config", "core.ignorecase", "true")
    lane = ul.create_lane(project, "lowercase")
    assert ul._tracked_lock_path(lane.dir) == lock
    (Path(lane.dir) / "Assets/a.txt").write_text("helper", encoding="utf-8")
    _run(lane.dir, "commit", "-qam", "Edit asset")
    (Path(lane.dir) / lock).write_bytes(b'{ "dependencies": {} }')

    result = ul.merge_lane(project, lane)

    assert result["result"] == "merged", result
    assert result["files"] == ["Assets/a.txt"]
    assert (root / lock).read_bytes() == b'{"dependencies":{}}'
