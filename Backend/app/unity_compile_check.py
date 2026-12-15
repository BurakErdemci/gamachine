"""Editorless C# compile check for a Unity project or Gamachine lane.

Reuses Unity's Bee response files (.rsp) and compiled package/Bee reference
assemblies READ-ONLY from a reference project's Library, substitutes the
source-root's own .cs files, and invokes Unity's bundled Roslyn (DotNetSdk
dotnet + csc.dll) against a fresh temp directory removed in try/finally.

Never writes into any Unity project's Library, Assets, or ProjectSettings.
Never raises to model callers: any condition the check cannot trust returns
verdict ``"unity_needed"`` with an explicit reason.
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import process_tree
import unity_lanes
from path_containment import is_within
from spawn_env import build_spawn_env

logger = logging.getLogger(__name__)

VERDICT_COMPILES = "compiles"
VERDICT_ERRORS = "errors"
VERDICT_UNITY_NEEDED = "unity_needed"

COMPILES_NOTE = (
    'Checked against the reference project\'s last Unity-compiled Library state. '
    'This "compiles" verdict is NOT Unity\'s "clean" verdict: new types, domain '
    'reload, Burst/ILPP, and run_tests still require Unity (refresh_unity + compile_status).'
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
    r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s*"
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
_PATH_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")

_FIRSTPASS_ROOTS = ("Plugins", "Standard Assets", "Pro Standard Assets")
_EDITOR_ONLY_PREDEFINED = frozenset(
    {"Assembly-CSharp-Editor", "Assembly-CSharp-Editor-firstpass"}
)

# Files under Packages/ that feed compilation (embedded/local package sources).
_PACKAGE_INPUT_SUFFIXES = (".cs", ".asmdef", ".asmref", ".rsp", ".dll")

# PlayerSettings keys that change the generated csc response files. A change in
# any of them changes defines or flags Unity would pass (audit C3: allowUnsafeCode
# and activeInputHandler flips gave wrong "errors" verdicts).
_SCRIPTING_SETTINGS_KEYS = (
    "scriptingDefineSymbols",
    "additionalCompilerArguments",
    "allowUnsafeCode",
    "activeInputHandler",
    "apiCompatibilityLevel",
    "apiCompatibilityLevelPerPlatform",
    "editorAssembliesCompatibilityLevel",
    "scriptingBackend",
    "scriptingRuntimeVersion",
    "suppressCommonWarnings",
    "useDeterministicCompilation",
    "useReferenceAssemblies",
    "enableRoslynAnalyzers",
    "il2cppCodeGeneration",
    "il2cppCompilerConfiguration",
)

# Bee rewrites only the rsp files whose content changed, so the last compile run
# is read from <dag> and <dag>_fsmtime next to artifacts/ as well (measured on
# BenchmarkTest4: player rsp max 1 Dec, player run marker 4 Dec).
_MTIME_SLACK_S = 1.0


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
        if self.verdict == VERDICT_COMPILES:
            targets = " + ".join(self.targets_checked) or "editor + player"
            warnings = sum(1 for d in self.diagnostics if d.get("severity") == "warning")
            warn_suffix = f", {warnings} warning(s)" if warnings else ""
            lines = [
                f"verdict: compiles ({targets}, {len(self.assemblies)} assembly check(s){warn_suffix}, {self.wall_s:.2f}s)",
                f"Note: {self.note or COMPILES_NOTE}",
            ]
            return "\n".join(lines)

        if self.verdict == VERDICT_ERRORS:
            errors = [d for d in self.diagnostics if d.get("severity") == "error"]
            header = (
                f"verdict: errors (target: {self.failed_target or 'unknown'}, "
                f"assembly: {self.failed_assembly or 'unknown'}, "
                f"{len(errors)} error(s), {self.wall_s:.2f}s)"
            )
            lines = [header]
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
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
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
    parts = _to_posix(path).split("/")
    ver = ""
    for i, part in enumerate(parts):
        if part.lower() == "sdk" and i + 1 < len(parts):
            ver = parts[i + 1]
            break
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
    """Locate Unity's bundled DotNetSdk dotnet executable and Roslyn csc.dll.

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
    for data_dir in _data_dir_candidates(unity_exe, plat):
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

    detail = f"DotNetSdk/Roslyn csc.dll not found under Unity {version}"
    if plat != "win32":
        return None, f"not supported on this platform yet ({detail})"
    return None, detail


# ---------------------------------------------------------------- DAG discovery

def _parse_rsp(path: str) -> List[str]:
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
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


def _classify_rsp_target(rsp_path: str) -> Optional[str]:
    """Classify a Bee csc .rsp file as 'editor', 'player', or None (not a Unity C# rsp)."""
    try:
        lines = _parse_rsp(rsp_path)
    except OSError:
        return None
    has_target = False
    has_unity_marker = False
    has_editor_define = False
    for line in lines:
        low = line.lower()
        if low in ("-target:library", "/target:library"):
            has_target = True
        elif low.startswith(("-define:", "/define:")):
            val = line.split(":", 1)[1]
            syms = [s.strip() for s in re.split(r"[;,]", val) if s.strip()]
            for sym in syms:
                if sym == "UNITY_EDITOR":
                    has_editor_define = True
                if sym.startswith("UNITY_"):
                    has_unity_marker = True
        elif low.startswith(("-r:", "/r:")) and "unityengine" in low:
            has_unity_marker = True
    if not (has_target and has_unity_marker):
        return None
    return "editor" if has_editor_define else "player"


def dag_compile_time(dag_dir: str) -> float:
    """Latest time Unity's Bee ran this DAG: its rsp files and the run markers beside artifacts/."""
    bee_dir = os.path.dirname(os.path.dirname(dag_dir))
    name = os.path.basename(dag_dir)
    paths = [os.path.join(bee_dir, name), os.path.join(bee_dir, name + "_fsmtime")]
    paths += [os.path.join(dag_dir, r) for r in _list_dag_rsps(dag_dir)]
    newest = 0.0
    for path in paths:
        try:
            newest = max(newest, os.path.getmtime(path))
        except OSError:
            continue
    return newest


def discover_dags(reference_project: str) -> Tuple[Dict[str, str], Optional[str]]:
    """Find editor and player Bee DAG folders under reference_project/Library/Bee/artifacts.

    Discovery is content-based: inspects ``*.dag`` subdirectories' ``.rsp`` files
    (preferring ``Assembly-CSharp.rsp``) for ``-define:UNITY_EDITOR`` (editor) vs
    no ``UNITY_EDITOR`` (player). Falls back to well-known Unity 6 names
    ``1900b0aE.dag`` / ``1900b0aP.dag`` if content classification finds nothing.
    """
    artifacts_dir = os.path.join(reference_project, "Library", "Bee", "artifacts")
    if not os.path.isdir(artifacts_dir):
        return {}, "reference Library/Bee/artifacts not found; compile once in Unity first"

    candidates: Dict[str, List[Tuple[float, bool, bool, str, str]]] = {
        "editor": [],
        "player": [],
    }

    try:
        entries = sorted(os.listdir(artifacts_dir))
    except OSError as exc:
        return {}, f"cannot read reference Library/Bee/artifacts: {exc}"

    for entry in entries:
        if not entry.endswith(".dag"):
            continue
        dag_path = os.path.join(artifacts_dir, entry)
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
            kind = _classify_rsp_target(os.path.join(dag_path, rsp_name))
            if kind is not None:
                break
        if kind is None:
            continue

        # Newest compile wins: Unity leaves old *.dag folders behind, and an old
        # one still holding Assembly-CSharp.rsp used to beat the current DAG.
        is_fallback = entry == _FALLBACK_DAGS[kind]
        candidates[kind].append((dag_compile_time(dag_path), is_fallback, has_default, entry, dag_path))

    found: Dict[str, str] = {}
    for kind in ("editor", "player"):
        if candidates[kind]:
            candidates[kind].sort(reverse=True)
            found[kind] = candidates[kind][0][4]
        else:
            fallback = os.path.join(artifacts_dir, _FALLBACK_DAGS[kind])
            if os.path.isdir(fallback) and _list_dag_rsps(fallback):
                found[kind] = fallback

    return found, None


# ---------------------------------------------------------------- source & asmdef scanning

def _is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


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
        current = stack.pop()
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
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


def _scan_assets_files(project: str, suffix: str) -> Dict[str, str]:
    """Return {posix_rel_path: abs_path} for files under Assets/ ending with suffix."""
    low_suffix = suffix.lower()
    return {
        rel: path
        for rel, path in _walk_files(project, os.path.join(project, "Assets")).items()
        if rel.lower().endswith(low_suffix)
    }


def find_asmdefs(project: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str], Optional[str]]:
    """Find and parse all .asmdef files under project/Assets.

    Returns ``(by_dir_rel, raw_by_file_rel, error_reason)``.
    """
    files = _scan_assets_files(project, ".asmdef")
    by_dir: Dict[str, Dict[str, Any]] = {}
    raw_by_file: Dict[str, str] = {}
    for rel, abs_path in files.items():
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
        dir_rel = rel.rsplit("/", 1)[0]
        if dir_rel in by_dir:
            return {}, {}, f"multiple asmdef files in same directory: {dir_rel}"
        by_dir[dir_rel] = data
    return by_dir, raw_by_file, None


def assign_sources(project: str, asmdefs_by_dir: Dict[str, Dict[str, Any]]) -> Dict[str, List[str]]:
    """Map {assembly_name: [posix_rel_cs_paths]} using Unity predefined-assembly & asmdef rules."""
    out: Dict[str, List[str]] = {}
    dirs_sorted = sorted(asmdefs_by_dir, key=len, reverse=True)
    for rel in sorted(_walk_files(project, os.path.join(project, "Assets"))):
        if rel.endswith(".cs"):
            owner = next((d for d in dirs_sorted if rel.startswith(d + "/")), None)
            if owner is not None:
                name = asmdefs_by_dir[owner]["name"]
            else:
                segs = rel.split("/")[1:-1]
                is_editor = any(s == "Editor" for s in segs)
                is_firstpass = bool(segs) and segs[0] in _FIRSTPASS_ROOTS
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
    syms: Set[str] = set()
    for line in rsp_lines:
        low = line.lower()
        if low.startswith(("-define:", "/define:")):
            val = line.split(":", 1)[1]
            for item in re.split(r"[;,]", val):
                item = item.strip()
                if item:
                    syms.add(item)
    return syms


def _file_sha256(path: str) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _yaml_key_blocks(text: str, key: str) -> List[str]:
    """Raw text of every 2-space-indented ``key:`` entry with its deeper-indented or ``  - `` continuation lines."""
    lines = text.split("\n")
    blocks: List[str] = []
    prefix = f"  {key}:"
    for i, line in enumerate(lines):
        if not line.startswith(prefix):
            continue
        block = [line]
        for nxt in lines[i + 1:]:
            if nxt.startswith("   ") or nxt.startswith("  - "):
                block.append(nxt)
            else:
                break
        blocks.append("\n".join(block))
    return blocks


def _package_inputs(project: str) -> Dict[str, str]:
    """{posix rel: abs} of compile inputs under Packages/ (embedded package sources, asmdefs, dlls, package.json)."""
    return {
        rel: path
        for rel, path in _walk_files(project, os.path.join(project, "Packages")).items()
        if rel.lower().endswith(_PACKAGE_INPUT_SUFFIXES) or rel.rsplit("/", 1)[-1] == "package.json"
    }


def _first_content_difference(src_files: Dict[str, str], ref_files: Dict[str, str]) -> Optional[str]:
    """First rel path present on one side only or whose bytes differ; None when the trees match."""
    if set(src_files) != set(ref_files):
        return sorted(set(src_files) ^ set(ref_files))[0]
    for rel in sorted(src_files):
        a, b = src_files[rel], ref_files[rel]
        if os.path.normcase(a) == os.path.normcase(b):
            continue
        try:
            if os.path.getsize(a) != os.path.getsize(b) or _file_sha256(a) != _file_sha256(b):
                return rel
        except OSError:
            return rel
    return None


def _local_package_difference(source_root: str, reference_project: str, manifest_text: str) -> Optional[str]:
    """Compare ``file:`` packages of the manifest as each project resolves them.

    Unity compiles a local package from where the manifest points, relative to
    each project's Packages/ folder, so a lane can see different sources than
    the reference compiled. Same location -> same content; else hash both.
    """
    try:
        deps = json.loads(manifest_text).get("dependencies") or {}
    except (ValueError, AttributeError):
        return "Packages/manifest.json cannot be parsed"
    if not isinstance(deps, dict):
        return "Packages/manifest.json dependencies cannot be parsed"
    for name, spec in sorted(deps.items()):
        if not isinstance(spec, str) or not spec.startswith("file:"):
            continue
        rel = spec[len("file:"):]
        src_p = os.path.realpath(os.path.join(source_root, "Packages", rel))
        ref_p = os.path.realpath(os.path.join(reference_project, "Packages", rel))
        if os.path.normcase(src_p) == os.path.normcase(ref_p):
            continue
        if os.path.isdir(src_p) and os.path.isdir(ref_p):
            if _first_content_difference(_walk_files(src_p, src_p), _walk_files(ref_p, ref_p)) is None:
                continue
        elif os.path.isfile(src_p) and os.path.isfile(ref_p):
            if _file_sha256(src_p) == _file_sha256(ref_p):
                continue
        return f"local package {name} ({spec}) differs from what the reference project compiled"
    return None


def _newer_than_compile(paths: Dict[str, str], compiled_at: float) -> Optional[str]:
    for rel in sorted(paths):
        try:
            if os.path.getmtime(paths[rel]) > compiled_at + _MTIME_SLACK_S:
                return rel
        except OSError:
            return rel
    return None


# ---------------------------------------------------------------- staleness gate

def check_staleness(
    source_root: str,
    reference_project: str,
    dags: Dict[str, str],
    targets: Sequence[str],
) -> Tuple[Optional[Dict[str, Dict[str, Any]]], Optional[Dict[str, List[str]]], Optional[str]]:
    """Verify source_root matches reference_project in every aspect Bee rsp reuse cannot model.

    Returns ``(asmdefs_by_dir, sources_by_assembly, staleness_reason)``.
    When ``staleness_reason`` is not None, the caller MUST return ``unity_needed``.
    A symlink/junction under Assets/, Packages/ or ProjectSettings/ of either
    project is a staleness reason: the check never reads through links.
    """
    try:
        return _check_staleness(source_root, reference_project, dags, targets)
    except _RefusedTree as exc:
        return None, None, f"refused: {exc}"
    except OSError as exc:
        return None, None, f"cannot scan project files: {exc}"


def _check_staleness(
    source_root: str,
    reference_project: str,
    dags: Dict[str, str],
    targets: Sequence[str],
) -> Tuple[Optional[Dict[str, Dict[str, Any]]], Optional[Dict[str, List[str]]], Optional[str]]:
    for project in (source_root, reference_project):
        for top in ("Assets", "Packages", "ProjectSettings"):
            if _is_link(os.path.join(project, top)):
                raise _RefusedTree(f"{top} is a symlink/junction; links are not followed")

    # 1. ProjectVersion.txt
    src_ver_txt = _norm_text(os.path.join(source_root, "ProjectSettings", "ProjectVersion.txt"))
    ref_ver_txt = _norm_text(os.path.join(reference_project, "ProjectSettings", "ProjectVersion.txt"))
    if src_ver_txt is None or ref_ver_txt is None:
        return None, None, "ProjectSettings/ProjectVersion.txt missing"
    if src_ver_txt.strip() != ref_ver_txt.strip():
        return None, None, "ProjectSettings/ProjectVersion.txt differs from reference project"

    # 2 & 3. Packages/manifest.json and Packages/packages-lock.json
    for pkg_file in ("manifest.json", "packages-lock.json"):
        src_p = os.path.join(source_root, "Packages", pkg_file)
        ref_p = os.path.join(reference_project, "Packages", pkg_file)
        src_exists = os.path.isfile(src_p)
        ref_exists = os.path.isfile(ref_p)
        if pkg_file == "manifest.json" and not (src_exists and ref_exists):
            return None, None, f"Packages/{pkg_file} missing"
        if src_exists != ref_exists:
            return None, None, f"Packages/{pkg_file} differs from reference project"
        if src_exists and _norm_text(src_p) != _norm_text(ref_p):
            return None, None, f"Packages/{pkg_file} differs from reference project"

    # Embedded packages are compiled by Unity from their sources; the check only
    # reuses the reference's compiled package dlls, so any source difference
    # would give a false verdict (audit C1/C2).
    src_pkg_inputs = _package_inputs(source_root)
    ref_pkg_inputs = _package_inputs(reference_project)
    pkg_diff = _first_content_difference(src_pkg_inputs, ref_pkg_inputs)
    if pkg_diff:
        return None, None, f"{pkg_diff} differs from reference project (package sources compile only in Unity)"
    manifest_text = _norm_text(os.path.join(reference_project, "Packages", "manifest.json")) or ""
    local_diff = _local_package_difference(source_root, reference_project, manifest_text)
    if local_diff:
        return None, None, local_diff

    # 4. Assets/csc.rsp and any other *.rsp under Assets/
    src_rsps = _scan_assets_files(source_root, ".rsp")
    ref_rsps = _scan_assets_files(reference_project, ".rsp")
    if set(src_rsps) != set(ref_rsps):
        diff = sorted(set(src_rsps) ^ set(ref_rsps))
        return None, None, f"Assets rsp file differs from reference project: {diff[0]}"
    for rel, src_path in src_rsps.items():
        if _norm_text(src_path) != _norm_text(ref_rsps[rel]):
            return None, None, f"{rel} differs from reference project"

    # 5. ProjectSettings.asset fields that feed the generated rsp files
    src_ps = _norm_text(os.path.join(source_root, "ProjectSettings", "ProjectSettings.asset"))
    ref_ps = _norm_text(os.path.join(reference_project, "ProjectSettings", "ProjectSettings.asset"))
    if src_ps is None or ref_ps is None:
        return None, None, "ProjectSettings/ProjectSettings.asset missing"
    if src_ps != ref_ps:
        for key in _SCRIPTING_SETTINGS_KEYS:
            if _yaml_key_blocks(src_ps, key) != _yaml_key_blocks(ref_ps, key):
                return None, None, f"{key} in ProjectSettings.asset differs from reference project"
    src_defines = _parse_yaml_string_map(src_ps, "scriptingDefineSymbols")

    # Even when source_root == reference_project, verify Standalone defines & Assets/csc.rsp
    # tokens are reflected in the reference editor rsp (catches edits made after the last Unity compile).
    ed_default = os.path.join(dags["editor"], "Assembly-CSharp.rsp") if "editor" in dags else ""
    ed_default_lines = _parse_rsp(ed_default) if ed_default and os.path.isfile(ed_default) else None
    if src_defines and ed_default_lines is not None:
        standalone_syms: Set[str] = set()
        for group_key in ("Standalone", "1"):
            raw = src_defines.get(group_key, "")
            standalone_syms.update(s.strip() for s in raw.split(";") if s.strip())
        missing_syms = sorted(standalone_syms - _rsp_defined_symbols(ed_default_lines))
        if missing_syms:
            return (
                None,
                None,
                f"scriptingDefineSymbols not reflected in reference Bee rsp: {', '.join(missing_syms)}",
            )

    if "Assets/csc.rsp" in src_rsps and ed_default_lines is not None:
        rsp_lines_set = set(ed_default_lines)
        rsp_syms = _rsp_defined_symbols(ed_default_lines)
        csc_text = _norm_text(src_rsps["Assets/csc.rsp"]) or ""
        for raw_line in csc_text.splitlines():
            token = raw_line.strip()
            if not token or token.startswith("#"):
                continue
            if token.lower().startswith(("-define:", "/define:")):
                wanted = {s.strip() for s in re.split(r"[;,]", token.split(":", 1)[1]) if s.strip()}
                if wanted and not wanted <= rsp_syms:
                    return None, None, f"Assets/csc.rsp define not reflected in reference Bee rsp: {token}"
            elif token not in rsp_lines_set:
                return None, None, f"Assets/csc.rsp flag not reflected in reference Bee rsp: {token}"

    # 6. Any .asmref files (not modelled)
    src_asmrefs = _scan_assets_files(source_root, ".asmref")
    ref_asmrefs = _scan_assets_files(reference_project, ".asmref")
    all_asmrefs = sorted(set(src_asmrefs) | set(ref_asmrefs))
    if all_asmrefs:
        return None, None, f"asmref files are not modelled: {all_asmrefs[0]}"

    # 7 & 8. Any .asmdef differs OR uses unmodelled features
    src_asmdefs, src_asmdef_raw, err = find_asmdefs(source_root)
    if err:
        return None, None, err
    _, ref_asmdef_raw, ref_err = find_asmdefs(reference_project)
    if ref_err:
        return None, None, f"reference {ref_err}"
    if set(src_asmdef_raw) != set(ref_asmdef_raw):
        diff = sorted(set(src_asmdef_raw) ^ set(ref_asmdef_raw))
        return None, None, f"asmdef differs from reference project: {diff[0]}"
    for rel, text in sorted(src_asmdef_raw.items()):
        if text != ref_asmdef_raw[rel]:
            return None, None, f"asmdef differs from reference project: {rel}"
    for dir_rel, data in sorted(src_asmdefs.items()):
        if data.get("defineConstraints"):
            return None, None, f"asmdef uses defineConstraints (not modelled): {dir_rel}/{data['name']}"
        if data.get("versionDefines"):
            return None, None, f"asmdef uses versionDefines (not modelled): {dir_rel}/{data['name']}"
        if (data.get("includePlatforms") or data.get("excludePlatforms")) and not _is_editor_only_asmdef(data):
            return None, None, f"asmdef uses platform lists (not modelled): {dir_rel}/{data['name']}"

    # 9. Precompiled .dll files under Assets/
    src_dlls = _scan_assets_files(source_root, ".dll")
    ref_dlls = _scan_assets_files(reference_project, ".dll")
    dll_diff = _first_content_difference(src_dlls, ref_dlls)
    if dll_diff:
        return None, None, f"precompiled dll under Assets differs from reference project: {dll_diff}"

    # 10. The reference's own inputs must be older than its last Unity compile.
    # The comparisons above are vacuous when source_root IS the reference (the
    # main project checking itself), and a lane equal to an edited-but-not-
    # recompiled main project would pass them too (second audit, item 1).
    # ProjectSettings.asset is gated against the editor DAG only: Unity saves it
    # after player builds without rebuilding the player DAG (measured on
    # BenchmarkTest4: saved 41 s after the player DAG's last run).
    structural: Dict[str, str] = {}
    for rel in ("ProjectSettings/ProjectVersion.txt", "Packages/manifest.json", "Packages/packages-lock.json"):
        path = os.path.join(reference_project, *rel.split("/"))
        if os.path.isfile(path):
            structural[rel] = path
    structural.update(ref_pkg_inputs)
    structural.update(ref_rsps)
    structural.update(_scan_assets_files(reference_project, ".asmdef"))
    structural.update(ref_dlls)
    for target in targets:
        dag_dir = dags.get(target)
        if not dag_dir:
            continue
        gated = dict(structural)
        if target == "editor":
            gated["ProjectSettings/ProjectSettings.asset"] = os.path.join(
                reference_project, "ProjectSettings", "ProjectSettings.asset"
            )
        newer = _newer_than_compile(gated, dag_compile_time(dag_dir))
        if newer:
            return None, None, (
                f"reference project's {newer} changed after its last Unity {target} compile; "
                "the reference Library is stale"
            )

    # 11. Source assignment & reference .rsp existence for every project assembly in every target
    sources = assign_sources(source_root, src_asmdefs)
    editor_only = editor_only_assemblies(src_asmdefs)
    for target in targets:
        dag_dir = dags.get(target)
        if not dag_dir:
            return None, None, f"no {target} Bee response files found in reference Library"
        target_assemblies = _target_sources(sources, target, editor_only)
        for asm_name in sorted(target_assemblies):
            rsp_path = os.path.join(dag_dir, f"{asm_name}.rsp")
            if not os.path.isfile(rsp_path):
                return None, None, f"no reference rsp for assembly {asm_name} in {target} target"

    return src_asmdefs, sources, None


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


def _looks_like_path(value: str) -> bool:
    raw = value.strip()
    if not raw:
        return False
    unq = _unquote(raw)
    if any(ch in unq for ch in ("/", "\\", '"', "~")):
        return True
    if ".." in unq:
        return True
    if re.match(r"^[A-Za-z]:", unq):
        return True
    if _PATH_EXT_RE.search(unq):
        return True
    return False


def _resolve_allowed_rsp_path(
    raw_path: str,
    abs_ref: str,
    allowed_roots: Sequence[str],
) -> Optional[str]:
    """Resolve a path carried in a reference rsp and require realpath inside allowed_roots."""
    path = _unquote(raw_path.strip())
    if not path:
        return None
    expanded = os.path.expanduser(path)
    if os.path.isabs(expanded):
        joined = expanded
    else:
        joined = os.path.join(abs_ref, *(_to_posix(expanded).split("/")))
    try:
        resolved = os.path.realpath(joined)
    except OSError:
        return None
    if not any(is_within(resolved, root) for root in allowed_roots):
        return None
    return resolved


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

    allowed_roots: List[str] = [
        os.path.realpath(os.path.join(abs_ref, "Library")),
        os.path.realpath(os.path.join(abs_ref, "Packages")),
    ]
    data_roots = [os.path.realpath(unity_data_dir)] if unity_data_dir else []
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
            return None, f"missing input in reference project for flag {prefix} ({path})", path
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
                if opt_name in _SAFE_BOOL_FLAGS:
                    out.append(arg)
                    continue
                if _looks_like_path(arg[1:]) or not re.fullmatch(r"[a-z0-9_]+[+-]?", opt_name):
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
                    tmp_ref = _to_posix(os.path.join(tmp_dir, f"{dep_name}.ref.dll"))
                    out.append(f'{prefix}{alias}"{tmp_ref}"')
                    continue
                if not os.path.isfile(resolved):
                    return [], f"missing reference assembly in reference project: {path}"
                out.append(f'{prefix}{alias}"{_to_posix(resolved)}"')
                continue

            # Single-path input flags (analyzers, additionalfile, ruleset, keyfile, lib, ...)
            if opt_lower in _SINGLE_PATH_FLAG_PREFIXES:
                is_unity_additional = opt_lower == "additionalfile:" and _to_posix(
                    "".join(_path_list(raw_val))
                ).lower().endswith("unityadditionalfile.txt")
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

            # Unknown value flag: fail closed whenever its value could name a file
            if (
                _looks_like_path(raw_val)
                or any(ch in raw_val for ch in ("=", ";", ","))
                or os.path.exists(os.path.join(abs_ref, _unquote(raw_val)))
            ):
                return [], f"disallowed unknown path flag in reference rsp: {prefix} ({raw_val})"
            out.append(arg)

    out.append(f'-out:"{_to_posix(os.path.join(tmp_dir, assembly_name + ".dll"))}"')
    out.append(f'-refout:"{_to_posix(os.path.join(tmp_dir, assembly_name + ".ref.dll"))}"')
    for src_rel in source_files:
        out.append(f'"{_to_posix(src_rel)}"')
    return out, None


def topological_order(rsps: Dict[str, List[str]]) -> Tuple[List[str], Optional[str]]:
    """Order project-owned assemblies so dependencies compile before dependents."""
    names = set(rsps)
    deps: Dict[str, Set[str]] = {n: set() for n in names}
    for name, lines in rsps.items():
        for line in lines:
            parsed = _split_flag(line.strip())
            if parsed is None or parsed[1] not in _REF_FLAG_PREFIXES:
                continue
            val = parsed[2]
            if "=" in val and not val.startswith('"'):
                _, val = val.split("=", 1)
            dep = _extract_ref_assembly_name(_unquote(val))
            if dep and dep in names and dep != name:
                deps[name].add(dep)

    order: List[str] = []
    state: Dict[str, int] = {}  # 1 = visiting, 2 = visited

    def visit(node: str) -> Optional[str]:
        st = state.get(node, 0)
        if st == 2:
            return None
        if st == 1:
            return f"circular assembly reference involving {node}"
        state[node] = 1
        for dep in sorted(deps[node]):
            cycle = visit(dep)
            if cycle:
                return cycle
        state[node] = 2
        order.append(node)
        return None

    for name in sorted(names):
        cycle = visit(name)
        if cycle:
            return [], cycle
    return order, None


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
    abs_root = os.path.abspath(source_root)
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _FILE_DIAG_RE.match(line)
        if m:
            raw_file = m.group("file").strip()
            if os.path.isabs(raw_file):
                try:
                    rel_file = _to_posix(os.path.relpath(raw_file, abs_root))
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
    try:
        raw_out, _ = proc.communicate(timeout=max(0.1, timeout_s))
        wall = time.perf_counter() - t0
        return int(proc.returncode or 0), raw_out.decode("utf-8", errors="replace"), wall, False
    except subprocess.TimeoutExpired:
        process_tree.end_tree_sync(proc)
        try:
            # A second communicate() reaps the process and closes its pipe once
            # the tree is gone (audit L4: the pipe was left to the GC).
            proc.communicate(timeout=5.0)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
        wall = time.perf_counter() - t0
        return -1, "", wall, True


# ---------------------------------------------------------------- main entry point

def compile_check(
    source_root: str,
    reference_project: Optional[str] = None,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    acquire_timeout_s: float = DEFAULT_ACQUIRE_TIMEOUT_S,
    runner: Optional[Callable[..., Tuple[int, str, float, bool]]] = None,
    semaphore: Optional[threading.BoundedSemaphore] = None,
    caller_root: Optional[str] = None,
) -> CompileCheckResult:
    """Run an editorless C# compile check for ``source_root`` against ``reference_project``.

    Checks both ``editor`` and ``player`` targets (stopping at the first failing
    assembly/target). Never writes to any Unity project's Library, Assets, or
    ProjectSettings, and always removes its single temporary output directory.
    Never raises to callers: unexpected issues return ``verdict="unity_needed"``.

    ``timeout_s`` caps the whole call, including the wait for a free slot.
    ``caller_root`` is the folder the caller can write (default ``source_root``);
    a reference inside it is treated as untrusted for analyzers.
    """
    t_start = time.perf_counter()
    try:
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
    except Exception as exc:
        logger.warning("[compile_check] unexpected failure: %s", exc)
        return _unity_needed(
            f"unexpected error during compile check: {type(exc).__name__}: {exc}",
            source_root=os.path.abspath(source_root) if source_root else "",
            reference_project=reference_project or "",
            wall_s=time.perf_counter() - t_start,
        )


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
    clamped_timeout = max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, float(timeout_s)))
    deadline = time.monotonic() + clamped_timeout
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

    toolchain, tc_err = discover_toolchain(ref)
    if tc_err or toolchain is None:
        return need(tc_err or "Unity DotNetSdk toolchain not found")

    dags, dag_err = discover_dags(ref)
    if dag_err:
        return need(dag_err)

    targets = ["editor", "player"]
    for t in targets:
        if t not in dags:
            return need(f"no {t} Bee response files found in reference Library; compile in Unity first")

    asmdefs, sources, stale_reason = check_staleness(src, ref, dags, targets)
    if stale_reason or sources is None or asmdefs is None:
        return need(stale_reason or "project state differs from reference Library")
    editor_only = editor_only_assemblies(asmdefs)
    reference_writable = is_within(os.path.realpath(ref), os.path.realpath(caller_root or src))

    sem = _COMPILE_SEMAPHORE if semaphore is None else semaphore
    wait_s = max(0.0, min(float(acquire_timeout_s), deadline - time.monotonic()))
    if not sem.acquire(timeout=wait_s):
        return need(f"compile check busy (max {MAX_CONCURRENT_CHECKS} concurrent checks per server); retry shortly or check in Unity")

    # Everything after the acquire sits inside the try, so the slot comes back
    # on every path (audit L1: a failing mkdtemp kept it forever).
    tmp_root: Optional[str] = None
    try:
        run_fn = _run_csc if runner is None else runner
        env = build_spawn_env(
            overrides={
                "DOTNET_HOST_PATH": toolchain.dotnet,
                "DOTNET_MULTILEVEL_LOOKUP": "0",
                "DOTNET_SYSTEM_GLOBALIZATION_USENLS": "1",
                "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            }
        )
        tmp_root = tempfile.mkdtemp(prefix="gm-cchk-")

        for target in targets:
            dag_dir = dags[target]
            target_sources = _target_sources(sources, target, editor_only)
            if not target_sources:
                targets_checked.append(target)
                continue

            rsps = {asm: _parse_rsp(os.path.join(dag_dir, f"{asm}.rsp")) for asm in target_sources}
            order, cycle_err = topological_order(rsps)
            if cycle_err:
                return need(cycle_err)

            target_tmp = os.path.join(tmp_root, target)
            os.makedirs(target_tmp, exist_ok=True)
            proj_asms = set(rsps)

            for asm_name in order:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return need(f"compile check timed out after {clamped_timeout:.0f}s")

                rewritten, missing_err = rewrite_rsp_lines(
                    rsps[asm_name],
                    assembly_name=asm_name,
                    source_files=target_sources[asm_name],
                    project_assemblies=proj_asms,
                    source_root=src,
                    reference_project=ref,
                    tmp_dir=target_tmp,
                    unity_data_dir=toolchain.data_dir,
                    reference_writable=reference_writable,
                )
                if missing_err:
                    return need(missing_err)

                tmp_rsp = os.path.join(target_tmp, f"{asm_name}.rsp")
                with open(tmp_rsp, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(rewritten) + "\n")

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
                try:
                    rc, out, wall, timed_out = run_fn(
                        cmd,
                        cwd=src,
                        env=env,
                        timeout_s=remaining,
                    )
                except OSError as exc:
                    return need(f"failed to launch compiler: {exc}")

                if timed_out:
                    return need(f"compile check timed out after {clamped_timeout:.0f}s during {target}/{asm_name}")

                diags = parse_diagnostics(
                    out,
                    source_root=src,
                    assembly=asm_name,
                    target=target,
                )
                errs = [d for d in diags if d["severity"] == "error"]
                warns = [d for d in diags if d["severity"] == "warning"]
                assemblies_report.append(
                    {
                        "target": target,
                        "name": asm_name,
                        "files": len(target_sources[asm_name]),
                        "rc": rc,
                        "wall_s": round(wall, 3),
                        "errors": len(errs),
                        "warnings": len(warns),
                    }
                )
                all_diagnostics.extend(diags)

                if rc != 0:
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
                    )

            targets_checked.append(target)

        return CompileCheckResult(
            verdict=VERDICT_COMPILES,
            source_root=src,
            reference_project=ref,
            targets_checked=targets_checked,
            assemblies=assemblies_report,
            diagnostics=all_diagnostics,
            wall_s=round(time.perf_counter() - t_start, 3),
            note=COMPILES_NOTE,
        )
    finally:
        if tmp_root:
            shutil.rmtree(tmp_root, ignore_errors=True)
        sem.release()
