"""Exercise the provisional checkout and the real two-parent merge with fake Unity."""
import json
import subprocess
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


def import_script(project):
    if Path(project, SCRIPT).exists():
        Path(project, META).write_text(GUID)
    return {"verdict": "clean"}


@pytest.mark.parametrize("restart", [False, True])
def test_interrupt_immediately_after_index_install(project, monkeypatch, restart):
    rec = new_lane(project)
    index = Path(project, ".git/index")
    replace = ul.os.replace
    installed = []

    def stop(src, dst):
        replace(src, dst)
        if Path(dst) == index and not installed:
            installed.append(ul._git_out(project, "show", ":" + META))
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(ul.os, "replace", stop)
        if restart:
            patch.setattr(ul, "_recover_pending", lambda *a, **kw: [])
        with pytest.raises(KeyboardInterrupt):
            ul.merge_lane(project, rec, operation_id="install", refresh=lambda: import_script(project))
    assert installed == [GUID.strip()]
    if restart:
        assert Path(ul._apply_marker(project)).exists()
        ul._recover_pending(project)
    assert ul._git_out(project, "status", "--porcelain") == ""
    retry = ul.merge_lane(project, rec, operation_id="install", refresh=lambda: import_script(project))
    assert retry["result"] == "merged", retry


@pytest.mark.parametrize("owner", ["dead", "live", "external"])
def test_recovery_respects_index_lock_ownership(project, monkeypatch, owner):
    rec = new_lane(project)
    index = Path(project, ".git/index")
    lock = index.with_suffix(".lock")
    marker = Path(ul._apply_marker(project))
    if owner == "dead":
        # One child exits without running context manager cleanup.
        worker = Path(project).parent / "crash.py"
        worker.write_text("""import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import unity_lanes as ul
project, script, guid = sys.argv[2:]
rec = ul.LaneRecord("assets", ul.lane_dir(project, "assets"), "gamachine/assets", editorless=True)
def refresh():
    Path(project, script + ".meta").write_text(guid)
    return {"verdict": "clean"}
replace = os.replace
def crash(src, dst):
    if Path(dst) == Path(project, ".git/index"):
        os._exit(27)
    replace(src, dst)
os.replace = crash
ul.merge_lane(project, rec, operation_id="lock", refresh=refresh)
""")
        child = subprocess.run([ul.sys.executable, "-B", worker, Path(ul.__file__).parent,
                                project, SCRIPT, GUID], timeout=45)
        assert child.returncode == 27 and marker.exists() and lock.exists()
        saved = Path(project, "Assets/a.txt")
        saved.write_text("local change")
        result = ul.merge_lane(project, rec, operation_id="lock", refresh=lambda: import_script(project))
        assert result["result"] == "merged", result
        assert "Assets/a.txt" in result["local_changes"]["paths"]
        assert not marker.exists() and not lock.exists()
        assert saved.read_bytes() == b"local change"
        assert ul._git_out(project, "show", "HEAD:Assets/a.txt") == "x"
        assert ul._git_names(project, "diff", "--name-only") == ["Assets/a.txt"]
        assert ul._git_names(project, "diff", "--cached", "--name-only") == []
        assert ul._git_names(project, "ls-tree", "-r", "--name-only", "HEAD", "--", SCRIPT, META) == [SCRIPT, META]
    elif owner == "external":
        original = ul._git

        def stop(cwd, *args, **kwargs):
            if args[:2] == ("read-tree", "-m") and "-u" not in args:
                raise KeyboardInterrupt
            return original(cwd, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(ul, "_recover_pending", lambda *a, **kw: [])
            patch.setattr(ul, "_git", stop)
            with pytest.raises(KeyboardInterrupt):
                ul.merge_lane(project, rec, operation_id="lock", refresh=lambda: import_script(project))
        lock.write_bytes(b"external git writer")
        with pytest.raises(OSError):
            ul._recover_pending(project)
        assert marker.exists() and lock.read_bytes() == b"external git writer"
    else:
        replace = ul.os.replace
        checks = []

        def check_lock(src, dst):
            if Path(dst) == index and not checks:
                before = lock.read_bytes()
                with pytest.raises(OSError):
                    ul._recover_pending(project)
                assert marker.exists() and lock.read_bytes() == before
                checks.append(True)
                raise KeyboardInterrupt
            replace(src, dst)

        with monkeypatch.context() as patch:
            patch.setattr(ul.os, "replace", check_lock)
            with pytest.raises(KeyboardInterrupt):
                ul.merge_lane(project, rec, operation_id="lock", refresh=lambda: import_script(project))
        assert checks == [True]


@pytest.mark.parametrize("stage", [False, True])
@pytest.mark.parametrize("tracked", [False, True])
def test_last_second_script_save_during_restore(project, monkeypatch, stage, tracked):
    rec = new_lane(project)
    path = "Assets/a.txt" if tracked else SCRIPT
    if tracked:
        Path(rec.dir, path).write_text("helper")
        _run(rec.dir, "commit", "-qam", "Edit tracked file")
    target = Path(project, path)
    original = subprocess.run
    hits = []

    def save(cmd, *args, **kwargs):
        if "restore" in cmd and path in cmd and not hits:
            hits.append(True)
            target.write_text("mine")
            if stage:
                _run(project, "add", path)
                target.write_text("later")
        return original(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", save)
    result = ul.merge_lane(project, rec, operation_id="save", refresh=lambda: {"verdict": "errors"})
    assert hits and result["result"] == "refused"
    assert target.read_text() == ("later" if stage else "mine")
    assert ul._git_out(project, "show", ":" + path) == ("mine" if stage else "x" if tracked else None)
    assert path in result["message"]


@pytest.mark.parametrize("verdict", ["clean", "errors"])
@pytest.mark.parametrize("boundary", ["preflight", "after_check", "install"])
def test_identical_stage_at_checkout_stays_with_user(project, monkeypatch, verdict, boundary):
    rec = new_lane(project)
    before = ul._git_out(project, "rev-parse", "HEAD")
    source = Path(rec.dir, SCRIPT).read_bytes()
    target = Path(project, SCRIPT)
    original = subprocess.run
    staged = []

    def stage(cmd, *args, **kwargs):
        checkout = ("apply" in cmd and "--index" in cmd if boundary == "install"
                    else "read-tree" in cmd and "-u" in cmd)
        if checkout and not staged:
            if boundary == "after_check":
                checked = original(cmd, *args, **kwargs)
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(source)
            _run(project, "add", SCRIPT)
            staged.append(ul._git_out(project, "rev-parse", ":" + SCRIPT))
            if boundary == "after_check":
                return checked
        return original(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", stage)
    result = ul.merge_lane(project, rec, operation_id="checkout", refresh=lambda: {"verdict": verdict})
    assert staged and result["result"] == "refused"
    assert target.read_bytes() == source
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    assert ul._git_out(project, "rev-parse", ":" + SCRIPT) == staged[0]
    assert not Path(ul._apply_marker(project)).exists()


@pytest.mark.parametrize("verdict", ["clean", "errors"])
@pytest.mark.parametrize("setting", ["executionOrder: 317", "icon: {instanceID: 42}",
                                     "defaultReferences: [custom]", "customField: edited"])
def test_preserve_first_importer_settings(project, verdict, setting):
    rec = new_lane(project)
    meta = Path(project, META)
    mine = GUID + f"MonoImporter:\n  serializedVersion: 2\n  {setting}\n  userData: \n"
    before = ul._git_out(project, "rev-parse", "HEAD")

    def refresh():
        if Path(project, SCRIPT).exists():
            meta.write_bytes(mine.encode())
        return {"verdict": verdict}

    result = ul.merge_lane(project, rec, operation_id="settings", refresh=refresh)
    assert result["result"] == "refused" and META in result["message"]
    assert meta.read_bytes() == mine.encode()
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    assert ul._git_out(project, "show", ":" + META) is None


def test_default_script_importer_remains_mergeable(project):
    rec = new_lane(project)
    default = (GUID + "MonoImporter:\n  externalObjects: {}\n  serializedVersion: 2\n"
               "  defaultReferences: []\n  executionOrder: 0\n  icon: {instanceID: 0}\n"
               "  userData: \n  assetBundleName: \n  assetBundleVariant: \n")

    def refresh():
        Path(project, META).write_text(default)
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, operation_id="default", refresh=refresh)
    assert result["result"] == "merged", result
    assert ul._git_out(project, "show", "HEAD:" + META) == default.strip()


def test_replay_receipt_preserves_retained_draft_warning(project):
    from agentic import subagents

    rec = new_lane(project)
    draft = Path(rec.dir, "Assets/draft.txt")

    def refresh():
        draft.write_text("new work")
        return import_script(project)

    op = {"operation_id": "lost"}
    first = ul.merge_lane(project, rec, refresh=refresh, **op)
    assert first["retained_for_review"]
    replay = ul.merge_lane(project, rec, refresh=lambda: pytest.fail("second import"), **op)
    receipt = subagents._merge_response(rec.name, op, replay)
    assert draft.read_text() == "new work"
    assert receipt["result"] == "merged" and receipt["retained_for_review"]
    assert "removed the lane" not in receipt["text"]
    assert "still exists" in receipt["text"] and receipt["recovered_commit"] in receipt["text"]


def test_initial_marker_short_write_allows_clean_retry(project, monkeypatch):
    rec = new_lane(project)
    marker = Path(ul._apply_marker(project))

    def short_write(data, stream):
        stream.write('{"base":')
        stream.flush()
        assert not marker.exists()
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(ul.json, "dump", short_write)
        with pytest.raises(OSError, match="disk full"):
            ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="short")
    assert not marker.exists() and not Path(project, SCRIPT).exists()
    retry = ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="short")
    assert retry["result"] == "merged", retry


def test_branch_change_at_publication_leaves_both_branches_untouched(project, monkeypatch):
    rec = new_lane(project)
    before = ul._git_out(project, "rev-parse", "HEAD")
    target = ul._git_out(project, "symbolic-ref", "HEAD")
    original = ul._git

    def switch(cwd, *args, **kwargs):
        if cwd == project and args[0] == "update-ref":
            _run(project, "switch", "-c", "other")
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(ul, "_git", switch)
    result = ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="branch")
    assert ul._git_out(project, "rev-parse", target) == before
    assert ul._git_out(project, "rev-parse", "refs/heads/other") == before
    assert result["result"] == "refused"
    assert ul._git_out(project, "status", "--porcelain") == ""


def test_publication_timeout_and_retry_report_the_original_files(project, monkeypatch):
    rec = new_lane(project)
    original = ul._git

    def timeout(cwd, *args, **kwargs):
        response = original(cwd, *args, **kwargs)
        if cwd == project and args[0] == "update-ref":
            assert response.returncode == 0
            raise subprocess.TimeoutExpired(args, 1)
        return response

    with monkeypatch.context() as patch:
        patch.setattr(ul, "_git", timeout)
        first = ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="lost")
    published = ul._git_out(project, "rev-parse", "HEAD")
    retry = ul.merge_lane(project, rec, refresh=lambda: pytest.fail("second import"), operation_id="lost")
    for result in (first, retry):
        assert result["result"] == "merged", result
        assert set(result["files"]) == {SCRIPT, META}
    assert retry["recovered_commit"] == published == ul._git_out(project, "rev-parse", "HEAD")
    assert ul._git_out(project, "status", "--porcelain") == ""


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
        if args[:3] == (project, "apply", "--index") and not result.returncode:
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


def test_generated_folder_respects_another_lane_claim(project):
    rec = new_lane(project)
    before = ul._git_out(project, "rev-parse", "HEAD")

    def refresh():
        if Path(project, SCRIPT).exists():
            Path(project, FOLDER).write_text(GUID + "folderAsset: yes\n")
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, operation_id="claim", refresh=refresh,
                           owners={"other": [FOLDER]})
    assert result["result"] == "refused" and result["kind"] == "file_owned"
    assert FOLDER in result["files"]
    assert ul._git_out(project, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("path", [META, FOLDER])
def test_ignored_sidecar_prevents_the_trial_checkout(project, path):
    rec = new_lane(project)
    before = ul._git_out(project, "rev-parse", "HEAD")
    local = Path(project, path)
    local.parent.mkdir(exist_ok=True)
    local.write_text(GUID)
    with Path(project, ".git/info/exclude").open("a") as stream:
        stream.write(f"\n{path}\n")
    result = ul.merge_lane(project, rec, operation_id="ignored", refresh=lambda: pytest.fail("import"))
    assert result["result"] == "refused" and path in result["files"]
    assert local.read_text() == GUID and ul._git_out(project, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("contents", ["local notes", GUID + "userData: Saved\n",
                                      GUID + "MonoImporter:\n  userData: custom\n"])
def test_first_local_save_is_preserved_outside_the_merge(project, contents):
    rec = new_lane(project)
    before = ul._git_out(project, "rev-parse", "HEAD")
    meta = Path(project, META)

    def refresh():
        if Path(project, SCRIPT).exists():
            meta.write_text(contents)
        return {"verdict": "clean"}

    result = ul.merge_lane(project, rec, operation_id="saved", refresh=refresh)
    assert result["result"] == "refused" and META in result["message"]
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    assert meta.read_text() == contents
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""


def test_generated_sidecar_does_not_replace_unrelated_staging(project):
    rec = new_lane(project)
    note = Path(project, "review.txt")

    def refresh():
        note.write_text("staged")
        _run(project, "add", "--", note.name)
        note.write_text("working")
        return import_script(project)

    result = ul.merge_lane(project, rec, operation_id="separate", refresh=refresh)
    assert result["result"] == "merged" and set(result["files"]) == {SCRIPT, META}
    assert ul._git_out(project, "show", ":" + note.name) == "staged"
    assert note.read_text() == "working"


@pytest.mark.parametrize("failure", ["errors", "exception", "private_index", "promotion"])
def test_failed_import_discards_only_generated_files(project, monkeypatch, failure):
    rec = new_lane(project)
    original = ul._git
    before = ul._git_out(project, "rev-parse", "HEAD")

    def fail(cwd, *args, **kwargs):
        if ((failure == "private_index" and kwargs.get("index_file") and "add" in args)
                or (failure == "promotion" and args[0] == "read-tree" and "-m" in args and "-u" not in args)):
            return subprocess.CompletedProcess(args, 1, "", "interrupted")
        return original(cwd, *args, **kwargs)

    def refresh():
        if not Path(project, SCRIPT).exists():
            return {"verdict": "unknown"}
        import_script(project)
        if failure == "exception":
            raise RuntimeError("refresh failed")
        return {"verdict": "errors" if failure == "errors" else "clean"}

    monkeypatch.setattr(ul, "_git", fail)
    result = ul.merge_lane(project, rec, refresh=refresh, operation_id="failed")
    assert result["result"] == "refused"
    assert not Path(project, META).exists() and not Path(project, SCRIPT).exists()
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    assert ul._git_out(project, "status", "--porcelain") == ""


@pytest.mark.parametrize("stage", [False, True])
@pytest.mark.parametrize("restart", [False, True])
def test_interruption_before_live_index_update(project, monkeypatch, stage, restart):
    rec = new_lane(project)
    original = ul._git
    marker = Path(ul._apply_marker(project))
    before = ul._git_out(project, "rev-parse", "HEAD")

    def interrupt(cwd, *args, **kwargs):
        if cwd == project and args[0] == "read-tree" and "-m" in args and "-u" not in args:
            assert json.loads(marker.read_text())["tree"] == args[-1]
            assert ul._git_out(project, "show", ":" + META) is None
            if stage:
                _run(project, "add", "--", META)
            raise KeyboardInterrupt
        return original(cwd, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ul, "_git", interrupt)
        if restart:
            patch.setattr(ul, "_recover_pending", lambda *a, **kw: [])
        with pytest.raises(KeyboardInterrupt):
            ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="gap")
    if restart:
        assert marker.exists()
        ul._recover_pending(project)
    assert not marker.exists() and not Path(project, SCRIPT).exists()
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    if stage:
        assert Path(project, META).read_text() == GUID
        assert ul._git_out(project, "show", ":" + META) == GUID.strip()
    else:
        assert not Path(project, META).exists()
        assert ul._git_out(project, "status", "--porcelain") == ""
        retry = ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="gap")
        assert retry["result"] == "merged"


def test_identical_user_stage_just_before_promotion_refuses_apply(project, monkeypatch):
    rec = new_lane(project)
    original = ul._git
    before = ul._git_out(project, "rev-parse", "HEAD")

    def stage(cwd, *args, **kwargs):
        if cwd == project and args[0] == "read-tree" and "-m" in args and "-u" not in args:
            _run(project, "add", "--", META)
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(ul, "_git", stage)
    result = ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="stage")
    assert result["result"] == "refused"
    assert ul._git_out(project, "rev-parse", "HEAD") == before
    assert Path(project, META).read_text() == GUID
    assert ul._git_out(project, "show", ":" + META) == GUID.strip()


@pytest.mark.parametrize("moment", ["move", "restore"])
def test_save_at_rollback_survives_restore(project, monkeypatch, moment):
    rec = new_lane(project)
    original = ul._git
    rename = ul.os.rename
    meta = Path(project, META)
    saved = []

    def save():
        meta.write_text("saved while rolling back")
        saved.append(meta.read_text())

    def move(src, dest, *args, **kwargs):
        if moment == "move" and Path(src) == meta:
            save()
        return rename(src, dest, *args, **kwargs)

    def interrupt(cwd, *args, **kwargs):
        if cwd == project and args[0] == "commit-tree":
            raise KeyboardInterrupt
        if moment == "restore" and cwd == project and "restore" in args and META in args:
            save()
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(ul.os, "rename", move)
    monkeypatch.setattr(ul, "_git", interrupt)
    with pytest.raises(KeyboardInterrupt):
        ul.merge_lane(project, rec, refresh=lambda: import_script(project), operation_id="save")
    assert saved == ["saved while rolling back"] and meta.read_text() == saved[0]
    assert ul._git_out(project, "diff", "--cached", "--name-only") == ""
