import hashlib
import os
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def fetch_node(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    import fetch_node

    return fetch_node


@pytest.fixture
def fake_archive(tmp_path, fetch_node, monkeypatch):
    def make(platform, arch="x64", missing=None):
        windows = platform == "win32"
        windows_or_darwin = "win" if windows else "darwin"
        root = f"node-v24.24.0-{windows_or_darwin}-{arch}"
        source = tmp_path / root
        node = "node.exe" if windows else "bin/node"
        npm = "node_modules/npm/bin/npm-cli.js" if windows else "lib/node_modules/npm/bin/npm-cli.js"
        files = [node, npm, "LICENSE", "README.md"]
        for relpath in files:
            if relpath == missing:
                continue
            path = source / relpath
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(relpath, encoding="utf-8")
            if relpath == node:
                path.chmod(0o755)

        archive = tmp_path / (root + (".zip" if windows else ".tar.xz"))
        if windows:
            with zipfile.ZipFile(archive, "w") as handle:
                for path in source.rglob("*"):
                    if path.is_file():
                        handle.write(path, path.relative_to(tmp_path).as_posix())
        else:
            with tarfile.open(archive, "w:xz") as handle:
                handle.add(source, arcname=root)
        pin = {
            "version": "v24.24.0",
            "url": f"https://nodejs.org/dist/v24.24.0/{archive.name}",
            "digest": "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest(),
        }
        monkeypatch.setattr(fetch_node.pinned_assets, "asset", {f"node/{windows_or_darwin}-{arch}": pin}.__getitem__)
        return archive, node, npm

    return make


@pytest.mark.parametrize("platform,arch", [
    ("win32", "x64"), ("win32", "arm64"), ("darwin", "arm64"), ("darwin", "x64"),
])
def test_local_archive_installs_only_the_runtime_tree(platform, arch, fake_archive, fetch_node, monkeypatch, tmp_path):
    archive, node, npm = fake_archive(platform, arch)
    monkeypatch.setattr(fetch_node, "_download", lambda *_: pytest.fail("Local archive triggered download"))
    out = tmp_path / "out"
    argv = ["--platform", platform, "--arch", arch, "--archive", str(archive), "--out", str(out)]
    assert fetch_node.main(argv) == 0
    dest = out / "node"
    assert (dest / node).read_text(encoding="utf-8") == node
    assert (dest / npm).read_text(encoding="utf-8") == npm
    assert (dest / "LICENSE").read_text(encoding="utf-8") == "LICENSE"
    assert not (dest / "README.md").exists()
    if platform == "darwin" and sys.platform != "win32":
        assert os.access(dest / node, os.X_OK)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_mocked_download_and_idempotent_second_run(platform, fake_archive, fetch_node, monkeypatch, tmp_path):
    archive, node, _ = fake_archive(platform)
    requests = []

    def download(url, path):
        assert path.name == archive.name
        assert not path.exists()
        requests.append(url)
        shutil.copyfile(archive, path)

    monkeypatch.setattr(fetch_node, "_download", download)
    out = tmp_path / "out"
    installed = fetch_node.fetch(platform, "x64", out)
    original_mtime = (installed / node).stat().st_mtime_ns
    assert fetch_node.fetch(platform, "x64", out) == installed
    assert (installed / node).stat().st_mtime_ns == original_mtime
    assert requests == [f"https://nodejs.org/dist/v24.24.0/{archive.name}"]


@pytest.mark.parametrize("local", [True, False])
def test_digest_mismatch_leaves_output_untouched(local, fake_archive, fetch_node, monkeypatch, tmp_path, capsys):
    archive, _, _ = fake_archive("win32")
    archive.write_bytes(b"bad archive")
    monkeypatch.setattr(fetch_node, "_download", lambda _, path: shutil.copyfile(archive, path))
    out = tmp_path / "out"
    argv = ["--platform", "win32", "--arch", "x64", "--out", str(out)]
    if local:
        argv.extend(["--archive", str(archive)])
    assert fetch_node.main(argv) == 1
    assert "sha256" in capsys.readouterr().err
    assert not out.exists()


def test_layout_failure_preserves_previous_runtime(fake_archive, fetch_node, tmp_path):
    archive, _, _ = fake_archive("win32", missing="node_modules/npm/bin/npm-cli.js")
    out = tmp_path / "out"
    previous = out / "node"
    previous.mkdir(parents=True)
    original = previous / "previous-runtime"
    original.write_text("usable by the previous build", encoding="utf-8")
    assert fetch_node.main(["--platform", "win32", "--arch", "x64", "--out", str(out), "--archive", str(archive)]) == 1
    assert original.read_text(encoding="utf-8") == "usable by the previous build"


@pytest.mark.parametrize("rollback_allowed", [True, False])
def test_publish_failure_preserves_previous_runtime(
    rollback_allowed, fake_archive, fetch_node, monkeypatch, tmp_path, capsys,
):
    archive, node, _ = fake_archive("win32")
    out = tmp_path / "out"
    dest = out / "node"
    dest.mkdir(parents=True)
    (dest / node).write_text("previous executable", encoding="utf-8")

    rename = Path.rename

    def fail_publish(source, target):
        if target == dest and (source.name.startswith("node-v") or not rollback_allowed):
            raise PermissionError("fixture blocks the rename")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", fail_publish)
    # macOS exchanges the folders atomically; this covers the rename path the other systems use.
    monkeypatch.setattr(fetch_node, "_swap_runtime", lambda runtime, dest: False)
    argv = ["--platform", "win32", "--arch", "x64", "--out", str(out), "--archive", str(archive)]
    assert fetch_node.main(argv) == 1
    error = capsys.readouterr().err
    assert "fixture blocks the rename" in error
    if rollback_allowed:
        assert (dest / node).read_text(encoding="utf-8") == "previous executable"
        assert list(out.iterdir()) == [dest]
    else:
        backups = list(out.glob(".node-previous-*/node"))
        assert len(backups) == 1
        assert (backups[0] / node).read_text(encoding="utf-8") == "previous executable"
        assert str(backups[0]) in error


def test_macos_replacement_exchanges_existing_runtime_atomically(fake_archive, fetch_node, monkeypatch, tmp_path):
    import ctypes
    from types import SimpleNamespace

    archive, node, _ = fake_archive("darwin", "arm64")
    out = tmp_path / "out"
    dest = out / "node"
    (dest / node).parent.mkdir(parents=True)
    (dest / node).write_text("previous executable", encoding="utf-8")
    exchanges = []

    def exchange(source, target, flags):
        staged, live = Path(os.fsdecode(source)), Path(os.fsdecode(target))
        assert live == dest
        assert (live / node).read_text(encoding="utf-8") == "previous executable"
        assert flags == 2
        backup = staged.with_name("swapping")
        live.rename(backup)
        staged.rename(live)
        backup.rename(staged)
        exchanges.append(True)
        return 0

    monkeypatch.setattr(fetch_node, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(ctypes, "CDLL", lambda *_, **__: SimpleNamespace(renamex_np=exchange))

    assert fetch_node.fetch("darwin", "arm64", out, archive) == dest
    assert exchanges == [True]
    assert (dest / node).read_text(encoding="utf-8") != "previous executable"
    assert list(out.iterdir()) == [dest]
