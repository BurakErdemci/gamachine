"""Cheap diagnostics from the current Unity editor session's log."""

import ntpath
import os
import re
import sys

from .unity_project_presence import _same_dir


def editor_log_path(platform: str | None = None, env=None, home=None) -> str | None:
    """Locate Editor.log without falling back to a previous editor session."""
    try:
        platform = sys.platform if platform is None else platform
        env = os.environ if env is None else env
        if platform == "win32":
            local = env.get("LOCALAPPDATA")
            return ntpath.join(local, "Unity", "Editor", "Editor.log") if local else None
        home = os.path.expanduser("~") if home is None else home
        if platform == "darwin":
            return os.path.join(home, "Library", "Logs", "Unity", "Editor.log")
        return os.path.join(home, ".config", "unity3d", "Editor.log")
    except Exception:
        return None


_BRIDGE_FOLDERS = {"MCPForUnity", "com.coplaydev.unity-mcp"}


def bridge_compile_errors(path: str, limit: int = 5, *, workspace: str | None = None) -> list[str]:
    """Return distinct bridge errors from the latest compile in a bounded tail."""
    return _compile_errors(path, limit, lambda folders: bool(_BRIDGE_FOLDERS.intersection(folders)), workspace)


def project_compile_errors(path: str, limit: int = 5, *, workspace: str | None = None) -> list[str]:
    """Return distinct errors of the project's own scripts (Assets/) from the latest compile."""
    return _compile_errors(path, limit, lambda folders: folders[:1] == ["Assets"], workspace)


_PROJECT_MARKER = re.compile(r"^\s*(?:-projectPath\b|Successfully changed project path to:)(.*)$", re.IGNORECASE)


def _project_in(lines: list[str], previous: str | None = None) -> tuple[str | None, int]:
    last_marker = 0
    for index, line in enumerate(lines):
        match = _PROJECT_MARKER.match(line)
        if match:
            value = match.group(1).strip()
            if not value and index + 1 < len(lines):
                value = lines[index + 1].strip()
            previous = value.strip('"') or None
            last_marker = index + 1
    return previous, last_marker


def _compile_errors(path: str, limit: int, wanted, workspace: str | None = None) -> list[str]:
    try:
        if not path or limit <= 0:
            return []
        with open(path, "rb") as log:
            log.seek(0, os.SEEK_END)
            start = max(0, log.tell() - 2 * 1024 * 1024)
            head = []
            if start and workspace:
                log.seek(0)
                head = log.read(min(start, 64 * 1024)).decode('utf-8', errors='replace').splitlines()
            log.seek(start)
            tail = log.read(2 * 1024 * 1024)
        if start:
            # The tail may begin inside a line; only complete lines are diagnostics.
            tail = tail.partition(b"\n")[2]
        lines = tail.decode("utf-8", errors="replace").splitlines()
        last_compile = 0
        if workspace:
            project, last_compile = _project_in(lines, _project_in(head)[0])
            if not project or not _same_dir(project, workspace):
                return []
        for index, line in enumerate(lines):
            if line.startswith("[ScriptCompilation] Requested script compilation"):
                last_compile = max(last_compile, index + 1)
        errors = []
        seen = set()
        for line in lines[last_compile:]:
            match = re.match(r"^\s*((?:[A-Za-z]:)?[^:\r\n]+?\.cs)\((\d+,\d+)\):\s*(error CS\d+:.*)", line)
            if not match:
                continue
            components = re.split(r"[/\\]", match.group(1))
            if not wanted(components[:-1]):
                continue
            shortened = f"{components[-1]}({match.group(2)}): {match.group(3)}"
            if shortened not in seen:
                seen.add(shortened)
                errors.append(shortened)
                if len(errors) >= limit:
                    break
        return errors
    except Exception:
        return []
