"""8080 portundaki bir sürecin GERÇEKTEN bizim MCP sunucumuz olduğunu doğrular.

Arıza (kod denetimi, 2026-07-27): hem backend açılışı (`main.py` lifespan) hem
`UnityMCPManager.stop_server` 8080'i LISTEN eden **her** PID'e SIGTERM /
`taskkill /T /F` gönderiyordu. Oradaki `-sTCP:LISTEN` filtresi yalnızca daha
eski bir hatayı ("Unity Editor client olarak bağlı, onu da öldürüyoruz")
kapatıyordu; asıl ölçütü karşılamıyordu. 8080 çok yaygın bir port — kullanıcının
alakasız bir dev server'ı orada duruyorsa uygulama açılışta onu sessizce
öldürüyordu.

Ölçüt: **yalnız kendi başlattığımız süreci öldür.** Kimliği doğrulanamayan süreç
öldürülmez, kullanıcıya anlaşılır bir hata verilir. Port çakışmasını çözememek,
başkasının işini haber vermeden öldürmekten daha iyidir.

Kimlik doğrulaması neden **komut satırı** üzerinden (üç aday tartıldı):

* **PID dosyası** NİYETİ kaydeder, KİMLİĞİ değil. Çöküşten sonra kalan bir kayıt
  PID geri dönüşümüyle yabancı bir sürece işaret edebilir; buna karşı sürecin
  başlangıç zamanını da karşılaştırmak gerekir — o da zaten aşağıdaki `ps` /
  CIM sorgusunun ta kendisi. Yani PID dosyası, bayatlayabilen fazladan bir disk
  durumu karşılığında ek hiçbir kanıt satın almıyor.
* **`/health` cevabı** bir PID'e BAĞLANAMIYOR: `lsof`'un bildirdiği PID ile
  health'e cevap veren sürecin aynı olduğunun garantisi yok (arada yarış var) ve
  o uç bilerek kimliksiz bırakıldı (toggle'ın canlılık kontrolü ona bağlı) —
  taklit etmek bedava. `is_running()` onu "port dolu ama MCP değil" ayrımı için
  kullanmaya devam ediyor; **öldürme kararı** için yetersiz.
* **Sürecin komut satırı** PID → kimlik bağını doğrudan kurar, yeni bağımlılık
  istemez (`psutil` bu ortamda kurulu değil) ve `ps`/`tasklist` bu kod tabanında
  zaten kullanılıyor (`is_unity_running`).

Canlı doğrulandı (2026-07-27, macOS, çalışan sunucuyla): 8080'i dinleyen süreç
``.../archive-v0/.../bin/mcp-for-unity --transport http --http-url
http://127.0.0.1:8080 --project-scoped-tools`` ve ata zinciri
``dinleyici → uv tool uvx --from .../unity-mcp/Server mcp-for-unity → backend``.
Yani dinleyen süreç bizim `Popen` çocuğumuz değil, **torunumuz**.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Mapping, Optional, Sequence, Set, Union
from urllib.parse import urlsplit
from urllib.request import url2pathname

from process_tree import creation_time as _windows_creation_time, note_kill, process_table

logger = logging.getLogger(__name__)

DEFAULT_MCP_PORT = 8080

SERVER_COMMAND_MARKER = "mcp-for-unity"

# Ata zinciri yürürken üst sınır: `ps` tutarsız bir ppid döndürürse (ya da bir
# döngü oluşursa) sonsuz döngüye girmeyelim.
_MAX_ANCESTRY_DEPTH = 16

_SUBPROCESS_TIMEOUT = 5


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: Optional[int]
    command: str


@dataclass
class PortCleanupResult:
    """`terminate_port_listeners` sonucu.

    `refused` boş değilse port hâlâ dolu ve çağıran kullanıcıya haber vermeli —
    sessizce devam etmek, düzeltilen arızanın kullanıcı gözündeki hâlini
    (açıklamasız port çakışması) geri getirir.
    """

    port: int
    killed: List[int] = field(default_factory=list)
    refused: List[int] = field(default_factory=list)

    @property
    def message(self) -> str:
        return port_busy_message(self.port, self.refused)


def port_busy_message(port: int, owners: Sequence[Union[int, ProcessInfo]]) -> str:
    """Kullanıcıya gösterilecek metin. Tek yerde: hem açılış logu, hem toggle
    hatası, hem stop_server uyarısı aynı cümleyi kullanmalı.

    `ProcessInfo` verilirse süreç ADI da yazılır. Sebebi ölçülmüş bir eksiklik:
    "PID 4321'i kapatın" bir kullanıcının uygulayabileceği talimat değil — hangi
    programı kapatacağını bilmiyor. Ad elde zaten vardı ve atılıyordu.
    """
    joined = ", ".join(_describe_owner(owner) for owner in owners)
    return (
        f"{port} portu bize ait olmayan bir süreç tarafından kullanılıyor "
        f"({joined}). O süreci kapatıp tekrar deneyin."
    )


def _describe_owner(owner: Union[int, ProcessInfo]) -> str:
    if not isinstance(owner, ProcessInfo):
        return f"PID {owner}"
    name = _executable_name(owner.command)
    return f"{name} · PID {owner.pid}" if name else f"PID {owner.pid}"


def _executable_name(command: str) -> str:
    """Komut satırından YALNIZ çalıştırılabilir adı.

    Tam komut satırı BİLEREK gösterilmiyor: başka bir programın argv'si onun
    sırrını taşıyabilir (bu depo kendi tarafında argv'nin `ps` ile herkese
    görünür olduğunu zaten bir gerekçe olarak kullanıyor). Kullanıcının ihtiyacı
    olan tek şey hangi programı kapatacağı.
    """
    first = command.strip().split(" ", 1)[0] if command else ""
    return os.path.basename(first)[:60]


# ─── Süreç sorgulama ────────────────────────────────────────────────────────


def _run(cmd: Sequence[str]) -> Optional[str]:
    """Komutu çalıştırır; araç yoksa/patlarsa None döner.

    None ile boş çıktı ayrımı önemli: araç yoksa 'port boş' sonucuna varmak
    yanlış olurdu, o yüzden çağıranlar None'ı 'bilinmiyor' olarak ele alıyor.
    """
    try:
        result = subprocess.run(
            list(cmd), capture_output=True, text=True, timeout=_SUBPROCESS_TIMEOUT
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug(f"[PortGuard] {cmd[0]} çalıştırılamadı: {e}")
        return None
    return result.stdout or ""


def list_listening_pids(port: int = DEFAULT_MCP_PORT) -> List[int]:
    """Porta LISTEN durumunda oturan PID'ler.

    LISTEN filtresi korunuyor: Unity Editor sunucuya CLIENT olarak bağlanıyor ve
    filtresiz sorgu onun PID'sini de listeliyor — onu öldürmek tüm Unity'yi
    kapatıyordu.
    """
    if sys.platform == "win32":
        out = _run(["netstat", "-ano", "-p", "TCP"])
        if out is None:
            return []
        pids: List[int] = []
        for line in out.splitlines():
            parts = line.split()
            # netstat sütunları: proto, local, foreign, state, pid
            if len(parts) < 5 or parts[3] != "LISTENING":
                continue
            # ":8080" ile bitme kontrolü ikinci noktayı da içeriyor; ":18080"
            # yanlışlıkla eşleşmesin diye ayıraç dahil karşılaştırılıyor.
            if not parts[1].endswith(f":{port}"):
                continue
            try:
                pid = int(parts[4])
            except ValueError:
                continue
            if pid not in pids:
                pids.append(pid)
        return pids

    out = _run(["lsof", "-ti", f":{port}", "-sTCP:LISTEN"])
    if out is None:
        return []
    pids = []
    for token in out.split():
        try:
            pid = int(token)
        except ValueError:
            continue
        if pid not in pids:
            pids.append(pid)
    return pids


def query_process(pid: int) -> Optional[ProcessInfo]:
    """PID'in ebeveyni ve komut satırı; süreç yoksa/sorgulanamazsa None."""
    if sys.platform == "win32":
        # `wmic` Windows 11 24H2'de kaldırıldı, o yüzden CIM kullanılıyor.
        # DİKKAT: bu dal macOS'ta doğrulanamadı (bkz. modül raporu).
        out = _run([
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            "$p = Get-CimInstance Win32_Process -Filter \"ProcessId=%d\"; "
            "if ($p) { \"$($p.ParentProcessId)`t$($p.CommandLine)\" }" % pid,
        ])
        if not out or not out.strip():
            return None
        head, _, command = out.strip().partition("\t")
        try:
            ppid: Optional[int] = int(head.strip())
        except ValueError:
            ppid = None
        return ProcessInfo(pid=pid, ppid=ppid, command=command.strip())

    out = _run(["ps", "-o", "ppid=,command=", "-p", str(pid)])
    if not out or not out.strip():
        return None
    head, _, command = out.strip().partition(" ")
    try:
        ppid = int(head.strip())
    except ValueError:
        ppid = None
    return ProcessInfo(pid=pid, ppid=ppid, command=command.strip())


def _installation_server_dirs() -> list[Path]:
    from .unity_mcp_manager import _app_data_dir, unity_mcp_manager

    directories = [Path(unity_mcp_manager.server_dir)]
    if getattr(sys, "frozen", False):
        directories.append(Path(_app_data_dir()) / "unity-mcp" / "Server")
    return directories


def _server_command(info: ProcessInfo, port: int) -> bool:
    """Recognize this installation's uvx invocation or its installed entry point."""
    try:
        args = [arg.strip('"') for arg in shlex.split(info.command, posix=sys.platform != "win32")]
    except ValueError:
        return False
    if args[-5:] != ["--transport", "http", "--http-url", f"http://127.0.0.1:{port}", "--project-scoped-tools"]:
        return False
    launcher = args[:-5]
    if not launcher:
        return False
    dirs = {os.path.normcase(os.path.realpath(path)) for path in _installation_server_dirs()}
    if (len(launcher) >= 4 and launcher[-3] == "--from" and launcher[-1] == SERVER_COMMAND_MARKER
            and Path(launcher[-2]).is_absolute()
            and Path(launcher[0]).stem.lower() in ("uv", "uvx")):
        return os.path.normcase(os.path.realpath(launcher[-2])) in dirs

    entry = Path(launcher[-1])
    if (not entry.is_absolute() or entry.stem.lower() != SERVER_COMMAND_MARKER
            or entry.parent.name.lower() not in ("bin", "scripts")):
        return False
    # uvx launches the entry point from its cache. The wheel's direct origin
    # identifies the local Server source even after the wrapper has exited.
    environment = entry.parent.parent
    if sys.platform == "win32":
        packages = (environment / "Lib" / "site-packages").glob("mcpforunityserver-*.dist-info")
    else:
        packages = (environment / "lib").glob("python*/site-packages/mcpforunityserver-*.dist-info")
    for package in packages:
        try:
            origin = urlsplit(json.loads((package / "direct_url.json").read_text(encoding="utf-8"))["url"])
            if origin.scheme == "file" and not origin.netloc:
                if os.path.normcase(os.path.realpath(url2pathname(origin.path))) in dirs:
                    return True
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return False


def process_creation_time(pid: int) -> Optional[int]:
    """Get a comparable creation stamp with subsecond resolution."""
    if type(pid) is not int or pid <= 0:
        return None
    if sys.platform == "win32":
        return _windows_creation_time(pid)
    try:
        if sys.platform == "darwin":
            import ctypes

            class ProcBSDInfo(ctypes.Structure):
                # Darwin's proc_bsdinfo: the creation timeval follows its fixed-size metadata.
                _fields_ = [("ids", ctypes.c_uint32 * 12), ("names", ctypes.c_char * 48),
                            ("job", ctypes.c_uint32 * 6), ("seconds", ctypes.c_uint64),
                            ("microseconds", ctypes.c_uint64)]

            query = ctypes.CDLL("/usr/lib/libSystem.B.dylib").proc_pidinfo
            query.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
            query.restype = ctypes.c_int
            info = ProcBSDInfo()
            size = ctypes.sizeof(info)
            if query(pid, 3, 0, ctypes.byref(info), size) == size:  # PROC_PIDTBSDINFO
                return info.seconds * 1_000_000 + info.microseconds
        elif sys.platform.startswith("linux"):
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            return int(stat.rsplit(")", 1)[1].split()[19])  # starttime, field 22
    except (OSError, AttributeError, IndexError, ValueError):
        pass
    return None


def verified_descendants(root_pid: int, root_created: int) -> Optional[dict[int, int]]:
    """Snapshot timed parent edges. None means the root or part of the tree is unknown."""
    if process_creation_time(root_pid) != root_created:
        return None
    try:
        parents = process_table()
        if not parents:
            return None
        by_parent: dict[int, list[int]] = {}
        for pid, parent in parents.items():
            by_parent.setdefault(parent, []).append(pid)

        stamps: dict[int, Optional[int]] = {root_pid: root_created}
        frontier = [(root_pid, root_created)]
        while frontier:
            parent, parent_created = frontier.pop()
            for pid in by_parent.get(parent, []):
                if pid in stamps or pid == os.getpid() or pid <= 1:
                    continue
                created = process_creation_time(pid)
                if created is None or created >= parent_created:
                    stamps[pid] = created
                    if created is not None:
                        frontier.append((pid, created))

        # Recheck each retained edge and stamp. A vanished child cannot authorize
        # kills further down its branch. A living child with unknown identity is ambiguous.
        confirmed = process_table() if len(stamps) > 1 else parents
        if not confirmed or process_creation_time(root_pid) != root_created:
            return None
        verified = {root_pid: root_created}
        for pid, stamp in stamps.items():
            if pid == root_pid or pid not in confirmed or parents[pid] not in verified:
                continue
            if confirmed[pid] != parents[pid] or stamp is None:
                return None
            current = process_creation_time(pid)
            if current is None:
                latest = process_table()
                if latest and pid not in latest:
                    continue
            if current != stamp:
                return None
            verified[pid] = stamp
        del verified[root_pid]
        return verified
    except (OSError, subprocess.SubprocessError):
        return None


def is_descendant_of(pid: int, ancestor_pid: int) -> bool:
    """`pid`, `ancestor_pid`'in süreç ağacında mı?

    Neden gerekli: asıl dinleyici bizim `Popen` çocuğumuz (uvx) değil, onun
    çocuğu. Yani "PID eşit mi" kontrolü hiçbir zaman tutmuyor.
    """
    current = pid
    for _ in range(_MAX_ANCESTRY_DEPTH):
        info = query_process(current)
        if info is None or info.ppid is None or info.ppid <= 1:
            return False
        if info.ppid == ancestor_pid:
            return True
        current = info.ppid
    return False


def collect_owned_listeners(
    port: int = DEFAULT_MCP_PORT, ancestor_pid: Optional[int] = None, *, pids: Optional[list[int]] = None
) -> Set[int]:
    """Report backend descendants for the read-only start preflight."""
    ancestor = os.getpid() if ancestor_pid is None else ancestor_pid
    listeners = list_listening_pids(port) if pids is None else pids
    return {pid for pid in listeners if is_descendant_of(pid, ancestor)}


def _terminate(pid: int, expected_created: int) -> bool:
    """Signal a single process after checking the identity of the kill target."""
    if pid <= 1 or pid == os.getpid():
        return False
    note_kill("mcp_port_guard._terminate", [pid])
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1001, False, pid)  # QUERY_LIMITED_INFORMATION | TERMINATE
        if not handle:
            return False
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
                return False
            created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            return created == expected_created and bool(kernel.TerminateProcess(handle, 1))
        finally:
            kernel.CloseHandle(handle)

    if process_creation_time(pid) != expected_created:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as error:
        logger.debug("[PortGuard] Could not terminate PID %s: %s", pid, error)
        return False
    return True


def terminate_port_listeners(
    port: int = DEFAULT_MCP_PORT,
    owned_pids: Optional[Mapping[int, int]] = None,
) -> PortCleanupResult:
    """Stop verified listeners using their original PID and creation stamp."""
    result = PortCleanupResult(port=port)
    for pid in list_listening_pids(port):
        if pid <= 1 or pid == os.getpid():
            continue
        created = process_creation_time(pid)
        if created is not None:
            if owned_pids is not None and pid in owned_pids:
                owned = owned_pids[pid] == created
            else:
                info = query_process(pid)
                owned = info is not None and _server_command(info, port)
            if owned and _terminate(pid, created):
                result.killed.append(pid)
                continue
        result.refused.append(pid)
        logger.warning("[PortGuard] Could not verify or stop PID %s on port %s.", pid, port)
    return result


def foreign_port_owner_infos(port: int = DEFAULT_MCP_PORT) -> List[ProcessInfo]:
    """Report listeners the start preflight cannot identify as this server."""
    self_pid = os.getpid()
    infos: List[ProcessInfo] = []
    listeners = list_listening_pids(port)
    related = collect_owned_listeners(port, pids=listeners)
    for pid in listeners:
        if pid == self_pid or pid in related:
            continue
        info = query_process(pid)
        if info is not None and _server_command(info, port):
            continue
        infos.append(info if info is not None else ProcessInfo(pid=pid, ppid=None, command=""))
    return infos


def foreign_port_owners(port: int = DEFAULT_MCP_PORT) -> List[int]:
    """Portu tutan ve bize ait OLMAYAN PID'ler (hiçbir şey öldürmez).

    `start_server` bunu ön kontrol olarak kullanıyor: aksi halde uvx bind
    edemeyip sessizce ölüyor, toggle sonsuza kadar sarıda kalıyor ve kullanıcı
    sebebi hiçbir yerde göremiyor.
    """
    return [info.pid for info in foreign_port_owner_infos(port)]
