"""Resolve and update the local Git exclude file shared by linked worktrees."""

import os
import stat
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


def resolve_git_exclude(
    workspace_path: str, *, linked_worktree_only: bool = False, check_plain=require_plain,
) -> tuple[str, str] | None:
    """Return the exclude path and an escaped pattern prefix from the worktree root."""
    project = os.path.abspath(workspace_path)
    work_tree = project
    while True:
        dot_git = os.path.join(work_tree, ".git")
        if linked_worktree_only:
            check_plain(work_tree, dot_git)
            if not os.path.isfile(dot_git):
                return None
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
    # The gitdir the project points at is checked before commondir is followed, then the common dir too.
    check_plain(git_dir, git_dir, os.path.join(git_dir, "info"), os.path.join(git_dir, "info", "exclude"))
    # A linked worktree's info/ lives in the common dir: git ignores <worktree gitdir>/info/exclude.
    common = os.path.join(git_dir, "commondir")
    if os.path.isfile(common):
        with open(common, encoding="utf-8") as pointer:
            git_dir = os.path.normpath(os.path.join(git_dir, pointer.readline().strip()))
        if not _trusted_git_dir(project, git_dir):
            return None
    elif linked_worktree_only:
        return None
    if not os.path.isdir(git_dir):
        return None
    exclude = os.path.join(git_dir, "info", "exclude")
    check_plain(git_dir, git_dir, os.path.dirname(exclude), exclude)
    relative = os.path.relpath(project, work_tree).replace(os.sep, "/")
    prefix = "" if relative == "." else "".join("\\" + c if c in "\\*?[" else c for c in relative) + "/"
    return exclude, prefix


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
        output = open(lock_path, "xb")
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
