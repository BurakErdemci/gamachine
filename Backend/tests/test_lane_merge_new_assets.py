"""Exercise the provisional checkout and the real two-parent merge with fake Unity."""
from pathlib import Path

import pytest

import unity_lanes as ul
from tests.test_unity_lanes import _run, project  # noqa: F401


SCRIPT = "Assets/New/Foo.cs"
META = SCRIPT + ".meta"
FOLDER = "Assets/New.meta"
GUID = "fileFormatVersion: 2\nguid: " + "a" * 32 + "\n"


def new_lane(project, *, with_meta=False, editorless=True):
    rec = ul.create_lane(project, "assets", editorless=editorless)
    script = Path(rec.dir, SCRIPT)
    script.parent.mkdir()
    script.write_text("class Foo {}")
    if with_meta:
        Path(rec.dir, META).write_text(GUID)
    _run(rec.dir, "add", "Assets")
    _run(rec.dir, "commit", "-qm", "Add Foo")
    return rec


@pytest.mark.parametrize("with_meta", [True, False])
def test_refresh_includes_only_new_asset_and_folder_metadata(project, with_meta):
    rec = new_lane(project, with_meta=with_meta)
    root = Path(project)
    head = ul._git_out(rec.dir, "rev-parse", "HEAD")

    def refresh():
        if (root / SCRIPT).exists():
            if not with_meta:
                (root / META).write_text(GUID)
            (root / FOLDER).write_text(GUID.replace("a" * 32, "b" * 32) + "folderAsset: yes\n")
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, refresh=refresh, operation_id="import")
    assert result["result"] == "merged", result
    assert set(result["files"]) == {SCRIPT, META, FOLDER}
    assert ul._git_out(project, "rev-parse", "HEAD^2") == head
    assert ul._git_out(project, "show", "HEAD:" + META) == GUID.strip()
    assert ul._git_out(project, "show", "HEAD:" + FOLDER).endswith("folderAsset: yes")
    assert ul._git_out(project, "status", "--porcelain") == ""
    assert set(ul.recover_apply(project, rec.name, "import")["files"]) == set(result["files"])


def test_editor_lane_keeps_committed_metadata(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _: None)
    rec = new_lane(project, with_meta=True, editorless=False)
    assert ul.merge_lane(project, rec)["result"] == "merged"
    assert ul._git_out(project, "show", "HEAD:" + META) == GUID.strip()


@pytest.mark.parametrize("edit", [False, True])
def test_metadata_created_immediately_after_checkout(project, monkeypatch, edit):
    rec = new_lane(project)
    meta = Path(project, META)
    original = ul._git

    def checkout(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[:4] == (project, "read-tree", "-m", "-u") and not result.returncode:
            meta.write_text(GUID)
        return result

    monkeypatch.setattr(ul, "_git", checkout)

    def refresh():
        if edit and Path(project, SCRIPT).exists():
            meta.write_text("mine")
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, refresh=refresh, operation_id="early")
    if edit:
        assert result.get("kind") == "interrupted", result
        assert meta.read_text() == "mine"
    else:
        assert result["result"] == "merged", result
        assert ul._git_out(project, "show", "HEAD:" + META) == GUID.strip()
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("stage", [True, False])
def test_user_edits_generated_meta_while_commit_is_prepared(project, monkeypatch, stage):
    rec = new_lane(project)
    meta = Path(project, META)
    base = ul._git_out(project, "rev-parse", "HEAD")
    original = ul._git

    def commit(*args, **kwargs):
        if args[:2] == (project, "commit-tree"):
            meta.write_text("mine")
            if stage:
                _run(project, "add", "--", META)
        return original(*args, **kwargs)

    monkeypatch.setattr(ul, "_git", commit)

    def refresh():
        if Path(project, SCRIPT).exists():
            meta.write_text(GUID)
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, refresh=refresh, operation_id="late")
    assert result.get("kind") == "interrupted", result
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert meta.read_text() == "mine"
    assert ul._git_out(project, "diff", "--cached", "--name-only") == (META if stage else "")
    if stage:
        assert ul._git_out(project, "show", ":" + META) == "mine"


def test_interrupted_commit_rolls_back_generated_metadata(project, monkeypatch):
    rec = new_lane(project)
    original = ul._git

    def interrupt(*args, **kwargs):
        if args[:2] == (project, "commit-tree"):
            assert ul._git_out(project, "show", ":" + META) == GUID.strip()
            raise KeyboardInterrupt()
        return original(*args, **kwargs)

    monkeypatch.setattr(ul, "_git", interrupt)

    def refresh():
        Path(project, META).write_text(GUID)
        return {"verdict": "clean"}

    with pytest.raises(KeyboardInterrupt):
        ul.merge_lane(project, rec, refresh=refresh, operation_id="interrupt")
    assert ul._git_out(project, "status", "--porcelain") == ""
    assert not Path(project, META).exists()
    assert not Path(project, SCRIPT).exists()
    assert Path(rec.dir, SCRIPT).exists()


@pytest.mark.parametrize("path,with_meta", [(SCRIPT, False), (META, False), (META, True), (FOLDER, False)])
def test_preexisting_user_file_survives(project, path, with_meta):
    rec = new_lane(project, with_meta=with_meta)
    local = Path(project, path)
    local.parent.mkdir(exist_ok=True)
    local.write_text("mine")
    base = ul._git_out(project, "rev-parse", "HEAD")
    result = ul.merge_lane(project, rec, refresh=lambda: {"verdict": "clean"}, operation_id="local")
    assert result["result"] == "refused"
    assert local.read_text() == "mine"
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("path,stage", [
    (SCRIPT, False), (META, True), (META, False), ("Assets/a.txt.meta", False),
])
def test_user_change_during_refresh_is_preserved(project, path, stage):
    rec = new_lane(project, with_meta=path == META and not stage)
    local = Path(project, path)
    base = ul._git_out(project, "rev-parse", "HEAD")

    def refresh():
        if Path(project, SCRIPT).exists():
            local.write_text("mine")
            if stage:
                _run(project, "add", "--", path)
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, refresh=refresh, operation_id="edit")
    assert result.get("kind") == "interrupted", result
    assert local.read_text() == "mine"
    assert ul._git_out(project, "rev-parse", "HEAD") == base
    assert ul._git_out(project, "diff", "--cached", "--name-only") == (path if stage else "")
