"""Install the pinned Node distribution into the build's vendor directory."""
import argparse
import ctypes
import errno
import io
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import pinned_assets


DEFAULT_OUT = Path(__file__).resolve().parents[1] / "Backend" / "vendor"
PLATFORMS = {"win32": "win", "darwin": "darwin"}


def _download(url: str, archive: Path) -> None:
    with urllib.request.urlopen(url, timeout=120) as response, archive.open("wb") as output:
        shutil.copyfileobj(response, output)


def _extract(data: bytes, staging: Path, root: str, windows: bool) -> None:
    npm = "node_modules/npm" if windows else "lib/node_modules/npm"
    paths = (f"{root}/LICENSE", f"{root}/{('node.exe' if windows else 'bin/node')}", f"{root}/{npm}")

    def wanted(name: str) -> bool:
        name = name.rstrip("/")
        return name in paths or name.startswith(paths[-1] + "/")

    if windows:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            archive.extractall(staging, (name for name in archive.namelist() if wanted(name)))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
            archive.extractall(staging, (member for member in archive if wanted(member.name)), filter="data")


def _has_layout(root: Path, windows: bool) -> bool:
    node = root / ("node.exe" if windows else "bin/node")
    modules = root / ("node_modules" if windows else "lib/node_modules")
    return node.is_file() and (modules / "npm/bin/npm-cli.js").is_file() and (root / "LICENSE").is_file()


def _is_current(dest: Path, stamp: str, windows: bool) -> bool:
    try:
        return _has_layout(dest, windows) and (dest / ".version").read_text(encoding="utf-8").strip() == stamp
    except OSError:
        return False


def _swap_runtime(runtime: Path, dest: Path) -> bool:
    """Exchange two directories in a single rename on supported macOS filesystems."""
    if sys.platform != "darwin" or not dest.is_dir():
        return False
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    rename_swap = 0x00000002  # RENAME_SWAP from Darwin's stdio.h
    if rename(os.fsencode(runtime), os.fsencode(dest), rename_swap) == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOTSUP, errno.ENOSYS, errno.EINVAL, errno.ENOENT):
        return False
    raise OSError(error, os.strerror(error), str(dest))


def fetch(platform: str, arch: str, out: Path, archive: Path | None = None) -> Path:
    key = f"node/{PLATFORMS[platform]}-{arch}"
    entry = pinned_assets.asset(key)
    filename = entry["url"].rsplit("/", 1)[-1]
    root = filename.removesuffix(".zip").removesuffix(".tar.xz")
    stamp = f"{entry['version']} {entry['digest']}"
    dest = out / "node"
    windows = platform == "win32"
    if _is_current(dest, stamp, windows):
        return dest

    if archive is None:
        with tempfile.TemporaryDirectory(prefix="fetch-node-") as scratch:
            downloaded = Path(scratch) / filename
            _download(entry["url"], downloaded)
            data = downloaded.read_bytes()
    else:
        data = archive.read_bytes()
    pinned_assets.verify_bytes(data, key)

    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".node-", dir=out) as scratch:
        staging = Path(scratch)
        _extract(data, staging, root, windows)
        runtime = staging / root
        if not _has_layout(runtime, windows):
            raise ValueError(f"{filename} does not contain Node, npm-cli.js and LICENSE")
        (runtime / ".version").write_text(stamp + "\n", encoding="utf-8")

        if _is_current(dest, stamp, windows):
            return dest
        if _swap_runtime(runtime, dest):
            # The previous tree is now in staging and can be cleaned up.
            return dest
        if not dest.exists():
            try:
                return runtime.rename(dest)
            except FileExistsError:
                # Another publisher created a destination during extraction.
                if _is_current(dest, stamp, windows):
                    return dest

        # Windows cannot exchange two nonempty directories. Keep the old tree
        # beside the destination until publication succeeds or rollback restores it.
        backup = Path(tempfile.mkdtemp(prefix=".node-previous-", dir=out))
        previous = backup / "node"
        published = False
        try:
            try:
                dest.rename(previous)
            except FileNotFoundError:
                pass
            try:
                runtime.rename(dest)
            except OSError as publish_error:
                if not _is_current(dest, stamp, windows):
                    if previous.exists():
                        try:
                            previous.rename(dest)
                        except OSError as rollback_error:
                            raise OSError(
                                f"{publish_error}; rollback failed ({rollback_error}). "
                                f"Previous runtime preserved at {previous}"
                            ) from publish_error
                    raise
            published = True
        finally:
            # A blocked rollback must leave the previous tree recoverable.
            if published or not previous.exists():
                shutil.rmtree(backup, ignore_errors=True)
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=PLATFORMS, required=True)
    parser.add_argument("--arch", choices=("x64", "arm64"), required=True)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--archive", type=Path, help="Verify and use an existing local archive")
    args = parser.parse_args(argv)
    try:
        dest = fetch(args.platform, args.arch, args.out, args.archive)
    except (KeyError, OSError, ValueError, pinned_assets.IntegrityError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"[fetch_node] {exc}", file=sys.stderr)
        return 1
    print(f"[fetch_node] {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
