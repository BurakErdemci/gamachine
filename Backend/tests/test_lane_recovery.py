"""Recovery from an actual process exit at apply checkpoints."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import unity_lanes as ul
from tests.test_lane_merge_unity_rewrites import LOCK, REORDERED, _change_proposed_lock, setup
from tests.test_unity_lanes import _run, project  # noqa: F401


SCRIPT = "Assets/new.cs"
META = SCRIPT + ".meta"
GUID = "fileFormatVersion: 2\nguid: " + "a" * 32 + "\n"
WORKER = r"""
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import unity_lanes as ul
root, point, side, meta, guid = sys.argv[2:]
lane = ul.LaneRecord("rewrite", ul.lane_dir(root, "rewrite"), "gamachine/rewrite", editorless=True)
write = ul._write_apply_marker
count = 0

def marker(*args, **kwargs):
    global count
    count += 1
    if point == str(count) and side == "before":
        os._exit(27)
    write(*args, **kwargs)
    if point == str(count):
        os._exit(27)

def refresh():
    if point == "refresh":
        Path(root, meta).write_text(guid, encoding="utf-8")
        Path(root, "Assets/other.cs.meta").write_text("\n".join(guid.splitlines()[:2]) + "\n", encoding="utf-8")
        os._exit(27)
    return {"verdict": "clean"}

ul._write_apply_marker = marker
ul.merge_lane(root, lane, operation_id="crash", refresh=refresh)
"""


def _crash(root, point, side="after", meta_text=GUID):
    child = subprocess.run(
        [sys.executable, "-B", "-c", WORKER, str(Path(ul.__file__).parent), str(root),
         str(point), side, META, meta_text], capture_output=True, text=True, timeout=20,
    )
    assert child.returncode == 27, child.stdout + child.stderr


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize("point", [1, 2, 3])
def test_recover_reordered_base_lock_at_each_marker(setup, point, side):
    root, lock, lane = setup
    _change_proposed_lock(lane)
    lock.write_bytes(REORDERED)
    base = ul._git_out(str(root), "rev-parse", "HEAD")
    _crash(root, point, side)
    retained = ul._recover_pending(str(root))
    # Immediately after the first marker, Git has yet to install Assets/a.txt.
    assert retained == (["Assets/a.txt"] if (point, side) == (1, "after") else [])
    assert ul._recover_pending(str(root)) == []
    assert ul._git_out(str(root), "rev-parse", "HEAD") == base
    assert ul._git_out(str(root), "status", "--porcelain") == f"M {LOCK}"
    assert lock.read_bytes() == REORDERED
    assert (root / "Assets/a.txt").read_text() == "x"
    assert not (root / ".git/index.lock").exists()


@pytest.mark.parametrize(("edited", "legacy"), [(False, False), (True, False), (False, True)])
def test_recover_meta_after_unrecorded_refresh_exit(setup, edited, legacy):
    root, _, lane = setup
    (Path(lane.dir) / SCRIPT).write_text("class Example {}")
    _run(lane.dir, "add", "--", SCRIPT)
    _run(lane.dir, "commit", "-qm", "Add asset without sidecar")
    content = GUID + ("MonoImporter:\n  executionOrder: 5\n" if edited else "")
    _crash(root, "refresh", meta_text=content)
    if legacy:
        marker = Path(ul._apply_marker(str(root)))
        pending = json.loads(marker.read_text(encoding="utf-8"))
        pending.pop("missing_metas", None)
        marker.write_text(json.dumps(pending), encoding="utf-8")
    retained = ul._recover_pending(str(root))
    assert (root / META).exists() is edited
    assert retained == ([META] if edited else [])
    assert (root / "Assets/other.cs.meta").read_text() == GUID
    assert not (root / SCRIPT).exists()
    assert ul._recover_pending(str(root)) == []
    if not edited:
        (root / "Assets/other.cs.meta").rename(root / "user-sidecar.txt")

        def refresh():
            (root / META).write_text(GUID, encoding="utf-8")
            return {"verdict": "clean"}

        retry = ul.merge_lane(str(root), lane, operation_id="retry", refresh=refresh)
        assert retry["result"] == "merged", retry
        assert META in retry["files"]


def test_recovery_keeps_baseline_bytes_and_omits_unrelated_meta(setup):
    root, _, lane = setup
    (Path(lane.dir) / SCRIPT).write_text("class Example {}", encoding="utf-8")
    _run(lane.dir, "add", "--", SCRIPT)
    _run(lane.dir, "commit", "-qm", "Add asset without sidecar")
    base = ul._git_out(str(root), "rev-parse", "HEAD")
    originals = {
        "ProjectSettings/ProjectVersion.txt": b"m_EditorVersion: 6000.1.2f1\r\nlocal edit\r\n",
        "Assets/local.cs": b"class Local {}\r\n",
        "Assets/local.cs.meta": GUID.encode(),
    }
    for name, data in originals.items():
        (root / name).write_bytes(data)

    _crash(root, "refresh")
    other_meta = root / "Assets/other.cs.meta"
    other_meta_before_recovery = other_meta.read_bytes()

    assert (root / SCRIPT).exists()
    assert ul._recover_pending(str(root)) == []
    assert ul._git_out(str(root), "rev-parse", "HEAD") == base
    assert (root / "Assets/a.txt").read_text(encoding="utf-8") == "x"
    assert not (root / SCRIPT).exists()
    assert not (root / META).exists()
    assert other_meta.read_bytes() == other_meta_before_recovery
    assert {name: (root / name).read_bytes() for name in originals} == originals
    assert ul._git_out(str(root), "diff", "--cached", "--name-only") == ""
