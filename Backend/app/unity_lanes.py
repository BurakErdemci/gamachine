"""Unity lanes: a git worktree of the user's Unity project plus its own batch-mode editor.

A lane lives at <project>/.gamachine/lanes/<name> on branch gamachine/<name>. This module only
creates, starts, stops and removes lanes; wiring them into routes or tools happens elsewhere.
"""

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
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import process_tree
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


def _git(project: str, *args: str, timeout: int = _GIT_TIMEOUT_S) -> "subprocess.CompletedProcess":
    return subprocess.run(
        ["git", "-C", project, *args],
        capture_output=True, text=True, timeout=timeout,
        env=build_spawn_env(),
    )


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
    if free_bytes is None:
        return "Boş bellek ölçülemedi, bu yüzden yeni şerit başlatılmadı."
    # Ready lanes already hold their memory; lanes still starting have not allocated theirs yet.
    need = PER_LANE_BYTES * (1 + starting_lanes) + HEADROOM_BYTES
    if free_bytes < need:
        return (f"Yeni bir şerit için yeterli boş bellek yok: {free_bytes / GB:.1f} GB boş, "
                f"en az {need / GB:.1f} GB gerekir (şerit başına 6 GB + 2 GB pay); "
                f"şu an çalışan şerit: {running_lanes}.")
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
    common = _git_out(project, "rev-parse", "--git-common-dir")
    if not common:
        raise LaneError("Git dizini bulunamadı.")
    common = common if os.path.isabs(common) else os.path.join(project, common)
    path = os.path.join(common, "info", "exclude")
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


def create_lane(project: str, name: str) -> LaneRecord:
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
        ok = _install_package(directory)
    except Exception as exc:
        _rollback(project, directory, branch, delete_branch=not branch_existed)
        raise LaneError(f"MCP paketi şeride kurulamadı: {exc}")
    if not ok:
        _rollback(project, directory, branch, delete_branch=not branch_existed)
        raise LaneError("MCP paketi şeride kurulamadı; şerit geri alındı.")
    return LaneRecord(name=name, dir=directory, branch=branch)


# ---------------------------------------------------------------- hub registry

_HUB_KEY = r"Software\Unity Technologies\Unity Editor 5.x"
_HUB_PREFIXES = ("LastUsedProjectPath_", "kWorkspacePath_", "kProjectBasePath_")


class _WinRegistry:
    """Thin HKCU registry wrapper for Unity Editor 5.x last-project values; no-op off Windows."""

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


def start_editor(record: LaneRecord, *, free_bytes: Optional[int] = None, running: int = 0,
                 starting: int = 0, popen: Callable = subprocess.Popen) -> LaneRecord:
    if record.proc is not None and record.proc.poll() is None:
        raise LaneError("Bu şeridin editörü zaten çalışıyor.")
    reason = memory_refusal(free_bytes, running, starting_lanes=starting)
    if reason:
        raise LaneError(reason)
    exe = resolve_unity_exe(record.dir)
    log = lane_log_path(record.dir)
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
    proc = popen([exe, "-batchmode", "-projectPath", record.dir, "-logFile", log],
                 env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, **kwargs)
    if scope is not None:
        with _HUB_LOCK:
            _ACTIVE_HUB_LANES.setdefault(scope[0], set()).add(record.name)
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
    want = expected_instance_hash(record.dir)
    deadline = clock() + timeout_s
    matched: Optional[dict] = None
    while True:
        proc = record.proc
        if proc is not None and proc.poll() is not None:
            rc = proc.poll()
            record.state = "failed"
            if rc == 198 or _has_license_error(record.dir):
                raise LaneError(
                    "Unity lisansı bulunamadı: Unity Hub'ı açıp oturum açın ve "
                    "lisansın etkin olduğunu kontrol edin, sonra tekrar deneyin."
                )
            raise LaneError(_failure(record, f"Unity süreci beklenmedik biçimde kapandı (kod {rc})."))
        if matched is None:
            try:
                instances = list_instances() or []
            except Exception:
                instances = []
            matched = next((i for i in instances if isinstance(i, dict) and i.get("hash") == want), None)
        if matched is not None:
            ready = probe is None
            if not ready:
                try:
                    ready = bool(probe(matched))
                except Exception:
                    ready = False
            if ready:
                record.state = "ready"
                try:
                    restore_hub_values(record)
                except Exception as exc:
                    logger.warning("Unity Hub son proje yolu geri yüklenemedi: %s", exc)
                return record
        if clock() >= deadline:
            record.state = "failed"
            raise LaneError(_failure(record, f"Şerit editörü {int(timeout_s)} sn içinde MCP'ye bağlanmadı."))
        sleep(poll_s)


def stop_editor(record: LaneRecord, *, sleep: Callable[[float], None] = time.sleep) -> LaneRecord:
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


def _ensure_lane_dir_safe(project: str, record: LaneRecord, *, outside_msg: str, mismatch_msg: str) -> None:
    if not _lanes_root_inside(project):
        raise LaneError(outside_msg)
    root = os.path.normcase(os.path.realpath(lanes_root(project)))
    target = os.path.normcase(os.path.realpath(record.dir))
    if os.path.dirname(target) != root or os.path.basename(target) != record.name:
        raise LaneError(mismatch_msg)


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


def _unquote_git_path(path: str) -> str:
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        return path[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    return path


def _parse_porcelain_path(xy: str, raw_path: str) -> str:
    if (xy[0] in ("R", "C") or xy[1] in ("R", "C")) and " -> " in raw_path:
        return _unquote_git_path(raw_path.split(" -> ", 1)[1])
    return _unquote_git_path(raw_path)


def _classify_lane_status(stdout: str) -> tuple[List[str], List[str], List[str]]:
    """Classify `git status --porcelain=v1 -uall` lines into (tracked_noise, untracked_noise, dirty).

    Tracked noise (discarded before the merge):
      - " M" / " D" under ProjectSettings/ (Unity editor settings)
      - " M" of Packages/packages-lock.json (Unity package lock)
      - " D" of Assets/Editor/UnityArchitectAIMCPSetup.cs{,.meta} and " M" of
        Packages/manifest.json (Gamachine's own lane setup removes the legacy
        autoconnect script and migrates the manifest entry)
    Untracked noise (cleaned before the merge):
      - "??" under ProjectSettings/ or outside Assets/ and Packages/
    Everything else is treated as uncommitted helper work and refuses the merge.
    """
    tracked_noise: List[str] = []
    untracked_noise: List[str] = []
    dirty: List[str] = []
    for line in stdout.splitlines():
        if len(line) < 4:
            continue
        xy = line[:2]
        path = _parse_porcelain_path(xy, line[3:])
        if xy == "??":
            first_seg = path.split("/", 1)[0]
            if path.startswith("ProjectSettings/") or first_seg not in ("Assets", "Packages"):
                untracked_noise.append(path)
            else:
                dirty.append(path)
        elif path.startswith("ProjectSettings/") and xy in (" M", " D"):
            tracked_noise.append(path)
        elif xy == " M" and path in ("Packages/packages-lock.json", "Packages/manifest.json"):
            tracked_noise.append(path)
        elif xy == " D" and path in (
            "Assets/Editor/UnityArchitectAIMCPSetup.cs",
            "Assets/Editor/UnityArchitectAIMCPSetup.cs.meta",
        ):
            tracked_noise.append(path)
        else:
            dirty.append(path)
    return tracked_noise, untracked_noise, dirty


def pending_helper_work(lane_dir: str) -> List[str]:
    """Paths of uncommitted helper work in a lane: what merge_lane would refuse
    (everything `_classify_lane_status` does not call Unity noise). Empty when
    the status cannot be read."""
    res = _git(lane_dir, "status", "--porcelain=v1", "-uall")
    if res.returncode != 0:
        return []
    return _classify_lane_status(res.stdout)[2]


_PENDING_ADD_CHUNK = 100


def _commit_pending(record: LaneRecord, dirty: List[str]) -> Optional[str]:
    """Commit the helper's remaining files on the lane branch; the error text
    when git refuses, else None."""
    for i in range(0, len(dirty), _PENDING_ADD_CHUNK):
        add_res = _git(record.dir, "add", "-A", "--", *dirty[i:i + _PENDING_ADD_CHUNK])
        if add_res.returncode != 0:
            return (add_res.stderr or add_res.stdout or "").strip() or "git add failed"
    commit_res = _git(record.dir, "commit", "-m", f"Commit pending helper work in lane {record.name}")
    if commit_res.returncode != 0:
        return (commit_res.stderr or commit_res.stdout or "").strip() or "git commit failed"
    return None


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


def _try_remove_after_merge(project: str, record: LaneRecord) -> Optional[str]:
    try:
        remove_lane(project, record, delete_branch=True)
    except LaneError as exc:
        return str(exc)
    return None


def merge_lane(project: str, record: LaneRecord, *, timeout_s: int = 300,
               commit_pending: bool = False) -> dict:
    validate_name(record.name)
    with _merge_lock_for(project):
        return _merge_lane_locked(project, record, timeout_s=timeout_s, commit_pending=commit_pending)


def _merge_lane_locked(project: str, record: LaneRecord, *, timeout_s: int = 300,
                       commit_pending: bool = False) -> dict:
    try:
        _ensure_lane_dir_safe(
            project,
            record,
            outside_msg="Şerit kök klasörü proje klasörünün dışına yönlendirilmiş; birleştirme reddedildi.",
            mismatch_msg="Şerit klasörü beklenen konumda değil; birleştirme reddedildi.",
        )
    except LaneError as exc:
        return {"result": "refused", "files": [], "message": str(exc)}
    if record.proc is not None and record.proc.poll() is None:
        return {
            "result": "refused",
            "files": [],
            "message": "Şeridin editörü hâlâ açık; önce yardımcıyı durdurun.",
        }
    if record.state == "removed" or not os.path.isdir(record.dir):
        return {
            "result": "refused",
            "files": [],
            "message": f"'{record.name}' şeridi artık mevcut değil (zaten birleştirilmiş veya kaldırılmış olabilir).",
        }

    sym_res = _git(record.dir, "symbolic-ref", "--quiet", "--short", "HEAD")
    if sym_res.returncode != 0:
        return {
            "result": "refused",
            "files": [],
            "message": (
                f"Şeritteki HEAD ayrık (detached HEAD); yardımcıya değişiklikleri "
                f"'{record.branch}' dalına commit ettirin (birleştirme yapılmadı)."
            ),
        }
    cur_branch = sym_res.stdout.strip()
    if cur_branch != record.branch:
        return {
            "result": "refused",
            "files": [],
            "message": (
                f"Şerit '{record.branch}' dalında değil ('{cur_branch}' dalında); "
                f"yardımcıya değişiklikleri '{record.branch}' dalına geçirip commit ettirin "
                "(birleştirme yapılmadı)."
            ),
        }
    head_sha = _git_out(record.dir, "rev-parse", "--verify", "HEAD")
    if head_sha:
        anc_res = _git(project, "merge-base", "--is-ancestor", head_sha, record.branch)
        if anc_res.returncode != 0:
            return {
                "result": "refused",
                "files": [],
                "message": (
                    f"'{record.branch}' dalı şeritteki HEAD commit'ini içermiyor; "
                    f"yardımcıya değişiklikleri '{record.branch}' dalına commit ettirin "
                    "(birleştirme yapılmadı)."
                ),
            }

    status_res = _git(record.dir, "status", "--porcelain=v1", "-uall")
    if status_res.returncode != 0:
        err = (status_res.stderr or status_res.stdout or "").strip()
        return {
            "result": "refused",
            "files": [],
            "message": f"Şerit durumu okunamadı: {err}" if err else "Şerit durumu okunamadı.",
        }
    tracked_noise, untracked_noise, dirty = _classify_lane_status(status_res.stdout)
    if tracked_noise:
        co_res = _git(record.dir, "checkout", "--", *tracked_noise)
        if co_res.returncode != 0:
            err = (co_res.stderr or co_res.stdout or "").strip()
            return {
                "result": "refused",
                "files": tracked_noise + untracked_noise + dirty,
                "message": f"Şeritteki Unity ayar değişiklikleri geri alınamadı: {err}",
            }
    if untracked_noise:
        clean_res = _git(record.dir, "clean", "-fdq", "--", *untracked_noise)
        if clean_res.returncode != 0:
            err = (clean_res.stderr or clean_res.stdout or "").strip()
            return {
                "result": "refused",
                "files": untracked_noise + dirty,
                "message": f"Şeritteki Unity geçici dosyaları temizlenemedi: {err}",
            }
    if dirty and commit_pending:
        error = _commit_pending(record, dirty)
        if error:
            return {
                "result": "refused",
                "files": dirty,
                "message": f"Yardımcının bekleyen dosyaları commit edilemedi (birleştirme yapılmadı): {error}",
            }
        head_sha = _git_out(record.dir, "rev-parse", "--verify", "HEAD")
        dirty = []
    if dirty:
        return {
            "result": "refused",
            "files": dirty,
            "message": (
                "Şeritte henüz commit edilmemiş değişiklikler var; önce yardımcıya bunları "
                "commit ettirin (veya silin) ya da lane_merge'i commit_pending=true ile "
                f"çağırın: {', '.join(dirty)}"
            ),
        }

    rev_res = _git(project, "rev-list", "--count", f"HEAD..{record.branch}")
    if rev_res.returncode != 0:
        err = (rev_res.stderr or rev_res.stdout or "").strip()
        return {
            "result": "refused",
            "files": [],
            "message": f"Şerit dalındaki commit sayısı okunamadı: {err}",
        }
    try:
        ahead = int(rev_res.stdout.strip())
    except ValueError:
        return {
            "result": "refused",
            "files": [],
            "message": f"Şerit dalındaki commit sayısı okunamadı: {rev_res.stdout.strip()}",
        }
    if ahead == 0:
        if head_sha:
            head_ahead_res = _git(project, "rev-list", "--count", f"HEAD..{head_sha}")
            try:
                head_ahead = int(head_ahead_res.stdout.strip()) if head_ahead_res.returncode == 0 else 0
            except ValueError:
                head_ahead = 0
            if head_ahead > 0:
                return {
                    "result": "refused",
                    "files": [],
                    "message": (
                        f"Şeritteki HEAD '{record.branch}' dalında değil; yardımcıya değişiklikleri "
                        f"'{record.branch}' dalına commit ettirin (birleştirme yapılmadı)."
                    ),
                }
        cleanup_error = _try_remove_after_merge(project, record)
        if cleanup_error:
            return {
                "result": "empty",
                "files": [],
                "cleanup_error": cleanup_error,
                "message": (
                    f"'{record.name}' şeridinde birleştirilecek yeni commit yok; "
                    f"ancak şerit klasörü silinemedi: {cleanup_error}"
                ),
            }
        return {
            "result": "empty",
            "files": [],
            "message": f"'{record.name}' şeridinde birleştirilecek yeni commit yok; şerit ve dal silindi.",
        }

    _ensure_excluded(project)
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
        merge_args.extend(["merge", "--no-ff", "-m", f"Merge Unity lane {record.name}", record.branch])
        try:
            merge_res = _git(project, *merge_args, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            if _git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD") is not None:
                _git(project, "merge", "--abort")
            return {
                "result": "refused",
                "files": [],
                "message": f"Birleştirme {timeout_s} saniye içinde tamamlanamadı ve geri alındı.",
            }
    finally:
        if attr_path:
            try:
                os.unlink(attr_path)
            except OSError:
                pass

    if merge_res.returncode != 0:
        diff_res = _git(project, "diff", "--name-only", "--diff-filter=U")
        unmerged = [ln for ln in diff_res.stdout.splitlines() if ln.strip()] if diff_res.returncode == 0 else []
        if _git_out(project, "rev-parse", "-q", "--verify", "MERGE_HEAD") is not None:
            _git(project, "merge", "--abort")
        if unmerged:
            return {
                "result": "conflict",
                "files": unmerged,
                "message": (
                    f"Birleştirme çakışması nedeniyle işlem geri alındı (değişiklik yapılmadı): "
                    f"{', '.join(unmerged)}"
                ),
            }
        err = (merge_res.stderr or merge_res.stdout or "").strip()
        return {
            "result": "refused",
            "files": [],
            "message": f"Birleştirme reddedildi: {err}" if err else "Birleştirme reddedildi.",
        }

    files_res = _git(project, "diff", "--name-only", "HEAD^1", "HEAD")
    files = [ln for ln in files_res.stdout.splitlines() if ln.strip()] if files_res.returncode == 0 else []
    cleanup_error = _try_remove_after_merge(project, record)
    if cleanup_error:
        return {
            "result": "merged",
            "files": files,
            "cleanup_error": cleanup_error,
            "message": (
                f"'{record.name}' şeridi birleştirildi ({len(files)} dosya), "
                f"ancak şerit klasörü silinemedi: {cleanup_error}"
            ),
        }
    return {
        "result": "merged",
        "files": files,
        "message": f"'{record.name}' şeridi birleştirildi ve kaldırıldı ({len(files)} dosya).",
    }
