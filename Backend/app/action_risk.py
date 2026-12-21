"""Rule-based risk classifier behind the "balanced" approval mode.

Owner decision (Burak, 27 Sep 2026): in balanced mode the AI works on its own
and only CRITICAL actions raise the approval card. The classification is
rule-based (no LLM), and anything the rules cannot prove routine is critical.

    classify(action) -> Risk(verdict, reason, detail)

`verdict` is "routine" or "critical"; `reason` is a stable code the UI maps to
text (the card shows "Kritik: <reason>"); `detail` names the program, path or
Unity tool.action behind it. Pure and deterministic apart from resolving paths
on the real file system (symlinks, 8.3 names), which is the point of it.

Owner decision (Burak, 2 Nov and 21 Dec 2026): only irreversible or
security-changing work gets a card. Shell lists, pipes and supported wrappers
are judged one command at a time. Output redirections are workspace writes.
The PowerShell reader recognizes a bounded set of commands, literal values,
path variables, confined recursive reads and property filters. Recursive reads
sample links for up to 50 ms and skip generated and dependency directories.
Unsupported syntax is critical. Native
commands still use the danger list, which checks known operations and paths,
without proving the behavior of arbitrary executable code.

The fixed Unity file rules (unity_file_guard: .meta files, raw writes to Unity
YAML) run BEFORE this in every mode; nothing here relaxes them.

Standard library only: agy_step_gate imports this on every gated agy tool
call. `agentic` is a lazy package, so `agentic.command_safety` costs nothing
extra; the Unity ledger (unity_tool_policy) is imported only for Unity
actions, which never reach the agy hook.
"""
from __future__ import annotations

import ast
import glob
import ntpath
import os
import re
import shlex
import socket
import sys
import unicodedata
from fnmatch import fnmatchcase
from time import monotonic
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from agentic import command_safety
from path_containment import parts_below
from powershell_risk import (
    Word, command_head, ps_argument_groups, ps_arguments, ps_assignment, ps_filter, ps_join, ps_words,
    split_commands, wrapper_script,
    _DEFAULT_READ, _PATH_OPTIONS, _PS_ALIAS, _READS as _PS_READ_OPTIONS,
    _WEB_OPTIONS, _WILDCARDS, _WRITES as _PS_WRITE_OPTIONS,
)


ROUTINE = "routine"
CRITICAL = "critical"

KINDS = frozenset({
    "shell", "file_write", "file_delete", "file_move", "read", "read_outside",
    "unity", "mail", "permission", "blender_code", "other",
})


class Risk(NamedTuple):
    verdict: str
    reason: str
    detail: str = ""

    @property
    def critical(self) -> bool:
        return self.verdict != ROUTINE


def _routine(reason: str, detail: str = "") -> Risk:
    return Risk(ROUTINE, reason, detail)


def _critical(reason: str, detail: str = "") -> Risk:
    return Risk(CRITICAL, reason, _short(detail))


def _short(text: Any, limit: int = 160) -> str:
    text = "" if text is None else str(text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def classify(action: Any) -> Risk:
    """Never raises: a malformed action, or a bug below, is critical."""
    try:
        return _classify(_normalize(action))
    except Exception as exc:  # noqa: BLE001 - fail closed, whatever went wrong
        return _critical("unknown_action", f"{type(exc).__name__}")


def _normalize(action: Any) -> dict:
    if not isinstance(action, Mapping):
        raise TypeError("action is not a mapping")
    out = dict(action)
    paths = out.get("paths")
    if isinstance(paths, str):
        paths = [paths]
    out["paths"] = list(paths) if isinstance(paths, (list, tuple)) else []
    return out


def _classify(action: dict) -> Risk:
    kind = action.get("kind")
    workspace = action.get("workspace") or ""
    workspace = workspace if isinstance(workspace, str) else ""
    cwd = action.get("cwd") or ""
    cwd = cwd if isinstance(cwd, str) else ""
    if kind == "shell":
        return classify_shell(action.get("command"), cwd=cwd, workspace=workspace,
                              dialect=action.get("dialect") or "")
    if kind == "file_write":
        return _classify_write(action["paths"], cwd or workspace, workspace)
    if kind == "file_delete":
        return _critical("file_delete", _first(action["paths"]))
    if kind == "file_move":
        return _critical("file_move", _first(action["paths"]))
    if kind == "read":
        return _classify_read(action["paths"], cwd or workspace, workspace)
    if kind == "read_outside":
        return _critical("read_outside_workspace", _first(action["paths"]))
    if kind == "unity":
        return classify_unity(action.get("tool"), action.get("args"))
    if kind == "blender_code":
        return classify_blender_code(action.get("code"))
    if kind == "mail":
        # Owner decision (Burak, 27 Sep 2026): notes between chats are not critical.
        return _routine("mail")
    if kind == "permission":
        return _critical("permission_request", action.get("tool") or "")
    if kind == "other":
        return _classify_other(action.get("tool"))
    return _critical("unknown_action", action.get("tool") or kind or "")


# Claude's built-in read, agent and planning tools. Its write and shell tools map
# to file_write and shell before this; a built-in added later stays critical.
_CLAUDE_ROUTINE_TOOLS = frozenset({
    "Task", "Agent", "Skill", "WebFetch", "WebSearch", "Read", "Glob", "Grep", "LS",
    "TodoWrite", "TodoRead", "NotebookRead", "ToolSearch", "AskUserQuestion", "ExitPlanMode",
    "EnterPlanMode", "BashOutput", "KillShell", "ListMcpResourcesTool", "ReadMcpResourceTool",
})


def _classify_other(tool: Any) -> Risk:
    # An MCP tool reaching here belongs to a server Gamachine does not own (its
    # own servers are allowed or carded before the classifier).
    if isinstance(tool, str) and tool.startswith("mcp__"):
        return _critical("mcp_unknown_tool", tool)
    if tool in _CLAUDE_ROUTINE_TOOLS:
        return _routine("builtin_tool", tool)
    return _critical("unknown_action", tool if isinstance(tool, str) else "other")


def _first(paths: list) -> str:
    return str(paths[0]) if paths else ""


# ── Paths ────────────────────────────────────────────────────────────────────

# Agent and tool configuration directories: a write there can change what the
# agents (or their gates) do next, so it is critical wherever it sits.
_PROTECTED_DIRS = frozenset({
    ".git", ".claude", ".cursor", ".opencode", ".agents", ".gemini", ".codex", ".vscode",
    "projectsettings",
})
_PROTECTED_NAMES = frozenset({".mcp.json", "opencode.json"})
_PACKAGES_FILES = frozenset({"manifest.json", "packages-lock.json"})
# An NTFS 8.3 alias that realpath could not expand may name any protected entry.
_SHORT_NAME = re.compile(r"^[^~]{1,6}~\d+(\.[^.]{0,3})?$")


def _part(name: str) -> str:
    # Windows drops trailing dots and spaces and reads `x::$DATA` as x.
    name = name.split(":", 1)[0].rstrip(" .")
    if sys.platform == "darwin":
        # Measured on APFS: `Projectſettings` opens ProjectSettings and .lower() leaves the ſ.
        return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())
    return name.lower()


def _real(path: str) -> str:
    real = os.path.realpath(path)
    # Windows realpath answers with the extended prefix for some names
    # (measured: a "ProjectSettings. " component came back as \\?\C:\...).
    if real.startswith("\\\\?\\UNC\\"):
        real = "\\\\" + real[8:]
    elif real.startswith("\\\\?\\"):
        real = real[4:]
    return os.path.normcase(real)


def _resolve(path: Any, base: str) -> Optional[str]:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        return None
    p = os.path.expanduser(path.strip())
    if not os.path.isabs(p) or (os.name == "nt" and not ntpath.splitdrive(p)[0]
                                 and not p.startswith(("\\\\", "//"))):
        # Relative, or drive-relative/rooted on Windows ("\\x", "D:x"): only a
        # known base makes it mean anything.
        if not base:
            return None
        p = os.path.join(base, p)
    return _real(p)


def _relative_parts(path: Any, base: str, workspace: str) -> Optional[list]:
    """The parts of `path` below the workspace, or None when it is not inside."""
    if not workspace:
        return None
    root = _real(os.path.abspath(os.path.expanduser(workspace)))
    target = _resolve(path, base or workspace)
    return _resolved_parts(target, root)


def _resolved_parts(target: Optional[str], root: str) -> Optional[list]:
    if target is None:
        return None
    if target == root:
        return []
    prefix = root if root.endswith(os.sep) else root + os.sep
    if not target.startswith(prefix):
        return parts_below(target, root)
    return [p for p in re.split(r"[\\/]", target[len(prefix):]) if p]


def protected_reason(parts: list) -> Optional[str]:
    names = [_part(p) for p in parts]
    if not names:
        return "workspace root"
    # Other dot files (.gitignore, .editorconfig, .env) are ordinary workspace files.
    if any(n in _PROTECTED_DIRS for n in names) or names[-1] in _PROTECTED_NAMES:
        return "/".join(parts)
    if len(names) >= 2 and names[-2] == "packages" and names[-1] in _PACKAGES_FILES:
        return "/".join(parts)
    if any(_SHORT_NAME.match(n) for n in names):
        return "/".join(parts)
    return None


# Owner decision (Burak, 4 Nov 2026): agents may write outside the workspace
# under the approval mode, but never to the files holding Gamachine's own keys
# and tokens. Every agent write path refuses these in every mode.
_SECRET_DB_NAMES = ("unity_master_v3.db", "unity_master_v3.db-wal", "unity_master_v3.db-shm",
                    "unity_master_v3.db-journal")


_LOCAL_UNC_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
_ADMIN_SHARE = re.compile(r"^[a-z]\$$", re.IGNORECASE)


def _local_admin_share(path: str) -> str:
    r"""`\\localhost\C$\x` (also 127.0.0.1, ::1, this computer's name) as `C:\x`.

    The same file under another spelling must meet the same secret rule; any
    other UNC path is returned unchanged.
    """
    if os.name != "nt" or not path.startswith(("\\\\", "//")):
        return path
    parts = re.split(r"[\\/]+", path[2:], maxsplit=2)
    if len(parts) < 2 or not _ADMIN_SHARE.match(parts[1]):
        return path
    host = parts[0].lower().rstrip(".")
    if host not in _LOCAL_UNC_HOSTS and host != socket.gethostname().lower():
        return path
    return parts[1][0] + ":\\" + (parts[2] if len(parts) > 2 else "")


def write_target(path: Any, workspace: str) -> Optional[str]:
    """The real path a write of `path` lands on (relative = under `workspace`), inside or not.

    None for an empty path, or for a relative one without a workspace. Case is
    kept (no normcase): callers write to it and show it on the card.
    """
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        return None
    p = _local_admin_share(os.path.expanduser(path))
    if not os.path.isabs(p):
        if not workspace:
            return None
        p = os.path.join(os.path.expanduser(workspace), p)
    return os.path.realpath(p)


def secret_refusal(path: Any) -> str:
    return f"'{path}' Gamachine'in kendi anahtar/token dosyası; hiçbir modda yazılmaz."


def _secret_files() -> list:
    # Built on every call: home and DB_PATH may change (tests, a moved profile).
    home = os.path.expanduser("~")
    app_dir = os.path.join(home, ".unity_architect_ai")
    files = [os.path.join(app_dir, name) for name in
             ("api_key_fernet.key", "local-app-token") + _SECRET_DB_NAMES]
    files.append(os.path.join(home, ".unity-mcp", "local-api-token"))
    db_path = os.environ.get("DB_PATH")
    if db_path:
        # database.py keeps the Fernet key next to whichever database is in use.
        files += [db_path, db_path + "-wal", db_path + "-shm", db_path + "-journal",
                  os.path.join(os.path.dirname(db_path), "api_key_fernet.key")]
    return files


def _file_id(path: str) -> Optional[tuple]:
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino) if st.st_ino else None


def _same_folder(first: str, second: str) -> bool:
    """Whether two realpaths are one folder; identical strings decide it on Windows.

    A folder that does not exist yet is the one its folded name would open
    under the same parent: creating it may create the secret's folder.
    """
    if first == second:
        return True
    if os.name == "nt":
        return False
    first_id, second_id = _file_id(first), _file_id(second)
    if first_id or second_id:
        return first_id == second_id
    first_up, first_name = os.path.split(first)
    second_up, second_name = os.path.split(second)
    return (first_up != first and second_up != second and _part(first_name) == _part(second_name)
            and _same_folder(first_up, second_up))


def gamachine_secret_target(path: Any, base: str = "") -> Optional[str]:
    """The resolved target when `path` names one of Gamachine's secret files, else None.

    Compared by folder identity plus the folded file name (covers a secret that
    does not exist yet), and by file identity (volume + file id) of
    the existing secrets, so no spelling, hard link or 8.3 name can slip past.
    """
    target = _resolve(_local_admin_share(path.strip()) if isinstance(path, str) else path, base)
    if target is None:
        return None
    head, name = os.path.split(target)
    secrets = _secret_files()
    for secret in secrets:
        s_head, s_name = os.path.split(_real(os.path.abspath(secret)))
        if _part(name) == _part(s_name) and _same_folder(head, s_head):
            return target
    raw = os.path.expanduser(path.strip())
    if not os.path.isabs(raw) and base:
        raw = os.path.join(base, raw)
    target_id = _file_id(raw)
    if target_id is not None and any(_file_id(s) == target_id for s in secrets):
        return target
    return None


def _classify_write(paths: list, base: str, workspace: str) -> Risk:
    if not paths:
        return _critical("unknown_action", "file write without a path")
    for path in paths:
        parts = _relative_parts(path, base, workspace)
        if parts is None:
            return _critical("file_outside_workspace", path)
        if protected_reason(parts) is not None:
            return _critical("file_protected", path)
    return _routine("file_in_workspace", _first(paths))


def _classify_read(paths: list, base: str, workspace: str) -> Risk:
    for path in paths:
        if _relative_parts(path, base, workspace) is None:
            return _critical("read_outside_workspace", path)
    return _routine("read_in_workspace")


# ── Unity ────────────────────────────────────────────────────────────────────

UNITY_PREFIX = "mcp__unityMCP__"


# Owner decision (2 Nov 2026): these writes are critical in the shared ledger
# (tool_actions.json, which the Unity server also reads) but are
# not destructive, so balanced runs them without a card. Deletes, removes,
# moves, renames, code, packages, dialogs and Save As stay critical.
_UNITY_BALANCED_ROUTINE = {
    "manage_scene": frozenset({"create", "load", "close_scene"}),
    "manage_build": frozenset({"build", "batch", "cancel", "platform", "profiles",
                                "settings", "scenes"}),
    "manage_physics": frozenset({"set_settings", "set_collision_matrix"}),
    "manage_graphics": frozenset({"pipeline_set_quality", "pipeline_set_settings"}),
}


# Owner rule (2 Nov 2026): whatever the ledger says, an action that removes,
# deletes or destroys something is irreversible, on every Unity tool. clear* is not: it resets logs and
# transient state (read_console clear, particle_clear); tool_actions.json still marks the destructive ones.
_UNITY_DESTRUCTIVE = re.compile(r"(?:^|_)(?:remove|delete|destroy)")


# Same nesting limit as the ledger; a deeper batch is critical.
_UNITY_MAX_DEPTH = 8


def _fold(key: Any) -> Optional[str]:
    # The ledger's collision fold: the layers up to the Unity handler only drop underscores and change case.
    return key.replace("_", "").lower() if isinstance(key, str) else None


def _unity_destructive(args: Mapping) -> bool:
    return any(_fold(k) == "action" and isinstance(v, str) and _UNITY_DESTRUCTIVE.search(v.lower())
               for k, v in args.items())


def _unity_balanced_routine(bare: str, args: Mapping) -> bool:
    allowed = _UNITY_BALANCED_ROUTINE.get(bare)
    if not allowed:
        return False
    # One spelling of the action key only: the server folds case and underscores.
    keys = [k for k in args if _fold(k) == "action"]
    if keys != ["action"]:
        return False
    action = args["action"]
    return isinstance(action, str) and action.lower() in allowed


def classify_unity(tool: Any, args: Any, _depth: int = 0) -> Risk:
    if not isinstance(tool, str) or not tool:
        return _critical("unity_unknown_tool", "")
    bare = tool[len(UNITY_PREFIX):] if tool.startswith(UNITY_PREFIX) else tool
    if args is None:
        args = {}
    if not isinstance(args, Mapping):
        return _critical("unity_unknown_tool", bare)
    if bare == "batch_execute" or (bare == "scene_visit" and args.get("action") == "edit"):
        return _classify_unity_batch(bare, args, _depth)
    import unity_tool_policy  # stdlib-only, loads the ledger by path
    risk = unity_tool_policy.unity_action_risk(bare, args)
    detail = bare
    action = args.get("action")
    if isinstance(action, str) and action:
        detail = f"{bare}.{action}"
    if risk in ("read", "routine") and _unity_destructive(args):
        return _critical("unity_critical_action", detail)
    if risk == "read":
        return _routine("unity_read", detail)
    if risk == "routine" or (risk == "critical" and _unity_balanced_routine(bare, args)):
        return _routine("unity_routine_write", detail)
    if risk == "unknown":
        return _critical("unity_unknown_tool", detail)
    return _critical("unity_critical_action", detail)


def _classify_unity_batch(bare: str, args: Mapping, depth: int) -> Risk:
    """batch_execute: each nested call is judged by the same balanced rules; the batch is critical
    when one of them is, or when its shape cannot be read."""
    if depth >= _UNITY_MAX_DEPTH:
        return _critical("unity_critical_action", f"{bare}: nested too deep")
    field = "steps" if bare == "scene_visit" else "commands"
    lists = [v for k, v in args.items() if _fold(k) == field]
    if bare == "scene_visit" and (not lists or lists == [None]):
        lists = [[]]
    if (len(lists) != 1 or not isinstance(lists[0], (list, tuple))
            or (not lists[0] and bare == "batch_execute")):
        return _critical("unity_critical_action", f"{bare}: malformed {field}")
    reads = bare == "batch_execute"
    for command in lists[0]:
        if not isinstance(command, Mapping):
            return _critical("unity_critical_action", f"{bare}: malformed commands")
        names = [v for k, v in command.items() if _fold(k) == "tool"]
        inner = [v for k, v in command.items() if _fold(k) == "params"]
        if len(names) != 1 or not isinstance(names[0], str) or len(inner) > 1:
            return _critical("unity_critical_action", f"{bare}: malformed commands")
        inner_params = inner[0] if inner else None
        if inner_params is not None and not isinstance(inner_params, Mapping):
            return _critical("unity_critical_action", f"{bare}: malformed command params")
        risk = classify_unity(names[0], inner_params, depth + 1)
        if risk.critical:
            return risk
        reads = reads and risk.reason == "unity_read"
    return _routine("unity_read" if reads else "unity_routine_write", bare)


# ── Blender code ─────────────────────────────────────────────────────────────

# Owner decision (Burak, 2 Nov 2026): in balanced mode ordinary scene building
# (objects, materials, modifiers, single deletes, selections) runs with no card;
# only code that reaches outside the scene asks. This reads the code, it does
# not sandbox it: getattr on bpy objects with names the code builds at run time
# can still hide intent; auto mode runs every call with no card at all.
_BLENDER_SYSTEM_MODULES = frozenset({
    "os", "sys", "subprocess", "shutil", "socket", "ctypes", "urllib", "http", "requests",
    "pathlib", "importlib", "multiprocessing", "threading", "webbrowser",
})
# A safe list, as for shell commands: an import outside it is critical, since a
# list of dangerous modules always misses one (io, pickle, tempfile, runpy, nt...).
# addon_utils stays: upstream's rigging guide enables Rigify with it. operator
# (attrgetter/methodcaller), functools, dataclasses and string (Formatter) reach
# attributes by run-time names, so they are not on it.
_BLENDER_MODULES = frozenset({
    "bpy", "bpy_extras", "bmesh", "mathutils", "bl_math", "addon_utils", "math", "cmath",
    "random", "colorsys", "collections", "itertools", "statistics",
    "typing", "enum", "copy", "re", "json", "time", "datetime",
    "decimal", "fractions", "heapq", "bisect", "textwrap", "numpy",
})
_BLENDER_BUILTINS = {
    "open": "file access", "exec": "runs code", "eval": "runs code", "compile": "runs code",
    "__import__": "dynamic import", "globals": "namespace access", "locals": "namespace access",
    "vars": "namespace access", "breakpoint": "runs code",
}
# Allowed only as a direct call on a bpy object with a literal attribute name.
_BLENDER_ATTR_BUILTINS = frozenset({"getattr", "setattr", "delattr"})
_BLENDER_INTERNAL_ATTRS = frozenset({
    "f_globals", "f_locals", "f_builtins", "f_back", "gi_frame", "cr_frame", "ag_frame",
    "tb_frame", "tb_next", "gi_code", "co_code", "func_globals",
})
# Methods that write a file wherever they are called (Image.save/save_render/unpack,
# ndarray.tofile) or run a text block as a module.
_BLENDER_WRITE_METHODS = frozenset({"save", "save_render", "unpack", "tofile"})
_NUMPY_FILE_FUNCS = frozenset({
    "save", "savez", "savez_compressed", "load", "loadtxt", "savetxt", "genfromtxt",
    "fromfile", "memmap", "fromregex", "DataSource",
})
_BLENDER_PREFIXES = (
    ("bpy.ops.wm", "window-manager operator"),
    ("bpy.ops.preferences", "preferences"),
    ("bpy.context.preferences", "preferences"),
    ("bpy.ops.script", "script operator"),
    ("bpy.ops.extensions", "extensions operator"),
    ("bpy.ops.file", "file operator"),
    ("bpy.ops.text.run_script", "runs a text block"),
    ("bpy.ops.outliner.orphans_purge", "mass delete"),
    ("bpy.data.orphans_purge", "mass delete"),
    ("bpy.data.batch_remove", "mass delete"),
    ("bpy.data.libraries.write", "library file access"),
    ("bpy.data.libraries.load", "library file access"),
    ("bpy.data.texts.load", "file read"),
    ("bpy.data.images.load", "file read"),
    ("bpy.data.fonts.load", "file read"),
    ("bpy.data.sounds.load", "file read"),
    ("bpy.data.movieclips.load", "file read"),
    ("bpy.data.volumes.load", "file read"),
    ("bpy.ops.sequencer.render_animation", "file write"),
    ("bpy.ops.ptcache", "cache on disk"),
    ("bpy.ops.fluid.bake", "cache on disk"),
    ("bpy.ops.dynamicpaint.bake", "cache on disk"),
    ("bpy.ops.sound.mixdown", "file write"),
    ("bpy.ops.console", "runs code"),
    ("bpy.app.handlers", "handlers or timers"),
    ("bpy.app.timers", "handlers or timers"),
    ("bpy.utils.execfile", "runs a file"),
    ("bpy.utils.load_scripts", "runs scripts"),
)
_LOOPS = (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp, ast.DictComp,
          ast.GeneratorExp)
_DATA_REMOVE = re.compile(r"bpy\.data\.[^.]+\.remove")
_OBJECT_DELETE = frozenset({"bpy.ops.object.delete", "bpy.ops.outliner.delete"})
_RENDER_OPS = frozenset({"bpy.ops.render.render", "bpy.ops.render.opengl"})
_BAKE_OPS = frozenset({"bpy.ops.object.bake", "bpy.ops.object.bake_image"})
_BLENDER_MAX_CHARS = 200_000


def _dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + ".")


def _blender_path_reason(path: str) -> Optional[str]:
    segs = path.split(".")
    if segs[0] in _BLENDER_SYSTEM_MODULES:
        return "system module"
    if segs[0] == "numpy" and len(segs) > 1 and segs[1] in _NUMPY_FILE_FUNCS:
        return "file access"
    for prefix, what in _BLENDER_PREFIXES:
        if _under(path, prefix):
            return what
    if len(segs) >= 3 and segs[:2] == ["bpy", "ops"]:
        group, op = segs[2], (segs[3] if len(segs) > 3 else "")
        # "open" or "open_*", not "opengl" (a viewport render that writes nothing by itself).
        if group.startswith(("export_", "import_")) or op.startswith(("export", "import", "open_")) or op == "open":
            return "file operator"
        if group == "fluid" and op.startswith("bake"):
            return "cache on disk"
        if op.startswith("save"):
            return "file write"
    if len(segs) >= 3 and segs[:2] == ["bpy", "utils"] and segs[2].startswith(("register", "unregister")):
        return "registers code"
    return None


class _BlenderScan(ast.NodeVisitor):
    """Collects every critical finding with its position; the first one wins."""

    def __init__(self, aliases: dict, parents: dict):
        self.aliases, self.parents = aliases, parents
        self.found: list = []
        self.loops = 0
        self.mass_select: list = []
        self.deletes: list = []

    def flag(self, node, what: str, name: str) -> None:
        self.found.append(((getattr(node, "lineno", 0), getattr(node, "col_offset", 0)), what, name))

    def chains(self, node) -> set:
        return _blender_chains(node, self.aliases)

    def generic_visit(self, node):
        loop = isinstance(node, _LOOPS)
        self.loops += loop
        super().generic_visit(node)
        self.loops -= loop

    def visit_Import(self, node):
        for alias in node.names:
            self._module(node, alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        if node.level or not node.module:
            self.flag(node, "relative import", node.module or ".")
        else:
            self._module(node, node.module)
            for alias in node.names:
                if alias.name == "*":
                    self.flag(node, "star import", node.module)
                elif (why := _blender_path_reason(f"{node.module}.{alias.name}")) is not None:
                    self.flag(node, why, f"{node.module}.{alias.name}")
        self.generic_visit(node)

    def _module(self, node, name: str) -> None:
        root = name.split(".")[0]
        if root in _BLENDER_SYSTEM_MODULES:
            self.flag(node, "system module", name)
        elif root not in _BLENDER_MODULES:
            self.flag(node, "module outside the scene-building list", name)

    def visit_Name(self, node):
        if node.id in _BLENDER_BUILTINS:
            self.flag(node, _BLENDER_BUILTINS[node.id], node.id)
        elif _dunder(node.id):
            self.flag(node, "dunder name", node.id)
        elif node.id in _BLENDER_SYSTEM_MODULES:
            self.flag(node, "system module", node.id)
        elif node.id in _BLENDER_ATTR_BUILTINS and not self._bpy_attr_call(node):
            self.flag(node, "dynamic attribute access", node.id)
        self.generic_visit(node)

    def _bpy_attr_call(self, node) -> bool:
        call = self.parents.get(node)
        if not isinstance(call, ast.Call) or call.func is not node or len(call.args) < 2:
            return False
        name = call.args[1]
        if not (isinstance(name, ast.Constant) and isinstance(name.value, str)) or _dunder(name.value):
            return False
        roots = self.chains(call.args[0])
        if not roots or not all(r == "bpy" or r.startswith("bpy.") for r in roots):
            return False
        for root in roots:
            if (why := _blender_path_reason(f"{root}.{name.value}")) is not None:
                self.flag(call, why, f"{root}.{name.value}")
        return True

    def visit_Constant(self, node):
        # getattr(x, "__cla" + "ss__") and friends: a dunder name assembled from strings.
        if isinstance(node.value, str) and "__" in node.value:
            self.flag(node, "dunder string", node.value)

    def visit_Attribute(self, node):
        if _dunder(node.attr):
            self.flag(node, "dunder attribute", node.attr)
        elif node.attr in _BLENDER_INTERNAL_ATTRS:
            self.flag(node, "interpreter internals", node.attr)
        elif node.attr in _BLENDER_SYSTEM_MODULES:
            self.flag(node, "system module", node.attr)
        elif node.attr == "as_module":
            self.flag(node, "runs a text block", node.attr)
        parent = self.parents.get(node)
        called = isinstance(parent, ast.Call) and parent.func is node
        if called and node.attr in _BLENDER_WRITE_METHODS:
            self.flag(node, "file write", node.attr)
        if not (isinstance(parent, ast.Attribute) and parent.value is node):
            for path in self.chains(node):
                if (why := _blender_path_reason(path)) is not None:
                    self.flag(node, why, path)
                if _DATA_REMOVE.fullmatch(path) and (self.loops or not called):
                    self.flag(node, "removes data in a loop", path)
                if called:
                    self._op_call(parent, path)
        self.generic_visit(node)

    def _op_call(self, call, path: str) -> None:
        pos = (call.lineno, call.col_offset)
        if path.startswith("bpy.ops."):
            # A render with animation=True writes every frame to the output path.
            writes = {"write_still"} | ({"animation"} if path in _RENDER_OPS else set())
            for kw in call.keywords:
                if kw.arg is None and (path in _RENDER_OPS or path in _BAKE_OPS):
                    # **kwargs may carry animation, write_still or save_mode.
                    self.flag(call, "file write", f"{path}(**)")
                elif kw.arg in writes and not (isinstance(kw.value, ast.Constant) and not kw.value.value):
                    self.flag(call, "file write", f"{path}({kw.arg})")
                elif (path in _BAKE_OPS and kw.arg == "save_mode"
                      and not (isinstance(kw.value, ast.Constant) and kw.value.value == "INTERNAL")):
                    self.flag(call, "file write", f"{path}(save_mode)")
        if path in _OBJECT_DELETE:
            if self.loops:
                self.flag(call, "removes data in a loop", path)
            self.deletes.append((pos, path))
        elif path.startswith("bpy.ops.object.select_"):
            action = next((kw.value for kw in call.keywords if kw.arg == "action"), None)
            if not (path == "bpy.ops.object.select_all" and isinstance(action, ast.Constant)
                    and action.value == "DESELECT"):
                self.mass_select.append(pos)
        elif path.endswith(".select_set") and self.loops:
            self.mass_select.append(pos)


def _blender_chains(node, aliases: dict) -> set:
    """Dotted paths `node` may name, with import and assignment aliases expanded."""
    parts = []
    while True:
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Subscript):
            parts.append("[]")
            node = node.value
        elif isinstance(node, ast.Call):
            parts.append("()")
            node = node.func
        elif isinstance(node, ast.Name):
            tail = ".".join(reversed(parts))
            return {f"{root}.{tail}" if tail else root for root in aliases.get(node.id, {node.id})}
        else:
            return set()


def _blender_aliases(tree) -> dict:
    """name -> the dotted paths it is bound to by imports, assignments and loop targets."""
    aliases: dict = {}

    def bind(name: str, paths) -> bool:
        before = aliases.get(name)
        aliases[name] = (before or set()) | set(paths)
        return aliases[name] != before

    for _ in range(5):
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.asname:
                        changed |= bind(a.asname, {a.name})
                    else:
                        changed |= bind(a.name.split(".")[0], {a.name.split(".")[0]})
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for a in node.names:
                    changed |= bind(a.asname or a.name, {f"{node.module}.{a.name}"})
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                paths = _blender_chains(node.value, aliases)
                for target in targets:
                    if isinstance(target, ast.Name) and paths:
                        changed |= bind(target.id, paths)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                paths = {p + ".[]" for p in _blender_chains(node.iter, aliases)}
                if isinstance(node.target, ast.Name) and paths:
                    changed |= bind(node.target.id, paths)
        if not changed:
            break
    return aliases


def classify_blender_code(code: Any) -> Risk:
    """execute_blender_code's code: critical when it reaches files, programs,
    the network, the open .blend, Blender's own code hooks, or removes data en
    masse; everything else (bpy scene building, maths) is routine."""
    if not isinstance(code, str):
        return _critical("blender_code: no code", type(code).__name__)
    if len(code) > _BLENDER_MAX_CHARS:
        return _critical("blender_code: too long to review", f"{len(code)} characters")
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return _critical("blender_code: unparsable", type(exc).__name__)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    scan = _BlenderScan(_blender_aliases(tree), parents)
    scan.visit(tree)
    for pos, path in scan.deletes:
        if any(sel < pos for sel in scan.mass_select):
            scan.flag(ast.Pass(lineno=pos[0], col_offset=pos[1]), "mass delete after select all", path)
    if scan.found:
        _, what, name = min(scan.found, key=lambda f: f[0])
        return _critical(f"blender_code: {what} ({_short(name, 60)})", name)
    return _routine("blender_code")


# ── Shell ────────────────────────────────────────────────────────────────────

# The only characters a build/test allow-list command may hold. Allowed, not
# filtered: quotes, $ ` ; & | < > ( ) { } @ # , % ! ^ * ? [ ] ~ and anything
# typographic change what a shell runs or how it splits the words, in one of
# bash, cmd.exe or PowerShell.
_TURKISH_LETTERS = "çÇğĞıİöÖşŞüÜâÂîÎûÛ"
_BUILD_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-./\\:=+"
    + _TURKISH_LETTERS)

_DOTNET_COMMON_VALUE = {"-c", "--configuration", "-f", "--framework", "-v", "--verbosity"}
_DOTNET_COMMON_FLAGS = {"--nologo", "--no-restore", "--no-dependencies"}
_DOTNET = {
    "build": (_DOTNET_COMMON_VALUE, _DOTNET_COMMON_FLAGS | {"--no-incremental"}),
    "test": (_DOTNET_COMMON_VALUE | {"--filter"}, _DOTNET_COMMON_FLAGS | {"--no-build"}),
    # Restore only from the lock file: without it a restore resolves versions
    # from the network.
    "restore": ({"-v", "--verbosity"}, {"--locked-mode", "--nologo"}),
}
_NPM_SCRIPTS = {"build", "test", "lint"}
_TSC_VALUE = {"-p", "--project"}
_TSC_FLAGS = {"--noemit", "--pretty", "--skiplibcheck"}
# pytest flags that only select, report or stop; --basetemp (deletes its
# directory), --junitxml and plugin loading are deliberately missing.
_PYTEST_VALUE = {"-k", "-m", "--tb", "--maxfail", "--durations"}
_PYTEST_FLAGS = {"-q", "-v", "-vv", "-x", "-s", "-l", "--quiet", "--verbose", "--exitfirst",
                 "--lf", "--last-failed", "--ff", "--failed-first", "--co", "--collect-only",
                 "--no-header", "--disable-warnings", "--showlocals"}
_PYTHONS = {"python", "python3", "py"}
_GIT_READS = {"status", "log", "diff", "show", "branch", "remote", "stash", "fetch"}


def _program(token: str) -> Optional[str]:
    """Bare program name, lower case; None for anything with a path in it."""
    if not token or re.search(r"[\\/:]", token):
        return None
    name = token.lower()
    for ext in (".exe", ".cmd"):
        if name.endswith(ext):
            name = name[:-len(ext)]
    return name


def _flags_ok(tokens: list, value_flags: set, flags: set, *, positional: bool) -> bool:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low.startswith("-"):
            name, eq, _ = low.partition("=")
            if name in value_flags:
                if eq:
                    i += 1
                    continue
                if i + 1 >= len(tokens) or tokens[i + 1].startswith("-"):
                    return False
                i += 2
                continue
            if low in flags and not eq:
                i += 1
                continue
            return False
        if not positional:
            return False
        i += 1
    return True


def _pytest_args_ok(tokens: list) -> bool:
    rest = []
    i = 0
    while i < len(tokens):
        # `-p no:<plugin>` only turns a plugin off; any other -p loads code.
        if tokens[i] == "-p" and i + 1 < len(tokens) and tokens[i + 1].startswith("no:"):
            i += 2
            continue
        if re.fullmatch(r"-r[a-zA-Z]+", tokens[i]):
            i += 1
            continue
        rest.append(tokens[i])
        i += 1
    return _flags_ok(rest, _PYTEST_VALUE, _PYTEST_FLAGS, positional=True)


def _build_form(tokens: list) -> Optional[str]:
    """The allow-list entry `tokens` matches exactly, else None."""
    head = _program(tokens[0])
    args = tokens[1:]
    if head == "dotnet" and args:
        spec = _DOTNET.get(args[0].lower())
        if spec is None:
            return None
        if args[0].lower() == "restore" and "--locked-mode" not in [a.lower() for a in args]:
            return None
        return f"dotnet {args[0].lower()}" if _flags_ok(args[1:], *spec, positional=True) else None
    if head == "npm" and args:
        if args[0] == "test":
            rest = args[1:]
            form = "npm test"
        elif args[0] == "run" and len(args) >= 2 and args[1] in _NPM_SCRIPTS:
            rest = args[2:]
            form = f"npm run {args[1]}"
        else:
            return None
        # Anything after `--` goes to the project's own script.
        return form if not rest or rest[0] == "--" else None
    if head == "npx" and args:
        if args[0] in ("--no-install", "--no"):
            args = args[1:]
        if not args or args[0] != "tsc":
            return None
        low = [a.lower() for a in args[1:]]
        if "--noemit" not in low:
            return None
        return "npx tsc --noEmit" if _flags_ok(args[1:], _TSC_VALUE, _TSC_FLAGS, positional=False) else None
    if head == "pytest":
        return "pytest" if _pytest_args_ok(args) else None
    if head in _PYTHONS and len(args) >= 2 and args[0] == "-m" and args[1] == "pytest":
        return "python -m pytest" if _pytest_args_ok(args[2:]) else None
    return None


def _confinement_root(cwd: str, workspace: str) -> "tuple[Optional[str], bool]":
    """(directory relative arguments resolve against, cwd is acceptable)."""
    if not workspace:
        return (cwd or None), not cwd
    if not cwd:
        return workspace, True
    if os.path.isabs(cwd) and os.path.normcase(cwd) == os.path.normcase(workspace):
        root = _resolve(cwd, workspace)
        return root, root is not None
    if _relative_parts(cwd, workspace, workspace) is None:
        return None, False
    return _resolve(cwd, workspace), True


def classify_shell(command: Any, *, cwd: str = "", workspace: str = "", _depth: int = 0,
                   dialect: str = "") -> Risk:
    if not isinstance(command, str) or not command.strip():
        return _critical("shell_unparseable", "")
    if _depth > 3:
        return _critical("shell_inline_code", "nested too deep")
    try:
        return _classify_script(command.strip(), cwd, workspace, _depth, dialect)
    except (OSError, ValueError):
        return _critical("shell_unparseable", command)


def _classify_script(raw: str, cwd: str, workspace: str, depth: int, dialect: str) -> Risk:
    ps = dialect == "powershell"
    syntax = dialect or ("plain" if command_safety._windows_kipi() else "posix")
    try:
        stages = split_commands(raw, syntax)
    except ValueError as exc:
        # Preserve the established reasons for a single unsupported form.
        if not dialect or str(exc) == "background command":
            risk = _trigger([w for w in _WORDS.split(raw) if w])
            if risk is not None:
                return risk
        head = _verb(command_head(raw)[0])
        if str(exc) in {"unbalanced shell syntax", "unbalanced group", "ambiguous shell punctuation"}:
            if head in _POWERSHELLS | {"cmd"} or (ps and str(exc) == "ambiguous shell punctuation"):
                return _critical("shell_inline_code", raw if ps else head)
            if str(exc) != "ambiguous shell punctuation":
                return _critical("shell_unparseable", raw)
        return _critical("shell_metachar", raw)
    root, cwd_ok = _confinement_root(cwd, workspace)
    states = [(root, {})]
    downloaded = False
    risk = _routine("shell_in_workspace")
    for stage in stages:
        if dialect == "cmd":
            exe, tail, grouped = _cmd_head(stage.command)
        else:
            exe, tail = command_head(stage.command)
            grouped = False
        head = _verb(exe)
        if exe in {"&", "."}:
            head = _verb(command_head(tail)[0])
        runs_code = (head in _SHELL_INTERPRETERS or head in _INLINE_VERBS
                     or _CODE_INTERPRETER.fullmatch(head) or head == "eval")
        if stage.incoming == "|" and (runs_code or head in {"xargs", "parallel"}):
            return _critical("shell_metachar", stage.command)
        if downloaded and (runs_code or exe in {"&", "."} or _EXECUTABLE_PATH.search(exe)):
            return _critical("shell_inline_code", stage.command)
        downloaded |= head in _HTTP_CLIENTS
        next_states = []
        for base, variables in states:
            if not cwd_ok:
                return _critical("shell_outside_workspace", head)
            try:
                if ps and stage.command.startswith("$") and stage.command.lower() != "$psversiontable":
                    assignment = ps_assignment(stage.command, variables, base or "")
                    if (assignment is None or stage.incoming in {"|", "&&", "||"} or stage.output
                            or assignment[0].endswith("preference")):
                        return _critical("shell_inline_code", stage.command)
                    name, value = assignment
                    next_states.append((base, {**variables, name: value}))
                    continue
                for target in stage.output:
                    risk = _output_risk(target, base, workspace, syntax, variables)
                    if risk.critical:
                        return risk
                if ps or (not dialect and (_EXPLICIT_PS.fullmatch(head)
                                           or _PS_PROPERTY_PIPELINE.fullmatch(stage.command))):
                    risk, location = _powershell_stage(stage, base, workspace, variables, depth)
                else:
                    risk, location = _command_stage(stage.command, base, workspace, depth, syntax,
                                                    command=(exe, tail))
            except ValueError:
                return _critical("shell_inline_code" if ps else "shell_unparseable", stage.command)
            except OSError:
                return _critical("shell_unparseable", stage.command)
            if risk.critical:
                return risk
            if grouped:
                # cmd groups can hide operators and redirections from the outer lexer.
                return _critical("shell_unparseable", stage.command)
            next_states.append((base, variables))
            # A failing or skipped location change leaves the previous cwd in
            # effect. Check subsequent relative operands in either location.
            if location is not None and all(loc != location or bindings != variables
                                            for loc, bindings in next_states):
                next_states.append((location, variables))
            if len(next_states) > 8:
                return _critical("shell_unparseable", stage.command)
        states = next_states
    return risk


def _path_risk(value: str, base: Optional[str], workspace: str, *, write: bool = False,
               recursive: bool = False, wildcards: bool = False) -> Risk:
    # On Unix, PowerShell also accepts backslashes as directory separators.
    path = value if os.name == "nt" else value.replace("\\", "/")
    has_wildcard = any(ch in path for ch in _WILDCARDS)
    if (not path or path != path.strip() or command_safety._names_a_provider(path)
            or _DEVICE_PATH.search(path)
            or (has_wildcard and (not wildcards or write or recursive))
            or (os.name != "nt" and ntpath.splitdrive(path)[0])
            or (os.name == "nt" and any(re.fullmatch(r"\.{2,}[ .]*", part) and part != ".."
                                       for part in re.split(r"[\\/]", path)))):
        return _critical("file_outside_workspace" if write else "read_outside_workspace", value)
    if has_wildcard:
        return _wildcard_read_risk(path, base, workspace)
    if recursive:
        return _recursive_read_risk(path, base or "", workspace)
    result = (_classify_write if write else _classify_read)([path], base or "", workspace)
    if write and (result.reason == "file_protected" or _GAMACHINE_CONFIG.search(path)):
        return _critical("shell_tool_config", value)
    return result


def _output_risk(raw: str, base: Optional[str], workspace: str, syntax: str,
                 variables: dict[str, str]) -> Risk:
    if syntax == "powershell":
        if raw.lower() == "$null":
            return _routine("file_in_workspace")
        words = ps_words(raw, variables, base or "")
        if len(words) != 1:
            return _critical("shell_unparseable", raw)
        value = words[0].value
    elif syntax == "posix":
        words = shlex.split(raw)
        if len(words) != 1 or any(ch in raw for ch in "$" + chr(96) + "{}"):
            return _critical("shell_metachar", raw)
        value = words[0]
    else:
        if any(ch in raw for ch in "$%" + chr(96) + "^{}!"):
            return _critical("shell_metachar", raw)
        value = raw[1:-1] if raw[0] in "'\"" and raw[-1] == raw[0] else raw
    if value == "/dev/null" or (syntax != "posix" and value.lower() == "nul"):
        return _routine("file_in_workspace")
    return _path_risk(value, base, workspace, write=True)


def _command_stage(raw: str, root: Optional[str], workspace: str, depth: int, dialect: str,
                   words: Optional[list[str]] = None, *,
                   command: Optional[tuple[str, str]] = None) -> tuple[Risk, Optional[str]]:
    exe, tail = command if command is not None else command_head(raw)
    head = _verb(exe)
    if head in _POWERSHELLS | {"cmd"}:
        try:
            script = wrapper_script(exe, head, tail, posix=dialect == "posix")
        except ValueError:
            return _critical("shell_inline_code", head), None
        syntax = "cmd" if head == "cmd" else "powershell"
        risk = classify_shell(script, cwd=root or "", workspace=workspace, _depth=depth + 1,
                              dialect=syntax)
        if (syntax == "powershell" and risk.reason == "read_outside_workspace"
                and any(mark in script for mark in ("'", ","))):
            # Keep the wrapped-code reason for quoted or comma-delimited outside operands.
            return _critical("shell_inline_code", risk.detail), None
        return risk, None
    if dialect == "cmd":
        if head in _CMD_DISPATCH:
            return _critical("shell_inline_code", head), None
        tokens = [exe, *_cmd_words(tail)]
    else:
        tokens = words if words is not None else command_safety._tokenize(raw)
    if head in _TEXT_PROGRAMS:
        return _text_program_risk(head, tail, tokens, dialect, root, workspace, depth), None
    if tokens and root and _brace_escapes(tokens, root):
        return _critical("shell_outside_workspace", _verb(tokens[0])), None
    if dialect == "cmd" and head in {"dir", "type", "cd", "chdir", "copy", "md", "mkdir"}:
        return _cmd_stage(head, tokens[1:], root, workspace)
    if words is None and dialect != "cmd" and command_safety.is_auto_safe(raw, root):
        return _routine("shell_safe_list", raw.split()[0]), None
    if tokens and all(ch in _BUILD_CHARS for ch in raw):
        form = _build_form(tokens)
        if form and command_safety._stays_in_workspace(tokens, root, native=True):
            return _routine("shell_build_allowlist", form), None
    if tokens and (risk := _native_option_risk(head, tokens[1:])) is not None:
        return risk, None
    if tokens and head in {"cd", "chdir"}:
        if len(tokens) != 2 or tokens[1].startswith("-"):
            return _critical("shell_inline_code", raw), None
        risk = _path_risk(tokens[1], root, workspace)
        return risk, None if risk.critical else _resolve(tokens[1], root or "")
    return _shell_reason(raw, tokens, True, root, root or "", workspace, depth,
                         trusted_words=words is not None or dialect == "cmd",
                         powershell_words=words is not None), None


def _cmd_stage(head: str, args: list[str], root: Optional[str], workspace: str
               ) -> tuple[Risk, Optional[str]]:
    if head in {"cd", "chdir"} and args and args[0].lower() == "/d":
        args = args[1:]
    if head == "dir":
        args = [a for a in args if not re.fullmatch(r"/(?:b|w|d|p|a(?::[-dhrsaiol]+)?)", a, re.I)]
    if not args and head in {"dir", "cd", "chdir"}:
        return _routine("shell_in_workspace", head), None
    if (not args or any(a.startswith(("-", "/")) for a in args)
            or (head in {"cd", "chdir"} and len(args) != 1)
            or (head == "copy" and (len(args) != 2 or any("+" in a for a in args)))):
        return _critical("shell_inline_code", head), None
    for i, path in enumerate(args):
        risk = _path_risk(path, root, workspace, write=head in {"md", "mkdir"} or
                          (head == "copy" and i == 1))
        if risk.critical:
            return risk, None
    return risk, _resolve(args[0], root or "") if head in {"cd", "chdir"} else None


_PS_PROPERTY_PIPELINE = re.compile(r"\((.+)\)\.[A-Za-z_][A-Za-z_0-9]*", re.DOTALL)


def _powershell_stage(stage, base: Optional[str], workspace: str, variables: dict[str, str],
                      depth: int, *, read_only: bool = False) -> tuple[Risk, Optional[str]]:
    raw = stage.command
    if not read_only and (property_read := _PS_PROPERTY_PIPELINE.fullmatch(raw)):
        pipeline = split_commands(property_read[1], "powershell")
        if (stage.incoming == "|" or stage.output or
                any(p.output or p.incoming not in {"", "|"} for p in pipeline)):
            return _critical("shell_inline_code", raw), None
        for part in pipeline:
            risk, _ = _powershell_stage(part, base, workspace, variables, depth, read_only=True)
            if risk.critical:
                return risk, None
        return risk, None
    if raw.lower() == "$psversiontable":
        return _routine("shell_in_workspace", "$PSVersionTable"), None
    exe, tail = command_head(raw)
    call = exe in {"&", "."}
    if call:
        raw = tail
        exe, tail = command_head(raw)
    head = _verb(exe)
    verb = _PS_ALIAS.get(head, head)
    if not exe or (not call and raw[0] in "'\"") or exe.startswith("$"):
        return _critical("shell_inline_code", stage.command), None
    if read_only:
        if not call and exe.lower() == head:
            if verb in _PS_READ_OPTIONS and verb != "set-location":
                return _powershell_paths(verb, ps_words(tail, variables, base or ""),
                                         base, workspace, stage.incoming == "|")
            if ps_filter(verb, tail, variables, base or ""):
                return _routine("shell_in_workspace", verb), None
        return _critical("shell_inline_code", raw), None
    if head in _POWERSHELLS | {"cmd"}:
        return _command_stage(raw, base, workspace, depth, "powershell")
    # Collect known cmdlets/aliases separately from native programs. A
    # path-qualified spelling does not name the built-in cmdlet.
    native = (head in _PS_NATIVE or _CODE_INTERPRETER.fullmatch(head)
              or exe.lower().endswith((".exe", ".com", ".bat", ".cmd")))
    qualified = exe != ntpath.basename(exe)
    explicit_native = exe.lower().endswith((".exe", ".com", ".bat", ".cmd"))
    if (call and (not native or (head in _PS_ALIAS and not explicit_native))
            or qualified and not explicit_native
            or qualified and _path_risk(exe, base, workspace).critical):
        return _critical("shell_inline_code", stage.command), None
    if verb in {"where-object", "foreach-object"} and not (call or explicit_native):
        if ps_filter(verb, tail, variables, base or ""):
            return _routine("shell_in_workspace", verb), None
        return _critical("shell_inline_code", stage.command), None
    if not call and not explicit_native:
        if head in _DELETE_MOVE | _INLINE_VERBS | _PERMISSION | _SYSTEM_INSTALLERS | _REGISTRY_WRITES:
            return _trigger([head]) or _critical("shell_inline_code", head), None
    words = ps_words(tail, variables, base or "")
    args = [w.value for w in words]
    if not call and not explicit_native:
        if head == "sc" and args and args[0].lower() in _SERVICE_CHANGES:
            return _critical("shell_permission", "sc " + args[0].lower()), None
        if verb in _PS_READ_OPTIONS or verb in _PS_WRITE_OPTIONS:
            return _powershell_paths(verb, words, base, workspace, stage.incoming == "|")
        if verb == "join-path":
            ps_join(words, base or "")
            return _routine("shell_in_workspace", verb), None
        if verb in {"invoke-webrequest", "invoke-restmethod", "curl", "wget"}:
            return _powershell_web(head, words, base, workspace)
        if ps_filter(verb, tail, variables, base or ""):
            return _routine("shell_in_workspace", verb), None
    if not native or any(w == Word(",") or "%" in w.value or w.value == "--%" for w in words):
        return _critical("shell_inline_code", stage.command), None
    if any(a.startswith("@") or any(c in ntpath.dirname(a) for c in _WILDCARDS) for a in args):
        return _critical("shell_inline_code", stage.command), None
    if head == "git" and any(a.startswith("-O") and len(a) > 2 for a in args):
        return _critical("shell_inline_code", stage.command), None
    return _command_stage(raw, base, workspace, depth, "powershell", [exe, *args])


def _powershell_paths(verb: str, words: list[Word], base: Optional[str], workspace: str,
                      piped: bool) -> tuple[Risk, Optional[str]]:
    write = verb in _PS_WRITE_OPTIONS
    options = _PS_WRITE_OPTIONS[verb] if write else _PS_READ_OPTIONS[verb]
    specs = {**_PATH_OPTIONS, **options}
    if not write:
        specs |= _DEFAULT_READ
    pattern = None
    if write or verb == "set-location":
        args, positional = ps_arguments(words, specs)
    else:
        args, groups = ps_argument_groups(words, specs)
        pattern = args.get("pattern")
        if verb == "select-string" and pattern is None and groups:
            pattern, *groups = groups
        positional = [value for group in groups for value in group]
    path_keys = [key for key in ("path", "literalpath", "filepath") if key in args]
    if len(path_keys) > 1:
        return _critical("shell_inline_code", verb), None
    paths = args[path_keys[0]] if path_keys else []
    if verb == "select-string":
        paths = [*paths, *positional]
        if (piped and pattern and not paths
                and all(specs[key] == "switch" for key in args if key != "pattern")):
            return _routine("shell_in_workspace", verb), None
    elif verb == "copy-item":
        destination = args.get("destination") or positional[-1:]
        remaining = positional if "destination" in args else positional[:-1]
        paths = [*paths, *remaining]
        if len(destination) != 1 or not paths:
            return _critical("shell_inline_code", verb), None
        for source in paths:
            risk = _path_risk(source, base, workspace)
            if risk.critical:
                return risk, None
        paths = destination
    elif write:
        if verb == "new-item" and any(t.lower() not in {"file", "directory"} for t in args.get("itemtype", [])):
            return _critical("shell_inline_code", verb), None
        if not paths:
            paths = positional[:1]
            positional = positional[1:]
        if len(positional) > (1 if verb in {"set-content", "add-content", "new-item"} else 0):
            return _critical("shell_inline_code", verb), None
        if "name" in args:
            names = args["name"]
            if len(names) != 1 or re.search(r"[\\/:]", names[0]) or names[0] in {".", ".."}:
                return _critical("shell_inline_code", verb), None
            paths = [os.path.join(p, names[0]) for p in (paths or ["."])]
    else:
        paths = [*paths, *positional]
    if not paths and (write or piped or verb not in {"get-location", "get-childitem", "get-item", "select-string"}):
        return _critical("shell_inline_code", verb), None
    if verb == "set-location" and len(paths) != 1:
        return _critical("shell_inline_code", verb), None
    if any(re.search(r"[\\/:]", value) for key in ("include", "exclude") for value in args.get(key, ())):
        return _critical("shell_inline_code", verb), None
    recursive = verb == "get-childitem" and ("recurse" in args or "r" in args)
    wildcards = not write and verb != "set-location" and "literalpath" not in args
    for path in paths or (["."] if recursive else []):
        risk = _path_risk(path, base, workspace, write=write, recursive=recursive, wildcards=wildcards)
        if risk.critical:
            return risk, None
    location = _resolve(paths[0].replace("\\", os.sep), base or "") if verb == "set-location" else None
    return _routine("shell_in_workspace", verb), location


_READ_SCAN_SECONDS = 0.050
_RECURSIVE_SKIP_DIRS = frozenset({"library", "temp", "logs", "obj", ".git", "node_modules"})


def _wildcard_read_risk(path: str, base: Optional[str], workspace: str) -> Risk:
    # Walk from the literal prefix and check containment before following a
    # match. Refuse bracket syntax and parent traversal after a wildcard.
    if "[" in path:
        return _critical("read_outside_workspace", path)
    prefix, suffix = path, []
    while any(ch in prefix for ch in _WILDCARDS):
        prefix, name = os.path.split(prefix)
        if not name or name in {".", ".."}:
            return _critical("read_outside_workspace", path)
        suffix.append(name)
    root = _real(os.path.abspath(workspace)) if workspace else ""
    anchor = _resolve(prefix or ".", base or workspace)
    if not root or _resolved_parts(anchor, root) is None:
        return _critical("read_outside_workspace", path)
    deadline = monotonic() + _READ_SCAN_SECONDS
    pending = [(anchor, len(suffix) - 1)]
    matched = False
    while pending:
        if monotonic() >= deadline:
            return _critical("read_outside_workspace", path)
        directory, index = pending.pop()
        name = suffix[index]
        if not any(ch in name for ch in _WILDCARDS):
            matches = [os.path.join(directory, name)]
        else:
            # Filesystem wildcard matching is case-insensitive in PowerShell.
            # Widen ? to cover filesystem variants that also match no character.
            mask = name.casefold().replace("?", "*")
            matches = []
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if monotonic() >= deadline:
                            return _critical("read_outside_workspace", path)
                        if fnmatchcase(entry.name.casefold(), mask):
                            matches.append(entry.path)
            except (FileNotFoundError, NotADirectoryError):
                continue
        for match in matches:
            if monotonic() >= deadline or _resolved_parts(_real(match), root) is None:
                return _critical("read_outside_workspace", match)
            if index:
                pending.append((match, index - 1))
            elif os.path.lexists(match):
                matched = True
    # With no observed targets, keep asking as for other unresolved patterns.
    return _routine("read_in_workspace") if matched else _critical("read_outside_workspace", path)


def _recursive_read_risk(path: str, base: str, workspace: str) -> Risk:
    deadline = monotonic() + _READ_SCAN_SECONDS
    if not workspace:
        return _critical("read_outside_workspace", path)
    root = _real(os.path.abspath(os.path.expanduser(workspace)))
    target = _resolve(path, base or workspace)
    home = _resolve("~", "")
    parts = _resolved_parts(target, root)
    if parts is None or target == home or target == os.path.dirname(target):
        return _critical("read_outside_workspace", path)
    if (_part(os.path.basename(os.path.normpath(path))) in _RECURSIVE_SKIP_DIRS
            or any(_part(part) in _RECURSIVE_SKIP_DIRS for part in parts)):
        return _routine("read_in_workspace")

    # Windows PowerShell 5.1 can descend into junctions. Check links even
    # at skipped directories and stop scanning when the time budget expires.
    pending, visited = [target], set()
    while pending and monotonic() < deadline:
        directory = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if monotonic() >= deadline:
                        return _routine("read_in_workspace")
                    if entry.is_symlink() or entry.is_junction():
                        resolved = _real(entry.path)
                        parts = _resolved_parts(resolved, root)
                        if (parts is None or resolved == home
                                or resolved == os.path.dirname(resolved)):
                            return _critical("read_outside_workspace", entry.path)
                        if (_part(entry.name) not in _RECURSIVE_SKIP_DIRS
                                and not any(_part(part) in _RECURSIVE_SKIP_DIRS for part in parts)
                                and entry.is_dir()):
                            pending.append(resolved)
                    elif entry.is_dir(follow_symlinks=False) and _part(entry.name) not in _RECURSIVE_SKIP_DIRS:
                        pending.append(entry.path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return _critical("shell_unparseable", path)
    return _routine("read_in_workspace")


def _powershell_web(head: str, words: list[Word], base: Optional[str], workspace: str
                    ) -> tuple[Risk, Optional[str]]:
    args = [w.value for w in words]
    if _sends(head, args) or any(a.lower().startswith(("-headers", "-websession", "-useragent"))
                                for a in args):
        return _critical("shell_network", head), None
    options, positional = ps_arguments(words, _WEB_OPTIONS)
    urls = options.get("uri") or positional
    if len(urls) != 1 or not _URL.match(urls[0]):
        return _critical("shell_network", head), None
    if "outfile" in options:
        paths = options["outfile"]
        if len(paths) != 1:
            return _critical("shell_unparseable", head), None
        risk = _path_risk(paths[0], base, workspace, write=True)
        if risk.critical:
            return risk, None
    return _routine("shell_in_workspace", head), None


_WORDS = re.compile(r"[\s;|&(){}<>`,]+")
_INNER_WORDS = re.compile(r"[\s;|&(){}<>`,\[\]=+:]+")
_DELETE_MOVE = frozenset({
    "rm", "del", "erase", "rmdir", "rd", "unlink", "shred", "rimraf", "remove-item", "ri",
    "mv", "move", "ren", "rename", "move-item", "mi", "rename-item", "rni", "clear-content",
    "clc", "clear-item", "cli", "diskpart", "cipher", "sdelete", "format-volume",
})
_FIND_DESTRUCTIVE = frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir"})
_ROBOCOPY_DESTRUCTIVE = frozenset({"/mir", "/purge", "/mov", "/move"})
_POWERSHELLS = frozenset({"powershell", "pwsh", "powershell_ise"})
_POSIX_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_POSIX_SYSTEM_DIRS = ("/bin/", "/usr/bin/", "/usr/local/bin/")
# Every name a language runtime is installed under: python3.12, pythonw, pypy3, nodejs, luajit...
_CODE_INTERPRETER = re.compile(
    r"(?:python|pythonw|pypy)(?:\d+(?:\.\d+)*)?|pyw?|node(?:js)?|deno|bun|tsx|ts-node|perl|ruby|php"
    r"|lua(?:jit|\d+(?:\.\d+)*)?|rscript")
_PYTHON = re.compile(r"(?:python|pythonw|pypy)(?:\d+(?:\.\d+)*)?|pyw?")
_SCRIPT_HOSTS = frozenset({"cmd", "wscript", "cscript", "mshta"})
_SHELL_INTERPRETERS = _POWERSHELLS | _POSIX_SHELLS | _SCRIPT_HOSTS
_INLINE_FLAGS = frozenset({
    "-c", "-e", "-p", "-r", "-command", "-encodedcommand", "-enc", "-ec", "-en", "-encoded",
    "/c", "/k", "/r", "--eval", "--print", "--command",
})
_INLINE_VERBS = frozenset({
    "iex", "invoke-expression", "invoke-command", "icm", "start-process", "saps",
    "rundll32", "regsvr32", "msiexec", "schtasks", "set-executionpolicy", "add-type",
    "invoke-item",
})
_NETWORK = frozenset({
    "start-bitstransfer", "certutil", "bitsadmin", "scp", "sftp", "ftp", "ssh", "nc", "ncat",
    "telnet", "rsync", "net.webclient", "system.net.webclient", "send-mailmessage", "gh", "twine",
})
# Downloaders: critical only when they send data or upload.
_HTTP_CLIENTS = frozenset({"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod"})
_CURL_SEND_LONG = ("--data", "--form", "--upload-file", "--json")
# curl short options that take a value: the rest of a cluster (`-Hx`, `-oout`) is that value.
_CURL_VALUE_SHORTS = frozenset("AbcCDEeHKmoPQrtUuwxYyz")
_WGET_SEND = ("--post-data", "--post-file", "--body-data", "--body-file")
# In Windows PowerShell curl and wget are Invoke-WebRequest; these parameters say it is that one.
_PS_WEB_PARAMS = frozenset({"-uri", "-method", "-body", "-infile", "-outfile", "-headers", "-form",
                            "-contenttype", "-usebasicparsing", "-websession", "-useragent"})
_READ_METHODS = frozenset({"get", "head", "options"})
_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun", "pip", "pip3", "pipx", "uv",
                               "gem", "cargo", "go", "composer", "nuget", "poetry", "pipenv", "pdm",
                               "conda", "mamba", "micromamba", "bundle"})
_INSTALL_SUBS = frozenset({
    "install", "i", "ci", "add", "update", "up", "upgrade", "uninstall", "remove", "rm", "un",
    "link", "publish", "exec", "x", "dlx", "get", "sync", "restore", "tool", "require", "download",
})
# `npm create vite` / `npm init vite` download and run a project template.
_JS_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_SYSTEM_INSTALLERS = frozenset({
    "winget", "choco", "scoop", "apt", "apt-get", "brew", "dnf", "yum", "pacman", "snap",
    "install-module", "install-package", "install-script", "npx", "pnpx", "bunx", "uvx",
    "dotnet-install",
})
# Permissions, accounts, security settings, services, boot and processes: security-changing or irreversible.
_PERMISSION = frozenset({
    "chmod", "chown", "chgrp", "icacls", "cacls", "takeown", "set-acl", "sudo", "runas",
    "gsudo", "netsh", "reg", "setx", "new-localuser", "set-localuser", "remove-localuser",
    "add-localgroupmember", "remove-localgroupmember", "set-mppreference", "add-mppreference",
    "remove-mppreference", "wmic", "bcdedit", "stop-process", "spps", "kill", "taskkill", "tskill", "pkill",
    "killall", "restart-computer", "stop-computer", "shutdown",
    "stop-service", "spsv", "set-service", "new-service", "remove-service", "suspend-service",
    "new-netfirewallrule", "set-netfirewallrule", "remove-netfirewallrule", "disable-netfirewallrule",
    "set-netfirewallprofile", "disable-localuser", "vssadmin", "wevtutil", "clear-eventlog",
})
_SERVICE_CHANGES = frozenset({"create", "config", "delete", "stop"})
_REGISTRY_WRITES = frozenset({"set-itemproperty", "sp", "new-itemproperty", "remove-itemproperty", "rp"})
# git global options that take the next word as their value.
_GIT_VALUE_OPTIONS = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace",
                                "--config-env", "--exec-path"})
# Options that make git run another program.
_GIT_RUNS_PROGRAMS = ("-c", "--config-env", "--exec-path", "--upload-pack", "--receive-pack")
_GIT_HISTORY = frozenset({"rebase", "filter-branch", "filter-repo", "update-ref", "prune",
                          "send-email"})
# git config keys that make git run a program, or change its transport or hooks.
_GIT_RUNNING_KEYS = re.compile(
    r"core\.(?:sshcommand|hookspath|fsmonitor|pager|editor)|.+\.command|url\..+\.insteadof"
    r"|credential\.(?:.+\.)?helper")
# Container engines pull images and run them with their own access to the machine.
_CONTAINER_ENGINES = frozenset({"docker", "podman", "nerdctl"})
# Inline code: language-level delete, network and outside-path forms.
_INLINE_API = re.compile(
    r"\bos\.(?:remove|unlink|rmdir|removedirs|rename|replace)\b"
    r"|\bshutil\.\w+|\bFileUtils\.(?:rm|mv|remove)|\bDeno\.(?:remove|rename)"
    r"|\.(?:unlink|rmdir|rm|rename)\s*\(|\b(?:rmtree|rmSync|unlinkSync|rmdirSync|renameSync|send2trash)\b"
    r"|\bfs\.(?:promises\.)?(?:rm|unlink|rmdir|rename)\b|\b(?:File|Directory)\.(?:Delete|Move)\b"
    r"|\bunlink\s*\(|\burllib\b|\burlopen\b|\brequests\.|\bhttp\.client\b|\bhttpx\b|\baiohttp\b"
    r"|\bsocket\b|\bsmtplib\b|\bftplib\b|\bparamiko\b|\bfetch\s*\(|\bXMLHttpRequest\b"
    r"|\bWebSocket\b|\bhttps?\.(?:get|request)\b|\bnet\.(?:connect|createConnection)\b"
    r"|\bLWP\b|\bWebClient\b|\bhttps?://|\bensurepip\b|\bpip\.main\b",
    re.IGNORECASE)
_INLINE_OUTSIDE = re.compile(
    r"(?:^|[\s'\"(=,\[])(?:[A-Za-z]:[\\/]|\\\\|//|~[\\/]|/(?![/\s*])|\.\.(?:[\\/]|['\"]|$))")
# Inline code that writes a tool config path, as a shell write of the same path would be caught.
_INLINE_CONFIG = re.compile(
    r"(?:^|[\s'\"(=,\\/])(?:\.mcp\.json|opencode\.json|\.(?:git|claude|cursor|opencode|agents|gemini|codex"
    r"|vscode)(?:[\\/'\"]|$)|projectsettings[\\/]|packages[\\/](?:manifest|packages-lock)\.json)", re.IGNORECASE)
_INLINE_WRITE = re.compile(r"write|append|dump|copy|move|replace|mkdir|touch|['\"][wax]b?\+?['\"]",
                           re.IGNORECASE)
_URL = re.compile(r"^https?://", re.IGNORECASE)
# PowerShell resolves these to provider cmdlets, where `Name:` is a drive.
_PS_PROVIDER_HEADS = frozenset({
    "ls", "ll", "la", "cat", "echo", "pwd", "diff", "dir", "gci", "gc", "type", "sc", "ac",
    "ni", "md", "mkdir", "copy", "cp", "cpi", "cd", "sl", "tee", "sp", "gp", "ii", "write",
})
_BRACE = re.compile(r"\{([^{}]*,[^{}]*)\}")
_BRACE_MAX = 64


def _verb(word: str) -> str:
    name = re.split(r"[\\/]", word.strip("'\"“”‘’"))[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1", ".com"):
        if name.endswith(ext):
            return name[:-len(ext)]
    return name



_EXECUTABLE_PATH = re.compile(r"[/\\]|\.(?:exe|com|cmd|bat|ps1|sh|py|js)$", re.I)
_DEVICE_PATH = re.compile(r"(?:^|[/\\])(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])(?:[ .]|$|[/\\])", re.I)
_GAMACHINE_CONFIG = re.compile(r"(?:^|[/\\])(?:\.unity_architect_ai|\.unity-mcp|\.kimi-code)(?:[/\\]|$)", re.I)
_EXPLICIT_PS = re.compile(r"(?:get-content|get-childitem|get-item|test-path|resolve-path|get-filehash|select-string|"
                          r"select-object|where-object|foreach-object|sort-object|measure-object|"
                          r"format-(?:table|list|wide|custom)|out-string|convertfrom-json|write-output|"
                          r"join-path|split-path|get-location|set-location|get-date|get-command|get-process|new-item|set-content|"
                          r"add-content|out-file|copy-item|invoke-webrequest|invoke-restmethod)")
_AWK_PROGRAMS = frozenset({"awk", "gawk", "mawk", "nawk"})
_TEXT_PROGRAMS = _AWK_PROGRAMS | {"sed"}
_PATTERN_PROGRAMS = frozenset({"rg", "grep", "egrep", "fgrep", "findstr"})
# These programs read `awk` or `sed` as text, not as a program to run.
_TEXT_ARGUMENT_HEADS = _TEXT_PROGRAMS | {"rg", "grep", "egrep", "fgrep", "findstr", "echo", "which",
                                         "where", "ls", "cat"}
_GIT_TEXT_SUBCOMMANDS = frozenset({"grep", "log", "show", "diff", "status", "add", "commit", "blame"})
_PS_NATIVE = (_TEXT_PROGRAMS | _POWERSHELLS | _POSIX_SHELLS | _SCRIPT_HOSTS | _DELETE_MOVE | _INLINE_VERBS
              | _NETWORK | _HTTP_CLIENTS | _PACKAGE_MANAGERS | _SYSTEM_INSTALLERS | _PERMISSION
              | _CONTAINER_ENGINES | frozenset({
                  "git", "rg", "grep", "egrep", "fgrep", "find", "fd", "head", "tail", "wc", "tree",
                  "dotnet", "msbuild", "pytest", "make", "cmake", "ninja", "tsc", "sort",
                  "jq", "where.exe", "where", "whoami", "hostname", "ipconfig", "systeminfo", "cmd",
                  "zip", "tar", "7z", "7za", "7zr", "robocopy", "xcopy", "sc", "net", "net1",
                  "cat", "ls", "dir", "echo", "pwd",
              }))


_CMD_INTERNAL = frozenset(
    "assoc break call cd chdir cls color copy date del dir echo endlocal erase exit for ftype "
    "goto if md mkdir mklink move path pause popd prompt pushd rd rem ren rename rmdir set "
    "setlocal shift start time title type ver verify vol".split()
)
_CMD_HEAD = re.compile(r"""([A-Za-z][A-Za-z0-9]*)(?:\.(?:exe|com|cmd|bat))?(?=[/;,=+."\\:*?\[(])""", re.I)
_CMD_EXECUTABLE = re.compile(r"[\w-]+(?:[\\/][\w.-]+)*\.(?:exe|com|cmd|bat)", re.I)
_CMD_DISPATCH = frozenset({"call", "for", "if", "start"})


def _cmd_head(raw: str) -> tuple[str, str, bool]:
    # cmd skips these separators before a command name.
    core = raw.lstrip(" @\t\r\n(,;=")
    grouped = "(" in raw[:len(raw) - len(core)]
    if grouped:
        core = core.rstrip(") \t\r\n")
    exe, tail = command_head(core) if not core.startswith("'") else ("", core)
    match = _CMD_HEAD.match(core)
    if match:
        name = match[1].lower()
        rest = core[match.end():]
        # cmd ends any name at a slash; only a backslash continues a path.
        if name in _CMD_INTERNAL or (rest.startswith("/") and not _CMD_EXECUTABLE.fullmatch(exe)):
            return match[1], rest, grouped
    return exe, tail, grouped


def _cmd_words(raw: str) -> list[str]:
    # cmd expands % and ! before binding arguments; the list reader has
    # already rejected them. Quotes must cover a whole argument.
    raw = raw.strip()
    words = re.findall(r'"[^"]*"|[^\s"]+', raw)
    if " ".join(words) != re.sub(r"[ \t]+", " ", raw) or "'" in raw or re.search(r"[(){}]", raw):
        raise ValueError("unsupported cmd argument")
    return [word.strip('"') for word in words]


# Accept only shell words whose value is independent of POSIX expansion.
_TEXT_POSIX_WORD = r"""(?:'[^'\r\n]*'|"(?:[^"\\$\x60\r\n]|\\[^\r\n])*"|\\[^\r\n]|[^\s'"\\$\x60*?\[\]{}~<>;&|()#])+"""
_TEXT_POSIX_TAIL = re.compile(_TEXT_POSIX_WORD + r"(?:[ \t]+" + _TEXT_POSIX_WORD + r")*")
_AWK_STRING = re.compile(r'"(?:[^"\\\r\n]|\\[^\r\n])*"')
_AWK_TEXT = re.compile(r"[\w$ \t\r\n.,;:(){}\[\]=+*?%!^-]+", re.ASCII)
# With a slash, strings cannot be told from regex literals, so the whole program must be harmless in
# either reading: no pipe, redirection or extension.
_AWK_ANY_READING = re.compile(r"[\w$ \t\r\n.,;:(){}\[\]=+*?%!^/\"-]+", re.ASCII)
_AWK_COMPARISON = re.compile(r">(?=[= \t]*[0-9])")
_AWK_UNSAFE_NAME = re.compile(r"\b(?:system|load|extension|getline|ARGV|ARGC|ENVIRON)\b")
# A bracket expression can contain the delimiter without ending the regex.
# Keep those expressions outside this bounded recognizer.
_SED_ADDRESS = r"(?:[0-9]+|\$|/(?:[^/\[\\\r\n]|\\[^\r\n])*/)"
_SED_PRINT = re.compile(rf"(?:{_SED_ADDRESS}(?:[ \t]*,[ \t]*{_SED_ADDRESS})?[ \t]*)?!?[pPdD=]")
_SED_SUBSTITUTE = re.compile(
    rf"(?:{_SED_ADDRESS}(?:[ \t]*,[ \t]*{_SED_ADDRESS})?[ \t]*)?"
    r"s(?P<sep>[/|:#_,@%+!~=-])"
    r"(?:(?!(?P=sep))[^\[\\\r\n]|\\[^\r\n])*(?P=sep)"
    r"(?:(?!(?P=sep))[^\\\r\n]|\\[^\r\n])*(?P=sep)[gpiImM0-9]*"
)


def _sed_read_only(program: str) -> bool:
    # Only accept complete print and substitute commands with read-only flags.
    remaining = program.strip()
    while remaining:
        command = _SED_PRINT.match(remaining) or _SED_SUBSTITUTE.match(remaining)
        if command is None:
            return False
        remaining = remaining[command.end():].lstrip()
        if not remaining:
            return True
        if not remaining.startswith(";"):
            return False
        remaining = remaining[1:].lstrip()
    return bool(program.strip())


def _text_program_risk(head: str, tail: str, tokens: Optional[list], dialect: str,
                       root: Optional[str], workspace: str, depth: int) -> Risk:
    awk = head in _AWK_PROGRAMS
    if dialect == "posix":
        if not _TEXT_POSIX_TAIL.fullmatch(tail):
            return _critical("shell_inline_code", head)
        args = shlex.split(tail)
    elif dialect == "plain":
        if "%" in tail or "!" in tail:
            return _critical("shell_inline_code", head)
        words = ps_words(tail, {}, root or "")
        if Word(",") in words:
            return _critical("shell_inline_code", head)
        args = [word.value for word in words]
    else:
        args = tokens[1:] if tokens is not None else []

    if dialect != "posix" and any('"' in arg for arg in args):
        # Native Windows argument binding can end an argument at an embedded quote and turn the
        # rest into further options or files.
        return _critical("shell_inline_code", head)
    programs = []
    in_place = False
    operands = iter(args)
    expression = "--source" if awk else "--expression"
    for arg in operands:
        if arg == "--":
            break
        if arg in {"-e", expression}:
            programs.append(next(operands, ""))
        elif arg.startswith("-e") or arg.startswith(expression + "="):
            programs.append(arg[2:] if arg.startswith("-e") else arg.split("=", 1)[1])
        elif not awk and arg in {"-i", "--in-place"}:
            in_place = True
            # BSD sed takes the word after -i as the backup suffix, so the program is the word after it.
            if sys.platform == "darwin" and next(operands, None) != "":
                return _critical("shell_inline_code", head)
        elif not awk and re.fullmatch(r"-[nErsu]+", arg):
            continue
        elif awk and re.fullmatch(r"-F[^\s=/\\]{1,3}|-v\w+=[\w.,-]*", arg, re.ASCII):
            continue
        elif awk and arg in {"-F", "-v"}:
            if not re.fullmatch(r"[^\s/\\]{1,3}|[ \t]|\w+=[\w.,-]*", next(operands, ""), re.ASCII):
                return _critical("shell_inline_code", head)
        elif arg.startswith("-"):
            # Script files and unrecognised options require approval.
            return _critical("shell_inline_code", head)
        else:
            if not programs:
                programs.append(arg)
                break
            operands = iter([arg, *operands])
            break
    if not programs:
        programs.append(next(operands, ""))
    paths = list(operands)
    if any((path.startswith("-") and path != "-") or (awk and "=" in path) for path in paths):
        return _critical("shell_inline_code", head)
    for program in programs:
        if not program.strip() or len(program) > 16_384:
            return _critical("shell_inline_code", head)
        if awk and "/" in program:
            allowed = _AWK_ANY_READING.fullmatch(program) and not _AWK_UNSAFE_NAME.search(program)
        elif awk:
            # Restrict the unquoted syntax. A slash or comment would make
            # string boundaries ambiguous without a full awk lexer.
            code = _AWK_STRING.sub(" ", program)
            if "{" not in code and "print" not in code:
                code = _AWK_COMPARISON.sub(" ", code)  # a bare pattern cannot redirect output
            allowed = _AWK_TEXT.fullmatch(code) and not _AWK_UNSAFE_NAME.search(code)
        else:
            allowed = _sed_read_only(program)
        if not allowed:
            return _critical("shell_inline_code", head)
    if in_place:
        # Safe auto already allows ordinary edits to files inside the workspace.
        if not paths or "-" in paths:
            return _critical("shell_inline_code", head)
        for path in paths:
            risk = _path_risk(path, root, workspace, write=True)
            if risk.critical:
                return risk
    return _shell_reason(head, [head, *paths], True, root, root or "", workspace, depth,
                         trusted_words=True)


def _native_option_risk(head: str, args: list[str]) -> Optional[Risk]:
    if head not in {"tree", "rg", "find", "grep", "egrep", "fgrep"}:
        return None
    flags = [a for a in args if a.startswith("-") and not a.startswith("--")]
    shorts = "".join(a[1:] for a in flags)
    if ((head == "tree" and (set(shorts) & {"o", "R"} or any(a.startswith("--output") for a in args)))
            or (head == "rg" and (set(shorts) & {"z", "L"} or any(
                a.startswith(("--pre", "--search-zip", "--hostname-bin", "--follow")) for a in args)))
            or (head in {"grep", "egrep", "fgrep"} and
                ("R" in shorts or "--dereference-recursive" in args))
            or (head == "find" and any(a in {"-fprint", "-fprint0", "-fprintf", "-fls", "-L", "-follow"}
                                       for a in args))):
        return _critical("shell_inline_code", head)
    return None


def _brace_variants(token: str) -> Optional[list]:
    """Every word bash makes of `token`'s comma braces; None past _BRACE_MAX."""
    out, todo = [], [token]
    while todo:
        word = todo.pop()
        m = _BRACE.search(word)
        if m is None:
            out.append(word)
        else:
            todo.extend(word[:m.start()] + alt + word[m.end():] for alt in m.group(1).split(","))
        if len(out) + len(todo) > _BRACE_MAX:
            return None
    return out


def _brace_escapes(tokens: list, root: str) -> bool:
    for token in tokens[1:]:
        if "{" not in token:
            continue
        variants = _brace_variants(token)
        if variants is None or not command_safety._stays_in_workspace([tokens[0]] + variants, root):
            return True
    return False


def _unquoted(raw: str) -> Optional[str]:
    """`raw` without the inside of '...' and "..." strings; None when a quote is open."""
    out, quote = [], None
    for ch in raw:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        else:
            out.append(ch)
    return None if quote else "".join(out)


def _trigger(words: list, *, inline: bool = False) -> Optional[Risk]:
    """The delete, network, install, permission or git-history trigger in `words`.
    In inline code any download counts, not only a send."""
    lows = [w.strip("'\"“”‘’") for w in words]
    verbs = [_verb(w) for w in words]
    for i, v in enumerate(verbs):
        if v in _DELETE_MOVE and not (v == "mv" and i and verbs[i - 1] == "git"):
            return _critical("shell_delete_move", v)
        if v == "find" and any(w.lower() in _FIND_DESTRUCTIVE for w in lows[i + 1:]):
            return _critical("shell_delete_move", "find")
        if v == "robocopy" and any(w.lower() in _ROBOCOPY_DESTRUCTIVE for w in lows[i + 1:]):
            return _critical("shell_delete_move", "robocopy")
        # Archivers that delete what they packed.
        if v == "tar" and any(w.lower() == "--remove-files" for w in lows[i + 1:]):
            return _critical("shell_delete_move", "tar --remove-files")
        if v == "zip" and any(w == "--move" or re.fullmatch(r"-[A-Za-z0-9]*m[A-Za-z0-9]*", w) for w in lows[i + 1:]):
            return _critical("shell_delete_move", "zip -m")
        if v in ("7z", "7za", "7zr") and any(w.lower() == "-sdel" for w in lows[i + 1:]):
            return _critical("shell_delete_move", "7z -sdel")
        if v == "pytest" and any(w.lower().startswith("--basetemp") for w in lows[i + 1:]):
            # pytest empties its --basetemp directory before the run.
            return _critical("shell_delete_move", "pytest --basetemp")
    for v in verbs:
        if v in _INLINE_VERBS:
            return _critical("shell_inline_code", v)
    if verbs and any(v in _TEXT_PROGRAMS for v in verbs[1:]) and (
            "=" in words[0] or verbs[0] not in _TEXT_ARGUMENT_HEADS
            and not (verbs[0] == "git" and verbs[1] in _GIT_TEXT_SUBCOMMANDS)):
        # A launcher or NAME=value prefix may run awk or sed, whose program text is judged only
        # when they lead the command.
        return _critical("shell_inline_code", verbs[0])
    for i, (v, w) in enumerate(zip(verbs, lows)):
        if v in _NETWORK or "net.webclient" in w.lower():
            return _critical("shell_network", v)
        if v in _HTTP_CLIENTS and (inline or _sends(v, lows[i + 1:])):
            return _critical("shell_network", v)
        if inline and _URL.match(w):
            return _critical("shell_network", w)
        if v in ("dotnet", "msbuild") and any(re.search(r"https?://", a, re.I) for a in lows[i + 1:]):
            # -p:RestoreSources=<url> and the like pull packages from that host.
            return _critical("shell_network", v)
    for i, v in enumerate(verbs):
        nxt = verbs[i + 1] if i + 1 < len(verbs) else ""
        third = verbs[i + 2] if i + 2 < len(verbs) else ""
        if v in _SYSTEM_INSTALLERS:
            return _critical("shell_installer", v)
        if v in _PACKAGE_MANAGERS and nxt in _INSTALL_SUBS:
            return _critical("shell_installer", f"{v} {nxt}")
        if v in _JS_PACKAGE_MANAGERS and nxt in ("create", "init"):
            return _critical("shell_installer", f"{v} {nxt}")
        if v == "yarn" and (not nxt or nxt.startswith("-")):
            return _critical("shell_installer", "yarn")  # bare yarn installs
        if (v == "uv" and nxt == "pip" and third in _INSTALL_SUBS) or (v == "go" and nxt == "mod"
                                                                       and third == "download"):
            return _critical("shell_installer", f"{v} {nxt} {third}")
        if v == "setup.py" and nxt in ("install", "develop"):
            return _critical("shell_installer", f"setup.py {nxt}")
        if v == "deno" and (nxt == "install" or (nxt == "run" and any(_URL.match(w) for w in lows[i + 2:]))):
            return _critical("shell_installer", f"deno {nxt}")
        if _PYTHON.fullmatch(v) and nxt == "-m" and third in ("pip", "venv", "ensurepip"):
            return _critical("shell_installer", f"{v} -m {third}")
        if v == "dotnet" and nxt in ("add", "remove", "tool", "new", "workload", "nuget", "restore"):
            return _critical("shell_installer", f"dotnet {nxt}")
        if v in _PERMISSION:
            return _critical("shell_permission", v)
        if v in _CONTAINER_ENGINES and nxt:
            return _critical("shell_installer", f"{v} {nxt}")
        if (v == "sc" and nxt in _SERVICE_CHANGES) or (v in ("net", "net1") and nxt in ("user", "localgroup", "stop")):
            return _critical("shell_permission", f"{v} {nxt}")
        if v in _REGISTRY_WRITES and any(w.lower().startswith(("hklm:", "hkcu:", "registry::"))
                                         for w in lows[i + 1:]):
            return _critical("shell_permission", v)
        if v == "git":
            risk = _git_risk(lows[i + 1:])
            if risk is not None:
                return risk
    return None


def _method_of(args: list, i: int, sep: str) -> str:
    arg = args[i]
    if sep in arg:
        return arg.split(sep, 1)[1].lower()
    return args[i + 1].lower() if i + 1 < len(args) else ""


def _curl_short_sends(args: list, i: int) -> bool:
    """A curl short-option cluster (`-sSd@f`, `-Ta.txt`, `-XPOST`) that sends data or a non-GET method."""
    arg = args[i]
    for k, ch in enumerate(arg[1:], start=1):
        if ch in "dFT":
            return True
        if ch == "X":
            method = arg[k + 1:].lower() or (args[i + 1].lower() if i + 1 < len(args) else "")
            return method not in _READ_METHODS
        if ch in _CURL_VALUE_SHORTS or not ch.isalpha():
            return False
    return False


def _sends(verb: str, args: list) -> bool:
    powershell = any(a.lower() in _PS_WEB_PARAMS for a in args)
    if verb == "curl" and not powershell:
        for i, a in enumerate(args):
            if a.startswith("--"):
                name = a.lower().split("=", 1)[0]
                if name.startswith(_CURL_SEND_LONG):
                    return True
                if name == "--request" and _method_of(args, i, "=") not in _READ_METHODS:
                    return True
            elif a.startswith("-") and _curl_short_sends(args, i):
                return True
        return False
    if verb == "wget" and not powershell:
        for i, a in enumerate(args):
            low = a.lower()
            if low.startswith(_WGET_SEND):
                return True
            if low.startswith("--method") and _method_of(args, i, "=") not in _READ_METHODS:
                return True
        return False
    # Invoke-WebRequest / Invoke-RestMethod (and PowerShell's curl/wget); PowerShell accepts any unique prefix.
    for i, a in enumerate(args):
        low = a.lower()
        if low.startswith(("-b", "-inf", "-fo")):
            return True
        if low.startswith("-me") and _method_of(args, i, ":") not in _READ_METHODS:
            return True
    return False


_GIT_BISECT_SAFE = frozenset({"start", "good", "bad", "old", "new", "skip", "reset", "log", "terms", "next"})
_GIT_RISKY_OPTIONS = ("--hard", "--force", "--force-create", "--delete", "--discard-changes", "--worktree", "--prune", "--global",
                      "--system", "--abort", "--exec", "--extcmd", "--open-files-in-pager", "--upload-pack",
                      "--receive-pack")


def _git_long_option(arg: str) -> str:
    """The full name of a risky option that git would accept abbreviated. Safe options such as
    --dry-run and --staged count only when spelled out."""
    name, sep, value = arg.lower().partition("=")
    if len(name) > 2:
        name = next((option for option in _GIT_RISKY_OPTIONS if option.startswith(name)), name)
    return name + sep + value


def _git_risk(args: list, operands: bool = False) -> Optional[Risk]:
    """Irreversible git, a global config change, or an option that runs a program. `operands`: `args` are
    one command's own words (not the trigger scan, which repeats them), so they may be counted."""
    for a in args:
        if a.startswith("-C"):
            continue  # Another working directory, checked with the other paths; -c sets a config value.
        low = a.lower()
        if any(low == o or low.startswith(o + "=") for o in _GIT_RUNS_PROGRAMS) \
                or low.startswith(("--upload-pack", "--receive-pack")):
            return _critical("shell_git_write", f"git {low}")
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _GIT_VALUE_OPTIONS else 1
    if i >= len(args):
        return None
    sub = _verb(args[i])
    rest = [_git_long_option(a) if a.startswith("--") else a for a in args[i + 1:]]
    shorts = "".join(a[1:] for a in rest if re.fullmatch(r"-[A-Za-z]+", a))
    detail = f"git {sub}"
    if sub in {"push", "pull", "fetch", "clone", "mv"} or sub in _GIT_HISTORY:
        return _critical("shell_git_write", detail)
    # These hand their arguments to a shell or to a named program.
    if (sub == "difftool" or (sub == "submodule" and "foreach" in rest)
            or (sub == "bisect" and rest[:1] and rest[0] not in _GIT_BISECT_SAFE)
            # -O may close a cluster of short options.
            or (sub == "grep" and any(re.match(r"-[A-Za-z0-9]*O|--open-files-in-pager", a) for a in rest))
            or any(a.startswith(("--exec", "--upload-pack", "--receive-pack")) for a in rest)):
        return _critical("shell_inline_code", detail)
    if (sub == "merge" and "--abort" in rest) or (sub == "remote" and rest[:1] in (["remove"], ["rm"], ["rename"], ["set-url"])):
        return _critical("shell_git_write", detail + " " + rest[0])
    if sub == "reset" and "--hard" in rest:
        return _critical("shell_git_write", detail + " --hard")
    if sub == "clean" and "n" not in shorts and "--dry-run" not in rest:
        return _critical("shell_git_write", detail)
    # Owner rule (2 Nov 2026): commands that throw away uncommitted work are irreversible.
    force = "f" in shorts or "--force" in rest
    if sub == "worktree" and rest[:1] == ["remove"]:
        flags = rest[1:rest.index("--")] if "--" in rest else rest[1:]
        if any(flag == "--force" or re.fullmatch(r"-f+", flag) for flag in flags):
            return _critical("shell_git_write", f"{detail} remove")
    if sub == "checkout" and ("--" in rest or "." in rest or force
                              or (operands and len(_checkout_operands(rest)) >= 2)):
        # `git checkout <ref> <path>` overwrites the working copy of that path.
        return _critical("shell_git_write", detail)
    # -C points an existing branch elsewhere; the name may be attached to the option. `checkout -B`
    # stays routine (2 Nov 2026): the old commits remain in the reflog.
    if sub == "switch" and any(re.match(r"-[A-Za-z]*C", a) for a in rest):
        return _critical("shell_git_write", detail)
    if sub == "switch" and (force or "--force-create" in rest or "--discard-changes" in rest):
        return _critical("shell_git_write", detail)
    if sub == "restore" and not (("--staged" in rest or "S" in shorts)
                                 and "--worktree" not in rest and "W" not in shorts):
        return _critical("shell_git_write", detail)
    if sub == "stash" and rest[:1] and rest[0].lower() in ("drop", "clear"):
        return _critical("shell_git_write", f"{detail} {rest[0].lower()}")
    if sub == "branch" and (set(shorts) & {"D", "M", "C"} or (
            ("d" in shorts or "--delete" in rest) and ("f" in shorts or "--force" in rest))):
        return _critical("shell_git_write", detail)
    if sub == "reflog" and rest[:1] and rest[0].lower() in ("expire", "delete"):
        return _critical("shell_git_write", f"{detail} {rest[0].lower()}")
    if sub == "gc" and any(a.startswith("--prune") for a in rest):
        return _critical("shell_git_write", detail + " --prune")
    if sub == "config" and (any(a in ("--global", "--system") for a in rest) or _git_config_runs(rest)):
        return _critical("shell_git_write", detail)
    if sub == "tag" and ("d" in shorts or "--delete" in rest):
        return _critical("shell_git_write", detail + " -d")
    return None


def _git_config_runs(rest: list) -> bool:
    """A `git config` that sets a key running a program, or an alias that runs a shell command (`!...`)."""
    words = [a for a in rest if not a.startswith("-")]
    if not words:
        return False
    key = words[0].lower()
    if _GIT_RUNNING_KEYS.fullmatch(key):
        return True
    return key.startswith("alias.") and len(words) > 1 and words[1].lstrip("'\"").startswith("!")


def _checkout_operands(rest: list) -> list:
    """The non-option words of a git checkout; a branch-creating option's value is not one."""
    out, skip = [], False
    for a in rest:
        if skip:
            skip = False
        elif a in ("-b", "-B", "--orphan"):
            skip = True
        elif not a.startswith("-"):
            out.append(a)
    return out


# Bash, not this module, splits a wrapped script: it removes quotes (`"grep"`),
# unescapes `.\.` to `..`, expands globs (a match may be a junction out) and
# binds attached flag values, and the safe list's argv guarantee does not hold.
_POSIX_SCRIPT_UNSAFE = re.compile(r"[\"'\\*?\[\]]|(?:^|\s)-[A-Za-z]+[.\\/:~]")


def _posix_script(raw: str) -> Optional[str]:
    """The script after a POSIX shell's -c flag, quoted the way the shell reads it
    (the Windows tokenizer keeps single quotes and drops double ones)."""
    try:
        words = shlex.split(raw, posix=True)
    except ValueError:
        return None
    flag = next((i for i, w in enumerate(words) if re.fullmatch(r"-[a-z]*c[a-z]*", w)), None)
    if flag is None or flag + 1 >= len(words):
        return None
    return words[flag + 1]


def _posix_script_unreadable(script: str) -> bool:
    if _POSIX_SCRIPT_UNSAFE.search(script):
        return True
    words = script.split()
    head = _verb(words[0]) if words else ""
    shorts = "".join(w[1:] for w in words[1:] if re.fullmatch(r"-[A-Za-z]+", w))
    if head == "tree":
        # -o writes the listing to a file; -R reruns with -o.
        return bool(set(shorts) & {"o", "R"}) or any(w.startswith("--output") for w in words)
    if head in ("grep", "egrep", "fgrep"):
        # -R follows symlinks out of the tree.
        return "R" in shorts or "--dereference-recursive" in words
    return False


def _interpreter_risk(raw: str, tokens: Optional[list], verbs: list, cwd: str, workspace: str,
                      depth: int) -> Optional[Risk]:
    """Inspect inline code in the existing native interpreter forms.

    Direct cmd and PowerShell wrappers are handled before this scan. Shell
    names embedded in opaque code stay critical. A supported POSIX script
    is classified recursively.
    """
    for v in verbs:
        if v in _POWERSHELLS:
            if "-file" in verbs and not any(w in _INLINE_FLAGS for w in verbs):
                break
            return _critical("shell_inline_code", v)
        if v in _SCRIPT_HOSTS:
            return _critical("shell_inline_code", v)
    if not tokens:
        return None
    for i, tok in enumerate(tokens):
        v = _verb(tok)
        if v == "eval":
            if not tokens[i + 1:]:
                # A bare eval runs nothing; this is a word like `npm run eval` or `rg eval`.
                return None
            # The shell runs the joined words as a command line: judged like one.
            inner = classify_shell(" ".join(tokens[i + 1:]), cwd=cwd, workspace=workspace, _depth=depth + 1)
            return inner if inner.critical else None
        if v in _POSIX_SHELLS:
            flag = next((j for j in range(i + 1, len(tokens))
                         if re.fullmatch(r"-[a-z]*c[a-z]*", tokens[j])), None)
            if flag is None:
                return None
            if re.search(r"[\\/]", tok) and not tok.startswith(_POSIX_SYSTEM_DIRS):
                # Not a system shell: a workspace binary may stand behind the path.
                return _critical("shell_inline_code", v)
            script = _posix_script(raw)
            if script is None:
                return _critical("shell_unparseable", v)
            if _posix_script_unreadable(script):
                return _critical("shell_inline_code", v)
            inner = classify_shell(script, cwd=cwd, workspace=workspace, _depth=depth + 1,
                                   dialect="posix")
            return inner if inner.critical else None
        if _CODE_INTERPRETER.fullmatch(v):
            code = _inline_code(v, tokens[i + 1:])
            if code is None:
                return None
            found = _trigger([w for w in _INNER_WORDS.split(code) if w], inline=True)
            if found is not None:
                return _critical("shell_inline_risky", f"{v}: {found.detail}")
            if _INLINE_API.search(code) or _INLINE_OUTSIDE.search(code):
                return _critical("shell_inline_risky", v)
            if _INLINE_CONFIG.search(code) and _INLINE_WRITE.search(code):
                return _critical("shell_tool_config", v)
            return None
    return None


def _inline_code(interpreter: str, args: list) -> Optional[str]:
    """The inline code after an interpreter's code flag, detached (`-c x`), clustered (`-pe x`), attached
    (`-cx`, `--eval=x`) or deno's `eval`; None when there is none. The tokenizer may split an attached
    quoted script, so every word after the flag is read as code."""
    for j, tok in enumerate(args):
        low = tok.lower()
        rest = args[j + 1:]
        if (low in _INLINE_FLAGS or re.fullmatch(r"-[a-z]*[ce]", low)
                or (interpreter == "deno" and j == 0 and low == "eval")):
            return " ".join(rest)
        if "=" in low and low.split("=", 1)[0] in _INLINE_FLAGS:
            return " ".join([tok.split("=", 1)[1]] + rest)
        if re.match(r"-[cepr].", tok):
            return " ".join([tok[2:]] + rest)
    return None


def _bash_words_risk(raw: str, verbs: list) -> Optional[Risk]:
    """The Windows word list keeps quotes and backslashes that bash removes inside a word (r'm', r\\m)."""
    try:
        words = shlex.split(raw, posix=True)
    except ValueError:
        return None  # judged unparseable by the caller
    if not words:
        return None
    if (found := _trigger(words)) is not None:
        return found
    head = _verb(words[0])
    if head not in verbs[:1] and (head in _TEXT_PROGRAMS or head in _SHELL_INTERPRETERS or head == "eval"
                                  or _CODE_INTERPRETER.fullmatch(head)):
        return _critical("shell_inline_code", head)
    return None


def _shell_reason(raw: str, tokens: Optional[list], cwd_ok: bool, root: Optional[str],
                  cwd: str, workspace: str, depth: int, *, trusted_words: bool = False,
                  powershell_words: bool = False) -> Risk:
    words = tokens if trusted_words and tokens else [w for w in _WORDS.split(raw) if w]
    verbs = [_verb(w) for w in words]
    interpreted = any(v in _SHELL_INTERPRETERS or v == "eval" or _CODE_INTERPRETER.fullmatch(v) for v in verbs)
    unquoted = _unquoted(raw)
    if trusted_words or interpreted or tokens is None or unquoted is None:
        scan = words
    else:
        # Quoted text is one argument (a commit message, a file name), not a verb.
        scan = [w for w in _WORDS.split(unquoted) if w] + tokens
    found = _trigger(scan)
    if found is not None:
        return found
    if not trusted_words and (found := _bash_words_risk(raw, verbs)) is not None:
        return found
    if interpreted:
        found = _interpreter_risk(raw, tokens, verbs, cwd, workspace, depth)
        if found is not None:
            return found
    head = verbs[0] if verbs else ""
    if unquoted is None or tokens is None:
        return _critical("shell_unparseable", head)
    # PowerShell's lexer already validated and bound each native argument, so a dollar sign left in
    # a search pattern is a regex anchor. Programs such as make expand it themselves.
    raw_metacharacters = "`\n\r" if powershell_words and (
        head in _PATTERN_PROGRAMS or verbs[:2] == ["git", "grep"]) else "$`\n\r"
    if (any(ch in unquoted for ch in command_safety._CONTROL_CHARS)
            or any(ch in raw for ch in raw_metacharacters)):
        return _critical("shell_metachar", head)
    if not cwd_ok:
        return _critical("shell_outside_workspace", head)
    git_at = next((k for k, tok in enumerate(tokens) if _verb(tok) == "git"), None)
    if git_at is not None:
        words = tokens[git_at + 1:]
        # The Windows word list keeps quotes and backslashes that bash would remove inside a word.
        plain = [re.sub(r"[\\'\"]", "", word) for word in words]
        found = _git_risk(words, operands=True) or (_git_risk(plain, operands=True) if plain != words else None)
        if found is not None:
            return found
    args = []
    for tok in tokens[1:]:
        if _URL.match(tok):
            continue
        args.append(tok)
        if "%" in tok:
            args.append(os.path.expandvars(tok))
        if root and any(ch in tok for ch in "*?["):
            # A match may be a junction that leads out of the workspace; each
            # prefix counts, since `lin*/new` names a file that does not exist yet.
            parts = re.split(r"[\\/]", tok)
            for k in range(1, len(parts) + 1):
                prefix = "/".join(parts[:k])
                if any(ch in prefix for ch in "*?["):
                    try:
                        args.extend(glob.glob(prefix, root_dir=root))
                    except (OSError, ValueError):
                        pass
    native = not ("-" in head or head in _PS_PROVIDER_HEADS)
    if not command_safety._stays_in_workspace([tokens[0]] + args, root, native=native):
        return _critical("shell_outside_workspace", head)
    if workspace and head != "git":
        for tok in args:
            candidate = command_safety._attached_flag_value(tok) if tok.startswith("-") else tok
            parts = _relative_parts(candidate, root or workspace, workspace) if candidate else None
            if parts and protected_reason(parts) is not None:
                return _critical("shell_tool_config", "/".join(parts))
    return _routine("shell_in_workspace", head)


def classify_many(actions: Iterable[Any]) -> Risk:
    """The first critical verdict among `actions`, else routine."""
    last = None
    for action in actions:
        risk = classify(action)
        if risk.critical:
            return risk
        last = risk
    return last if last is not None else _critical("unknown_action", "no action")
