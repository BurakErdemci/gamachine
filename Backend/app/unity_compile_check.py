"""Editorless C# compile check for a Unity project or Gamachine lane.

Reuses Unity's Bee response files (.rsp) and compiled package/Bee reference
assemblies READ-ONLY from a reference project's Library, substitutes the
source-root's own .cs files, and invokes Unity's bundled Roslyn and .NET host
from DotNetSdk or NetCoreRuntime/DotNetSdkRoslyn in a fresh temp directory.

Never writes into any Unity project's Library, Assets, or ProjectSettings.
The editor replay is required. An unavailable player replay is reported with
the editor verdict when the shared inputs and editor cache are usable.
Never raises to model callers. A refusal returns ``"unity_needed"`` with a reason.
"""

from __future__ import annotations

import glob
import graphlib
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import process_tree
import unity_lanes
from package_lock import MCP_PACKAGE_NAME, PACKAGE_LOCK, embedded_mcp_in_lock, package_locks_equal
from path_containment import is_within
from spawn_env import build_spawn_env

logger = logging.getLogger(__name__)

VERDICT_NO_ERRORS = "no_errors_found"
VERDICT_ERRORS = "errors"
VERDICT_UNITY_NEEDED = "unity_needed"

_REFRESH_NOTE = "Before tests or merge, run refresh_unity on these changes and wait for compile_status = clean."
CHECK_NOTE = (
    "Checked a snapshot of Assets C# against cached Unity editor and player inputs. "
    f"Packages, settings and target may be stale. {_REFRESH_NOTE}"
)

MAX_CONCURRENT_CHECKS = 2
DEFAULT_TIMEOUT_S = 60.0
MIN_TIMEOUT_S = 5.0
MAX_TIMEOUT_S = 180.0
DEFAULT_ACQUIRE_TIMEOUT_S = 15.0

_COMPILE_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_CHECKS)

# Well-known Unity 6 Bee DAG directory names, used only as a tie-breaker or
# documented fallback when content-based classification finds nothing.
_FALLBACK_DAGS = {
    "editor": "1900b0aE.dag",
    "player": "1900b0aP.dag",
}

# The file group is lazy and unrestricted: Windows copies get folders like
# "Copy (1)", and a "[^(]" file group dropped those diagnostics (audit C4).
_FILE_DIAG_RE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)(?:,\d+,\d+)?\):\s*"
    r"(?P<sev>error|warning)\s+(?P<code>[A-Za-z]+\d+):\s*(?P<msg>.*)$"
)
_GLOBAL_DIAG_RE = re.compile(
    r"^(?:CSC\s*:\s*)?(?P<sev>error|warning)\s+(?P<code>[A-Za-z]+\d+):\s*(?P<msg>.*)$"
)

_OUTPUT_FLAG_PREFIXES = (
    "out:",
    "refout:",
    "pdb:",
    "doc:",
    "errorlog:",
    "generatedfilesout:",
)

_REF_FLAG_PREFIXES = ("r:", "reference:")
_SINGLE_PATH_FLAG_PREFIXES = (
    "a:",
    "analyzer:",
    "additionalfile:",
    "analyzerconfig:",
    "ruleset:",
    "keyfile:",
    "link:",
    "l:",
    "appconfig:",
    "win32icon:",
    "win32res:",
    "win32manifest:",
    "sourcelink:",
    "addmodule:",
    "lib:",
    "embed:",
)
# Flags whose file csc loads and runs as code (analyzers and source generators).
_EXECUTED_PATH_FLAG_PREFIXES = ("a:", "analyzer:")
_RESOURCE_FLAG_PREFIXES = ("resource:", "res:", "linkresource:", "linkres:")
_SAFE_BOOL_FLAGS = frozenset(
    {
        "checked", "checked+", "checked-",
        "debug", "debug+", "debug-",
        "delaysign", "delaysign+", "delaysign-",
        "deterministic", "deterministic+", "deterministic-",
        "errorendlocation",
        "fullpaths",
        "highentropyva", "highentropyva+", "highentropyva-",
        "noconfig",
        "nologo",
        "nostdlib", "nostdlib+", "nostdlib-",
        "nullable", "nullable+", "nullable-",
        "optimize", "optimize+", "optimize-",
        "parallel", "parallel+", "parallel-",
        "produceoutputs",
        "publicsign", "publicsign+", "publicsign-",
        "refonly",
        "reportanalyzer",
        "unsafe", "unsafe+", "unsafe-",
        "utf8output",
        "warnaserror", "warnaserror+", "warnaserror-",
    }
)
_SAFE_NONPATH_VALUE_FLAGS = frozenset(
    {
        "baseaddress:",
        "checksumalgorithm:",
        "codepage:",
        "d:",
        "debug:",
        "define:",
        "errorreport:",
        "features:",
        "filealign:",
        "keycontainer:",
        "langversion:",
        "m:",
        "main:",
        "modulename:",
        "nowarn:",
        "nullable:",
        "platform:",
        "preferreduilang:",
        "runtimemetadataversion:",
        "subsystemversion:",
        "target:",
        "warn:",
        "warnaserror:",
        "warnaserror+:",
        "warnaserror-:",
    }
)

_FIRSTPASS_ROOTS = ("plugins", "standard assets", "pro standard assets")
_EDITOR_ONLY_PREDEFINED = frozenset(
    {"Assembly-CSharp-Editor", "Assembly-CSharp-Editor-firstpass"}
)

# Files under Packages/ that feed compilation (embedded/local package sources).
_PACKAGE_INPUT_SUFFIXES = (
    ".cs", ".asmdef", ".asmref", ".rsp", ".dll", ".dll.meta", ".asmdef.meta", ".asmref.meta",
)

@dataclass(frozen=True)
class _Budget:
    deadline: float
    cancel: Optional[threading.Event]


# One call spans project discovery, snapshotting, slot acquisition and csc.
# Keep the runner signature usable by callers supplying their own runner.
_BUDGET: ContextVar[Optional[_Budget]] = ContextVar("compile_budget", default=None)


def _checkpoint(reserve: float = 0) -> None:
    budget = _BUDGET.get()
    if budget is not None:
        if budget.cancel is not None and budget.cancel.is_set():
            raise _RefusedTree("compile check cancelled")
        if time.monotonic() + reserve >= budget.deadline:
            raise _RefusedTree("compile check timed out")


class _MissingReplayInput(str):
    """A replay dependency is missing from an otherwise supported response."""


class _RefusedTree(Exception):
    """A scanned tree holds something the check must not follow (a link)."""


@dataclass
class Toolchain:
    unity_version: str
    unity_exe: str
    data_dir: str
    dotnet: str
    csc: str


@dataclass
class CompileCheckResult:
    verdict: str
    reason: str = ""
    source_root: str = ""
    reference_project: str = ""
    targets_checked: List[str] = field(default_factory=list)
    failed_target: Optional[str] = None
    failed_assembly: Optional[str] = None
    assemblies: List[Dict[str, Any]] = field(default_factory=list)
    diagnostics: List[Dict[str, Any]] = field(default_factory=list)
    wall_s: float = 0.0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "source_root": self.source_root,
            "reference_project": self.reference_project,
            "targets_checked": list(self.targets_checked),
            "failed_target": self.failed_target,
            "failed_assembly": self.failed_assembly,
            "assemblies": list(self.assemblies),
            "diagnostics": list(self.diagnostics),
            "wall_s": self.wall_s,
            "note": self.note,
        }

    def format_text(self, max_diagnostics: int = 50) -> str:
        if self.verdict == VERDICT_NO_ERRORS:
            targets = " + ".join(self.targets_checked) or "editor + player"
            warnings = sum(1 for d in self.diagnostics if d.get("severity") == "warning")
            warn_suffix = f", {warnings} warning(s)" if warnings else ""
            lines = [
                f"verdict: {self.verdict} ({targets}, {len(self.assemblies)} assembly check(s){warn_suffix}, {self.wall_s:.2f}s)",
                f"Note: {self.note or CHECK_NOTE}",
            ]
            return "\n".join(lines)

        if self.verdict == VERDICT_ERRORS:
            errors = [d for d in self.diagnostics if d.get("severity") == "error"]
            header = (
                f"verdict: errors (target: {self.failed_target or 'unknown'}, "
                f"assembly: {self.failed_assembly or 'unknown'}, "
                f"{len(errors)} error(s), {self.wall_s:.2f}s)"
            )
            lines = [header, self.note or CHECK_NOTE]
            shown = errors[:max_diagnostics]
            for d in shown:
                lines.append(format_diagnostic(d))
            if len(errors) > len(shown):
                lines.append(f"... and {len(errors) - len(shown)} more error(s)")
            return "\n".join(lines)

        reason = self.reason or "compile check could not be trusted"
        return (
            f"verdict: unity_needed ({reason})\n"
            "Run refresh_unity and check compile_status in Unity for an authoritative compile verdict."
        )


def format_diagnostic(diag: Dict[str, Any]) -> str:
    file_path = diag.get("file") or ""
    line = diag.get("line", 0)
    col = diag.get("col", 0)
    sev = diag.get("severity", "error")
    code = diag.get("code", "")
    msg = diag.get("message", "")
    if file_path:
        return f"{file_path}({line},{col}): {sev} {code}: {msg}"
    return f"{sev} {code}: {msg}"


def _unity_needed(
    reason: str,
    *,
    source_root: str = "",
    reference_project: str = "",
    targets_checked: Optional[List[str]] = None,
    assemblies: Optional[List[Dict[str, Any]]] = None,
    wall_s: float = 0.0,
) -> CompileCheckResult:
    return CompileCheckResult(
        verdict=VERDICT_UNITY_NEEDED,
        reason=reason,
        source_root=source_root,
        reference_project=reference_project,
        targets_checked=list(targets_checked or []),
        assemblies=list(assemblies or []),
        wall_s=round(wall_s, 3),
    )


def _skip_dir(name: str) -> bool:
    return name.startswith(".") or name.endswith("~") or name.lower() == "cvs"


def _is_unity_project_dir(path: str) -> bool:
    return bool(path) and os.path.isdir(os.path.join(path, "Assets")) and os.path.isdir(
        os.path.join(path, "ProjectSettings")
    )


def _norm_text(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8-sig", errors="strict") as fh:
            return fh.read().replace("\r\n", "\n").replace("\r", "\n")
    except OSError:
        return None


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return value[1:-1]
    return value


def _to_posix(path: str) -> str:
    return path.replace("\\", "/")


# ---------------------------------------------------------------- reference resolution

def resolve_reference_project(
    source_root: str,
    reference_project: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve the reference Unity project holding a compiled Library/.

    Derivation when ``reference_project`` is omitted reads only the path, never
    files inside ``source_root`` (a lane can write those: a ``.git`` file used to
    redirect the reference to any project on disk, audit K3):
    1. ``source_root`` is a Gamachine lane ``<project>/.gamachine/lanes/<name>``
       (the layout ``unity_lanes.create_lane`` makes): use ``<project>``.
    2. ``source_root`` is a project root that is not inside any lane and has
       ``Library/Bee/artifacts``: use ``source_root`` itself. The caller treats
       such a reference as writable by the agent (see ``caller_root``).
    """
    if reference_project and reference_project.strip():
        ref = os.path.abspath(reference_project.strip())
        if not _is_unity_project_dir(ref):
            return None, f"reference project is not a Unity project: {ref}"
        return ref, None

    src = os.path.abspath(source_root)
    lanes_dir = os.path.dirname(src)
    gamachine_dir = os.path.dirname(lanes_dir)
    if (
        os.path.basename(lanes_dir).casefold() == "lanes"
        and os.path.basename(gamachine_dir).casefold() == ".gamachine"
    ):
        main_project = os.path.dirname(gamachine_dir)
        if _is_unity_project_dir(main_project):
            return main_project, None
        return None, f"lane's main project is not a Unity project: {main_project}"

    if _inside_lane(src):
        return None, "source_root is inside a Gamachine lane but is not the lane root; it cannot be its own reference"

    if os.path.isdir(os.path.join(src, "Library", "Bee", "artifacts")):
        return src, None

    return None, "reference project with compiled Library/Bee/artifacts could not be found"


def _inside_lane(path: str) -> bool:
    parts = [p.casefold() for p in _to_posix(os.path.abspath(path)).split("/")]
    return any(a == ".gamachine" and b == "lanes" for a, b in zip(parts, parts[1:]))


# ---------------------------------------------------------------- toolchain discovery

def _version_sort_key(path: str) -> Tuple[Tuple[int, str], ...]:
    # Extract the sdk version directory name under DotNetSdk/sdk/<ver>/Roslyn/bincore/csc.dll
    ver = _to_posix(path).split("/")[-4]
    tokens: List[Tuple[int, str]] = []
    for seg in re.split(r"[.\-]", ver):
        if seg.isdigit():
            tokens.append((1, f"{int(seg):012d}"))
        else:
            tokens.append((0, seg))
    return tuple(tokens)


def _data_dir_candidates(unity_exe: str, platform: str) -> List[str]:
    if platform == "darwin":
        contents = os.path.dirname(os.path.dirname(unity_exe))
        return [contents, os.path.join(contents, "Data")]
    return [os.path.join(os.path.dirname(unity_exe), "Data")]


def discover_toolchain(
    reference_project: str,
    *,
    platform: Optional[str] = None,
) -> Tuple[Optional[Toolchain], Optional[str]]:
    """Locate Unity's bundled .NET host and Roslyn csc.dll.

    Prefer DotNetSdk and fall back to the NetCoreRuntime host with the
    DotNetSdkRoslyn compiler used by Unity 6000.0.

    Reuses ``unity_lanes.project_editor_version`` and ``unity_lanes.resolve_unity_exe``.
    On macOS/Linux, returns ``not supported on this platform yet`` if paths are not found.
    """
    plat = platform or sys.platform
    version = unity_lanes.project_editor_version(reference_project)
    if not version:
        reason = "ProjectSettings/ProjectVersion.txt missing or unreadable"
        if plat != "win32":
            return None, f"not supported on this platform yet ({reason})"
        return None, reason

    try:
        unity_exe = unity_lanes.resolve_unity_exe(reference_project)
    except (unity_lanes.LaneError, OSError) as exc:
        if plat != "win32":
            return None, f"not supported on this platform yet (Unity {version} executable not found)"
        return None, f"Unity {version} install not found ({exc})"

    dotnet_name = "dotnet.exe" if plat == "win32" else "dotnet"
    data_dirs = _data_dir_candidates(unity_exe, plat)
    for data_dir in data_dirs:
        dotnet_path = os.path.join(data_dir, "DotNetSdk", dotnet_name)
        if not os.path.isfile(dotnet_path):
            continue
        csc_pattern = os.path.join(data_dir, "DotNetSdk", "sdk", "*", "Roslyn", "bincore", "csc.dll")
        csc_matches = [p for p in glob.glob(csc_pattern) if os.path.isfile(p)]
        if csc_matches:
            csc_matches.sort(key=_version_sort_key, reverse=True)
            return Toolchain(
                unity_version=version,
                unity_exe=unity_exe,
                data_dir=data_dir,
                dotnet=dotnet_path,
                csc=csc_matches[0],
            ), None

    for data_dir in data_dirs:
        dotnet_path = os.path.join(data_dir, "NetCoreRuntime", dotnet_name)
        csc_path = os.path.join(data_dir, "DotNetSdkRoslyn", "csc.dll")
        if os.path.isfile(dotnet_path) and os.path.isfile(csc_path):
            return Toolchain(
                unity_version=version,
                unity_exe=unity_exe,
                data_dir=data_dir,
                dotnet=dotnet_path,
                csc=csc_path,
            ), None

    detail = (
        f"Bundled compiler not found under Unity {version}: tried "
        f"DotNetSdk/{dotnet_name} + DotNetSdk/sdk/*/Roslyn/bincore/csc.dll and "
        f"NetCoreRuntime/{dotnet_name} + DotNetSdkRoslyn/csc.dll"
    )
    if plat != "win32":
        return None, f"not supported on this platform yet ({detail})"
    return None, detail


# ---------------------------------------------------------------- DAG discovery

def _parse_rsp(path: str) -> List[str]:
    with open(path, "r", encoding="utf-8-sig", errors="strict") as fh:
        return [ln.rstrip("\r\n") for ln in fh if ln.strip()]


def _list_dag_rsps(dag_dir: str) -> List[str]:
    try:
        entries = os.listdir(dag_dir)
    except OSError:
        return []
    return sorted(
        f
        for f in entries
        if f.endswith(".rsp") and not f.endswith(".mvfrm.rsp")
    )


def _rsp_target(lines: Sequence[str]) -> Optional[str]:
    if not any(line.lower() in ("-target:library", "/target:library") for line in lines):
        return None
    symbols = _rsp_defined_symbols(lines)
    if "UNITY_EDITOR" in symbols:
        return "editor"
    if any(s.startswith("UNITY_") for s in symbols) or any(
        line.lower().startswith(("-r:", "/r:")) and "unityengine" in line.lower() for line in lines
    ):
        return "player"
    return None


def _platform_symbols(lines: Sequence[str]) -> Set[str]:
    return {s for s in _rsp_defined_symbols(lines)
            if s.startswith("UNITY_STANDALONE") or s in {"UNITY_ANDROID", "UNITY_IOS", "UNITY_WEBGL", "UNITY_WSA"}}


def dag_compile_time(dag_dir: str) -> float:
    """Use a Bee run marker, or the time covered by *all* response files.

    A single recently rewritten response cannot vouch for older assemblies.
    Bee can also leave unchanged responses in place across a full run.
    """
    bee_dir = os.path.dirname(os.path.dirname(dag_dir))
    name = os.path.basename(dag_dir)
    markers = [_project_path(bee_dir, name + suffix) for suffix in ("", "_fsmtime")]
    run = max((os.path.getmtime(path) for path in markers if os.path.isfile(path)), default=0.0)
    if run:
        return run
    times = []
    for rsp in _list_dag_rsps(dag_dir):
        _checkpoint()
        times.append(os.path.getmtime(_project_path(dag_dir, rsp)))
    return min(times, default=0.0)


def discover_dags(reference_project: str) -> Tuple[Dict[str, str], Optional[str]]:
    """Find editor and player Bee DAG folders under reference_project/Library/Bee/artifacts.

    Discovery is content-based: inspects ``*.dag`` subdirectories' ``.rsp`` files
    (preferring ``Assembly-CSharp.rsp``) for ``-define:UNITY_EDITOR`` (editor) vs
    no ``UNITY_EDITOR`` (player). Falls back to well-known Unity 6 names
    ``1900b0aE.dag`` / ``1900b0aP.dag`` if content classification finds nothing.
    """
    artifacts_dir = _project_path(os.path.abspath(reference_project), "Library", "Bee", "artifacts")
    if not os.path.isdir(artifacts_dir):
        return {}, "reference Library/Bee/artifacts not found; compile once in Unity first"

    platforms: Dict[str, Set[str]] = {}
    editor_only_dags = set()
    candidates: Dict[str, List[Tuple[float, bool, bool, str, str]]] = {
        "editor": [],
        "player": [],
    }

    try:
        entries = sorted(os.listdir(artifacts_dir))
    except OSError as exc:
        return {}, f"cannot read reference Library/Bee/artifacts: {exc}"

    for entry in entries:
        _checkpoint()
        if not entry.endswith(".dag"):
            continue
        dag_path = _project_path(artifacts_dir, entry)
        if not os.path.isdir(dag_path):
            continue
        rsps = _list_dag_rsps(dag_path)
        if not rsps:
            continue

        has_default = "Assembly-CSharp.rsp" in rsps
        probe_order = (["Assembly-CSharp.rsp"] if has_default else []) + [
            r for r in rsps if r != "Assembly-CSharp.rsp"
        ]
        kind: Optional[str] = None
        for rsp_name in probe_order[:10]:
            lines = _parse_rsp(_project_path(dag_path, rsp_name))
            kind = _rsp_target(lines)
            if kind is not None:
                platforms[dag_path] = _platform_symbols(lines)
                break
        if kind is None:
            continue

        if kind == "editor" and "Assembly-CSharp-Editor.rsp" in rsps:
            editor_only_dags.add(dag_path)

        # Newest compile wins: Unity leaves old *.dag folders behind, and an old
        # one still holding Assembly-CSharp.rsp used to beat the current DAG.
        is_fallback = entry == _FALLBACK_DAGS[kind]
        candidates[kind].append((dag_compile_time(dag_path), is_fallback, has_default, entry, dag_path))

    found: Dict[str, str] = {}
    for kind in ("editor", "player"):
        if candidates[kind]:
            ranked = sorted(candidates[kind], reverse=True)
            if kind == "editor" and editor_only_dags:
                # A player response that declares UNITY_EDITOR can look like
                # an editor cache. Prefer a DAG with an editor-only assembly.
                ranked = [item for item in ranked if item[4] in editor_only_dags]
            if kind == "player" and "editor" in found:
                editor_platform = platforms.get(found["editor"], set())
                ranked = [item for item in ranked if platforms[item[4]] == editor_platform]
                if not ranked:
                    return found, "cached editor and player platforms do not match"
            found[kind] = ranked[0][4]
        else:
            fallback = os.path.join(artifacts_dir, _FALLBACK_DAGS[kind])
            if os.path.isdir(fallback) and _list_dag_rsps(fallback):
                found[kind] = fallback

    return found, None


# ---------------------------------------------------------------- source & asmdef scanning

def _is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _project_path(root: str, *parts: str) -> str:
    """Check containment before inspecting a manifest path or a compiler input."""
    path = os.path.abspath(os.path.join(root, *parts))
    try:
        inside = os.path.commonpath([os.path.normcase(root), os.path.normcase(path)]) == os.path.normcase(root)
    except ValueError:
        inside = False
    if not inside:
        raise _RefusedTree(f"path outside project: {path}")
    current = root
    for part in os.path.relpath(path, root).split(os.sep):
        current = os.path.join(current, part)
        if _is_link(current):
            raise _RefusedTree(f"{current} is a symlink/junction; links are not followed")
    return path


def _walk_files(project: str, top: str) -> Dict[str, str]:
    """Return {posix path relative to project: abs path} for every file under ``top``.

    Never follows a symlink or junction: os.walk follows junctions on Windows,
    which let a link under Assets/ compile and echo a file from outside the
    workspace (audit K2). A link anywhere in the tree raises ``_RefusedTree``.
    Hidden and ``~`` folders are skipped as Unity skips them.
    """
    if _is_link(top):
        raise _RefusedTree(f"{_to_posix(os.path.relpath(top, project))} is a symlink/junction; links are not followed")
    out: Dict[str, str] = {}
    if not os.path.isdir(top):
        return out
    stack = [top]
    while stack:
        _checkpoint()
        current = stack.pop()
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            _checkpoint()
            if entry.name.startswith("."):
                continue
            if entry.is_symlink() or entry.is_junction():
                rel = _to_posix(os.path.relpath(entry.path, project))
                raise _RefusedTree(f"{rel} is a symlink/junction; links are not followed")
            if entry.is_dir():
                if not _skip_dir(entry.name):
                    stack.append(entry.path)
            elif entry.is_file():
                out[_to_posix(os.path.relpath(entry.path, project))] = entry.path
    return out


def _matching(files: Dict[str, str], *suffixes: str) -> Dict[str, str]:
    return {rel: path for rel, path in files.items() if rel.lower().endswith(suffixes)}


def find_asmdefs(assets: Dict[str, str]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str], Optional[str]]:
    files = _matching(assets, ".asmdef")
    by_dir: Dict[str, Dict[str, Any]] = {}
    raw_by_file: Dict[str, str] = {}
    names = set()
    for rel, abs_path in files.items():
        _checkpoint()
        text = _norm_text(abs_path)
        if text is None:
            return {}, {}, f"cannot read asmdef: {rel}"
        raw_by_file[rel] = text
        try:
            data = json.loads(text)
        except ValueError as exc:
            return {}, {}, f"invalid JSON in asmdef {rel}: {exc}"
        if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
            return {}, {}, f"asmdef missing valid name: {rel}"
        if not re.fullmatch(r"[\w. -]+", data["name"]) or data["name"] in (".", ".."):
            return {}, {}, f"unsupported assembly name in {rel}"
        name = data["name"].casefold()
        if name in names:
            return {}, {}, f"duplicate assembly name {data['name']} in {rel}"
        names.add(name)
        dir_rel = rel.rsplit("/", 1)[0]
        if dir_rel in by_dir:
            return {}, {}, f"multiple asmdef files in same directory: {dir_rel}"
        by_dir[dir_rel] = data
    return by_dir, raw_by_file, None


def assign_sources(assets: Dict[str, str], asmdefs_by_dir: Dict[str, Dict[str, Any]]) -> Dict[str, List[str]]:
    """Map {assembly_name: [posix_rel_cs_paths]} using Unity predefined-assembly & asmdef rules."""
    out: Dict[str, List[str]] = {}
    dirs_sorted = sorted(asmdefs_by_dir, key=len, reverse=True)
    for rel in sorted(assets):
        _checkpoint()
        if rel.lower().endswith(".cs"):
            owner = next((d for d in dirs_sorted if rel.startswith(d + "/")), None)
            if owner is not None:
                name = asmdefs_by_dir[owner]["name"]
            else:
                segs = rel.split("/")[1:-1]
                is_editor = any(s.lower() == "editor" for s in segs)
                is_firstpass = bool(segs) and segs[0].lower() in _FIRSTPASS_ROOTS
                if is_editor and is_firstpass:
                    name = "Assembly-CSharp-Editor-firstpass"
                elif is_editor:
                    name = "Assembly-CSharp-Editor"
                elif is_firstpass:
                    name = "Assembly-CSharp-firstpass"
                else:
                    name = "Assembly-CSharp"
            out.setdefault(name, []).append(rel)
    return out


# ---------------------------------------------------------------- ProjectSettings parsing

def _parse_yaml_string_map(text: str, key: str) -> Optional[Dict[str, str]]:
    """Extract a 2-space-indented YAML mapping (e.g. scriptingDefineSymbols) from ProjectSettings.asset."""
    m = re.search(rf"^  {re.escape(key)}:(.*)$", text, re.M)
    if not m:
        return None
    inline = m.group(1).strip()
    if inline == "{}":
        return {}
    if inline:
        # Non-empty inline value we do not parse -> preserve verbatim under sentinel key
        return {"__raw__": inline}
    result: Dict[str, str] = {}
    pos = m.end()
    for line in text[pos:].splitlines():
        if not line:
            continue
        if not line.startswith("    "):
            if line.startswith("  ") and not line.startswith("   "):
                break
            if not line.startswith(" "):
                break
            continue
        entry = re.match(r"^    ([^:\r\n]+?):\s*(.*)$", line)
        if entry:
            k = entry.group(1).strip().strip("'\"")
            v = entry.group(2).strip().strip("'\"")
            result[k] = v
    return result


def _rsp_defined_symbols(rsp_lines: Sequence[str]) -> Set[str]:
    symbols = set()
    for line in rsp_lines:
        args, _ = _split_rsp_line(line)
        for arg in args:
            flag = _split_flag(arg)
            if flag and flag[1] in ("define:", "d:"):
                symbols.update(s for s in re.split(r"[;,\s]+", flag[2].replace('"', '')) if s)
    return symbols


def _file_sha256(path: str) -> str:
    with open(path, "rb") as fh:
        digest = hashlib.sha256()
        while chunk := fh.read(1024 * 1024):
            _checkpoint()
            digest.update(chunk)
        return digest.hexdigest()


def _same_content(a: str, b: str) -> bool:
    # Checkout conversion is expected for source text only. Preserve every
    # other byte, including malformed UTF-8, BOMs and binary package inputs.
    if a.lower().endswith((".cs", ".asmdef", ".asmref", ".rsp", ".json", ".meta")):
        with open(a, "rb") as left, open(b, "rb") as right:
            return left.read().replace(b"\r\n", b"\n") == right.read().replace(b"\r\n", b"\n")
    return os.path.getsize(a) == os.path.getsize(b) and _file_sha256(a) == _file_sha256(b)


def _package_input(rel: str) -> bool:
    return rel.lower().endswith(_PACKAGE_INPUT_SUFFIXES) or rel.rsplit("/", 1)[-1] == "package.json"


def _package_inputs(project: str, *, exclude_mcp: bool) -> Dict[str, str]:
    """{posix rel: abs} of compile inputs under Packages/."""
    mcp_prefix = os.path.normcase(os.path.join("Packages", MCP_PACKAGE_NAME, ""))
    return {
        rel: path
        for rel, path in _walk_files(project, os.path.join(project, "Packages")).items()
        if _package_input(rel) and not (exclude_mcp and os.path.normcase(rel).startswith(mcp_prefix))
    }


def _first_content_difference(src_files: Dict[str, str], ref_files: Dict[str, str]) -> Optional[str]:
    if set(src_files) != set(ref_files):
        return sorted(set(src_files) ^ set(ref_files))[0]
    for rel in sorted(src_files):
        _checkpoint()
        a, b = src_files[rel], ref_files[rel]
        if os.path.normcase(a) != os.path.normcase(b) and not _same_content(a, b):
            return rel
    return None


def _local_package_inputs(project: str, manifest_text: str) -> Dict[str, str]:
    """Include project-local file dependencies in both comparison and freshness checks."""
    deps = json.loads(manifest_text).get("dependencies", {})
    if not isinstance(deps, dict):
        raise _RefusedTree("Packages/manifest.json dependencies cannot be parsed")
    files = {}
    for name, spec in sorted(deps.items()):
        if not isinstance(spec, str) or not spec.startswith("file:"):
            continue
        path = _project_path(project, "Packages", spec[5:])
        key = f"local package {name}"
        if os.path.isdir(path):
            inputs = _walk_files(project, path)
            files.update({f"{key}/{rel}": p for rel, p in inputs.items() if _package_input(rel)})
        elif os.path.isfile(path):
            files[key] = path
        else:
            raise _RefusedTree(f"{key} missing")
    return files


def _package_response(lines: Sequence[str]) -> bool:
    """An unmatched Bee response must identify itself as package code."""
    found = False
    for line in lines:
        args, error = _split_rsp_line(line)
        if error:
            return False
        for arg in args:
            path = _to_posix(_unquote(arg)).lower()
            if not path.endswith(".cs") or arg.startswith(("-", "/")):
                continue
            if not path.startswith(("packages/", "library/packagecache/")):
                return False
            found = True
    return found


def _newer_than_compile(paths: Dict[str, str], compiled_at: float) -> Optional[str]:
    for rel in sorted(paths):
        _checkpoint()
        try:
            if os.path.getmtime(paths[rel]) > compiled_at:
                return rel
        except OSError:
            return rel
    return None


def _matches_prior_commit(project: str, path: str, compiled_at: float, *, lock=False) -> bool:
    """Corroborate an unchanged resave with the last committed file, without filters or fetches."""
    if not os.path.isdir(_project_path(project, ".git")):
        return False
    budget = _BUDGET.get()
    timeout = min(2.0, budget.deadline - time.monotonic()) if budget else 2.0
    if timeout <= 0:
        return False
    flags = ("--no-optional-locks", "--no-lazy-fetch", "--no-replace-objects")
    try:
        result = unity_lanes._git(
            project, *flags,
            "log", "-1", "--format=%ct", "--raw", "--no-abbrev", "--no-renames",
            "--no-ext-diff", "--no-textconv", "--no-show-signature", "HEAD", "--", path,
            timeout=timeout, utf8=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    match = re.fullmatch(
        r"(\d+)\s+:\d+ 100644 [0-9a-f]+ ([0-9a-f]+) [AM]\t" + re.escape(path),
        result.stdout.strip(),
    )
    if result.returncode or not match or int(match[1]) >= int(compiled_at):
        return False
    with open(_project_path(project, path), "rb") as stream:
        content = stream.read()
    if lock:
        try:
            blob = unity_lanes._git(project, *flags, "cat-file", "blob", match[2],
                                    binary=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return False
        return blob.returncode == 0 and package_locks_equal(content, blob.stdout)
    digest = hashlib.sha256 if len(match[2]) == 64 else hashlib.sha1
    return digest(b"blob %d\0" % len(content) + content).hexdigest() == match[2]


# ---------------------------------------------------------------- staleness gate

def check_staleness(
    source_root: str,
    reference_project: str,
    dags: Dict[str, str],
    targets: Sequence[str],
    snapshot: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Dict[str, List[str]] | str]], Optional[Dict[str, List[str]]], Optional[str]]:
    """Prepare a replay, declining known incompatible inputs.

    Returns (responses by target, source paths by assembly, refusal reason).
    Player-only response issues are returned as a string in place of that
    target's responses. A refusal reason prevents replay of either target.
    A symlink/junction under Assets/, Packages/ or ProjectSettings/ of either
    project is a staleness reason: the check never reads through links.
    """
    try:
        return _check_staleness(source_root, reference_project, dags, targets, snapshot)
    except _RefusedTree as exc:
        return None, None, f"refused: {exc}"
    except OSError as exc:
        return None, None, f"cannot scan project files: {exc}"


def _check_staleness(
    source_root: str,
    reference_project: str,
    dags: Dict[str, str],
    targets: Sequence[str],
    snapshot: Optional[str],
) -> Tuple[Optional[Dict[str, Dict[str, List[str]] | str]], Optional[Dict[str, List[str]]], Optional[str]]:
    for project in {source_root, reference_project}:
        for top, name in (("ProjectSettings", "ProjectVersion.txt"), ("ProjectSettings", "ProjectSettings.asset"),
                          ("Packages", "manifest.json"), ("Packages", "packages-lock.json")):
            _project_path(project, top, name)

    # ProjectVersion.txt
    src_ver_txt = _norm_text(os.path.join(source_root, "ProjectSettings", "ProjectVersion.txt"))
    ref_ver_txt = _norm_text(os.path.join(reference_project, "ProjectSettings", "ProjectVersion.txt"))
    if src_ver_txt is None or ref_ver_txt is None:
        return None, None, "ProjectSettings/ProjectVersion.txt missing"
    if src_ver_txt.strip() != ref_ver_txt.strip():
        return None, None, "ProjectSettings/ProjectVersion.txt differs from reference project"

    src_lock, ref_lock = (
        unity_lanes._tracked_lock_path(project) if os.path.lexists(_project_path(project, ".git")) else PACKAGE_LOCK
        for project in (source_root, reference_project)
    )
    manifest = "Packages/manifest.json"
    src_manifest = _project_path(source_root, manifest)
    ref_manifest = _project_path(reference_project, manifest)
    if not (os.path.isfile(src_manifest) and os.path.isfile(ref_manifest)):
        return None, None, f"{manifest} missing"
    if not _same_content(src_manifest, ref_manifest):
        return None, None, f"{manifest} differs from reference project"

    src_path = _project_path(source_root, src_lock)
    ref_path = _project_path(reference_project, ref_lock)
    src_exists, ref_exists = os.path.isfile(src_path), os.path.isfile(ref_path)
    if src_exists != ref_exists:
        return None, None, f"{ref_lock} differs from reference project"
    exclude_mcp = False
    if src_exists:
        with open(src_path, "rb") as src, open(ref_path, "rb") as ref:
            src_bytes, ref_bytes = src.read(), ref.read()
        if (src_bytes.replace(b"\r\n", b"\n") != ref_bytes.replace(b"\r\n", b"\n")
                and not package_locks_equal(src_bytes, ref_bytes)):
            return None, None, f"{ref_lock} differs from reference project"
        exclude_mcp = embedded_mcp_in_lock(ref_bytes) or embedded_mcp_in_lock(src_bytes)

    # Embedded packages are compiled by Unity from their sources; the check only
    # reuses the reference's compiled package dlls, so any source difference
    # would give a false verdict (audit C1/C2).
    manifest_text = _norm_text(ref_manifest) or ""
    src_pkg_inputs = _package_inputs(source_root, exclude_mcp=exclude_mcp)
    src_pkg_inputs.update(_local_package_inputs(source_root, manifest_text))
    if source_root == reference_project:
        ref_pkg_inputs = src_pkg_inputs
    else:
        ref_pkg_inputs = _package_inputs(reference_project, exclude_mcp=exclude_mcp)
        ref_pkg_inputs.update(_local_package_inputs(reference_project, manifest_text))
    pkg_diff = _first_content_difference(src_pkg_inputs, ref_pkg_inputs)
    if pkg_diff:
        return None, None, f"{pkg_diff} differs from reference project (package sources compile only in Unity)"
    src_assets = _walk_files(source_root, os.path.join(source_root, "Assets"))
    ref_assets = src_assets if source_root == reference_project else _walk_files(
        reference_project, os.path.join(reference_project, "Assets")
    )
    src_rsps = _matching(src_assets, ".rsp")
    ref_rsps = _matching(ref_assets, ".rsp")
    if set(src_rsps) != set(ref_rsps):
        diff = sorted(set(src_rsps) ^ set(ref_rsps))
        return None, None, f"Assets rsp file differs from reference project: {diff[0]}"
    for rel, src_path in src_rsps.items():
        if not _same_content(src_path, ref_rsps[rel]):
            return None, None, f"{rel} differs from reference project"

    # Compare the entire file, including settings added by newer Unity versions.
    settings = "ProjectSettings/ProjectSettings.asset"
    src_ps = _norm_text(os.path.join(source_root, settings))
    ref_ps = _norm_text(os.path.join(reference_project, settings))
    if not src_ps or not ref_ps:
        return None, None, f"{settings} missing"
    if src_ps != ref_ps:
        return None, None, f"{settings} differs from reference project"

    # Do not pick a build group on Unity's behalf. Inconsistent maps cannot
    # be validated against a single pair of cached targets.
    defines = _parse_yaml_string_map(src_ps, "scriptingDefineSymbols") or {}
    groups = {frozenset(filter(None, value.split(";"))) for value in defines.values()}
    if "__raw__" in defines or len(groups) > 1:
        return None, None, "ambiguous scriptingDefineSymbols in ProjectSettings.asset"
    expected = next(iter(groups), frozenset())
    unsafe = re.search(r"^  allowUnsafeCode: ([01])\s*$", src_ps, re.M)
    csc = next((p for rel, p in src_rsps.items() if rel.lower() == "assets/csc.rsp"), None)
    csc_lines = _parse_rsp(csc) if csc else []
    expected = expected | _rsp_defined_symbols(csc_lines)

    # Any .asmref files (not modelled)
    src_asmrefs = _matching(src_assets, ".asmref")
    ref_asmrefs = _matching(ref_assets, ".asmref")
    all_asmrefs = sorted(set(src_asmrefs) | set(ref_asmrefs))
    if all_asmrefs:
        return None, None, f"asmref files are not modelled: {all_asmrefs[0]}"

    # Any .asmdef differs OR uses unmodelled features
    src_asmdefs, src_asmdef_raw, err = find_asmdefs(src_assets)
    if err:
        return None, None, err
    _, ref_asmdef_raw, ref_err = find_asmdefs(ref_assets)
    if ref_err:
        return None, None, f"reference {ref_err}"
    if set(src_asmdef_raw) != set(ref_asmdef_raw):
        diff = sorted(set(src_asmdef_raw) ^ set(ref_asmdef_raw))
        return None, None, f"asmdef differs from reference project: {diff[0]}"
    for rel, text in sorted(src_asmdef_raw.items()):
        if text != ref_asmdef_raw[rel]:
            return None, None, f"asmdef differs from reference project: {rel}"
    meta_diff = _first_content_difference(
        _matching(src_assets, ".asmdef.meta"), _matching(ref_assets, ".asmdef.meta")
    )
    if meta_diff:
        return None, None, f"assembly metadata differs from reference project: {meta_diff}"
    for dir_rel, data in sorted(src_asmdefs.items()):
        if data.get("defineConstraints"):
            return None, None, f"asmdef uses defineConstraints (not modelled): {dir_rel}/{data['name']}"
        if data.get("versionDefines"):
            return None, None, f"asmdef uses versionDefines (not modelled): {dir_rel}/{data['name']}"
        if (data.get("includePlatforms") or data.get("excludePlatforms")) and not _is_editor_only_asmdef(data):
            return None, None, f"asmdef uses platform lists (not modelled): {dir_rel}/{data['name']}"

    # Precompiled .dll files under Assets/
    src_dlls = _matching(src_assets, ".dll", ".dll.meta")
    ref_dlls = _matching(ref_assets, ".dll", ".dll.meta")
    dll_diff = _first_content_difference(src_dlls, ref_dlls)
    if dll_diff:
        return None, None, f"precompiled dll under Assets differs from reference project: {dll_diff}"

    # Timestamps can indicate stale structural inputs. They cannot establish
    # that two independent Bee builds describe Unity's current state.
    structural: Dict[str, str] = {}
    for rel in (settings, "ProjectSettings/ProjectVersion.txt", manifest, ref_lock):
        path = os.path.join(reference_project, *rel.split("/"))
        if os.path.isfile(path):
            structural[rel] = path
    structural.update(ref_pkg_inputs)
    structural.update(ref_rsps)
    structural.update(_matching(ref_assets, ".asmdef", ".asmdef.meta"))
    structural.update(ref_dlls)

    sources = assign_sources(src_assets, src_asmdefs)
    if not sources:
        return None, None, "no Assets C# sources to check"
    removed = set(assign_sources(ref_assets, src_asmdefs)) - set(sources)
    if removed:
        return None, None, f"project assembly lost its last source: {sorted(removed)[0]}"

    editor_only = editor_only_assemblies(src_asmdefs)
    responses = {}
    for target in targets:
        dag_dir = dags.get(target)
        if not dag_dir:
            return None, None, f"no {target} Bee response files found in reference Library"
        compiled_at = dag_compile_time(dag_dir)
        candidates = structural.copy()
        newer = _newer_than_compile(candidates, compiled_at)
        while newer:
            # Unity can reorder the package lock or resave player settings.
            # In either case a commit must corroborate the cached inputs.
            if newer == ref_lock:
                same = _matches_prior_commit(reference_project, newer, compiled_at, lock=True)
            elif newer == settings and target == "player" and "editor" in responses:
                same = _matches_prior_commit(reference_project, newer, compiled_at)
            else:
                break
            if not same:
                break
            del candidates[newer]
            newer = _newer_than_compile(candidates, compiled_at)
        if newer:
            reason = f"reference project's {newer} changed after its last Unity {target} compile"
            if target == "editor":
                return None, None, reason
            # A player build is often weeks older than the editor compile that vouches for
            # these same inputs, so only the player replay is given up.
            responses[target] = reason
            continue

        target_sources = _target_sources(sources, target, editor_only)
        cached = _cached_responses(dag_dir, target, target_sources, editor_only, expected, unsafe, csc_lines,
                                   not csc and os.path.getmtime(os.path.join(reference_project, "Assets")) > compiled_at)
        if isinstance(cached, str) and target == "editor":
            return None, None, cached
        responses[target] = cached

    if snapshot:
        previous_cost = 0.0
        for paths in sources.values():
            for rel in paths:
                # On slow disks even opening one more file can exhaust the
                # budget. Reserve the last observed copy cost before starting.
                _checkpoint(previous_cost)
                start = time.monotonic()
                _snapshot_source(source_root, rel, snapshot)
                previous_cost = time.monotonic() - start
        _checkpoint()
    return responses, sources, None


def _cached_responses(
    dag_dir, target, sources, editor_only, expected, unsafe, csc_lines, possible_deletion,
) -> Dict[str, List[str]] | str:
    # Deleting Assets/csc.rsp updates its parent, not any surviving file.
    injected = _unity_package_defines(dag_dir) if possible_deletion else None
    responses = {}
    for name in sources:
        rsp_path = _project_path(dag_dir, f"{name}.rsp")
        if not os.path.isfile(rsp_path):
            return f"no reference rsp for assembly {name} in {target} target"
        lines = _parse_rsp(rsp_path)
        if target == "player" and "UNITY_EDITOR" in _rsp_defined_symbols(lines):
            return f"player response defines UNITY_EDITOR for {name}"
        extra = _project_path(dag_dir, f"{name}.rsp2")
        if os.path.isfile(extra) and _parse_rsp(extra):
            raise _RefusedTree(f"additional compiler response is not supported: {name}.rsp2")
        responses[name] = lines
        mismatch = _response_mismatch(
            lines, expected, unsafe if name == "Assembly-CSharp" else None, csc_lines,
            injected.get(name in editor_only, set()) if injected is not None else None,
        )
        if mismatch:
            return f"{mismatch} in last Unity {target} response for {name}"

    # Comparing two live trees cannot reveal an assembly removed from both.
    # Never substitute its old Bee reference for a fresh build.
    for rsp in _list_dag_rsps(dag_dir):
        _checkpoint()
        name = rsp[:-4]
        if name not in responses and not _package_response(_parse_rsp(_project_path(dag_dir, rsp))):
            return f"unmatched assembly {name} in last Unity {target} compile"
    return responses


def _snapshot_source(root: str, rel: str, snapshot: str) -> None:
    """Check the open file's identity before reading it, then use only its copy."""
    if any(ch in rel for ch in '"\r\n\\*?'):
        raise _RefusedTree(f"unsupported source path: {rel!r}")
    src = _project_path(root, rel)
    dest = os.path.join(snapshot, rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    before = os.lstat(src)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise _RefusedTree(f"expected an unlinked regular source: {rel}")
    with open(src, "rb") as fh:
        if not os.path.samestat(before, os.fstat(fh.fileno())) or not is_within(src, root):
            raise _RefusedTree(f"source changed during scan: {rel}")
        with open(dest, "xb") as copy:
            while chunk := fh.read(1024 * 1024):
                _checkpoint()
                copy.write(chunk)
        after = os.fstat(fh.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise _RefusedTree(f"source changed during copy: {rel}")


def _unity_package_defines(dag_dir: str) -> Dict[bool, Set[str]]:
    """Find symbols Unity supplied across packages before response-file options.

    Editor-only assemblies can target a different framework from runtime code
    in the very same DAG. Intersect within each profile so a package's own
    versionDefines cannot enlarge the common set.
    """
    bee = os.path.dirname(os.path.dirname(dag_dir))
    name = os.path.basename(dag_dir).removesuffix(".dag")
    path = _project_path(bee, name + "-inputdata.json")
    if not os.path.isfile(path):
        return {}
    with open(path, "rb") as stream:
        data = json.load(stream).get("ScriptCompilationBuildProgram.Data.ScriptCompilationData", {})
    groups: Dict[bool, List[Set[str]]] = {}
    for assembly in data.get("Assemblies", []):
        _checkpoint()
        files = assembly.get("SourceFiles")
        if not files or not all(_to_posix(f).startswith(("Packages/", "Library/PackageCache/")) for f in files):
            continue
        symbols = set(assembly["Defines"])
        symbols.difference_update(_rsp_defined_symbols(assembly.get("CustomCompilerOptions") or []))
        editor_only = "UNITY_EDITOR_ONLY_COMPILATION" in symbols
        groups.setdefault(editor_only, []).append(symbols)
    return {profile: set.intersection(*sets) for profile, sets in groups.items() if len(sets) > 1}


_BUILTIN_DEFINE = re.compile(
    r"UNITY_(?:\d+(?:_\d+)*(?:_OR_NEWER)?|EDITOR(?:_WIN|_OSX|_LINUX)?|STANDALONE(?:_WIN|_OSX|_LINUX)?"
    r"|ANDROID|IOS|WEBGL|WSA|ASSERTIONS|INCLUDE_TESTS|64|32|PRO_LICENSE)"
    r"|DEBUG|TRACE|DEVELOPMENT_BUILD|NET(?:_STANDARD)?_[0-9_]+|CSHARP_\d+_OR_LATER"
)


def _response_mismatch(lines, expected, unsafe, csc_lines, injected: Optional[Set[str]]) -> Optional[str]:
    # A deleted csc.rsp leaves no timestamp. Never replay an unexplained
    # custom define from the cache, even if every surviving file is old.
    symbols = _rsp_defined_symbols(lines)
    if expected - symbols:
        return f"missing defines: {', '.join(sorted(expected - symbols))}"
    if injected is not None:
        unknown = {s for s in symbols - expected - injected if not _BUILTIN_DEFINE.fullmatch(s)}
        if unknown:
            return f"unverified defines: {', '.join(sorted(unknown))}"
    if unsafe:
        enabled = False
        for line in lines:
            if line.lower().lstrip("-/") in ("unsafe", "unsafe+", "unsafe-"):
                enabled = not line.endswith("-")
        if enabled != (unsafe.group(1) == "1"):
            return "allowUnsafeCode does not match -unsafe"
    for raw in csc_lines:
        token = raw.strip()
        if not token or token.startswith("#"):
            continue
        if token.lower().startswith(("-define:", "/define:")):
            if _rsp_defined_symbols([token]) <= symbols:
                continue
        elif token in lines:
            continue
        return f"Assets/csc.rsp option missing: {token}"
    return None


def _is_editor_only_asmdef(data: Dict[str, Any]) -> bool:
    return data.get("includePlatforms") == ["Editor"] and not data.get("excludePlatforms")


def editor_only_assemblies(asmdefs_by_dir: Dict[str, Dict[str, Any]]) -> Set[str]:
    """Assemblies Unity leaves out of player builds: the predefined editor ones and Editor-only asmdefs."""
    names = set(_EDITOR_ONLY_PREDEFINED)
    names.update(data["name"] for data in asmdefs_by_dir.values() if _is_editor_only_asmdef(data))
    return names


def _target_sources(
    sources: Dict[str, List[str]],
    target: str,
    editor_only: Optional[Set[str]] = None,
) -> Dict[str, List[str]]:
    # Unity decides editor-only by platform, never by name: an asmdef named
    # "Game-Editor" without includePlatforms is a player assembly (audit C5).
    if target == "player":
        skip = _EDITOR_ONLY_PREDEFINED if editor_only is None else editor_only
        return {name: files for name, files in sources.items() if name not in skip}
    return dict(sources)


# ---------------------------------------------------------------- rsp rewriting & ordering

def _extract_ref_assembly_name(path: str) -> Optional[str]:
    norm = _to_posix(path)
    base = norm.rsplit("/", 1)[-1]
    if base.endswith(".ref.dll"):
        return base[: -len(".ref.dll")]
    if base.endswith(".dll"):
        return base[: -len(".dll")]
    return None


def _resolve_allowed_rsp_path(
    raw_path: str,
    abs_ref: str,
    allowed_roots: Sequence[str],
) -> Optional[str]:
    path = _unquote(raw_path.strip())
    if not path or any(c in path for c in '";,*?\r\n'):
        return None
    joined = os.path.abspath(os.path.join(abs_ref, path))
    for root in allowed_roots:
        try:
            checked = _project_path(root, joined)
        except _RefusedTree:
            continue
        if not _is_link(root) and is_within(checked, root):
            return os.path.realpath(checked)
    return None


def _split_flag(line: str) -> Optional[Tuple[str, str, str]]:
    """If line is `-opt:value` or `/opt:value`, return (prefix_with_colon, opt_lower_with_colon, value)."""
    if not line or line[0] not in ("-", "/"):
        return None
    colon = line.find(":")
    if colon <= 1:
        return None
    prefix = line[: colon + 1]
    opt_lower = line[1 : colon + 1].lower()
    value = line[colon + 1 :]
    return prefix, opt_lower, value


def _split_rsp_line(line: str) -> Tuple[List[str], Optional[str]]:
    """Split one response-file line into arguments the way csc does.

    csc treats whitespace outside double quotes as an argument separator inside
    a response file line, so "-nowarn:1701 -analyzer:C:/x.dll" is two arguments
    (measured with Unity's csc, audit K1). Escaped quotes and '#' comments are
    refused rather than modelled. Quotes stay in the returned arguments.
    """
    if '\\"' in line:
        return [], "escaped quote"
    tokens: List[str] = []
    cur: List[str] = []
    in_quotes = False
    for ch in line:
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes and ch.isspace():
            if cur:
                tokens.append("".join(cur))
                cur = []
            continue
        elif not in_quotes and ch == "#":
            return [], "'#' outside quotes"
        cur.append(ch)
    if in_quotes:
        return [], "unbalanced quote"
    if cur:
        tokens.append("".join(cur))
    return tokens, None


def _path_list(raw_val: str) -> List[str]:
    """Split a csc file-list value on ',' / ';' outside quotes and drop the quotes, as csc does."""
    parts: List[str] = []
    cur: List[str] = []
    in_quotes = False
    for ch in raw_val:
        if ch == '"':
            in_quotes = not in_quotes
            continue
        if not in_quotes and ch in ",;":
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    parts.append("".join(cur).strip())
    return parts


def rewrite_rsp_lines(
    rsp_lines: Sequence[str],
    *,
    assembly_name: str,
    source_files: Sequence[str],
    project_assemblies: Set[str],
    source_root: str,
    reference_project: str,
    tmp_dir: str,
    unity_data_dir: Optional[str] = None,
    reference_writable: bool = False,
    dependencies: Optional[Set[str]] = None,
) -> Tuple[List[str], Optional[str]]:
    """Rewrite a reference Bee .rsp into an isolated response file writing only into tmp_dir.

    - Splits every line into arguments like csc and judges each argument alone.
    - Rejects any ``@include`` argument and any unexpected non-flag non-``.cs`` entry.
    - Strips original ``.cs`` source arguments and all output-file flags (``-out``, ``-refout``, ``-pdb``, ...).
    - Requires every path-bearing flag to carry exactly one path that resolves via
      ``realpath`` inside ``<reference_project>/Library``, ``<reference_project>/Packages``
      or ``unity_data_dir`` and exists there; else a ``unity_needed`` reason.
    - When ``reference_writable`` (the reference lies inside the caller's workspace),
      analyzers, which csc runs as code, load only from ``unity_data_dir``.
    - Rewrites references to project-owned assemblies being compiled in this run to ``tmp_dir/<dep>.ref.dll``.
    - Redirects ``*.UnityAdditionalFile.txt`` to a temp file pointing at ``source_root``.
    - Appends ``-out:``, ``-refout:``, and the ``source_root`` ``.cs`` file list.

    Returns ``(rewritten_lines, refusal_or_missing_reason)``.
    """
    out: List[str] = []
    abs_src = os.path.realpath(source_root)
    abs_ref = os.path.realpath(reference_project)

    allowed_roots = [os.path.join(abs_ref, name) for name in ("Library", "Packages")]
    data_roots = [os.path.abspath(unity_data_dir)] if unity_data_dir else []
    allowed_roots += data_roots
    executed_roots = data_roots if reference_writable else allowed_roots

    def checked(prefix: str, raw_val: str, *, must_exist: bool = True) -> Tuple[Optional[str], Optional[str], str]:
        paths = _path_list(raw_val)
        if len(paths) != 1 or not paths[0]:
            return None, f"disallowed path list in flag {prefix} ({raw_val})", ""
        path = paths[0]
        executed = prefix[1:].lower() in _EXECUTED_PATH_FLAG_PREFIXES
        resolved = _resolve_allowed_rsp_path(path, abs_ref, executed_roots if executed else allowed_roots)
        if resolved is None:
            if executed and reference_writable:
                return None, (
                    f"refused analyzer in flag {prefix} ({path}): the reference project is writable from the "
                    "workspace, so only Unity's own analyzers are loaded"
                ), path
            return None, f"disallowed path outside allowed roots in flag {prefix} ({path})", path
        if must_exist and not os.path.exists(resolved):
            return None, _MissingReplayInput(f"missing input in reference project for flag {prefix} ({path})"), path
        return resolved, None, path

    for raw in rsp_lines:
        line = raw.strip()
        if not line:
            continue
        args, split_err = _split_rsp_line(line)
        if split_err:
            return [], f"disallowed reference rsp line ({split_err}): {line}"

        for arg in args:
            # Never pass through @include directives, wherever they sit on the line
            if arg.lstrip('"').startswith("@"):
                return [], f"disallowed @include directive in reference rsp: {arg}"

            # Strip source file arguments; fail closed on any other bare path/argument
            if arg[0] not in ("-", "/"):
                if _unquote(arg).lower().endswith(".cs"):
                    continue
                return [], f"disallowed bare argument in reference rsp: {arg}"

            parsed = _split_flag(arg)
            if parsed is None:
                opt_name = arg[1:].lower()
                if opt_name not in _SAFE_BOOL_FLAGS:
                    return [], f"disallowed flag in reference rsp: {arg}"
                out.append(arg)
                continue

            prefix, opt_lower, raw_val = parsed

            # Strip all output flags so csc never writes outside tmp_dir
            if opt_lower in _OUTPUT_FLAG_PREFIXES:
                continue

            if opt_lower in _SAFE_NONPATH_VALUE_FLAGS:
                out.append(arg)
                continue

            # Reference flags (-r: / /r: / -reference: / /reference:), optional alias=
            if opt_lower in _REF_FLAG_PREFIXES:
                alias = ""
                val = raw_val
                m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)$", val)
                if m:
                    alias = m.group(1) + "="
                    val = m.group(2)
                resolved, err, path = checked(prefix, val, must_exist=False)
                if err:
                    return [], err
                dep_name = _extract_ref_assembly_name(path)
                if dep_name and dep_name in project_assemblies and dep_name != assembly_name:
                    if dependencies is not None:
                        dependencies.add(dep_name)
                    tmp_ref = _to_posix(os.path.join(tmp_dir, f"{dep_name}.ref.dll"))
                    out.append(f'{prefix}{alias}"{tmp_ref}"')
                    continue
                if not os.path.isfile(resolved):
                    return [], _MissingReplayInput(f"missing reference assembly in reference project: {path}")
                out.append(f'{prefix}{alias}"{_to_posix(resolved)}"')
                continue

            # Single-path input flags (analyzers, additionalfile, ruleset, keyfile, lib, ...)
            if opt_lower in _SINGLE_PATH_FLAG_PREFIXES:
                is_unity_additional = opt_lower == "additionalfile:" and _unquote(raw_val).lower().endswith(
                    "unityadditionalfile.txt"
                )
                resolved, err, _ = checked(prefix, raw_val, must_exist=not is_unity_additional)
                if err:
                    return [], err
                if is_unity_additional:
                    add_file = os.path.join(tmp_dir, f"{assembly_name}.UnityAdditionalFile.txt")
                    with open(add_file, "w", encoding="utf-8") as fh:
                        fh.write(abs_src + "\n")
                    out.append(f'{prefix}"{_to_posix(add_file)}"')
                    continue
                out.append(f'{prefix}"{_to_posix(resolved)}"')
                continue

            # Resource flags (<file>[,<ident>[,public|private]])
            if opt_lower in _RESOURCE_FLAG_PREFIXES:
                parts = _path_list(raw_val)
                if any(not re.fullmatch(r"[\w.\-]+", p) for p in parts[1:]):
                    return [], f"disallowed resource flag in reference rsp: {arg}"
                resolved, err, _ = checked(prefix, f'"{parts[0]}"')
                if err:
                    return [], err
                suffix = "".join("," + p for p in parts[1:])
                out.append(f'{prefix}"{_to_posix(resolved)}"{suffix}')
                continue

            return [], f"disallowed unknown flag in reference rsp: {prefix} ({raw_val})"

    out.append(f'-out:"{_to_posix(os.path.join(tmp_dir, assembly_name + ".dll"))}"')
    out.append(f'-refout:"{_to_posix(os.path.join(tmp_dir, assembly_name + ".ref.dll"))}"')
    for src_rel in source_files:
        out.append(f'"{_to_posix(src_rel)}"')
    return out, None


# ---------------------------------------------------------------- diagnostics parsing

def parse_diagnostics(
    output: str,
    *,
    source_root: str,
    assembly: str,
    target: str,
) -> List[Dict[str, Any]]:
    """Parse Roslyn csc output into Unity-format diagnostics relative to source_root."""
    diags: List[Dict[str, Any]] = []
    abs_root = os.path.realpath(source_root)
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _FILE_DIAG_RE.match(line)
        if m:
            raw_file = m.group("file").strip()
            if os.path.isabs(raw_file):
                try:
                    rel_file = _to_posix(os.path.relpath(os.path.realpath(raw_file), abs_root))
                except ValueError:
                    rel_file = _to_posix(raw_file)
            else:
                rel_file = _to_posix(raw_file)
            diags.append(
                {
                    "file": rel_file,
                    "line": int(m.group("line")),
                    "col": int(m.group("col")),
                    "severity": m.group("sev").lower(),
                    "code": m.group("code"),
                    "message": m.group("msg").strip(),
                    "assembly": assembly,
                    "target": target,
                }
            )
            continue
        gm = _GLOBAL_DIAG_RE.match(line)
        if gm:
            diags.append(
                {
                    "file": "",
                    "line": 0,
                    "col": 0,
                    "severity": gm.group("sev").lower(),
                    "code": gm.group("code"),
                    "message": gm.group("msg").strip(),
                    "assembly": assembly,
                    "target": target,
                }
            )
    return diags


# ---------------------------------------------------------------- subprocess runner

def _run_csc(
    cmd: Sequence[str],
    *,
    cwd: str,
    env: Dict[str, str],
    timeout_s: float,
) -> Tuple[int, str, float, bool]:
    """Run csc.dll via plain subprocess with timeout. Returns (rc, output, wall_s, timed_out)."""
    kwargs: Dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        list(cmd),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    job = None
    try:
        job = process_tree.new_job_object_for(proc)
        budget = _BUDGET.get()
        while True:
            _checkpoint()
            remaining = timeout_s - (time.perf_counter() - t0)
            if remaining <= 0:
                return -1, "", time.perf_counter() - t0, True
            try:
                # communicate can resume after TimeoutExpired without losing output.
                interval = min(remaining, 0.1) if budget and budget.cancel else remaining
                raw_out, _ = proc.communicate(timeout=interval)
                return int(proc.returncode or 0), raw_out.decode("utf-8", errors="replace"), time.perf_counter() - t0, False
            except subprocess.TimeoutExpired:
                if interval == remaining:
                    return -1, "", time.perf_counter() - t0, True
    finally:
        try:
            if proc.poll() is None:
                if job:
                    job.terminate()
                else:
                    process_tree.end_tree_sync(proc)
                proc.wait(timeout=5)
        finally:
            if job:
                job.close()
            if proc.stdout is not None:
                proc.stdout.close()


# ---------------------------------------------------------------- main entry point

# A compiler or virus scanner can hold a Windows handle past process exit.
# Serialize delayed retries instead of creating a thread for every locked file.
_CLEANUP = ThreadPoolExecutor(max_workers=1, thread_name_prefix="compile-cleanup")


def _retry_cleanup(directory: tempfile.TemporaryDirectory) -> None:
    for delay in (0.05, 0.2, 0.5, 1.0, 2.0):
        time.sleep(delay)
        try:
            directory.cleanup()
            return
        except OSError as exc:
            last_error = exc
    logger.warning("Cannot remove compile directory %s: %s", directory.name, last_error)


def _cleanup(directory: tempfile.TemporaryDirectory) -> None:
    try:
        # TemporaryDirectory also clears read-only attributes on Windows.
        directory.cleanup()
    except OSError:
        try:
            _CLEANUP.submit(_retry_cleanup, directory)
        except RuntimeError:  # Interpreter shutdown
            _retry_cleanup(directory)


def compile_check(
    source_root: str,
    reference_project: Optional[str] = None,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    acquire_timeout_s: float = DEFAULT_ACQUIRE_TIMEOUT_S,
    runner: Optional[Callable[..., Tuple[int, str, float, bool]]] = None,
    semaphore: Optional[threading.BoundedSemaphore] = None,
    caller_root: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> CompileCheckResult:
    """Run an editorless C# compile check for ``source_root`` against ``reference_project``.

    Checks the required ``editor`` target and replays ``player`` when its cache is
    usable, stopping at the first failing assembly. Never writes to any Unity
    project's Library, Assets, or ProjectSettings. Locked temporary outputs
    are retried after return.
    Never raises to callers: unexpected issues return ``verdict="unity_needed"``.

    ``timeout_s`` caps the whole call, including the wait for a free slot.
    ``caller_root`` is the folder the caller can write (default ``source_root``);
    a reference inside it is treated as untrusted for analyzers.
    """
    t_start = time.perf_counter()
    token = None
    try:
        timeout_s = max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, float(timeout_s)))
        token = _BUDGET.set(_Budget(time.monotonic() + timeout_s, cancel_event))
        return _compile_check_impl(
            source_root,
            reference_project,
            t_start=t_start,
            timeout_s=timeout_s,
            acquire_timeout_s=acquire_timeout_s,
            runner=runner,
            semaphore=semaphore,
            caller_root=caller_root,
        )
    except _RefusedTree as exc:
        return _unity_needed(str(exc), source_root=source_root, reference_project=reference_project or "",
                             wall_s=time.perf_counter() - t_start)
    except Exception as exc:
        logger.warning("[compile_check] unexpected failure: %s", exc)
        return _unity_needed(
            f"unexpected error during compile check: {type(exc).__name__}: {exc}",
            source_root=os.path.abspath(source_root) if source_root else "",
            reference_project=reference_project or "",
            wall_s=time.perf_counter() - t_start,
        )
    finally:
        if token is not None:
            _BUDGET.reset(token)


def _compile_check_impl(
    source_root: str,
    reference_project: Optional[str],
    *,
    t_start: float,
    timeout_s: float,
    acquire_timeout_s: float,
    runner: Optional[Callable[..., Tuple[int, str, float, bool]]],
    semaphore: Optional[threading.BoundedSemaphore],
    caller_root: Optional[str],
) -> CompileCheckResult:
    budget = _BUDGET.get()
    assert budget is not None
    deadline = budget.deadline
    src = os.path.abspath(source_root) if source_root else ""
    ref: str = ""
    assemblies_report: List[Dict[str, Any]] = []
    all_diagnostics: List[Dict[str, Any]] = []
    targets_checked: List[str] = []

    def need(reason: str, checked: Optional[List[str]] = None) -> CompileCheckResult:
        return _unity_needed(
            reason,
            source_root=src,
            reference_project=ref or reference_project or "",
            targets_checked=targets_checked if checked is None else checked,
            assemblies=assemblies_report,
            wall_s=time.perf_counter() - t_start,
        )

    if not src or not _is_unity_project_dir(src):
        return need(f"source_root is not a Unity project (missing Assets/ or ProjectSettings/): {src or source_root!r}")

    resolved_ref, ref_err = resolve_reference_project(src, reference_project)
    if ref_err or not resolved_ref:
        return need(ref_err or "reference project not found")
    ref = resolved_ref

    _project_path(ref, "ProjectSettings", "ProjectVersion.txt")
    toolchain, tc_err = discover_toolchain(ref)
    if tc_err or toolchain is None:
        return need(tc_err or "Unity bundled compiler toolchain not found")

    dags, dag_err = discover_dags(ref)
    if "editor" not in dags:
        return need(dag_err or "no editor Bee response files found in reference Library; compile in Unity first")

    targets = ["editor"]
    player_skip = dag_err
    if "player" in dags:
        targets.append("player")
    elif player_skip is None:
        player_skip = "no player Bee response files found in reference Library"

    reference_writable = is_within(os.path.realpath(ref), os.path.realpath(caller_root or src))
    with ExitStack() as cleanup:
        directory = tempfile.TemporaryDirectory(prefix="gm-cchk-")
        cleanup.callback(_cleanup, directory)
        tmp_root = directory.name
        snapshot = os.path.join(tmp_root, "sources")
        responses, sources, stale_reason = check_staleness(src, ref, dags, targets, snapshot)
        if stale_reason or sources is None or responses is None:
            return need(stale_reason or "project state differs from reference Library")

        player_responses = responses.get("player")
        if isinstance(player_responses, str):
            player_skip = player_responses
        elif player_responses == {}:
            player_skip = "no applicable Assets C# sources for the player target"

        def player_note():
            if player_skip:
                return (f"The player target was skipped ({player_skip}). "
                        f"This check cannot catch UnityEditor calls in runtime code. {_REFRESH_NOTE}")
            return ""

        sem = _COMPILE_SEMAPHORE if semaphore is None else semaphore
        wait_until = min(deadline, time.monotonic() + float(acquire_timeout_s))
        while True:
            _checkpoint()
            wait_s = max(0.0, wait_until - time.monotonic())
            if sem.acquire(timeout=min(wait_s, 0.1) if budget.cancel else wait_s):
                break
            if time.monotonic() >= wait_until:
                return need(f"compile check busy (max {MAX_CONCURRENT_CHECKS} concurrent checks per server); retry shortly or check in Unity")
        cleanup.callback(sem.release)
        run_fn = _run_csc if runner is None else runner
        env = build_spawn_env(
            overrides={
                "DOTNET_HOST_PATH": toolchain.dotnet,
                "DOTNET_MULTILEVEL_LOOKUP": "0",
                "DOTNET_SYSTEM_GLOBALIZATION_USENLS": "1",
                "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            }
        )
        replays = {}
        for target in targets:
            rsps = responses[target]
            if not rsps or isinstance(rsps, str):
                continue
            target_tmp = os.path.join(tmp_root, target)
            os.makedirs(target_tmp, exist_ok=True)
            proj_asms = set(rsps)
            # Discover dependencies from the very arguments we emit. A separate
            # line-based parser misses aliased references after another flag.
            deps: Dict[str, Set[str]] = {name: set() for name in rsps}
            for asm_name in rsps:
                _checkpoint()

                rewritten, missing_err = rewrite_rsp_lines(
                    rsps[asm_name],
                    assembly_name=asm_name,
                    source_files=sources[asm_name],
                    project_assemblies=proj_asms,
                    source_root=snapshot,
                    reference_project=ref,
                    tmp_dir=target_tmp,
                    unity_data_dir=toolchain.data_dir,
                    reference_writable=reference_writable,
                    dependencies=deps[asm_name],
                )
                if missing_err:
                    if target == "player" and isinstance(missing_err, _MissingReplayInput):
                        player_skip = missing_err
                        break
                    return need(missing_err)

                tmp_rsp = os.path.join(target_tmp, f"{asm_name}.rsp")
                with open(tmp_rsp, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(rewritten) + "\n")

            if target == "player" and player_skip:
                continue
            try:
                order = list(graphlib.TopologicalSorter(deps).static_order())
            except graphlib.CycleError as exc:
                return need(f"circular assembly reference: {exc}")
            replays[target] = target_tmp, order

        for target, (target_tmp, order) in replays.items():
            for asm_name in order:
                tmp_rsp = os.path.join(target_tmp, f"{asm_name}.rsp")

                # A prior dotnet invocation may leave read-only cache files.
                home = tempfile.mkdtemp(dir=target_tmp)
                env.update(TEMP=home, TMP=home, TMPDIR=home, DOTNET_CLI_HOME=home)

                # /utf8output: without it csc writes diagnostics in the console
                # code page (Turkish text came back garbled in the audit runs).
                cmd = [
                    toolchain.dotnet,
                    "exec",
                    toolchain.csc,
                    "/nostdlib",
                    "/noconfig",
                    "/utf8output",
                    f"@{tmp_rsp}",
                ]
                _checkpoint()
                try:
                    rc, out, wall, timed_out = run_fn(
                        cmd,
                        cwd=snapshot,
                        env=env,
                        timeout_s=deadline - time.monotonic(),
                    )
                except OSError as exc:
                    return need(f"failed to launch compiler: {exc}")

                if timed_out:
                    return need(f"compile check timed out after {timeout_s:.0f}s during {target}/{asm_name}")

                _checkpoint()
                diags = parse_diagnostics(
                    out,
                    source_root=snapshot,
                    assembly=asm_name,
                    target=target,
                )
                errs = [d for d in diags if d["severity"] == "error"]
                warns = [d for d in diags if d["severity"] == "warning"]
                assemblies_report.append(
                    {
                        "target": target,
                        "name": asm_name,
                        "files": len(sources[asm_name]),
                        "rc": rc,
                        "wall_s": round(wall, 3),
                        "errors": len(errs),
                        "warnings": len(warns),
                    }
                )
                all_diagnostics.extend(diags)

                if rc != 0 or errs:
                    if not errs:
                        tail = (out or "").strip()[-400:]
                        detail = f": {tail}" if tail else ""
                        return need(
                            f"compiler exited with code {rc} without C# diagnostics in {target}/{asm_name}{detail}",
                            checked=targets_checked + [target],
                        )
                    return CompileCheckResult(
                        verdict=VERDICT_ERRORS,
                        source_root=src,
                        reference_project=ref,
                        targets_checked=targets_checked + [target],
                        failed_target=target,
                        failed_assembly=asm_name,
                        assemblies=assemblies_report,
                        diagnostics=all_diagnostics,
                        wall_s=round(time.perf_counter() - t_start, 3),
                        note=player_note(),
                    )

            targets_checked.append(target)

        return CompileCheckResult(
            verdict=VERDICT_NO_ERRORS,
            source_root=src,
            reference_project=ref,
            targets_checked=targets_checked,
            assemblies=assemblies_report,
            diagnostics=all_diagnostics,
            wall_s=round(time.perf_counter() - t_start, 3),
            note=player_note() or CHECK_NOTE,
        )
