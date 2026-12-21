"""Resolve and update the local Git exclude file shared by linked worktrees."""

import os
import stat
import time
import threading
from typing import Iterable

_EXCLUDE_MARKER = b"# Gamachine (local, not committed)"
_EXCLUDE_WRITE_LOCK = threading.Lock()


class Refused(Exception):
    """A path Gamachine would write is a link or resolves outside the folder it belongs to."""


def is_link(path: str) -> bool:
    return os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path))


def is_network_path(path: str) -> bool:
    """\\\\host\\share or //host/share: on Windows any lookup there sends the user's NTLM credentials to that host."""
    return path.startswith(("//", "\\\\")) or os.path.splitdrive(path)[0].startswith(("//", "\\\\"))


def _trusted_git_dir(project: str, git_dir: str) -> bool:
    """A git dir named by a file inside the project (.git pointer, commondir) is used only when it stays on the
    project's own share (or off the network) and really is a git dir; checked before anything else touches it."""
    if is_network_path(git_dir) and os.path.normcase(os.path.splitdrive(git_dir)[0]) \
            != os.path.normcase(os.path.splitdrive(project)[0]):
        return False
    return os.path.isfile(os.path.join(git_dir, "HEAD"))


def require_plain(root: str, *paths: str, check_link=is_link) -> None:
    """Raise Refused when a path is a link/junction or its real location leaves root."""
    real_root = os.path.normcase(os.path.realpath(root))
    for path in paths:
        if check_link(path):
            raise Refused(f"{path} is a link")
        real = os.path.normcase(os.path.realpath(path))
        try:
            inside = os.path.commonpath([real, real_root]) == real_root
        except ValueError:  # another drive
            inside = False
        if not inside:
            raise Refused(f"{path} resolves outside {root}")


def _find_git_dir(project: str) -> tuple[str, str] | None:
    work_tree = project
    while True:
        dot_git = os.path.join(work_tree, ".git")
        if os.path.isdir(dot_git):
            git_dir = dot_git
            break
        if os.path.isfile(dot_git):
            with open(dot_git, encoding="utf-8") as pointer:
                line = pointer.readline().strip()
            if not line.startswith("gitdir:"):
                return None
            git_dir = os.path.normpath(os.path.join(work_tree, line[len("gitdir:"):].strip()))
            if not _trusted_git_dir(project, git_dir):
                return None
            break
        parent = os.path.dirname(work_tree)
        if parent == work_tree:
            return None
        work_tree = parent
    return git_dir, work_tree


def _common_git_dir(project: str, git_dir: str, *, linked_only: bool = False) -> str | None:
    # A linked worktree's info/ lives in the common dir.
    common = os.path.join(git_dir, "commondir")
    if os.path.isfile(common):
        with open(common, encoding="utf-8") as pointer:
            git_dir = os.path.normpath(os.path.join(git_dir, pointer.readline().strip()))
        if not _trusted_git_dir(project, git_dir):
            return None
    elif linked_only:
        return None
    return git_dir if os.path.isdir(git_dir) else None


def _exclude_path(git_dir: str, check_plain) -> str:
    exclude = os.path.join(git_dir, "info", "exclude")
    check_plain(git_dir, git_dir, os.path.dirname(exclude), exclude)
    return exclude


def resolve_git_exclude(workspace_path: str, *, check_plain=require_plain) -> tuple[str, str] | None:
    """Return the exclude path and an escaped pattern prefix from the worktree root."""
    project = os.path.abspath(workspace_path)
    found = _find_git_dir(project)
    if found is None:
        return None
    git_dir, work_tree = found
    # Validate both locations, in case the Git directory is a linked worktree.
    _exclude_path(git_dir, check_plain)
    common = _common_git_dir(project, git_dir)
    if common is None:
        return None
    exclude = _exclude_path(common, check_plain)
    relative = os.path.relpath(project, work_tree).replace(os.sep, "/")
    prefix = "" if relative == "." else "".join("\\" + c if c in "\\*?[" else c for c in relative) + "/"
    return exclude, prefix


def resolve_lane_git_exclude(project: str, lane: str) -> str:
    """Resolve excludes only for a worktree registered to this project's Git directory."""
    project = os.path.realpath(project)
    found = _find_git_dir(project)
    common = _common_git_dir(project, found[0]) if found else None
    if common is None:
        raise Refused("could not resolve the project's common Git directory")
    common = os.path.realpath(common)
    worktrees = os.path.join(common, "worktrees")

    dot_git = os.path.join(lane, ".git")
    require_plain(project, lane, dot_git)
    with open(dot_git, encoding="utf-8") as pointer:
        line = pointer.readline().strip()
    if not line.startswith("gitdir:"):
        raise Refused("invalid lane .git pointer")
    git_dir = os.path.normpath(os.path.join(lane, line[len("gitdir:"):].strip()))
    if is_network_path(git_dir) and os.path.normcase(os.path.splitdrive(git_dir)[0]) != os.path.normcase(
        os.path.splitdrive(common)[0]
    ):
        raise Refused("lane .git pointer leaves the project's drive")
    git_dir = os.path.realpath(git_dir)
    if os.path.normcase(os.path.dirname(git_dir)) != os.path.normcase(worktrees):
        raise Refused("lane Git directory is outside the project's worktrees directory")

    common_pointer = os.path.join(git_dir, "commondir")
    back_pointer = os.path.join(git_dir, "gitdir")
    require_plain(common, worktrees, git_dir, common_pointer, back_pointer)
    lane_common = _common_git_dir(project, git_dir, linked_only=True)
    if lane_common is None or os.path.normcase(os.path.realpath(lane_common)) != os.path.normcase(common):
        raise Refused("the lane belongs to another Git directory")
    with open(back_pointer, encoding="utf-8") as pointer:
        back = os.path.normpath(os.path.join(git_dir, pointer.readline().strip()))
    if is_network_path(back) and os.path.normcase(os.path.splitdrive(back)[0]) != os.path.normcase(
        os.path.splitdrive(dot_git)[0]
    ):
        raise Refused("lane Git back-pointer leaves the lane's drive")
    if os.path.normcase(os.path.realpath(back)) != os.path.normcase(os.path.realpath(dot_git)):
        raise Refused("lane Git back-pointer does not name this lane")
    return _exclude_path(common, require_plain)


def _exclude_update(exclude: str, patterns: tuple[bytes, ...]) -> tuple[bytes | None, int | None]:
    existing = b""
    mode = None
    try:
        descriptor = os.open(
            exclude, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
        )
    except FileNotFoundError:
        pass
    else:
        with os.fdopen(descriptor, "rb") as current:
            file_mode = os.fstat(current.fileno()).st_mode
            if not stat.S_ISREG(file_mode):
                raise OSError(f"{exclude} is not a regular file")
            mode = stat.S_IMODE(file_mode)
            existing = current.read()

    lines = {line.strip() for line in existing.splitlines()}
    missing = [pattern for pattern in patterns if pattern not in lines]
    if not missing:
        return None, mode
    separator = b"\n" if existing and not existing.endswith(b"\n") else b""
    marker = b"" if _EXCLUDE_MARKER in lines else _EXCLUDE_MARKER + b"\n"
    return existing + separator + marker + b"\n".join(missing) + b"\n", mode


def _acquire_exclude_lock(path: str):
    deadline = time.monotonic() + 0.5
    while True:
        try:
            return open(path, "xb")
        except FileExistsError:
            try:
                info = os.lstat(path)
                if stat.S_ISREG(info.st_mode) and time.time() - info.st_mtime > 60:
                    # Another writer may already have reclaimed the stale file.
                    current = os.lstat(path)
                    if (current.st_ino, current.st_mtime_ns) == (info.st_ino, info.st_mtime_ns):
                        os.unlink(path)
                        continue
            except FileNotFoundError:
                continue
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def append_git_excludes(exclude: str, patterns: Iterable[str]) -> None:
    """Atomically append missing patterns while preserving the user's existing bytes."""
    wanted = tuple(dict.fromkeys(pattern.encode("utf-8") for pattern in patterns))
    with _EXCLUDE_WRITE_LOCK:
        content, _ = _exclude_update(exclude, wanted)
        if content is None:
            return
        os.makedirs(os.path.dirname(exclude), exist_ok=True)
        # Re-read after taking the lock so a second process's updates are kept.
        lock_path = exclude + ".lock"
        output = _acquire_exclude_lock(lock_path)
        try:
            with output:
                content, mode = _exclude_update(exclude, wanted)
                if content is None:
                    return
                output.write(content)
            if mode is not None and os.name != "nt":
                os.chmod(lock_path, mode)
            os.replace(lock_path, exclude)
            lock_path = ""
        finally:
            if lock_path:
                os.unlink(lock_path)
