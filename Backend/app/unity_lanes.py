"""Unity lanes: a git worktree with an optional batch-mode editor.

A lane lives at <project>/.gamachine/lanes/<name> on branch gamachine/<name>. This module only
creates, starts, stops and removes lanes; wiring them into routes or tools happens elsewhere.
"""

import base64
import ctypes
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
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import process_tree
from package_lock import MCP_PACKAGE_NAME, PACKAGE_LOCK as _PACKAGE_LOCK, embedded_mcp_in_lock, package_locks_equal
from providers.workspace_config import PROVIDER_LOCAL_PATHS, is_provider_local_path
from spawn_env import build_spawn_env

logger = logging.getLogger(__name__)

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
GB = 1024 ** 3
# Live measurement on two batch lanes: ~6.5 GB free RAM consumed per lane during import.
PER_LANE_BYTES = 6 * GB
HEADROOM_BYTES = 2 * GB
_GIT_TIMEOUT_S = 120
_EXCLUDE_LINE = ".gamachine/"

# Interface pin with the Unity side: the lane editor reads these two variables.
ENV_ALLOW_BATCH = "UNITY_MCP_ALLOW_BATCH"
ENV_LANE_ID = "GAMACHINE_LANE_ID"


class LaneError(Exception):
    """A lane operation failed; the message is a Turkish reason for the user."""


@dataclass
class LaneRecord:
    name: str
    dir: str
    branch: str
    pid: Optional[int] = None
    state: str = "created"
    proc: Any = field(default=None, repr=False)
    job: Any = field(default=None, repr=False)
    hub_snapshot: dict = field(default_factory=dict, repr=False)
    editorless: bool = False


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError("Şerit adı küçük harf, rakam ve tireden oluşmalı (en çok 32 karakter, harf ya da rakamla başlamalı).")
    if name in _RESERVED_NAMES:
        raise ValueError(f"Şerit adı olarak '{name}' kullanılamaz (ayrılmış sistem adı).")
    return name


def lanes_root(project: str) -> str:
    return os.path.join(project, ".gamachine", "lanes")


def _lanes_root_inside(project: str) -> bool:
    real_proj = os.path.normcase(os.path.realpath(project))
    real_root = os.path.normcase(os.path.realpath(lanes_root(project)))
    try:
        return os.path.commonpath([real_proj, real_root]) == real_proj and real_root != real_proj
    except ValueError:
        return False


def lane_dir(project: str, name: str) -> str:
    return os.path.join(lanes_root(project), name)


def _index_path(project):
    index = _git_out(project, "rev-parse", "--path-format=absolute", "--git-path", "index")
    if not index:
        raise LaneError("Cannot locate the main index.")
    return index


def _recover_index_lock(index, operation_id):
    """Only reclaim our own abandoned hard link, never an ordinary Git lock."""
    lock = index + ".lock"
    if not os.path.lexists(lock):
        return
    busy = FileExistsError(f"Another writer holds {lock}")
    if not stat.S_ISREG(os.lstat(lock).st_mode):
        raise busy
    with open(lock, "rb") as stream:
        match = re.fullmatch(rb"gamachine-index-([a-z0-9_]+) (\d+) ([0-9a-f]{64})", stream.read(256))
    if not match or match[3].decode() != hashlib.sha256(operation_id.encode()).hexdigest():
        raise busy
    private = os.path.join(os.path.dirname(index), "gamachine-index-" + match[1].decode())
    owner = os.path.join(private, "owner")
    parents, _ = process_tree.process_table_with_names()
    if (os.getpid() not in parents or int(match[2]) in parents
            or not os.path.samefile(owner, lock)):
        raise busy
    # Claim this particular abandoned owner once, even with two recoverers.
    os.unlink(owner)
    os.unlink(lock)
    for name in ("index", "index.lock"):
        path = os.path.join(private, name)
        if os.path.isfile(path):
            os.unlink(path)
    os.rmdir(private)


@contextmanager
def _locked_index(project, *, write, before_install=None):
    """Keep the check and the update under the same Git index lock."""
    index = _index_path(project)
    lock = index + ".lock"
    with open(_apply_marker(project), encoding="utf-8") as fh:
        operation = json.load(fh)["operation_id"]
    digest = hashlib.sha256(operation.encode()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="gamachine-index-", dir=os.path.dirname(index)) as private:
        owner = os.path.join(private, "owner")
        with open(owner, "wb") as stream:
            stream.write(f"{os.path.basename(private)} {os.getpid()} {digest}".encode())
        os.link(owner, lock)
        try:
            candidate = os.path.join(private, "index")
            if write:
                shutil.copyfile(index, candidate)
            yield candidate
            if write:
                if before_install:
                    before_install(os.stat(candidate).st_ino)
                os.replace(candidate, index)
        finally:
            if os.path.lexists(lock) and os.path.samefile(owner, lock):
                os.unlink(lock)


def _checkout_filters(project: str) -> list[str]:
    """Supply the absent checkout half of clean-only filters for this invocation."""
    config = _git(project, "config", "--null", "--get-regexp",
                  r"^filter\..*\.(clean|smudge|process)$", utf8=True)
    if config.returncode:
        return []
    drivers = {}
    for entry in config.stdout.split("\0"):
        key, _, value = entry.partition("\n")
        driver, _, action = key.rpartition(".")
        if driver:
            drivers.setdefault(driver, {})[action] = value.strip()
    options = []
    for driver, commands in drivers.items():
        if (driver.casefold() != "filter.lfs" and commands.get("clean")
                and not commands.get("smudge") and not commands.get("process")):
            options.extend(["-c", f"{driver}.smudge=cat"])
    return options


def _git(project: str, *args: str, timeout: int = _GIT_TIMEOUT_S,
         utf8: bool = False, index_file: Optional[str] = None,
         expected_branch: Optional[str] = None, work_tree: Optional[str] = None,
         before_install=None, binary: bool = False) -> "subprocess.CompletedProcess":
    """`git`; `utf8`: its output decoded as UTF-8 whatever the console's code page is."""
    if expected_branch and _git_out(project, "symbolic-ref", "--quiet", "HEAD") != expected_branch:
        raise LaneError(f"The active branch changed before publication to {expected_branch}.")

    command = args
    while command[:1] == ("-c",):
        command = command[2:]
    checkout = (command[:2] == ("worktree", "add") or command[0] in ("checkout", "apply", "merge")
                or command[:2] == ("--literal-pathspecs", "restore"))
    options = _checkout_filters(project) if checkout else []

    def run(index):
        overrides = {}
        if index:
            overrides["GIT_INDEX_FILE"] = index
        if work_tree:
            overrides["GIT_WORK_TREE"] = work_tree
        return subprocess.run(
            ["git", "-C", project, *options, *args],
            capture_output=True, text=not binary, timeout=timeout,
            encoding="utf-8" if utf8 and not binary else None,
            errors="replace" if utf8 and not binary else None,
            env=build_spawn_env(overrides=overrides),
        )

    # An index-only two-tree merge accepts an identical user stage. Once
    # accepted it would be indistinguishable from our own entry on rollback.
    if not index_file and args[:2] == ("read-tree", "-m") and len(args) == 4:
        with _locked_index(project, write=True, before_install=before_install) as lock:
            staged = _staged_since(project, args[2])
            incoming = _git_names(project, "diff", "--name-only", "--no-renames", *args[2:])
            if incoming is None or claim_overlap(incoming, staged):
                raise LaneError("Cannot safely install the lane over concurrent staging.")
            result = run(lock)
            if result.returncode:
                raise LaneError(result.stderr.strip())
            return result
    return run(index_file)


def _git_out(project: str, *args: str) -> Optional[str]:
    try:
        res = _git(project, *args)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


# ---------------------------------------------------------------- memory

def _darwin_vm_stat_bytes() -> Optional[int]:
    try:
        res = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10,
                             env=build_spawn_env())
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    page = re.search(r"page size of (\d+) bytes", res.stdout)
    free = re.search(r"Pages free:\s+(\d+)", res.stdout)
    inactive = re.search(r"Pages inactive:\s+(\d+)", res.stdout)
    if not (page and free and inactive):
        return None
    speculative = re.search(r"Pages speculative:\s+(\d+)", res.stdout)
    purgeable = re.search(r"Pages purgeable:\s+(\d+)", res.stdout)
    pages = (
        int(free.group(1))
        + int(inactive.group(1))
        + (int(speculative.group(1)) if speculative else 0)
        + (int(purgeable.group(1)) if purgeable else 0)
    )
    return pages * int(page.group(1))


def _darwin_sysctl_bytes() -> Optional[int]:
    vals: Dict[str, int] = {}
    for key in ("kern.memorystatus_level", "hw.memsize"):
        try:
            res = subprocess.run(["sysctl", "-n", key], capture_output=True, text=True, timeout=10,
                                 env=build_spawn_env())
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        try:
            vals[key] = int(res.stdout.strip())
        except ValueError:
            return None
    pct = vals["kern.memorystatus_level"]
    memsize = vals["hw.memsize"]
    if pct < 0 or pct > 100 or memsize <= 0:
        return None
    return (memsize * pct) // 100


def free_memory_bytes() -> Optional[int]:
    try:
        if sys.platform == "win32":
            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            status = _MemStatus()
            status.dwLength = ctypes.sizeof(_MemStatus)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return int(status.ullAvailPhys)
        if sys.platform == "darwin":
            # vm_stat free+inactive excludes compressor-backed/reclaimable cache; take the larger
            # of reclaimable vm_stat pages and kernel memorystatus_level * hw.memsize.
            candidates = [v for v in (_darwin_vm_stat_bytes(), _darwin_sysctl_bytes()) if v is not None]
            return max(candidates) if candidates else None
        with open("/proc/meminfo", "r", encoding="ascii", errors="replace") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        return None
    return None


def memory_refusal(free_bytes: Optional[int], running_lanes: int, starting_lanes: int = 0) -> Optional[str]:
    # Ready lanes already hold their memory; lanes still starting have not allocated theirs yet.
    need = PER_LANE_BYTES * (1 + starting_lanes) + HEADROOM_BYTES
    if free_bytes is None or free_bytes < need:
        available = "ölçülemedi" if free_bytes is None else f"{free_bytes / GB:.1f} GiB"
        return (f"Kullanılabilir RAM (available memory): {available}. Gereken: {need / GB:g} GiB "
                f"(yeni import için şerit başına 6 GB + {starting_lanes} devam eden import için "
                f"{starting_lanes * PER_LANE_BYTES / GB:g} GiB + 2 GiB sistem payı). "
                'Use lane_mode="editorless" for a lane without its own editor.')
    return None


# ---------------------------------------------------------------- unity exe

def _hub_roots() -> List[str]:
    """Hub editor roots in lookup order: the user's secondary install path, then the default."""
    roots: List[str] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            try:
                with open(os.path.join(appdata, "UnityHub", "secondaryInstallPath.json"), "r", encoding="utf-8") as fh:
                    value = json.load(fh)
                if isinstance(value, str) and value.strip():
                    roots.append(value.strip())
            except (OSError, ValueError):
                pass
        roots.append(r"C:\Program Files\Unity\Hub\Editor")
    elif sys.platform == "darwin":
        roots.append("/Applications/Unity/Hub/Editor")
    else:
        roots.append(os.path.expanduser("~/Unity/Hub/Editor"))
    return roots


def _exe_under(root: str, version: str) -> str:
    if sys.platform == "win32":
        return os.path.join(root, version, "Editor", "Unity.exe")
    if sys.platform == "darwin":
        return os.path.join(root, version, "Unity.app", "Contents", "MacOS", "Unity")
    return os.path.join(root, version, "Editor", "Unity")


def project_editor_version(project: str) -> Optional[str]:
    try:
        with open(os.path.join(project, "ProjectSettings", "ProjectVersion.txt"), "r", encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"\s*m_EditorVersion:\s*(\S+)", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


_UNITY_VERSION = re.compile(r"\d+\.\d+\.\d+[abfpx]\d+(?:c\d+)?")


def resolve_unity_exe(project: str) -> str:
    version = project_editor_version(project)
    if not version:
        raise LaneError("Projenin Unity sürümü okunamadı (ProjectSettings/ProjectVersion.txt).")
    # ProjectVersion.txt comes with the project, so it is untrusted: a version like
    # "..\\..\\x" or an absolute path would make os.path.join pick another program to run.
    if not _UNITY_VERSION.fullmatch(version):
        raise LaneError(f"Projenin Unity sürümü geçersiz: {version!r}")
    for root in _hub_roots():
        exe = _exe_under(root, version)
        real_root = os.path.realpath(root)
        try:
            inside = os.path.commonpath([real_root, os.path.realpath(exe)]) == real_root
        except ValueError:
            inside = False
        if inside and os.path.isfile(exe):
            return exe
    raise LaneError(f"Unity {version} bu bilgisayarda kurulu değil; Unity Hub'dan bu sürümü kurun.")


# ---------------------------------------------------------------- instance identity

def expected_instance_hash(lane_directory: str) -> str:
    """The /api/instances hash of a lane's editor.

    ProjectIdentityUtility.ComputeProjectHash hashes Application.dataPath: the absolute
    Assets path with forward slashes and no trailing slash, as UTF-8; SHA1, first 16 hex chars.
    """
    assets = os.path.abspath(os.path.join(lane_directory, "Assets")).replace("\\", "/")
    return hashlib.sha1(assets.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- create

def _install_package(directory: str) -> bool:
    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
    return bool(unity_mcp_manager.install_package(directory, write_autoconnect=True))


def _ensure_excluded(project: str) -> None:
    # Linked worktrees and submodules can share Git metadata outside this
    # checkout. Keep our excludes and recovery record local to the project.
    dot_git = os.path.join(project, ".git")
    _plain_path(project, dot_git)
    if os.path.isfile(dot_git):
        path = os.path.join(lanes_root(project), ".gitignore")
        _plain_path(project, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):
            with open(path, "x", encoding="utf-8", newline="\n") as fh:
                fh.write("*\n")
        return
    common = _git_out(project, "rev-parse", "--git-common-dir")
    if not common:
        raise LaneError("Git dizini bulunamadı.")
    common = common if os.path.isabs(common) else os.path.join(project, common)
    path = os.path.join(common, "info", "exclude")
    _plain_path(project, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = ""
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            existing = fh.read()
    if _EXCLUDE_LINE in (ln.strip() for ln in existing.splitlines()):
        return
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        if existing and not existing.endswith("\n"):
            fh.write("\n")
        fh.write(_EXCLUDE_LINE + "\n")


def _rollback(project: str, directory: str, branch: str, *, delete_branch: bool = True) -> None:
    if not _lanes_root_inside(project):
        logger.warning("Şerit geri alma atlandı: şerit kök klasörü proje dışında (%s).", project)
        return
    _plain_path(project, directory)
    _plain_worktree(directory)
    commands = [("worktree", "remove", "--force", directory)]
    if delete_branch:
        commands.append(("branch", "-D", branch))
    for args in commands:
        try:
            _git(project, *args)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _has_worktree_at(project: str, directory: str) -> bool:
    out = _git_out(project, "worktree", "list", "--porcelain", "-z")
    if not out:
        return False
    target = os.path.normcase(os.path.realpath(directory))
    for entry in out.split("\0"):
        if entry.startswith("worktree "):
            wt_path = entry[len("worktree "):]
            if os.path.normcase(os.path.realpath(wt_path)) == target:
                return True
    return False


def _copy_embedded_bridge(project: str, directory: str) -> None:
    # Git usually excludes the installed package.
    rel = os.path.join("Packages", MCP_PACKAGE_NAME)
    source, target = (os.path.join(os.path.realpath(root), rel) for root in (project, directory))
    if not os.path.isdir(source) or os.path.lexists(target):
        return
    def redirected(path):
        return os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.abspath(path))
    if redirected(source) or redirected(target):
        raise LaneError("Cannot copy a redirected Unity package.")
    shutil.copytree(source, target, ignore=lambda folder, names: [
        n for n in names if redirected(os.path.join(folder, n))])


def create_lane(project: str, name: str, *, editorless: bool = False) -> LaneRecord:
    validate_name(name)
    if not all(os.path.isdir(os.path.join(project, d)) for d in ("Assets", "ProjectSettings")):
        raise LaneError("Bu klasör bir Unity projesi değil (Assets ve ProjectSettings yok).")
    if not _lanes_root_inside(project):
        raise LaneError("Şerit kök klasörü proje klasörünün dışına yönlendirilmiş; şerit oluşturulamadı.")
    top = _git_out(project, "rev-parse", "--show-toplevel")
    if not top or os.path.normcase(os.path.realpath(top)) != os.path.normcase(os.path.realpath(project)):
        raise LaneError("Unity projesi, bir git deposunun kök klasörü olmalı.")
    if _git_out(project, "rev-parse", "--verify", "HEAD") is None:
        raise LaneError("Git deposunda henüz hiç commit yok; şerit için en az bir commit gerekir.")
    directory = lane_dir(project, name)
    _plain_path(project, directory)
    if os.path.lexists(directory):
        raise LaneError(f"'{name}' şeridi zaten var.")
    branch = f"gamachine/{name}"
    branch_existed = _git_out(project, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") is not None
    _ensure_excluded(project)
    add_args = ["worktree", "add"]
    if _has_worktree_at(project, directory):
        add_args.append("-f")
    if branch_existed:
        add_args.extend([directory, branch])
    else:
        add_args.extend(["-b", branch, directory, "HEAD"])
    res = _git(project, *add_args)
    if res.returncode != 0:
        raise LaneError(f"Git worktree açılamadı: {(res.stderr or res.stdout).strip()}")
    try:
        if editorless:
            _copy_embedded_bridge(project, directory)
            return LaneRecord(name=name, dir=directory, branch=branch, editorless=True)
        ok = _install_package(directory)
    except Exception as exc:
        _rollback(project, directory, branch, delete_branch=not branch_existed)
        raise LaneError(f"MCP paketi şeride kurulamadı: {exc}")
    if not ok:
        _rollback(project, directory, branch, delete_branch=not branch_existed)
        raise LaneError("MCP paketi şeride kurulamadı; şerit geri alındı.")
    return LaneRecord(name=name, dir=directory, branch=branch)


# ---------------------------------------------------------------- hub registry

# -useTestPrefs redirects native EditorPrefs here. Even the Hub path repair must
# stay off the interactive editor's key: a path match cannot identify its writer.
_HUB_KEY = r"Software\Unity Technologies\Unity Editor 5.x Automated Testing"
_HUB_PREFIXES = ("LastUsedProjectPath_", "kWorkspacePath_", "kProjectBasePath_")
# Unity 2021.3.0f1, the first release Gamachine supports, selects the Windows
# test registry key when -useTestPrefs is present.
_MIN_TEST_PREFS_VERSION = (2021, 3, 0)


class _WinRegistry:
    """Last-project values in Unity's test store only. No-op off Windows."""

    def read_all(self) -> Dict[str, bytes]:
        if sys.platform != "win32":
            return {}
        import winreg

        out: Dict[str, bytes] = {}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _HUB_KEY, 0, winreg.KEY_READ) as key:
                idx = 0
                while True:
                    try:
                        name, val, val_type = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    if (
                        name.startswith(_HUB_PREFIXES)
                        and val_type == winreg.REG_BINARY
                        and isinstance(val, (bytes, bytearray))
                    ):
                        out[name] = bytes(val)
        except OSError:
            return {}
        return out

    def write(self, name: str, data: bytes) -> None:
        if sys.platform != "win32":
            return
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _HUB_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_BINARY, bytes(data))


_registry = _WinRegistry()
_HUB_LOCK = threading.Lock()
_PRE_LANE_SNAPSHOTS: Dict[str, Dict[str, bytes]] = {}
_ACTIVE_HUB_LANES: Dict[str, set] = {}


def _path_matches_prefix(candidate_norm: str, target_norm: str) -> bool:
    if not target_norm:
        return False
    return candidate_norm == target_norm or candidate_norm.startswith(target_norm + "/")


def _is_lane_registry_value(raw: Any) -> bool:
    if not isinstance(raw, (bytes, bytearray)):
        return False
    norm = bytes(raw).decode("utf-8", errors="replace").rstrip("\x00").replace("\\", "/").rstrip("/").casefold()
    return "/.gamachine/lanes/" in norm or norm.endswith("/.gamachine/lanes")


def _lane_hub_scope(directory: str) -> Optional[tuple[str, str]]:
    """Return (project_key, lanes_dir_norm) when `directory` sits under <project>/.gamachine/lanes/<name>."""
    lane_abs = os.path.abspath(directory).replace("\\", "/").rstrip("/")
    lanes_dir = os.path.dirname(lane_abs).rstrip("/")
    gamachine_dir = os.path.dirname(lanes_dir).rstrip("/")
    project_dir = os.path.dirname(gamachine_dir).rstrip("/")
    if (
        project_dir
        and os.path.basename(lanes_dir).casefold() == "lanes"
        and os.path.basename(gamachine_dir).casefold() == ".gamachine"
    ):
        proj_key = os.path.normcase(os.path.realpath(project_dir))
        return proj_key, lanes_dir.casefold()
    return None


def restore_hub_values(record: LaneRecord, registry: Any = None) -> int:
    """Write back snapshot Hub values that currently point into this project's lanes folder."""
    snapshot = getattr(record, "hub_snapshot", None) or {}
    scope = _lane_hub_scope(record.dir)
    with _HUB_LOCK:
        pre_snap = dict(_PRE_LANE_SNAPSHOTS.get(scope[0], {})) if scope else {}
    candidates: Dict[str, bytes] = {}
    for name, val in snapshot.items():
        if not _is_lane_registry_value(val):
            candidates[name] = bytes(val)
    for name, val in pre_snap.items():
        if not _is_lane_registry_value(val):
            candidates[name] = bytes(val)
    if not candidates:
        return 0
    reg = _registry if registry is None else registry
    try:
        current = reg.read_all() or {}
    except Exception as exc:
        logger.warning("Unity Hub kayıt defteri değerleri okunamadı: %s", exc)
        return 0

    try:
        lane_abs = os.path.abspath(record.dir).replace("\\", "/").rstrip("/")
        lane_norm = lane_abs.casefold()
        lanes_norm = scope[1] if scope else os.path.dirname(lane_abs).replace("\\", "/").rstrip("/").casefold()
    except Exception as exc:
        logger.warning("Şerit yolu çözümlenemedi: %s", exc)
        return 0

    written = 0
    for name, old_bytes in candidates.items():
        if name not in current:
            continue
        cur_bytes = current[name]
        if not isinstance(cur_bytes, (bytes, bytearray)):
            continue
        try:
            decoded = bytes(cur_bytes).decode("utf-8", errors="replace").rstrip("\x00")
            cur_norm = decoded.replace("\\", "/").rstrip("/").casefold()
            if scope is not None:
                matches = cur_norm.startswith(lanes_norm + "/")
            else:
                matches = _path_matches_prefix(cur_norm, lane_norm)
            if not matches and name.startswith("kWorkspacePath_"):
                matches = _path_matches_prefix(cur_norm, lanes_norm)
            if not matches:
                continue
            # A snapshot taken while another lane ran can hold that lane's path; never write it back.
            if _is_lane_registry_value(old_bytes):
                continue
            reg.write(name, bytes(old_bytes))
            written += 1
        except Exception as exc:
            logger.warning("Unity Hub kayıt defteri değeri geri yazılamadı (%s): %s", name, exc)
    return written


# ---------------------------------------------------------------- editor process

def lane_log_path(directory: str) -> str:
    return os.path.join(directory, "Logs", "gamachine-lane.log")


def _windows_editor_version(exe: str) -> Optional[tuple[int, int, int]]:
    """Read the resolved executable's fixed version resource without starting it."""
    try:
        import pywintypes
        import win32api
    except ImportError:
        return None

    try:
        info = win32api.GetFileVersionInfo(exe, "\\")
    except (OSError, pywintypes.error):
        return None

    high = info["ProductVersionMS"]
    low = info["ProductVersionLS"]
    major = high >> 16
    if not major:
        return None
    return major, high & 0xFFFF, (low >> 16) & 0xFFFF


_EDITOR_LOCK = threading.Lock()


def start_editor(record: LaneRecord, *, free_bytes: Optional[int] = None, running: int = 0,
                 starting: int = 0, popen: Callable = subprocess.Popen) -> LaneRecord:
    if record.editorless:
        raise LaneError("An editorless lane cannot start Unity.")
    if record.proc is not None and record.proc.poll() is None:
        raise LaneError("Bu şeridin editörü zaten çalışıyor.")
    reason = memory_refusal(free_bytes, running, starting_lanes=starting)
    if reason:
        raise LaneError(reason)
    exe = resolve_unity_exe(record.dir)
    log = lane_log_path(record.dir)
    # McpPrefs keeps URL overrides session-local only with BOTH batch mode and
    # a lane id. Unity itself also writes preferences before managed code runs.
    if not record.name or not record.name.strip():
        raise LaneError("A lane ID is required to isolate MCP preferences.")
    argv = [exe, "-batchmode", "-projectPath", record.dir, "-logFile", log]
    if sys.platform == "win32":
        version = _windows_editor_version(exe)
        if version is None:
            raise LaneError(f"Cannot read the version of '{exe}' to verify EditorPrefs isolation.")
        if version < _MIN_TEST_PREFS_VERSION:
            installed = ".".join(map(str, version))
            required = ".".join(map(str, _MIN_TEST_PREFS_VERSION))
            raise LaneError(f"Windows lane EditorPrefs isolation requires Unity {required} or later (found {installed}).")
        argv.append("-useTestPrefs")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    env = build_spawn_env(overrides={ENV_ALLOW_BATCH: "1", ENV_LANE_ID: record.name})
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    else:
        kwargs["start_new_session"] = True
    try:
        current_reg = dict(_registry.read_all() or {})
    except Exception:
        current_reg = {}
    record.hub_snapshot = current_reg
    scope = _lane_hub_scope(record.dir)
    if scope is not None:
        proj_key = scope[0]
        with _HUB_LOCK:
            if not _ACTIVE_HUB_LANES.get(proj_key):
                _PRE_LANE_SNAPSHOTS[proj_key] = {
                    k: bytes(v) for k, v in current_reg.items() if not _is_lane_registry_value(v)
                }
            else:
                snap = _PRE_LANE_SNAPSHOTS.setdefault(proj_key, {})
                for k, v in current_reg.items():
                    if k not in snap and not _is_lane_registry_value(v):
                        snap[k] = bytes(v)
    proc = popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, **kwargs)
    if scope is not None:
        with _HUB_LOCK:
            _ACTIVE_HUB_LANES.setdefault(scope[0], set()).add(record.name)
    with _EDITOR_LOCK:
        record.proc = proc
        record.pid = getattr(proc, "pid", None)
        record.job = process_tree.new_job_object_for(proc)
        record.state = "starting"
    return record


def _log_tail(directory: str, lines: int = 20) -> str:
    try:
        with open(lane_log_path(directory), "r", encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:]).strip()
    except OSError:
        return ""


def _has_license_error(directory: str) -> bool:
    try:
        with open(lane_log_path(directory), "r", encoding="utf-8", errors="replace") as fh:
            return "No valid Unity Editor license" in fh.read()
    except OSError:
        return False


def _failure(record: LaneRecord, reason: str) -> str:
    tail = _log_tail(record.dir)
    return f"{reason}\n{tail}" if tail else reason


def wait_ready(record: LaneRecord, list_instances: Callable[[], list], timeout_s: float = 300,
               poll_s: float = 2, *, sleep: Callable[[float], None] = time.sleep,
               clock: Callable[[], float] = time.monotonic,
               probe: Optional[Callable[[dict], bool]] = None) -> LaneRecord:
    """Allow timeout_s of silence between signs of startup progress, even during the probe."""
    if record.editorless:
        record.state = "ready"
        return record
    want = expected_instance_hash(record.dir)
    log = lane_log_path(record.dir)

    def log_size(previous):
        try:
            return os.path.getsize(log)
        except OSError:
            return previous

    size = log_size(0)
    last_progress = clock()
    matched: Optional[dict] = None
    proc = record.proc

    def check_editor():
        if proc is None or proc is not record.proc:
            raise LaneError("Lane editor is no longer running.")
        rc = proc.poll()
        if rc is not None:
            record.state = "failed"
            if rc == 198 or _has_license_error(record.dir):
                raise LaneError(
                    "Unity lisansı bulunamadı: Unity Hub'ı açıp oturum açın ve "
                    "lisansın etkin olduğunu kontrol edin, sonra tekrar deneyin."
                )
            raise LaneError(_failure(record, f"Unity süreci beklenmedik biçimde kapandı (kod {rc})."))

    while True:
        with _EDITOR_LOCK:
            check_editor()
        if matched is None:
            try:
                instances = list_instances() or []
            except Exception:
                instances = []
            matched = next((i for i in instances if isinstance(i, dict) and i.get("hash") == want), None)
            if matched is not None:
                last_progress = clock()
        if matched is not None:
            ready = probe is None
            if not ready:
                try:
                    ready = bool(probe(matched))
                except Exception:
                    ready = False
            if ready:
                # Discovery and probes run outside the lock and can outlive Stop.
                with _EDITOR_LOCK:
                    check_editor()
                    record.state = "ready"
                try:
                    restore_hub_values(record)
                except Exception as exc:
                    logger.warning("Unity Hub son proje yolu geri yüklenemedi: %s", exc)
                return record
        now = clock()
        current = log_size(size)
        if current > size:
            last_progress = now
        size = current
        if now - last_progress >= timeout_s:
            with _EDITOR_LOCK:
                check_editor()
                record.state = "failed"
            raise LaneError(_failure(record, f"Lane editor made no startup progress for {int(timeout_s)}s."))
        sleep(poll_s)


def stop_editor(record: LaneRecord, *, sleep: Callable[[float], None] = time.sleep) -> LaneRecord:
    if record.editorless:
        record.state = "stopped"
        return record
    proc, job = record.proc, record.job
    if job is not None:
        try:
            job.terminate()
        except Exception:
            pass
    if proc is not None:
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                pass
        except OSError:
            pass
    if job is not None:
        try:
            job.close()
        except Exception:
            pass
    with _EDITOR_LOCK:
        if record.proc is not proc:
            return record
        record.job = None
        record.proc = None
        record.pid = None
    try:
        restore_hub_values(record)
    except Exception as exc:
        logger.warning("Unity Hub son proje yolu geri yüklenemedi: %s", exc)
    scope = _lane_hub_scope(record.dir)
    if scope is not None:
        proj_key = scope[0]
        with _HUB_LOCK:
            active = _ACTIVE_HUB_LANES.get(proj_key)
            if active is not None:
                active.discard(record.name)
                if not active:
                    _ACTIVE_HUB_LANES.pop(proj_key, None)
                    _PRE_LANE_SNAPSHOTS.pop(proj_key, None)
    lock = os.path.join(record.dir, "Temp", "UnityLockfile")
    for attempt in range(10):
        if not os.path.isfile(lock):
            break
        try:
            os.remove(lock)
            break
        except FileNotFoundError:
            break
        except OSError:
            if attempt < 9:
                sleep(0.5)
    with _EDITOR_LOCK:
        if record.proc is None:
            record.state = "stopped"
    return record


# ---------------------------------------------------------------- remove

def _long_path(path: str) -> str:
    if sys.platform != "win32":
        return path
    abs_path = os.path.abspath(path)
    if abs_path.startswith("\\\\?\\"):
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path[2:]
    return "\\\\?\\" + abs_path


def _plain_path(root: str, path: str) -> None:
    """Check each existing component, including Windows junctions and dangling links."""
    root, path = os.path.abspath(root), os.path.abspath(path)
    try:
        if os.path.normcase(os.path.commonpath([root, path])) != os.path.normcase(root):
            raise LaneError(f"Path outside the project: {path}")
        current = root
        for part in [""] + os.path.relpath(path, root).split(os.sep):
            if part and part != ".":
                current = os.path.join(current, part)
            try:
                info = os.lstat(_long_path(current))
            except (FileNotFoundError, NotADirectoryError):
                break
            if stat.S_ISLNK(info.st_mode) or (
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise LaneError(f"Refusing a linked path: {current}. Use a plain folder or file.")
    except (OSError, ValueError) as exc:
        raise LaneError(f"Cannot check path {path}: {exc}") from exc


def _plain_worktree(directory: str) -> None:
    # Git clean and worktree removal can descend into untracked and ignored folders.
    _plain_path(directory, directory)
    if not os.path.lexists(directory):
        return
    pending = [_long_path(directory)]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_symlink() or (os.name == "nt" and
                            entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                        raise LaneError(f"Refusing a linked path in the lane: {entry.path}. Use a plain folder or file.")
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
        except OSError as exc:
            raise LaneError(f"Cannot check lane paths: {exc}") from exc


def _ensure_lane_dir_safe(project: str, record: LaneRecord, *, outside_msg: str, mismatch_msg: str) -> None:
    if not _lanes_root_inside(project):
        raise LaneError(outside_msg)
    root = os.path.normcase(os.path.realpath(lanes_root(project)))
    target = os.path.normcase(os.path.realpath(record.dir))
    if os.path.dirname(target) != root or os.path.basename(target) != record.name:
        raise LaneError(mismatch_msg)
    _plain_path(project, record.dir)


def _rmtree_long(path: str) -> None:
    def _handle_readonly(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
        except OSError:
            pass
        func(p)

    target = _long_path(path)
    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=_handle_readonly)
    else:
        shutil.rmtree(target, onerror=_handle_readonly)


def remove_lane(project: str, record: LaneRecord, delete_branch: bool = False) -> None:
    validate_name(record.name)
    _ensure_lane_dir_safe(
        project,
        record,
        outside_msg="Şerit kök klasörü proje klasörünün dışına yönlendirilmiş; silme reddedildi.",
        mismatch_msg="Şerit klasörü beklenen konumda değil; silme reddedildi.",
    )
    if record.proc is not None or record.job is not None or record.state in ("starting", "ready"):
        stop_editor(record)
    long_dir = _long_path(record.dir)
    if os.path.lexists(long_dir):
        _plain_worktree(record.dir)
        res = _git(project, "-c", "core.longpaths=true", "worktree", "remove", "--force", record.dir)
        if res.returncode != 0:
            git_err = (res.stderr or res.stdout).strip()
            rmtree_err = ""
            if os.path.lexists(long_dir):
                _ensure_lane_dir_safe(
                    project,
                    record,
                    outside_msg="Şerit kök klasörü proje klasörünün dışına yönlendirilmiş; silme reddedildi.",
                    mismatch_msg="Şerit klasörü beklenen konumda değil; silme reddedildi.",
                )
                try:
                    _plain_worktree(record.dir)
                    _rmtree_long(record.dir)
                except OSError as exc:
                    rmtree_err = str(exc)
            _git(project, "-c", "core.longpaths=true", "worktree", "prune")
            if os.path.lexists(long_dir):
                detail = rmtree_err or git_err
                raise LaneError(f"Şerit silinemedi: {detail}" if detail else "Şerit silinemedi.")
    else:
        _git(project, "-c", "core.longpaths=true", "worktree", "prune")
    if delete_branch:
        _git(project, "branch", "-D", record.branch)
    record.state = "removed"


# ---------------------------------------------------------------- merge

_YAML_EXTENSIONS = (
    "*.unity",
    "*.prefab",
    "*.asset",
    "*.mat",
    "*.controller",
    "*.anim",
    "*.overrideController",
    "*.physicMaterial",
    "*.playable",
)


def _yaml_merge_exe(project: str) -> Optional[str]:
    try:
        unity_exe = resolve_unity_exe(project)
    except (LaneError, OSError):
        return None
    if sys.platform == "darwin":
        yaml_exe = os.path.join(
            os.path.dirname(os.path.dirname(unity_exe)), "Tools", "UnityYAMLMerge"
        )
    elif sys.platform == "win32":
        yaml_exe = os.path.join(os.path.dirname(unity_exe), "Data", "Tools", "UnityYAMLMerge.exe")
    else:
        yaml_exe = os.path.join(os.path.dirname(unity_exe), "Data", "Tools", "UnityYAMLMerge")
    return yaml_exe if os.path.isfile(yaml_exe) else None


_GIT_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _unquote_git_path(path: str) -> str:
    """A path as git prints it with core.quotepath on: "..." with C escapes and
    octal bytes (a UTF-8 name comes out as octal bytes)."""
    if not (len(path) >= 2 and path[0] == '"' and path[-1] == '"'):
        return path
    raw, i, body = bytearray(), 0, path[1:-1]
    while i < len(body):
        ch = body[i]
        nxt = body[i + 1] if i + 1 < len(body) else ""
        if ch == "\\" and nxt in "01234567" and nxt:
            digits = ""
            while i + 1 + len(digits) < len(body) and len(digits) < 3 and body[i + 1 + len(digits)] in "01234567":
                digits += body[i + 1 + len(digits)]
            raw.append(int(digits, 8) & 0xFF)
            i += 1 + len(digits)
        elif ch == "\\" and nxt in _GIT_ESCAPES:
            raw.append(_GIT_ESCAPES[nxt])
            i += 2
        else:
            raw.extend(ch.encode("utf-8"))
            i += 1
    return raw.decode("utf-8", errors="replace")


def _parse_porcelain_path(xy: str, raw_path: str) -> str:
    if (xy[0] in ("R", "C") or xy[1] in ("R", "C")) and " -> " in raw_path:
        return _unquote_git_path(raw_path.split(" -> ", 1)[1])
    return _unquote_git_path(raw_path)


def _status_entries(stdout: str) -> List[tuple]:
    """(xy, path) pairs of `git status --porcelain=v1`: NUL-separated (`-z`, real
    names) when the text holds a NUL, else the line form with git's quoting."""
    if "\0" not in stdout:
        return [(ln[:2], _parse_porcelain_path(ln[:2], ln[3:]))
                for ln in stdout.splitlines() if len(ln) >= 4]
    parts = stdout.split("\0")
    entries, i = [], 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            i += 1  # the rename's original path follows its own NUL
        entries.append((xy, entry[3:]))
    return entries


# Untracked content Unity/IDEs generate: cleaned after a merge. Every other
# untracked path is the helper's work.
_UNTRACKED_NOISE_DIRS = ("ProjectSettings/", "Logs/", "UserSettings/", "Temp/", "obj/", "Library/",
                         "MemoryCaptures/", ".vs/", ".vscode/", ".idea/", ".gamachine/")
_UNTRACKED_NOISE_SUFFIXES = (".csproj", ".sln", ".slnx", ".user", ".pidb", ".booproj", ".svd")
_LEGACY_SETUP_FILES = ("Assets/Editor/UnityArchitectAIMCPSetup.cs",
                       "Assets/Editor/UnityArchitectAIMCPSetup.cs.meta")


def _is_untracked_noise(path: str) -> bool:
    if path.startswith(_UNTRACKED_NOISE_DIRS):
        return True
    # Unity and the IDEs write their project files at the project root only: the same
    # suffix in a folder is the helper's own file.
    return "/" not in path and path.lower().endswith(_UNTRACKED_NOISE_SUFFIXES)


def _is_unmerged(xy: str) -> bool:
    return "U" in xy or xy in ("AA", "DD")


def _classify_lane_status(stdout: str, *, editorless: bool = False) -> tuple[List[str], List[str], List[str]]:
    """Classify `git status --porcelain=v1 -uall` entries into (tracked_noise, untracked_noise, dirty).

    Tracked noise (discarded after the merge):
      - under ProjectSettings/ (Unity editor settings): changed in the worktree, the
        index or both ("M ", " M", "MM", "A ", "AM", "D ", " D"; never an unmerged entry)
      - " M" of Packages/packages-lock.json and Packages/manifest.json (Unity package
        lock; Gamachine's own lane setup migrates the manifest entry)
      - " D" of Assets/Editor/UnityArchitectAIMCPSetup.cs{,.meta} (Gamachine's lane
        setup removes the legacy autoconnect script)
    Untracked noise (cleaned after the merge): `_is_untracked_noise`.
    Untracked provider configuration is omitted from helper work.
    Everything else is uncommitted helper work and refuses the merge.
    """
    tracked_noise: List[str] = []
    untracked_noise: List[str] = []
    dirty: List[str] = []
    for xy, path in _status_entries(stdout):
        if xy == "??" and is_provider_local_path(path):
            continue
        if editorless and (xy != "??" or path.startswith("ProjectSettings/")):
            # No editor or package installer ran to generate settings noise.
            dirty.append(path)
        elif xy == "??":
            (untracked_noise if _is_untracked_noise(path) else dirty).append(path)
        elif (path.startswith("ProjectSettings/") and not _is_unmerged(xy)
              and xy[0] in " MAD" and xy[1] in " MD"):
            tracked_noise.append(path)
        elif xy == " M" and (path.casefold() == _PACKAGE_LOCK.casefold() or path == "Packages/manifest.json"):
            tracked_noise.append(path)
        elif xy == " D" and path in _LEGACY_SETUP_FILES:
            tracked_noise.append(path)
        else:
            dirty.append(path)
    return tracked_noise, untracked_noise, dirty


def _unmerged_paths(stdout: str) -> List[str]:
    return [path for xy, path in _status_entries(stdout) if _is_unmerged(xy)]


def _lane_status(lane_dir: str) -> "subprocess.CompletedProcess":
    """The one status read of a lane: NUL-separated, so a name holds no quoting; a rename
    is listed as a delete and an add, so both of its paths are known."""
    return _git(lane_dir, "status", "--porcelain=v1", "-z", "-uall", "--no-renames", utf8=True)


def _git_names(project: str, command: str, *args: str) -> Optional[List[str]]:
    """The NUL-separated names `git <command> -z ...` prints (real names, no quoting);
    None when git fails or does not answer in time."""
    try:
        res = _git(project, command, "-z", *args, utf8=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return [n for n in res.stdout.split("\0") if n] if res.returncode == 0 else None


def _lane_state(lane_dir: str, *, editorless: bool = False) -> tuple:
    """(helper work paths, unmerged paths) of a lane; both empty when the status cannot
    be read. The helper work is what merge_lane would refuse (everything
    `_classify_lane_status` does not call Unity noise) except the unmerged paths, which
    only the helper can resolve."""
    try:
        res = _lane_status(lane_dir)
    except (OSError, subprocess.SubprocessError):
        return [], []
    if res.returncode != 0:
        return [], []
    unmerged = _unmerged_paths(res.stdout)
    dirty = _classify_lane_status(res.stdout, editorless=editorless)[2]
    return [p for p in dirty if p not in unmerged], unmerged


def pending_helper_work(lane_dir: str, *, editorless: bool = False) -> List[str]:
    """Paths of uncommitted helper work in a lane (not the unmerged ones)."""
    return _lane_state(lane_dir, editorless=editorless)[0]


def unmerged_lane_paths(lane_dir: str) -> List[str]:
    """Paths of a lane's unfinished merge: the helper has to resolve them."""
    return _lane_state(lane_dir)[1]


_PENDING_ADD_CHUNK = 100


def _commit_pending(record: LaneRecord, dirty: List[str]) -> Optional[str]:
    """Commit the checked lane index so Git hooks see the real index."""
    with tempfile.TemporaryDirectory(prefix="gamachine-pending-") as directory:
        pathspec = os.path.join(directory, "paths")
        # A tracked file replaced by a directory is a deletion. Stage its
        # tracked entries separately so Git never walks new descendants.
        replaced, ordinary = [], []
        for path in dirty:
            target = os.path.join(record.dir, path)
            (replaced if os.path.isdir(target) and not os.path.islink(target) else ordinary).append(path)
        for mode, names in (("-u", replaced), ("-A", ordinary)):
            if not names:
                continue
            with open(pathspec, "wb") as stream:
                for path in names:
                    stream.write(f":(literal){path}\0".encode("utf-8"))
            result = _git(record.dir, "add", mode, f"--pathspec-from-file={pathspec}", "--pathspec-file-nul")
            if result.returncode:
                return (result.stderr or result.stdout or "").strip() or "git add failed"

    staged = _git_names(record.dir, "diff", "--cached", "--name-only", "--no-renames", "HEAD")
    if staged is None:
        return "Cannot check the pending lane index."
    additional = sorted(set(staged) - set(dirty))
    if additional:
        return "Additional files were staged in the lane: " + ", ".join(additional)
    commit_res = _git(record.dir, "commit", "-m", f"Commit pending helper work in lane {record.name}")
    if commit_res.returncode != 0:
        return (commit_res.stderr or commit_res.stdout or "").strip() or "git commit failed"
    return None


def _provider_history_refusal(project: str, base: str, head: str) -> Optional[dict]:
    if base == head:
        return None
    # Walk the whole incoming range, including files since removed and
    # changes introduced by merge commits. -m is supported by older Git.
    revisions = f"{base}..{head}"
    options = ("-m", "--format=", "--name-only", "--no-renames")
    pathspecs = [f":(icase,glob)**/{p}" for p in sorted(PROVIDER_LOCAL_PATHS)]
    added = _git_names(project, "log", "--full-history", *options, "--diff-filter=A",
                       revisions, "--", *pathspecs)
    if added is None:
        history = _git_names(project, "log", *options, revisions)
        incoming = _git_names(project, "ls-tree", "-r", "--name-only", head)
        if history is None or incoming is None:
            return _refused([], "Cannot check incoming history for provider configuration.", "provider_config")
        candidates = sorted({p for p in history + incoming if is_provider_local_path(p)})
        if candidates:
            return _refused(candidates, "Cannot verify incoming provider configuration: "
                            + ", ".join(candidates), "provider_config")
        return None

    candidates = {path for path in added if is_provider_local_path(path)}
    if not candidates:
        return None
    tracked = _git_names(project, "ls-tree", "-r", "--name-only", base)
    if tracked is None:
        return _refused(sorted(candidates), "Cannot verify incoming provider configuration.", "provider_config")
    added_providers = sorted(candidates - set(tracked))
    if added_providers:
        return _refused(added_providers, "The lane's history adds local provider configuration: "
                        + ", ".join(added_providers) + ". Review the lane history before merging.",
                        "provider_config")
    return None


def _main_overlap(project: str, record: LaneRecord, dirty: List[str]) -> List[str]:
    """Paths the lane's merge would write that the user's folder holds locally: a modified,
    staged (a rename counts with both paths), untracked or ignored file there, or a file where
    the lane has a folder or a folder where the lane has a file. The lane's paths are those it
    changed since the merge base (a rename counts with both paths) plus the helper work
    commit_pending would add. git refuses most of these merges and silently overwrites the
    ignored ones; this is checked before the lane is touched in any way."""
    # -uall: an untracked folder of the user's is listed file by file, so a lane file beside
    # them is not mistaken for a clash (measured: same cost as -unormal on a real Unity project).
    res = _git(project, "status", "--porcelain=v1", "-z", "-uall", "--ignored=matching",
               "--no-renames", utf8=True)
    if res.returncode != 0:
        return []
    # On a case-insensitive file system (Windows, macOS: git sets core.ignorecase) `Foo.cs` from
    # the lane lands on the user's `foo.cs`, so names are compared case-folded there.
    fold = str.casefold if (_git_out(project, "config", "--bool", "core.ignorecase") or "") == "true" else str
    # For editorless apply, compare a modified lock with the actual checkout
    # proposal once its tree is known. Staged and untracked paths stay protected.
    local = [fold(p) for xy, p in _status_entries(res.stdout)
             if not (record.editorless and xy == " M" and fold(p) == fold(_PACKAGE_LOCK))]
    if not local:
        return []
    files, folders, held = set(), set(), set()  # held: folders git listed whole (untracked, ignored)
    for path in local:
        parts = path.rstrip("/").split("/")
        folders.update("/".join(parts[:i]) for i in range(1, len(parts)))
        if path.endswith("/"):
            held.add(path.rstrip("/"))
            folders.add(path.rstrip("/"))
        else:
            files.add(path)
    incoming = set(dirty) | set(_git_names(project, "diff", "--name-only", "--no-renames",
                                           f"HEAD...{record.branch}") or [])

    def clashes(path: str) -> bool:
        path = fold(path)
        above = path.split("/")[:-1]
        parents = ["/".join(above[:i]) for i in range(1, len(above) + 1)]
        return (path in files or path in folders
                or any(p in held or p in files for p in parents))

    return sorted(p for p in incoming if clashes(p))


# ---------------------------------------------------------------- evidence kept from a lane

EVIDENCE_CAP_BYTES = 500 * 1024 * 1024
LANE_NOTE_PATHS = 20
_EVIDENCE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm")
# Folders a lane's evidence is never looked for in: git's own data or Unity's own data; only
# <lane>/Library/GamachineCaptures is taken from Library. Files a commit holds or the helper's
# pending work holds are skipped by name, so what is left under Assets/Packages is ignored media.
_EVIDENCE_SKIP_TOP = (".git", "ProjectSettings", "Library")


def _evidence_files(record: LaneRecord, dirty: List[str]) -> List[tuple]:
    """(mtime, size, relative path, full path) of the lane's pictures, videos and
    playtest captures that no commit holds: the files its removal would delete."""
    root = record.dir
    tracked = set(_git_names(root, "ls-files") or [])
    skip = tracked | set(dirty)
    found: List[tuple] = []

    def add(full: str, only_media: bool) -> None:
        if os.path.islink(full) or (only_media and not full.lower().endswith(_EVIDENCE_SUFFIXES)):
            return
        rel = os.path.relpath(full, root).replace(os.sep, "/")
        if rel in skip:
            return
        try:
            st = os.stat(full)
        except OSError:
            return
        found.append((st.st_mtime, st.st_size, rel, full))

    for entry in os.scandir(root):
        if entry.is_file(follow_symlinks=False):
            add(entry.path, True)
        elif entry.is_dir(follow_symlinks=False) and entry.name not in _EVIDENCE_SKIP_TOP:
            for base, _dirs, names in os.walk(entry.path):
                for name in names:
                    add(os.path.join(base, name), True)
    for base, _dirs, names in os.walk(os.path.join(root, "Library", "GamachineCaptures")):
        for name in names:
            add(os.path.join(base, name), False)
    return found


def _evidence_dest(project: str, name: str) -> str:
    """A new folder per merge: <project>/Library/GamachineCaptures/lanes/<lane>/<UTC time>,
    so a later lane of the same name never overwrites earlier evidence."""
    base = os.path.join(project, "Library", "GamachineCaptures", "lanes", name,
                        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    dest, n = base, 1
    _plain_path(project, base)
    while os.path.lexists(dest):
        n += 1
        dest = f"{base}-{n}"
    return dest


def _keep_evidence(project: str, record: LaneRecord, dirty: List[str]) -> dict:
    """Copy the lane's evidence to <project>/Library/GamachineCaptures/lanes/<lane>/<UTC time>/
    (same relative paths; Library is not tracked in a Unity project) before the lane's
    untracked files are cleaned or its folder removed. At most EVIDENCE_CAP_BYTES: the newest files
    stay, the rest are counted as skipped. Never raises: a failure is reported in `error`."""
    out = {"kept": 0, "skipped": 0, "dest": None, "error": None}
    try:
        files = sorted(_evidence_files(record, dirty), reverse=True)
        if not files:
            return out
        dest_root = _evidence_dest(project, record.name)
        out["dest"] = dest_root
        used = 0
        for _mtime, size, rel, full in files:
            if used + size > EVIDENCE_CAP_BYTES:
                out["skipped"] += 1
                continue
            try:
                dest = os.path.join(dest_root, *rel.split("/"))
                _plain_path(record.dir, full)
                _plain_path(project, dest)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(full, dest)
                used += size
                out["kept"] += 1
            except OSError as exc:
                out["skipped"] += 1
                out["error"] = str(exc)
    except Exception as exc:
        out["error"] = str(exc)
    return out


def lane_note(evidence: Optional[dict]) -> str:
    """What a merge that happened kept of its lane before the folder was removed."""
    parts = []
    if evidence and evidence.get("kept"):
        parts.append(f"{evidence['kept']} evidence file(s) (pictures, videos, playtest captures) of the lane "
                     f"were copied to {evidence.get('dest')}")
    if evidence and evidence.get("skipped"):
        parts.append(f"{evidence['skipped']} more were skipped (size cap or an error; the newest were kept)")
    if evidence and evidence.get("error"):
        parts.append(f"keeping evidence failed in part: {evidence['error']}")
    return "; ".join(parts) + "." if parts else ""


_MERGE_LOCKS_GUARD = threading.Lock()
_MERGE_LOCKS: Dict[str, threading.Lock] = {}


def _merge_lock_for(project: str) -> threading.Lock:
    key = os.path.normcase(os.path.realpath(project))
    with _MERGE_LOCKS_GUARD:
        lock = _MERGE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _MERGE_LOCKS[key] = lock
        return lock


def _try_remove_after_merge(project: str, record: LaneRecord,
                            before_remove: Optional[Callable[[], None]] = None) -> Optional[str]:
    """`before_remove` closes whatever still holds the lane folder (the helper's CLI
    session). A folder that still cannot go stays, with its branch: the error names the
    folder and the reason. Nothing retries it; it can be deleted after Gamachine restarts."""
    if before_remove is not None:
        try:
            before_remove()
        except Exception:
            logger.warning("Şerit silinmeden önce oturum kapatılamadı: %s", record.name, exc_info=True)
    try:
        remove_lane(project, record, delete_branch=True)
    except LaneError as exc:
        return f"{exc} (folder: {record.dir})"
    return None


def _clean_lane_noise(record: LaneRecord, tracked_noise: List[str], untracked_noise: List[str]) -> None:
    """Discard the lane's Unity noise once its merge happened. Best effort: the folder is
    removed next whatever stays."""
    try:
        for name in tracked_noise + untracked_noise:
            _plain_path(record.dir, os.path.join(record.dir, name))
        if tracked_noise:
            # Staged noise first leaves the index; what HEAD has goes back to it, what the
            # helper added (no HEAD to go back to) is removed.
            _git(record.dir, "reset", "-q", "HEAD", "--", *tracked_noise)
            in_head = set(_git_names(record.dir, "ls-tree", "-r", "--name-only", "HEAD", "--",
                                     *tracked_noise) or [])
            kept = [p for p in tracked_noise if p in in_head]
            added = [p for p in tracked_noise if p not in in_head]
            if kept:
                _git(record.dir, "checkout", "--", *kept)
            if added:
                _git(record.dir, "clean", "-fdq", "--", *added)
        if untracked_noise:
            _git(record.dir, "clean", "-fdq", "--", *untracked_noise)
    except (LaneError, OSError, subprocess.SubprocessError):
        logger.warning("Şeritteki Unity geçici dosyaları temizlenemedi: %s", record.name, exc_info=True)


def _finish_merged_lane(project: str, record: LaneRecord, ctx: dict, noise: tuple, dirty: List[str]) -> Optional[str]:
    """What a merge that really happened does to its lane, in this order: keep the evidence,
    clean the noise, close the helper's session, remove the folder. The folder-removal error or None."""
    try:
        _plain_path(project, record.dir)
        _plain_worktree(record.dir)
    except LaneError as exc:
        return str(exc)
    ctx["evidence"] = _keep_evidence(project, record, dirty)
    if ctx["evidence"].get("error"):
        return f"Evidence could not be saved. Retained the lane: {ctx['evidence']['error']}"
    _clean_lane_noise(record, *noise)
    return _try_remove_after_merge(project, record, ctx.get("before_remove"))


def _give_back_commit(project: str, record: LaneRecord, ctx: dict) -> None:
    """A merge that did not happen leaves no new commit on the lane: the helper's files
    go back to uncommitted (not when the commit is in the user's branch after all)."""
    if not ctx.get("head") or not ctx.get("commit"):
        return
    try:
        if _git_out(record.dir, "rev-parse", "HEAD") != ctx["commit"]:
            return
        if _git(project, "merge-base", "--is-ancestor", ctx["commit"], "HEAD").returncode == 0:
            return
        _git(record.dir, "reset", "-q", "--mixed", ctx["head"])
    except Exception:
        logger.warning("Şeritteki bekleyen commit geri alınamadı: %s", record.name, exc_info=True)


def claim_overlap(incoming, owned) -> List[str]:
    """A Unity asset and its .meta belong together, including on case-insensitive disks."""
    def key(p):
        return p.replace("\\", "/").casefold().removesuffix(".meta")
    keys = {key(p) for p in owned}
    return sorted(p for p in incoming if key(p) in keys)


def _apply_conflict(project: str, record: LaneRecord, dirty: List[str], owners: dict,
                    base: str, head: str) -> Optional[dict]:
    incoming = _git_names(project, "diff", "--name-only", "--no-renames", f"{base}...{head}")
    if incoming is None:
        return _refused([], "Cannot determine the lane's changed files.")
    paths = set(incoming).union(dirty)
    try:
        for name in paths:
            _plain_path(project, os.path.join(project, name))
    except LaneError as exc:
        return _refused([name], str(exc), "linked_path")
    for owner, claims in owners.items():
        conflicts = claim_overlap(paths, claims)
        if conflicts:
            return _refused(conflicts, f'Lane "{owner}" owns {", ".join(conflicts)}.', "file_owned")
    if record.editorless:
        # Git can merge independent lines in one file. A helper may not take
        # over a file another lane (or the user) changed since this fork.
        changed = _git_names(project, "diff", "--name-only", "--no-renames", f"{head}...{base}")
        if changed is None:
            return _refused([], "Cannot determine changes on the main branch.")
        conflicts = claim_overlap(paths, changed)
        if conflicts:
            return _refused(conflicts, "Changed on main since this lane forked: " + ", ".join(conflicts),
                            "ownership_conflict")
    return None


def recover_apply(project: str, name: str, operation_id: str) -> Optional[dict]:
    """Recover the commit if the backend exited before recording its SQLite receipt."""
    trailer = f"Gamachine-Operation: {operation_id}"
    sha = _git_out(project, "log", "--first-parent", "--merges", "-1", "--format=%H",
                   "--fixed-strings", f"--grep={trailer}", "HEAD")
    if not sha or _git_out(project, "show", "-s", "--format=%B", sha) != (
            f"Merge Unity lane {name}\n\n{trailer}"):
        return None
    files = _git_names(project, "diff", "--name-only", f"{sha}^1", sha)
    if files is None:
        raise LaneError(f"Cannot read the files of recovered merge {sha}.")
    text = f"Operation {operation_id} already merged in {sha} after Unity confirmed a clean compile."
    result = {"result": "merged", "operation_id": operation_id, "files": files,
              "unity": {"verdict": "clean"}, "recovered_commit": sha}
    if os.path.lexists(lane_dir(project, name)):
        warning = "The lane directory still exists. Inspect it before reuse."
        result.update(retained_for_review=True, message=f"Already merged in {sha}. {warning}")
        text += " " + warning
    return {**result, "text": text}


def _apply_marker(project: str) -> str:
    dot_git = os.path.join(project, ".git")
    _plain_path(project, dot_git)
    directory = lanes_root(project) if os.path.isfile(dot_git) else dot_git
    path = os.path.join(directory, "gamachine-apply.json")
    _plain_path(project, path)
    return path


def _apply_paths(project: str, base: str, tree: str) -> tuple:
    # With renames disabled Git emits one NUL-separated status/path pair
    # per change. The two trees are immutable throughout the refresh.
    changes = _git_names(project, "diff", "--name-status", "--no-renames", base, tree)
    if changes is None or len(changes) % 2:
        raise LaneError("Cannot determine provisional paths.")
    paths = changes[1::2]
    added = {p for status, p in zip(changes[::2], paths) if status == "A"}
    deleted = {p for status, p in zip(changes[::2], paths) if status == "D"}
    if not deleted:
        return paths, set(), added
    fold = str.casefold if _git_out(project, "config", "--bool", "core.ignorecase") == "true" else str
    # A file replaced by a tracked subtree still exists as a directory.
    # Treat its root and descendants as one replacement during rollback.
    present = set()
    for path in set(paths) - deleted:
        name = fold(path)
        while name and name not in present:
            present.add(name)
            name = name.rpartition("/")[0]
    return paths, {p for p in deleted if fold(p) not in present}, added


def _recreated_files(project: str, deleted: set) -> set:
    # A save after a deletion is untracked. Recheck the live files every time.
    return {p for p in deleted if os.path.lexists(os.path.join(project, p))}


def _file_digest(path):
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as stream:
        return _stream_digest(stream)


def _stream_digest(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.digest()


def _isolate_file(project, private, path, stamp, observe):
    full = os.path.join(project, path)
    held = os.path.join(private, path)
    _plain_path(project, full)
    _plain_path(private, held)
    if not stamp or observe(full) != stamp:
        return False
    # Moving first keeps new saves at the live name out of Git's restore.
    # Recheck the moved file in case a save raced the rename itself.
    os.makedirs(os.path.dirname(held), exist_ok=True)
    os.rename(full, held)
    if observe(held) != stamp:
        try:
            os.link(held, full)
        except OSError as exc:
            raise LaneError(f"Concurrent save at {path}. Review the preserved copy at {held}.") from exc
        os.unlink(held)
        return False
    return True


def _restore_generated(project, base, tree, generated, committed, indexed):
    """Remove only observed imports. A later save must never be a Git restore target."""
    with _locked_index(project, write=indexed) as lock:
        owned = sorted(generated.keys() - _staged_since(project, tree) - set(committed))
        retained = {p for p in generated.keys() - set(owned) if os.path.lexists(os.path.join(project, p))}
        if not owned:
            return retained
        root = os.path.dirname(_apply_marker(project))
        # Do not automatically delete this directory on an isolation error.
        # It can hold the only copy of a save that raced the move.
        private = tempfile.mkdtemp(prefix="gamachine-rollback-", dir=root)
        for path in owned:
            if not path.startswith("Assets/") or not path.endswith(".meta") or ".." in path.split("/"):
                raise LaneError(f"Invalid generated metadata path: {path}")
            full = os.path.join(project, path)
            try:
                _plain_path(project, full)
            except LaneError:
                retained.add(path)
                continue
            if os.path.lexists(full) and not _isolate_file(project, private, path, generated[path],
                                                          _generated_meta_stamp):
                retained.add(path)
        try:
            if indexed:
                for i in range(0, len(owned), _PENDING_ADD_CHUNK):
                    result = _git(project, "--literal-pathspecs", "restore", f"--source={base}",
                                  "--staged", "--worktree", "--", *owned[i:i + _PENDING_ADD_CHUNK],
                                  index_file=lock, work_tree=private)
                    if result.returncode:
                        raise LaneError(f"Cannot restore generated metadata: {result.stderr.strip()}")
        finally:
            shutil.rmtree(private)
        return retained


def _restore_paths(project, index, source, names, worktree=None):
    names = sorted(names)
    flags = ["--worktree"] if worktree else []
    for i in range(0, len(names), _PENDING_ADD_CHUNK):
        result = _git(project, "--literal-pathspecs", "restore", f"--source={source}",
                      "--staged", *flags, "--", *names[i:i + _PENDING_ADD_CHUNK],
                      index_file=index, work_tree=worktree)
        if result.returncode:
            raise LaneError(f"Cannot prepare provisional files: {result.stderr.strip()}")


def _staged_since(project, tree):
    staged = _git_names(project, "diff", "--cached", "--name-only", "--no-renames", tree)
    if staged is None:
        raise LaneError("Cannot distinguish provisional files from user staging.")
    return set(staged)


def _path_groups(paths):
    """A replacement must restore its file parent together with its descendants."""
    changed = set(paths)
    groups = {}
    for path in paths:
        root = path
        parent = path.rpartition("/")[0]
        while parent:
            if parent in changed:
                root = parent
            parent = parent.rpartition("/")[0]
        groups.setdefault(root, set()).add(path)
    return groups


def _restore_apply(
    project: str, base: str, tree: str, generated=None, indexed=False, *, preserve_lock=False,
    lock_path=_PACKAGE_LOCK, rewritten_lock=None, lock_installing=False,
) -> List[str]:
    paths, _, _ = _apply_paths(project, base, tree)
    for path in paths:
        try:
            _plain_path(project, os.path.join(project, path))
        except LaneError:
            if path != lock_path:
                raise
            # A linked lock fails verification. Leave the link in place and
            # restore the index and other provisional files.
            preserve_lock = True
    retained = set()
    if generated:
        current = _git_out(project, "rev-parse", "HEAD")
        committed = _git_names(project, "diff", "--name-only", "--no-renames", base, current) if current else None
        if committed is None:
            raise LaneError("Cannot determine the current main revision.")
        retained.update(_restore_generated(project, base, tree, generated, committed, indexed))
        paths = [p for p in paths if p not in generated]

    # Reconstruct the exact checkout bytes, including Git's newline conversion.
    # Neither Git restore below has permission to write into the live worktree.
    root = os.path.dirname(_apply_marker(project))
    with tempfile.TemporaryDirectory(dir=root) as private:
        expected = os.path.join(private, "expected")
        original = os.path.join(private, "original")
        os.mkdir(expected)
        os.mkdir(original)
        scratch = os.path.join(private, "index")
        if _git(project, "read-tree", base, index_file=scratch).returncode:
            raise LaneError("Cannot reconstruct the provisional checkout.")
        groups = _path_groups(paths)
        _restore_paths(project, scratch, tree, groups, expected)
        _restore_paths(project, scratch, base, groups, original)
        with _locked_index(project, write=True) as index:
            protected = _staged_since(project, tree)
            committed = _git_names(project, "diff", "--name-only", "--no-renames", base, "HEAD")
            if committed is None:
                raise LaneError("Cannot check main for concurrent commits.")
            protected.update(committed)
            restore = set()
            held = tempfile.mkdtemp(prefix="gamachine-held-", dir=root)
            if rewritten_lock and lock_path not in protected:
                if not _restore_rewritten_lock(project, lock_path, rewritten_lock, original, held,
                                               installing=lock_installing):
                    retained.add(lock_path)
            for name, group in groups.items():
                prefix = name + "/"
                blocked = any(p == name or p.startswith(prefix) for p in protected)
                if blocked:
                    retained.add(name)
                else:
                    restore.add(name)
                for path in sorted(group, reverse=True):
                    if path in protected or (path == lock_path and (preserve_lock or rewritten_lock)):
                        continue
                    proposed = os.path.join(expected, path)
                    if not os.path.isfile(proposed):
                        continue
                    if blocked:
                        if path == name:
                            continue
                        # A staged child prevents restoring its file parent.
                        restore.add(path)
                    if not _isolate_file(project, held, path, _file_digest(proposed), _file_digest):
                        retained.add(name)
                if name in retained:
                    continue
                for path in sorted(group):
                    if path == lock_path and (preserve_lock or rewritten_lock):
                        continue
                    src = os.path.join(original, path)
                    if not os.path.isfile(src):
                        continue
                    dst = os.path.join(project, path)
                    _plain_path(project, dst)
                    try:
                        if os.path.isdir(dst):
                            os.rmdir(dst)  # Never remove untracked descendants.
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        os.link(src, dst)  # A concurrent save wins.
                    except OSError:
                        retained.add(name)
            _restore_paths(project, index, base, restore)
            shutil.rmtree(held)
            return sorted(retained)


def _restore_rewritten_lock(project, path, record, original, held, *, installing):
    original_bytes = base64.b64decode(record["original"], validate=True)
    full = os.path.join(project, path)
    try:
        _plain_path(project, full)
    except LaneError:
        return False
    if os.path.lexists(full):
        if not stat.S_ISREG(os.lstat(full).st_mode):
            return False
        with open(full, "rb") as stream:
            current = stream.read()
        if current == original_bytes:
            return True
        digest = hashlib.sha256(current).digest()
        if digest.hex() != record["proposed_digest"]:
            proposal = _lock_blob(project, record["proposal"], path)
            if proposal is None or not package_locks_equal(current, proposal):
                return False
        if not _isolate_file(project, held, path, digest, _file_digest):
            return False
    elif record["proposed_digest"] is not None and not installing:
        # After the install completed, a missing proposed file is a user deletion.
        return False
    source = os.path.join(original, path)
    os.makedirs(os.path.dirname(source), exist_ok=True)
    with open(source, "wb") as stream:
        stream.write(original_bytes)
    try:
        os.link(source, full)
    except FileExistsError:
        return False
    return True


def _pending_meta_paths(project, pending, base, tree):
    candidates = pending.get("missing_metas")
    if candidates is not None:
        return set(candidates)
    # Earlier markers lack an absence record. Infer file sidecars only for
    # new assets whose proposed entries actually reached the live index.
    paths, _, added = _apply_paths(project, base, tree)
    installed = added - _staged_since(project, tree)
    sidecars = {p + ".meta" for p in installed if p.startswith("Assets/")
                and not p.casefold().endswith(".meta") and os.path.lexists(os.path.join(project, p))}
    return sidecars.difference(paths)


def _recover_pending(project: str, observed=None) -> List[str]:
    marker = _apply_marker(project)
    if not os.path.lexists(marker):
        return []
    with open(marker, encoding="utf-8") as fh:
        pending = json.load(fh)
    base, tree = pending["base"], pending.get("checkout", pending["tree"])
    if not all(re.fullmatch(r"[0-9a-f]{40,64}", oid) for oid in (base, tree)):
        raise LaneError("Invalid pending lane revisions.")
    # The ref update may have succeeded just before the process died.
    retained = []
    if not recover_apply(project, pending["lane"], pending["operation_id"]):
        index = _index_path(project)
        _recover_index_lock(index, pending["operation_id"])
        generated = dict(pending.get("generated", observed) or {})
        indexed = pending.get("indexed", False)
        if pending.get("install_inode"):
            # A rename preserves the file identity. Tree equality alone would
            # also match a user who staged the same bytes before installation.
            if os.stat(index).st_ino == pending["install_inode"]:
                tree, indexed = pending["tree"], True
        # The marker lists only sidecars that were absent before checkout.
        # A crash before the first observation may leave some of them behind.
        candidates = _pending_meta_paths(project, pending, base, tree)
        unrecorded = candidates - generated.keys()
        for path in sorted(unrecorded):
            full = os.path.join(project, path)
            try:
                _plain_path(project, full)
            except LaneError:
                retained.append(path)
                continue
            if os.path.lexists(full):
                stamp = _generated_meta_stamp(full, unrecorded=True)
                if stamp:
                    generated[path] = stamp
                else:
                    retained.append(path)
        rewritten_lock = pending.get("rewritten_lock")
        lock_path = pending.get("lock_path", _PACKAGE_LOCK)
        if lock_path.casefold() != _PACKAGE_LOCK.casefold():
            raise LaneError("Invalid pending package lock path.")
        lock_installing = bool(rewritten_lock and pending.get("install_inode") and not indexed
                               and pending["tree"] == rewritten_lock["proposal"])
        retained.extend(_restore_apply(project, base, tree, generated, indexed,
                                       preserve_lock=pending.get("preserve_lock", False),
                                       lock_path=lock_path, rewritten_lock=rewritten_lock,
                                       lock_installing=lock_installing))
    os.unlink(marker)
    return sorted(set(retained))


def _asset_meta_candidates(project, added, files):
    """Sidecars omitted by the helper for new assets and their new folders."""
    candidates = set()
    for path in added:
        if not path.startswith("Assets/") or path.casefold().endswith(".meta"):
            continue
        while path != "Assets" and not os.path.lexists(os.path.join(project, path)):
            candidates.add(path + ".meta")
            path = path.rpartition("/")[0]
    return candidates.difference(files)


_SCRIPT_IMPORT_DEFAULTS = {
    "externalObjects": "{}", "serializedVersion": "2", "defaultReferences": "[]",
    "executionOrder": "0", "icon": "{instanceID: 0}", "userData": "",
    "assetBundleName": "", "assetBundleVariant": "",
}


def _generated_meta_stamp(full, *, unrecorded=False):
    """Recognize fresh Unity metadata conservatively and pin its exact bytes."""
    try:
        info = os.lstat(full)
        if not stat.S_ISREG(info.st_mode):
            return None
        with open(full, "rb") as stream:
            data = stream.read()
        lines = data.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return None
    if (len(lines) < 2 or lines[0] != "fileFormatVersion: 2"
            or not re.fullmatch(r"guid: [0-9a-f]{32}", lines[1])):
        return None
    # A GUID alone does not establish ownership of notes or custom settings.
    importer = None
    script = full.casefold().endswith(".cs.meta")
    seen = set()
    for line in lines[2:]:
        if not line.strip() or (not script and line == "folderAsset: yes"):
            continue
        if not importer and re.fullmatch(r"\w+Importer:", line):
            if script and line != "MonoImporter:":
                return None
            if unrecorded and line not in {"MonoImporter:", "DefaultImporter:", "TextScriptImporter:"}:
                return None
            importer = line
            continue
        if not importer or not line.startswith("  ") or line.lstrip().startswith("#"):
            return None
        key, separator, value = line.strip().partition(":")
        if importer == "MonoImporter:":
            # A first observation can already contain a user's settings.
            if (not separator or key in seen or not line.startswith("  " + key + ":")
                    or _SCRIPT_IMPORT_DEFAULTS.get(key) != value.strip()):
                return None
            seen.add(key)
        elif unrecorded:
            defaults = {"externalObjects": "{}", "userData": "", "assetBundleName": "", "assetBundleVariant": ""}
            if not separator or key in seen or not line.startswith("  " + key + ":"):
                return None
            if defaults.get(key) != value.strip():
                return None
            seen.add(key)
        if key in {"userData", "assetBundleName", "assetBundleVariant"} and value.strip():
            return None
    return [info.st_ino, info.st_mtime_ns, hashlib.sha256(data).hexdigest()]


def _tree_with_metas(project, tree, generated):
    # Build from the immutable proposal. A concurrent user 'git add' must
    # neither enter the merge commit nor be overwritten by our own add.
    with tempfile.TemporaryDirectory(prefix="gamachine-meta-") as directory:
        index = os.path.join(directory, "index")

        def run(*args):
            result = _git(project, *args, index_file=index, utf8=True)
            if result.returncode:
                raise LaneError("Cannot include generated metadata: " + result.stderr.strip())
            return result.stdout.strip()

        run("read-tree", tree)
        for i in range(0, len(generated), _PENDING_ADD_CHUNK):
            run("--literal-pathspecs", "add", "-f", "--", *generated[i:i + _PENDING_ADD_CHUNK])
        return run("write-tree")


def _write_apply_marker(path, record, ctx, base, tree, *, replace=False, **extra):
    with tempfile.TemporaryDirectory(dir=os.path.dirname(path)) as directory:
        pending = os.path.join(directory, "pending")
        # Keep the logical filename for diagnostics, but write privately
        # until the complete record is durable.
        with open(path, "x", encoding="utf-8", opener=lambda _, flags: os.open(pending, flags, 0o600)) as fh:
            json.dump({"base": base, "tree": tree, "lane": record.name,
                       "operation_id": ctx["operation_id"], "lock_path": ctx.get("lock_path", _PACKAGE_LOCK),
                       "missing_metas": ctx.get("missing_metas", []),
                       "rewritten_lock": ctx.get("rewritten_lock"), **extra}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        if replace:
            os.replace(pending, path)
        else:
            # Publish exclusively so we cannot clobber another pending apply.
            os.link(pending, path)


def _tracked_lock_path(project: str) -> str:
    dot_git = os.path.join(project, ".git")
    if not (os.path.isfile(dot_git) or os.path.isfile(os.path.join(dot_git, "HEAD"))):
        return _PACKAGE_LOCK
    if _git_out(project, "config", "--bool", "core.ignorecase") == "true":
        tracked = _git_names(project, "ls-files", "--", f":(icase,literal){_PACKAGE_LOCK}") or []
        if len(tracked) == 1:
            return tracked[0]
    return _PACKAGE_LOCK


def _lock_blob(project, tree, path):
    entry = _git_out(project, "ls-tree", tree, "--", path)
    if not entry or not entry.startswith(("100644 blob ", "100755 blob ")):
        return None
    blob = _git(project, "cat-file", "blob", f"{tree}:{path}", binary=True)
    return blob.stdout if blob.returncode == 0 else None


def _matching_lock_bytes(project, tree, path):
    full = os.path.join(project, path)
    try:
        _plain_path(project, full)
        if not stat.S_ISREG(os.lstat(full).st_mode):
            return None
        mode_change = _git(project, "diff", "--summary", "--", path)
        if mode_change.returncode or mode_change.stdout:
            return None
        blob = _lock_blob(project, tree, path)
        if blob is None:
            return None
        with open(full, "rb") as stream:
            current = stream.read()
        return current if package_locks_equal(current, blob) else None
    except (OSError, LaneError, subprocess.SubprocessError):
        return None


def _lock_matches_tree(project: str, tree: str, path: Optional[str] = None) -> bool:
    return _matching_lock_bytes(project, tree, path or _tracked_lock_path(project)) is not None


def _main_diff_refusal(differences: dict, files: List[str]) -> dict:
    message = ("Main differs from the proposed Unity inputs. Review local changes "
               "and commit or set them aside before retrying.")
    if differences:
        paths = sorted(differences)
        shown = ", ".join(f"{json.dumps(path, ensure_ascii=False)} ({', '.join(sorted(differences[path]))})"
                          for path in paths[:10])
        remaining = f" and {len(paths) - 10} more" if len(paths) > 10 else ""
        message += f" Paths: {shown}{remaining}."
        files = paths[:10]
    return _refused(files, message, "interrupted")


def _apply_input(path, incoming):
    folded = path.casefold()
    return (path in incoming or folded.startswith(("assets/", "packages/", "projectsettings/"))
            or folded.endswith((".cs", ".meta", ".asmdef", ".asmref", ".rsp", ".dll")))


def _untracked_link_root(project, path, links):
    # Git for Windows can list children of a junction. Fingerprint the
    # junction itself so the check never reads a child through it.
    parts = path.split("/")
    for end in range(1, len(parts)):
        parent = "/".join(parts[:end])
        if parent not in links:
            try:
                info = os.lstat(_long_path(os.path.join(project, parent)))
            except (FileNotFoundError, NotADirectoryError):
                return path
            links[parent] = stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))
        if links[parent]:
            return parent
    return path


def _local_apply_paths(project, incoming):
    changed = _git_names(project, "diff", "--name-only", "--no-renames")
    others = _git_names(project, "ls-files", "--others", "--exclude-standard")
    if changed is None or others is None:
        raise LaneError("Cannot check local Unity inputs.")
    untracked = {p for p in (path.rstrip("/") for path in others) if _apply_input(p, incoming)}
    if os.name == "nt":
        links = {}
        untracked = {_untracked_link_root(project, path, links) for path in untracked}
    return {"changed": {p for p in changed if _apply_input(p, incoming)}, "untracked": untracked}


def _local_fingerprint(project, path, previous=None):
    full = _long_path(os.path.join(project, path))
    _plain_path(project, os.path.dirname(os.path.join(project, path)))
    try:
        info = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return (None, "missing")
    reparse = getattr(info, "st_reparse_tag", 0)
    identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode, reparse)
    # Verification runs several times per merge. Avoid rereading large local assets
    # as long as the file identity and metadata still match the baseline.
    if previous and info.st_ino and identity == previous[0]:
        return previous
    if stat.S_ISLNK(info.st_mode) or reparse:
        digest = hashlib.sha256(os.fsencode(os.readlink(full))).digest()
    elif stat.S_ISREG(info.st_mode):
        with open(full, "rb") as stream:
            digest = _stream_digest(stream)
    else:
        digest = None
    return identity, (info.st_mode, reparse, digest)


def _local_meta_candidates(project, untracked):
    candidates = set()
    for path in untracked:
        if not path.casefold().startswith("assets/"):
            continue
        if path.casefold().endswith(".meta"):
            path = path.rpartition("/")[0]
        while "/" in path:
            candidates.add(path + ".meta")
            path = path.rpartition("/")[0]
    return {p for p in candidates if not os.path.lexists(os.path.join(project, p))}


def local_changes_note(summary: dict) -> str:
    paths = ", ".join(json.dumps(p, ensure_ascii=False) for p in summary["paths"])
    if summary["remaining"]:
        paths += f" and {summary['remaining']} more"
    return f"The Unity check included these uncommitted local files, which were not committed: {paths}."


def _checkout_without_lock(project, directory, base, tree, lock_path):
    index = os.path.join(directory, "index")
    if _git(project, "read-tree", tree, index_file=index).returncode:
        raise LaneError("Cannot prepare the lane checkout index.")
    _restore_paths(project, index, base, [lock_path])
    checkout = _git(project, "write-tree", index_file=index)
    if checkout.returncode:
        raise LaneError("Cannot prepare the lane checkout tree.")
    return checkout.stdout.strip()


def _apply_editorless(project, record, ctx, base, head, timeout_s):
    # Compute the result without creating MERGE_HEAD. Persist the rollback
    # coordinates before the first checkout, so even a process exit is retryable.
    result = _git(project, "merge-tree", "--write-tree", base, head, timeout=timeout_s, utf8=True)
    if result.returncode:
        return _refused([], "Cannot prepare the lane tree: " + (result.stderr or result.stdout).strip())
    tree = result.stdout.strip()
    try:
        files, deleted, added = _apply_paths(project, base, tree)
    except LaneError as exc:
        return _refused([], str(exc))
    if _git_out(project, "rev-parse", "HEAD") != base:
        return _refused([], "Cannot confirm the main revision and incoming paths.")
    for path in files:
        _plain_path(project, os.path.join(project, path))
    missing_metas = _asset_meta_candidates(project, added, files)
    existing = sorted(p for p in missing_metas if os.path.lexists(os.path.join(project, p)))
    if existing:
        return _refused(existing, "Metadata already exists on main: " + ", ".join(existing),
                        "ownership_conflict")
    for owner, claims in ctx["owners"].items():
        conflicts = claim_overlap(missing_metas, claims)
        if conflicts:
            return _refused(conflicts, f'Lane "{owner}" owns {", ".join(conflicts)}.', "file_owned")
    marker = _apply_marker(project)
    lock_path = _tracked_lock_path(project)
    ctx["lock_path"] = lock_path
    ctx["missing_metas"] = sorted(missing_metas)
    lock_worktree = _git_names(project, "diff", "--name-only", "--no-renames", "--", lock_path)
    if lock_worktree is None:
        return _refused(files, "Cannot check the main package lock.", "interrupted")
    separate_lock = bool(lock_worktree and lock_path in files)
    original_lock = None
    if lock_worktree and not _lock_matches_tree(project, tree, lock_path):
        original_lock = _matching_lock_bytes(project, base, lock_path) if separate_lock else None
        if original_lock is None:
            return _main_diff_refusal({lock_path: {"changed"}}, files)
    elif not lock_worktree and lock_path in files:
        # Unity can re-add the embedded bridge even when it was already committed on main.
        clean_lock = _matching_lock_bytes(project, base, lock_path)
        if clean_lock is not None and embedded_mcp_in_lock(clean_lock):
            original_lock = clean_lock
            separate_lock = True
    preserve_lock = separate_lock and original_lock is None

    try:
        local = _local_apply_paths(project, set(files))
        ctx["local_baseline"] = {
            path: (label, _local_fingerprint(project, path))
            for label, paths in local.items() for path in paths
            if path.casefold() != _PACKAGE_LOCK.casefold()
        }
        ctx["local_meta_candidates"] = _local_meta_candidates(
            project, local["untracked"]).difference(files, missing_metas)
    except (OSError, LaneError) as exc:
        return _refused(files, f"Cannot record the local Unity inputs: {exc}", "interrupted")

    with tempfile.TemporaryDirectory(dir=os.path.dirname(marker)) as directory:
        checkout_tree = _checkout_without_lock(project, directory, base, tree, lock_path) if separate_lock else tree
        # Check before checkout, then let Git atomically reject any overlapping
        # staging or an untracked file in the exact delta.
        check = _git(project, "read-tree", "-m", "-u", "--dry-run", base, checkout_tree, timeout=timeout_s)
        if check.returncode:
            return _refused(files, "Cannot check out the lane tree: " + check.stderr.strip())
        delta = os.path.join(directory, "lane.patch")
        diff = _git(project, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
                    "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "--output=" + delta,
                    base, checkout_tree, timeout=timeout_s)
        staged = _staged_since(project, base)
        if staged:
            return _main_diff_refusal({path: {"staged"} for path in staged}, files)
        if diff.returncode or _git_out(project, "rev-parse", "HEAD") != base:
            return _refused(files, "Cannot confirm a clean main index before checkout.", "interrupted")
        _write_apply_marker(marker, record, ctx, base, checkout_tree, preserve_lock=preserve_lock)
        if not separate_lock or len(files) > 1:
            checkout = _git(project, "apply", "--index", "--whitespace=nowarn", delta, timeout=timeout_s)
            if checkout.returncode:
                # Git rejected the patch. There is no installed proposal to undo.
                os.unlink(marker)
                return _refused(files, "Cannot check out the lane tree: " + checkout.stderr.strip())
    try:
        refusal = None
        if separate_lock:
            def installing(inode):
                if original_lock is not None:
                    proposed = os.path.join(expected, lock_path)
                    digest = _file_digest(proposed)
                    ctx["rewritten_lock"] = {
                        "original": base64.b64encode(original_lock).decode("ascii"),
                        "proposal": tree,
                        "proposed_digest": digest.hex() if digest is not None else None,
                    }
                _write_apply_marker(marker, record, ctx, base, tree, replace=True,
                                    checkout=checkout_tree, preserve_lock=preserve_lock, install_inode=inode)
                if original_lock is not None:
                    # Leave the holding directory intact if isolation raises:
                    # it could contain a concurrent save that could not be relinked.
                    held = tempfile.mkdtemp(prefix="gamachine-lock-", dir=os.path.dirname(marker))
                    isolated = _isolate_file(project, held, lock_path, hashlib.sha256(original_lock).digest(),
                                             _file_digest)
                    try:
                        if not isolated:
                            raise LaneError("The main package lock changed during checkout.")
                        if digest is not None:
                            os.link(proposed, os.path.join(project, lock_path))
                    finally:
                        shutil.rmtree(held)

            try:
                with tempfile.TemporaryDirectory(dir=os.path.dirname(marker)) as private:
                    expected = os.path.join(private, "expected") if original_lock is not None else None
                    if expected:
                        os.mkdir(expected)
                    with _locked_index(project, write=True, before_install=installing) as index:
                        if lock_path in _staged_since(project, checkout_tree):
                            raise LaneError("The main package lock was staged during checkout.")
                        _restore_paths(project, index, tree, [lock_path], expected)
                _write_apply_marker(marker, record, ctx, base, tree, replace=True, preserve_lock=preserve_lock)
            except (OSError, LaneError, subprocess.SubprocessError) as exc:
                refusal = _refused([lock_path], f"Cannot install the proposed lock: {exc}", "interrupted")
        if not refusal:
            refusal = _verify_apply(project, record, ctx, base, head, tree, files, deleted,
                                    missing_metas, timeout_s, preserve_lock=preserve_lock)
        if not refusal:
            os.unlink(marker)
            return None
    finally:
        if os.path.lexists(marker):
            retained = _recover_pending(project, ctx.get("generated"))
    if retained:
        refusal["message"] += (" Local changes were preserved. Review these paths before retrying: "
                               + ", ".join(retained))
    ctx["rollback_unity"] = _refresh_verdict(ctx)
    return refusal


def _refresh_verdict(ctx):
    try:
        result = ctx["refresh"]()
        if isinstance(result, dict) and isinstance(result.get("verdict"), str):
            return result
    except Exception as exc:
        return {"verdict": "unknown", "reason": str(exc)}
    return {"verdict": "unknown", "reason": "No Unity verdict returned."}


def _verify_apply(
    project, record, ctx, base, head, tree, files, deleted, missing_metas, timeout_s, *, preserve_lock=False,
):
    """Check all Unity inputs, including dependencies the helper never touched."""
    incoming = set(files)
    lock_path = ctx["lock_path"]
    baseline = ctx["local_baseline"]
    local_meta_candidates = ctx["local_meta_candidates"]
    local_metas = {}
    refreshed = False
    generated = ctx["generated"] = {}
    differences = {}

    def mark(path, change):
        differences.setdefault(path, set()).add(change)

    def same_local(path, label):
        if path not in baseline or baseline[path][0] != label:
            return False
        prior = baseline[path][1]
        try:
            return _local_fingerprint(project, path, prior)[1] == prior[1]
        except (OSError, LaneError):
            return False

    def unchanged(expected, *, importing=False):
        differences.clear()
        if _git_out(project, "rev-parse", "HEAD") != base:
            return False
        staged = _git_names(project, "diff", "--cached", "--name-only", "--no-renames", expected)
        if staged is None:
            return False
        for path in staged:
            if _apply_input(path, incoming):
                mark(path, "staged")
        try:
            local = _local_apply_paths(project, incoming)
        except (OSError, LaneError):
            return False
        for path in local["changed"]:
            if path == lock_path and path not in differences and _lock_matches_tree(project, expected, lock_path):
                continue
            if not same_local(path, "changed"):
                mark(path, "changed")
        for path in baseline.keys() - local["changed"] - local["untracked"] - differences.keys():
            mark(path, "changed")
        ignored_lock = _git_names(project, "ls-files", "--others", "--ignored", "--exclude-standard",
                                  "--", lock_path)
        if ignored_lock is None:
            return False
        # Ignored sidecars are also inputs to Unity. Inspect each candidate
        # directly even when Git omits it from the untracked listing.
        present = {p for p in missing_metas if os.path.lexists(os.path.join(project, p))}
        unexpected = local["untracked"] | set(ignored_lock)
        if importing:
            unexpected -= missing_metas
        for path in unexpected:
            if same_local(path, "untracked"):
                continue
            if refreshed and path in local_meta_candidates:
                full = os.path.join(project, path)
                try:
                    _plain_path(project, full)
                    stamp = _generated_meta_stamp(full)
                except LaneError:
                    stamp = None
                if stamp and local_metas.setdefault(path, stamp) == stamp:
                    continue
            mark(path, "untracked")
        for path in local_metas.keys() - local["untracked"] - differences.keys():
            mark(path, "changed")
        for path in _recreated_files(project, deleted):
            mark(path, "untracked")
        if differences:
            return False
        for path in (present if importing else ()):
            full = os.path.join(project, path)
            try:
                _plain_path(project, full)
                stamp = _generated_meta_stamp(full)
            except (OSError, LaneError):
                return False
            if not stamp or generated.setdefault(path, stamp) != stamp:
                mark(path, "untracked")
        for path in present - generated.keys():
            mark(path, "untracked")
        for path in generated.keys() - present:
            mark(path, "changed")
        if not importing:
            for path in present & generated.keys():
                if _generated_meta_stamp(os.path.join(project, path)) != generated[path]:
                    mark(path, "changed")
        return not differences

    def interrupted():
        return _main_diff_refusal(differences, files)

    if not unchanged(tree, importing=True):
        return interrupted()
    report = ctx["unity"] = _refresh_verdict(ctx)
    refreshed = True
    if not unchanged(tree, importing=True):
        return interrupted()
    if report["verdict"] == "clean":
        message = f'Merge Unity lane {record.name}\n\nGamachine-Operation: {ctx["operation_id"]}'
        try:
            if generated:
                verified = _tree_with_metas(project, tree, sorted(generated))
                if not unchanged(tree, importing=True):
                    return interrupted()
                # Publish the new rollback coordinates before touching the index.
                # Without -u the two-tree merge never writes working files.
                marker = _apply_marker(project)
                _write_apply_marker(marker, record, ctx, base, verified, replace=True,
                                    checkout=tree, generated=generated, preserve_lock=preserve_lock)
                def installing(inode):
                    _write_apply_marker(marker, record, ctx, base, verified, replace=True,
                                        checkout=tree, generated=generated, install_inode=inode,
                                        preserve_lock=preserve_lock)

                if _git(project, "read-tree", "-m", tree, verified, before_install=installing).returncode:
                    return interrupted()
                tree = verified
                _write_apply_marker(marker, record, ctx, base, tree, replace=True,
                                    generated=generated, indexed=True, preserve_lock=preserve_lock)
            # A porcelain commit can run a formatter and re-read a different
            # index. Construct the two-parent commit from the verified object.
            commit = _git(project, "commit-tree", tree, "-p", base, "-p", head, "-m", message,
                          timeout=timeout_s, utf8=True)
            if commit.returncode == 0:
                if not unchanged(tree):
                    return interrupted()
                # Name the original ref explicitly. A switch after the last
                # check must never redirect the update via HEAD.
                branch = ctx["branch"]
                sha = commit.stdout.strip()
                try:
                    commit = _git(project, "update-ref", "--no-deref", "-m", f"Apply Unity lane {record.name}",
                                  branch, sha, base, expected_branch=branch, timeout=timeout_s, utf8=True)
                except (OSError, subprocess.TimeoutExpired):
                    if _git_out(project, "rev-parse", "--verify", branch) != sha:
                        raise
                else:
                    if commit.returncode:
                        raise LaneError((commit.stderr or commit.stdout).strip())
                ctx["published"] = sha
                return None
        except (OSError, subprocess.TimeoutExpired, LaneError) as exc:
            reason = f"Could not finish the merge commit: {exc}"
        else:
            reason = (commit.stderr or commit.stdout).strip()
    else:
        reason = "Unity did not confirm a clean compile. " + json.dumps(report, ensure_ascii=False)[:2500]
    return _refused(files, reason + " The merge was aborted and the lane retained. "
                    "Check for any Unity-generated files.", "apply_failed")


def merge_lane(project: str, record: LaneRecord, *, timeout_s: int = 300,
               commit_pending: bool = False,
               operation_id: Optional[str] = None,
               refresh: Optional[Callable[[], dict]] = None,
               owners: Optional[Dict[str, List[str]]] = None,
               before_empty_cleanup: Optional[Callable[[], None]] = None,
               before_remove: Optional[Callable[[], None]] = None) -> dict:
    validate_name(record.name)
    if record.editorless and (not operation_id or refresh is None):
        return _refused([], "Editorless apply needs an operation id and a Unity refresh callback.")
    with _merge_lock_for(project):
        try:
            retained = _recover_pending(project)
            if record.editorless:
                recovered = recover_apply(project, record.name, operation_id)
                if recovered:
                    return recovered
        except (OSError, ValueError, KeyError, LaneError) as exc:
            return _refused([], f"Cannot recover the previous apply: {exc}", "interrupted")
        ctx: dict = {"before_remove": before_remove, "refresh": refresh,
                     "before_empty_cleanup": before_empty_cleanup,
                     "operation_id": operation_id, "owners": owners or {}}
        try:
            res = _merge_lane_locked(project, record, timeout_s=timeout_s,
                                     commit_pending=commit_pending, undo=ctx)
        except BaseException:
            _give_back_commit(project, record, ctx)
            raise
        if res.get("result") not in ("merged", "empty"):
            _give_back_commit(project, record, ctx)
        for key in ("operation_id", "unity", "rollback_unity"):
            if ctx.get(key) is not None:
                res[key] = ctx[key]
        if ctx.get("local_baseline"):
            paths = sorted(ctx["local_baseline"])
            summary = {"paths": paths[:10], "remaining": max(0, len(paths) - 10)}
            if res["result"] == "merged":
                res["local_changes"] = summary
                res["message"] += " " + local_changes_note(summary)
            elif ctx.get("unity", {}).get("verdict", "clean") != "clean":
                res["message"] += " " + local_changes_note(summary)
        if retained:
            res["message"] += " Recovery preserved local paths: " + ", ".join(retained)
        note = lane_note(ctx.get("evidence"))
        if note:
            res["evidence"] = ctx["evidence"]
            res["message"] = f"{res.get('message', '')} {note}".strip()
        return res


def _refused(files: List[str], message: str, kind: Optional[str] = None) -> dict:
    res = {"result": "refused", "files": files, "message": message}
    if kind:
        res["kind"] = kind
    return res


def _merge_lane_locked(project: str, record: LaneRecord, *, timeout_s: int = 300,
                       commit_pending: bool = False, undo: Optional[dict] = None) -> dict:
    undo = undo if undo is not None else {}
    try:
        _ensure_lane_dir_safe(
            project,
            record,
            outside_msg="Şerit kök klasörü proje klasörünün dışına yönlendirilmiş; birleştirme reddedildi.",
            mismatch_msg="Şerit klasörü beklenen konumda değil; birleştirme reddedildi.",
        )
        _plain_worktree(record.dir)
        _plain_path(project, os.path.join(project, "Library", "GamachineCaptures", "lanes", record.name))
    except LaneError as exc:
        return _refused([], str(exc))
    if record.proc is not None and record.proc.poll() is None:
        return _refused([], "Şeridin editörü hâlâ açık; önce yardımcıyı durdurun.")
    if record.state == "removed" or not os.path.isdir(record.dir):
        return _refused([], f"'{record.name}' şeridi artık mevcut değil (zaten birleştirilmiş veya kaldırılmış olabilir).")

    sym_res = _git(record.dir, "symbolic-ref", "--quiet", "--short", "HEAD")
    if sym_res.returncode != 0:
        return _refused([], (
            f"Şeritteki HEAD ayrık (detached HEAD); yardımcıya değişiklikleri "
            f"'{record.branch}' dalına commit ettirin (birleştirme yapılmadı)."
        ))
    cur_branch = sym_res.stdout.strip()
    if cur_branch != record.branch:
        return _refused([], (
            f"Şerit '{record.branch}' dalında değil ('{cur_branch}' dalında); "
            f"yardımcıya değişiklikleri '{record.branch}' dalına geçirip commit ettirin "
            "(birleştirme yapılmadı)."
        ))
    head_sha = _git_out(record.dir, "rev-parse", "--verify", "HEAD")
    if head_sha:
        anc_res = _git(project, "merge-base", "--is-ancestor", head_sha, record.branch)
        if anc_res.returncode != 0:
            return _refused([], (
                f"'{record.branch}' dalı şeritteki HEAD commit'ini içermiyor; "
                f"yardımcıya değişiklikleri '{record.branch}' dalına commit ettirin "
                "(birleştirme yapılmadı)."
            ))

    # Every refusal that needs no change to the lane comes first: a refused merge cleans
    # nothing, copies nothing and commits nothing.
    try:
        status_res = _lane_status(record.dir)
    except (OSError, subprocess.SubprocessError) as exc:
        return _refused([], f"Şerit durumu okunamadı: {exc}")
    if status_res.returncode != 0:
        err = (status_res.stderr or status_res.stdout or "").strip()
        return _refused([], f"Şerit durumu okunamadı: {err}" if err else "Şerit durumu okunamadı.")
    tracked_noise, untracked_noise, dirty = _classify_lane_status(status_res.stdout, editorless=record.editorless)
    unmerged = _unmerged_paths(status_res.stdout)
    if unmerged:
        return _refused(unmerged, (
            "Şeritte bitmemiş bir birleştirme var (çözülmemiş dosyalar: "
            f"{', '.join(unmerged)}); yardımcı önce bunları çözmeli, hiçbir şey commit edilmedi."
        ), "unmerged")
    base = _git_out(project, "rev-parse", "--verify", "HEAD")
    if not head_sha or not base:
        return _refused([], "Cannot determine the lane and main revisions.")
    denied = _provider_history_refusal(project, base, head_sha)
    if denied:
        return denied
    protected = [path for path in dirty if is_provider_local_path(path)]
    if protected and commit_pending:
        return _refused(protected, "Automatic lane commits exclude tracked or staged provider "
                        "configuration. Review these paths first: " + ", ".join(protected), "provider_config")
    if dirty and not commit_pending:
        return _refused(dirty, (
            "Şeritte henüz commit edilmemiş değişiklikler var; önce yardımcıya bunları "
            "commit ettirin (veya silin) ya da lane_merge'i commit_pending=true ile "
            f"çağırın: {', '.join(dirty)}"
        ), "uncommitted")
    if record.editorless:
        undo["branch"] = _git_out(project, "symbolic-ref", "--quiet", "HEAD")
        if not undo["branch"] or not undo["branch"].startswith("refs/heads/"):
            return _refused([], "Select a main project branch before applying a lane.")
    denied = _apply_conflict(project, record, dirty, undo.get("owners", {}), base, head_sha)
    if denied:
        return denied
    if record.editorless:
        try:
            staged = _staged_since(project, base)
        except LaneError as exc:
            return _refused([], str(exc), "main_busy")
        if staged:
            return _main_diff_refusal({path: {"staged"} for path in staged}, [])
    overlap = _main_overlap(project, record, dirty)
    if overlap:
        if record.editorless:
            return _refused(overlap, "Local edits on main overlap this lane. Reconcile before retrying: "
                            + ", ".join(overlap), "ownership_conflict")
        return _refused(overlap, (
            "Kullanıcının klasöründe şu yollarda yerel değişiklik, yoksayılan dosya ya da "
            f"dosya/klasör çakışması var, birleştirme bunların üzerine yazardı: {', '.join(overlap)}; "
            "şerit ve klasör değişmedi, hiçbir şey commit edilmedi."
        ), "main_dirty")
    if _git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
        return _refused([], "Finish the pending merge or staged changes on main first.", "main_busy")
    rev_res = _git(project, "rev-list", "--count", f"HEAD..{record.branch}")
    if rev_res.returncode != 0:
        err = (rev_res.stderr or rev_res.stdout or "").strip()
        return _refused([], f"Şerit dalındaki commit sayısı okunamadı: {err}")
    try:
        ahead = int(rev_res.stdout.strip())
    except ValueError:
        return _refused([], f"Şerit dalındaki commit sayısı okunamadı: {rev_res.stdout.strip()}")
    if ahead == 0 and not dirty and head_sha:
        head_ahead_res = _git(project, "rev-list", "--count", f"HEAD..{head_sha}")
        try:
            head_ahead = int(head_ahead_res.stdout.strip()) if head_ahead_res.returncode == 0 else 0
        except ValueError:
            head_ahead = 0
        if head_ahead > 0:
            return _refused([], (
                f"Şeritteki HEAD '{record.branch}' dalında değil; yardımcıya değişiklikleri "
                f"'{record.branch}' dalına commit ettirin (birleştirme yapılmadı)."
            ))

    # Every refusal is behind this line: only the helper's own files are committed from here
    # (never the noise that may be staged), and nothing else in the lane changes until git
    # has merged the branch.
    if dirty:
        pre_head = head_sha
        if tracked_noise:
            _git(record.dir, "reset", "-q", "HEAD", "--", *tracked_noise)
        error = _commit_pending(record, dirty)
        if error:
            if pre_head:
                _git(record.dir, "reset", "-q", "--mixed", pre_head)
            return _refused(dirty, f"Yardımcının bekleyen dosyaları commit edilemedi (birleştirme yapılmadı): {error}",
                            "commit_failed")
        head_sha = _git_out(record.dir, "rev-parse", "--verify", "HEAD")
        undo["head"], undo["commit"] = pre_head, head_sha
        if not head_sha:
            return _refused([], "Cannot read the pending work commit.")
        # A commit hook may have staged additional paths.
        committed = _git_names(project, "diff", "--name-only", "--no-renames", pre_head, head_sha)
        if committed is None:
            return _refused([], "Cannot check the pending commit for provider configuration.")
        protected = sorted(p for p in committed if is_provider_local_path(p))
        if protected:
            return _refused(protected, "The automatic lane commit changed provider configuration: "
                            + ", ".join(protected), "provider_config")
        denied = (_provider_history_refusal(project, base, head_sha)
                  or _apply_conflict(project, record, [], undo.get("owners", {}), base, head_sha))
        if denied:
            return denied
        ahead += 1

    noise = (tracked_noise, untracked_noise)
    if ahead == 0:
        if undo.get("before_empty_cleanup"):
            undo["before_empty_cleanup"]()
        cleanup_error = _finish_merged_lane(project, record, undo, noise, dirty)
        if cleanup_error:
            return {
                "result": "empty",
                "files": [],
                "cleanup_error": cleanup_error,
                "message": (
                    f"'{record.name}' şeridinde birleştirilecek yeni commit yok; "
                    f"ancak şerit klasörü silinemedi: {cleanup_error}; dal kaldı, Gamachine yeniden "
                    "başlatıldıktan sonra klasör silinebilir, kendiliğinden yeniden denenmez"
                ),
            }
        return {
            "result": "empty",
            "files": [],
            "message": f"'{record.name}' şeridinde birleştirilecek yeni commit yok; şerit ve dal silindi.",
        }

    _ensure_excluded(project)
    if record.editorless:
        refusal = _apply_editorless(project, record, undo, base, head_sha, timeout_s)
        if refusal:
            return refusal
    else:
        refusal = _merge_editor_lane(project, record, timeout_s)
        if refusal:
            return refusal
    return _after_merge(project, record, undo, head_sha, noise, dirty)


def _merge_editor_lane(project, record, timeout_s):
    yaml_exe = _yaml_merge_exe(project)
    attr_path: Optional[str] = None
    merge_args: List[str] = []
    try:
        if yaml_exe:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix="gamachine-attrs-",
                suffix=".gitattributes", delete=False, newline="\n",
            ) as fh:
                attr_path = fh.name
                fh.write("\n".join(f"{ext} merge=unityyamlmerge" for ext in _YAML_EXTENSIONS) + "\n")
            merge_args.extend([
                "-c", "merge.unityyamlmerge.name=Unity SmartMerge",
                "-c", f'merge.unityyamlmerge.driver="{yaml_exe}" merge -h -p --force %O %B %A %A',
                "-c", "merge.unityyamlmerge.recursive=binary",
                "-c", f"core.attributesFile={attr_path}",
            ])
        merge_args.extend(["merge", "--no-ff", "--no-overwrite-ignore"])
        merge_args.extend(["-m", f"Merge Unity lane {record.name}", record.branch])
        try:
            merge_res = _git(project, *merge_args, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            if _git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD") is not None:
                _git(project, "merge", "--abort")
            return _refused([], f"Birleştirme {timeout_s} saniye içinde tamamlanamadı ve geri alındı.")
    finally:
        if attr_path:
            try:
                os.unlink(attr_path)
            except OSError:
                pass

    if merge_res.returncode != 0:
        conflicts = _git_names(project, "diff", "--name-only", "--diff-filter=U") or []
        if _git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD") is not None:
            _git(project, "merge", "--abort")
        if conflicts:
            return {
                "result": "conflict",
                "files": conflicts,
                "message": (
                    f"Birleştirme çakışması nedeniyle işlem geri alındı (kullanıcının dalında ve şeritte "
                    f"değişiklik yapılmadı): {', '.join(conflicts)}"
                ),
            }
        err = (merge_res.stderr or merge_res.stdout or "").strip()
        return _refused([], f"Birleştirme reddedildi: {err}" if err else "Birleştirme reddedildi.")


def _after_merge(project, record, undo, head_sha, noise, dirty):
    revision = undo.get("published", "HEAD")
    files_res = _git(project, "diff", "--name-only", revision + "^1", revision)
    files = ([_unquote_git_path(ln) for ln in files_res.stdout.splitlines() if ln.strip()]
             if files_res.returncode == 0 else [])
    # A refresh can take minutes. Work added in the meantime must survive.
    cleanup_error = None
    if record.editorless:
        try:
            current = _lane_status(record.dir)
            if (current.returncode or _git_out(record.dir, "rev-parse", "HEAD") != head_sha
                    or _classify_lane_status(current.stdout, editorless=True)[2]):
                cleanup_error = f"new work in {record.dir}"
        except (OSError, subprocess.SubprocessError):
            cleanup_error = f"could not recheck {record.dir}"
    if cleanup_error:
        return {"result": "merged", "files": files, "retained_for_review": True,
                "cleanup_error": cleanup_error,
                "message": f"Lane merged. Inspect the retained worktree and branch: {cleanup_error}."}
    cleanup_error = _finish_merged_lane(project, record, undo, noise, dirty)
    if cleanup_error:
        return {
            "result": "merged",
            "files": files,
            "cleanup_error": cleanup_error,
            "message": (
                f"'{record.name}' şeridi birleştirildi ({len(files)} dosya, birleştirme tamamlandı), "
                f"ancak şerit klasörü silinemedi: {cleanup_error}; dal kaldı, Gamachine yeniden "
                "başlatıldıktan sonra klasör silinebilir, kendiliğinden yeniden denenmez"
            ),
        }
    return {
        "result": "merged",
        "files": files,
        "message": f"'{record.name}' şeridi birleştirildi ve kaldırıldı ({len(files)} dosya).",
    }
