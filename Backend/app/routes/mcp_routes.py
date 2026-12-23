import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from hashlib import sha1

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException
from pydantic import BaseModel, Field
from typing import Optional
from unity_ai_mcp.unity_mcp_manager import _PACKAGE_DIR, focus_editor, unity_mcp_disabled, unity_mcp_manager
from unity_ai_mcp import unity_project_presence
from auth_utils import _check_token
from spawn_env import build_spawn_env
from routes.workspace_routes import require_saved_workspace_when_remote

router = APIRouter(prefix="/mcp", tags=["mcp"])
logger = logging.getLogger(__name__)

_AUTO_RESUME_SETTING = "unity.auto_resume"
_REMEMBERED_WORKSPACES_SETTING = "unity.remembered_workspaces"
_MAX_REMEMBERED_WORKSPACES = 200
_settings_store = None


def _workspace_key(workspace: str) -> str:
    return os.path.normcase(os.path.realpath(workspace))


def _remembered_workspaces() -> list[str]:
    if _settings_store is None:
        return []
    try:
        value = json.loads(_settings_store.get_setting(_REMEMBERED_WORKSPACES_SETTING) or "[]")
    except ValueError:
        return []
    return [path for path in value if isinstance(path, str)] if isinstance(value, list) else []


def _remember_unity_intent(workspace: Optional[str], enabled: bool) -> None:
    if not workspace or _settings_store is None or unity_mcp_disabled():
        return
    key = _workspace_key(workspace)
    try:
        previous = _remembered_workspaces()
        updated = [path for path in previous if path != key]
        if enabled:
            updated.insert(0, key)
        updated = updated[:_MAX_REMEMBERED_WORKSPACES]
        if updated != previous:
            _settings_store.set_setting(_REMEMBERED_WORKSPACES_SETTING, json.dumps(updated))
    except Exception:
        logger.exception("Could not save Unity connection intent")


def _desktop_only() -> None:
    from remote.ui_dispatch import REMOTE_DEVICE

    if REMOTE_DEVICE.get() is not None:
        raise HTTPException(status_code=403, detail="remote_forbidden")


# ── A project's editor that is still opening ────────────────────────────────
# Unity writes Library/EditorInstance.json only once the project is open; the
# first open of a project took ~8 min (Mac, 12 Nov 2026), and in that window
# `editor_pid` says "not open" although our editor is on its way. The editor
# process already carries `-projectPath <project>`, so the process table tells
# the two apart. Reading it costs 0.5-1 s on Windows (PowerShell) and can hang,
# so status polls use a background cache. The launch decision waits for a fresh
# scan after the package copy. The status poll asks every 8 s; the cache lives 15 s.
_PROCESS_TABLE_TTL = 15.0
_SCAN_TIMEOUT = 5.0
_STALE_AFTER = 3 * _PROCESS_TABLE_TTL  # a cache nobody refreshed this long says nothing any more
_process_table: Optional[tuple] = None  # (monotonic time, [(command line, monotonic start or None)])
_scan_lock = threading.Lock()
_scan_failure_logged = False
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _etime_seconds(value: str) -> Optional[int]:
    """`ps` elapsed time ([[dd-]hh:]mm:ss) in seconds."""
    match = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", value.strip())
    if match is None:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def _query(args: list, deadline: float):
    return subprocess.run(args, creationflags=_CREATE_NO_WINDOW, env=build_spawn_env(), check=True,
                          capture_output=True, text=True, timeout=max(0.5, deadline - time.monotonic()))


def _read_unity_editors(deadline: Optional[float] = None) -> list:
    """(command line, seconds since start or None) of every running Unity editor."""
    if deadline is None:
        deadline = time.monotonic() + _SCAN_TIMEOUT
    if sys.platform == "win32":
        listed = _query(["tasklist", "/FI", "IMAGENAME eq Unity.exe", "/FO", "CSV", "/NH"], deadline)
        if "unity.exe" not in (listed.stdout or "").lower():
            return []  # the cheap check first: no editor, no PowerShell
        script = ("Get-CimInstance Win32_Process -Filter \"Name='Unity.exe'\" | ForEach-Object { "
                  "\"$([int]((Get-Date) - $_.CreationDate).TotalSeconds)`t$($_.CommandLine)\" }")
        out = _query(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], deadline)
        rows = []
        for line in (out.stdout or "").splitlines():
            head, _, command = line.partition("\t")
            rows.append((command.strip(), int(head) if head.strip().isdigit() else None))
        # tasklist saw Unity, but CIM can omit its details. Require a fresh
        # measurement or the user's own launch decision.
        return rows or [("", None)]
    # One `ps` for every process: the full command line comes with the table, so the
    # count does not grow with the editor's import workers.
    out = _query(["ps", "-axo", "pid=,etime=,command="], deadline)
    rows = []
    for line in (out.stdout or "").splitlines():
        match = re.match(r"^\s*\d+\s+(\S+)\s+((.*?/(?:Unity\.app/Contents/MacOS|Editor)/Unity)(?:\s.*)?)$", line)
        if match is not None and unity_project_presence._is_unity_editor_executable(match.group(3)):
            rows.append((match.group(2).strip(), _etime_seconds(match.group(1))))
    return rows


def refresh_process_table(*, fresh: bool = False) -> None:
    """Refresh the cache, waiting for an in-flight scan when deciding whether to launch."""
    global _process_table, _scan_failure_logged
    if not _scan_lock.acquire(blocking=fresh):
        return
    try:
        try:
            measured = _read_unity_editors()
            now = time.monotonic()
            rows = [(command, None if age is None else now - age) for command, age in measured]
            _scan_failure_logged = False
        except Exception as exc:
            rows = None
            if not _scan_failure_logged:
                _scan_failure_logged = True
                logger.warning("Unity editor scan failed: %s", exc)
        _process_table = (time.monotonic(), rows)
    finally:
        _scan_lock.release()


def _start_scan() -> None:
    if not _scan_lock.locked():
        threading.Thread(target=refresh_process_table, name="unity-editor-scan", daemon=True).start()


def _unity_editors(*, fresh: bool = False) -> Optional[list]:
    """Return editor commands and elapsed times, or None while presence is unknown."""
    if fresh:
        refresh_process_table(fresh=True)
        table = _process_table
    else:
        table = _process_table
        if table is None or time.monotonic() - table[0] >= _PROCESS_TABLE_TTL:
            _start_scan()
            table = _process_table
    now = time.monotonic()
    if table is None or table[1] is None or now - table[0] >= _STALE_AFTER:
        return None
    return [(command, None if start is None else max(0, int(now - start))) for command, start in table[1]]


def _project_paths(command: str) -> list:
    # Unity Hub quotes the path on Windows (`-projectpath "C:\...\My Game"`); unquoted ones,
    # spaces included, are resolved the way unity_project_presence resolves them.
    quoted = re.search(r'(?<!\S)-projectPath\s+"([^"]+)"', command, re.IGNORECASE)
    return [quoted.group(1)] if quoted else unity_project_presence._project_candidates(command)


def _editor_projects(workspace_path, rows) -> tuple[Optional[dict], list[str], bool]:
    opening = None
    others = set()
    known = rows is not None
    for command, seconds in rows or ():
        if unity_project_presence._is_import_worker(command):
            continue
        paths = _project_paths(command)
        if len(paths) != 1:
            known = False
        elif unity_project_presence._same_dir(paths[0], workspace_path):
            opening = {"seconds": seconds}
        else:
            others.add(os.path.basename(os.path.normpath(paths[0])))
    return opening, sorted(others), known


def editor_loading(workspace_path) -> Optional[dict]:
    """Return elapsed time when this project's editor is still opening."""
    return _editor_projects(workspace_path, _unity_editors())[0]


def other_open_projects(workspace_path) -> list:
    return _editor_projects(workspace_path, _unity_editors())[1]


def project_facts(workspace_path) -> dict:
    """What the connection card needs to know about the project folder itself; plain file checks."""
    def has(*parts):
        return os.path.isdir(os.path.join(workspace_path, *parts))
    return {
        "unity_project": has("Assets") and has("ProjectSettings"),
        "package_present": has(*_PACKAGE_DIR),
        "opened_before": has("Library"),
    }


def editor_state(workspace_path) -> dict:
    """Measure before offering a launch, independently of the status poll cache."""
    loading, others, known = _editor_projects(workspace_path, _unity_editors(fresh=True))
    if unity_project_presence.editor_pid(workspace_path) is not None:
        state = "open"
    elif loading is not None:
        state = "opening"
    else:
        state = "closed" if known else "unknown"
    return {"editor": state, "other_projects": others}


def project_mismatch_detail(workspace_path) -> Optional[str]:
    """unity_project_presence.mcp_mismatch_detail, saying "still opening" while this project's editor loads."""
    detail = unity_project_presence.mcp_mismatch_detail(workspace_path)
    if detail is None or editor_loading(workspace_path) is None:
        return detail
    name = os.path.basename(os.path.normpath(workspace_path))
    return f"Unity bu projeyi hâlâ açıyor: {name}. Açılması bitince tekrar dene."


# uvx downloads the server's dependencies on a computer's first start, which can outlast a minute.
_SERVER_READY_TIMEOUT_S = 600


class MCPFocusRequest(BaseModel):
    workspace_path: str


class MCPAutoResumeSetting(BaseModel):
    enabled: bool


@router.get("/unity/auto-resume-setting")
async def get_unity_auto_resume_setting(x_session_token: str = Header(alias="X-Session-Token", default="")):
    _check_token(x_session_token)
    _desktop_only()
    return {"enabled": _auto_resume_enabled()}


def _auto_resume_enabled() -> bool:
    return _settings_store is not None and _settings_store.get_setting(_AUTO_RESUME_SETTING) != "0"


@router.put("/unity/auto-resume-setting")
async def set_unity_auto_resume_setting(
    request: MCPAutoResumeSetting, x_session_token: str = Header(alias="X-Session-Token", default="")
):
    _check_token(x_session_token)
    _desktop_only()
    async with unity_mcp_manager.mcp_lock:
        _settings_store.set_setting(_AUTO_RESUME_SETTING, "1" if request.enabled else "0")
    return {"enabled": request.enabled}


class MCPAutoResumeRequest(BaseModel):
    workspace_path: str
    language: Optional[str] = None


@router.post("/unity/auto-resume")
async def auto_resume_unity(
    request: MCPAutoResumeRequest, background_tasks: BackgroundTasks,
    x_session_token: str = Header(alias="X-Session-Token", default=""),
):
    _check_token(x_session_token)
    _desktop_only()
    if unity_mcp_disabled() or not request.workspace_path:
        return {"status": "skipped"}
    manager = unity_mcp_manager
    workspace = request.workspace_path
    key = _workspace_key(workspace)

    def eligible():
        if not _auto_resume_enabled() or key not in _remembered_workspaces():
            return False
        selected = _settings_store.get_last_workspace(1)
        return bool(selected and _workspace_key(selected) == key and not manager.enabled and not manager.is_running())

    async with manager.mcp_lock:
        if key in manager.auto_resume_attempts or not eligible():
            return {"status": "skipped"}
        manager.auto_resume_attempts.add(key)
        generation = manager.generation

    current_package = await asyncio.to_thread(manager.package_is_current, workspace)
    async with manager.mcp_lock:
        if not current_package or generation != manager.generation or not eligible():
            return {"status": "skipped"}
        if not manager.start_server(reason="auto_resume"):
            return {"status": "skipped"}
        manager.reset_supervision()
        if request.language in ("tr", "en"):
            manager.language = request.language
        manager.enabled = True
        manager.generation += 1
        manager.auto_resume_generation = manager.generation
        manager.active_workspace = workspace
        _remember_unity_intent(workspace, True)
        background_tasks.add_task(
            _schedule_readiness, manager, workspace, generation=manager.generation,
            timeout=_SERVER_READY_TIMEOUT_S, bring_forward=False,
        )
        return {"status": "started", "generation": manager.generation}


class MCPToggleRequest(BaseModel):
    enabled: bool
    workspace_path: Optional[str] = None
    language: Optional[str] = None
    # The caller opens the editor itself (or asks the user to): the package and the server are made
    # ready first, so Unity finds both on its first load and links up without a second press.
    wait_for_editor: bool = False
    press_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    generation: Optional[int] = None
    # Leaving a workspace cancels its in-flight press but keeps the user's saved preference.
    preserve_memory: bool = False


@router.post("/unity/toggle")
async def toggle_unity_mcp(req: MCPToggleRequest, background_tasks: BackgroundTasks, x_session_token: str = Header(alias="X-Session-Token", default=""),
                           x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
    """
    Unity MCP sunucusunu başlatır veya durdurur.
    Toggle ON için Unity Editor'ün açık olması ZORUNLUDUR (`wait_for_editor` hariç).
    """
    _check_token(x_session_token)
    if req.workspace_path:
        require_saved_workspace_when_remote(req.workspace_path, x_session_token)
    language = req.language or x_ui_lang
    if req.enabled and req.wait_for_editor and req.workspace_path:
        return await _prepare_press(req.workspace_path, background_tasks, language, req.press_id)

    async with unity_mcp_manager.mcp_lock:
        if not req.enabled and (req.press_id is not None or req.generation is not None):
            return await _stop_press(req)
        unity_mcp_manager.reset_supervision()
        if req.enabled:
            result = await start_mcp_for(req.workspace_path, background_tasks, language)
            active = unity_mcp_manager.active_workspace
            if req.workspace_path and active and unity_project_presence._same_dir(active, req.workspace_path):
                _remember_unity_intent(req.workspace_path, True)
            return result
        if not req.preserve_memory:
            _remember_unity_intent(req.workspace_path, False)
        return stop_mcp(req.workspace_path)


_readiness_tasks: set[asyncio.Task] = set()


async def _schedule_readiness(manager, workspace_path, **options):
    # The server's startup budget belongs to its generation, not to the
    # shorter ASGI lifetime of the phone's completed reply.
    task = asyncio.create_task(manager.write_autoconnect_when_ready(workspace_path, **options))
    _readiness_tasks.add(task)
    task.add_done_callback(_readiness_done)


def _readiness_done(task):
    _readiness_tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("Unity auto-connect preparation failed", exc_info=task.exception())


# A cancel can reach the backend before the press. Retain recent IDs so an
# out-of-order start still sees the user's latest intent.
_cancelled_presses = OrderedDict()
_install_lock = asyncio.Lock()


async def _resume_workspace(manager):
    workspace = manager.active_workspace
    if manager.enabled and workspace and project_facts(workspace)["package_present"]:
        # A refused request has no response background jobs to run this.
        await _schedule_readiness(manager, workspace, generation=manager.generation,
                                  timeout=_SERVER_READY_TIMEOUT_S, bring_forward=False)


async def _stop_press(req):
    manager = unity_mcp_manager
    if req.press_id is not None:
        key = (req.workspace_path, req.press_id)
        # An explicit cancel can also be followed by a stale cleanup for the same press.
        _cancelled_presses[key] = _cancelled_presses.get(key, False) or not req.preserve_memory
        if len(_cancelled_presses) > 1024:
            _cancelled_presses.popitem(last=False)
        if manager.active_press != req.press_id:
            return {"status": "ignored"}
    generation = manager.active_press_generation if req.press_id is not None else manager.generation
    active = manager.active_workspace
    same_workspace = active == req.workspace_path or (
        req.press_id is None and active and req.workspace_path
        and unity_project_presence._same_dir(active, req.workspace_path)
    )
    if (req.generation is not None and generation != req.generation) or not same_workspace:
        return {"status": "ignored"}
    if not req.preserve_memory:
        _remember_unity_intent(req.workspace_path, False)
    if req.press_id is not None and manager.press_owner != req.press_id:
        manager.enabled, manager.active_workspace = manager.press_origin
        manager.generation += 1
        manager.active_press = None
        manager.active_press_generation = None
        manager.press_origin = None
        if req.workspace_path in manager._autoconnect_workspaces and (
            manager.active_workspace is None
            or not unity_project_presence._same_dir(req.workspace_path, manager.active_workspace)
        ):
            manager.reset_autoconnect_off(req.workspace_path)
        await _resume_workspace(manager)
        return {"status": "cancelled"}
    manager.reset_supervision()
    return stop_mcp(req.workspace_path)


def _refused(status_code, reason_code):
    return HTTPException(status_code=status_code, detail={"reason_code": reason_code})


async def _prepare_press(workspace_path, background_tasks, language, press_id):
    manager = unity_mcp_manager
    if unity_mcp_disabled():
        raise _refused(409, "disabled")
    if not project_facts(workspace_path)["unity_project"]:
        raise _refused(409, "not_project")

    async with manager.mcp_lock:
        key = (workspace_path, press_id)
        if key in _cancelled_presses:
            if _cancelled_presses[key] and (
                not manager.active_workspace
                or not unity_project_presence._same_dir(manager.active_workspace, workspace_path)
            ):
                _remember_unity_intent(workspace_path, False)
            return {"status": "cancelled"}
        manager.reset_supervision()
        if language in ("tr", "en"):
            manager.language = language
        was_enabled = manager.enabled
        previous = (was_enabled, manager.active_workspace, manager.active_press,
                    manager.press_owner, manager.active_press_generation, manager.press_origin)
        started = not manager.is_running()
        if started and not manager.start_server(reason="toggle_on"):
            raise _refused(500, "server_start_failed")
        owns_server = manager.press_owner is not None or (started and not manager.enabled)
        if manager.press_origin is None:
            manager.press_origin = (manager.enabled, manager.active_workspace)
        manager.enabled = True
        manager.generation += 1
        generation = manager.generation
        manager.active_workspace = workspace_path
        manager.active_press = press_id
        manager.active_press_generation = generation
        manager.press_owner = press_id if owns_server else None

    # Copy operations are serialized, but do not hold the switch lock: a stop
    # or a new workspace can supersede this preparation while the disk is busy.
    async with _install_lock:
        if generation != manager.generation:
            return {"status": "cancelled"}
        had_package = project_facts(workspace_path)["package_present"]
        installed = await asyncio.to_thread(manager.install_package, workspace_path, write_autoconnect=False)
        package_added = not had_package and project_facts(workspace_path)["package_present"]
    if generation != manager.generation:
        return {"status": "cancelled"}
    if not installed:
        async with manager.mcp_lock:
            if generation != manager.generation:
                return {"status": "cancelled"}
            if started and not was_enabled:
                stop_mcp()
            else:
                # Restore the earlier press token. The status/readiness epoch must keep
                # moving forward so work superseded by either press cannot become current.
                (manager.enabled, manager.active_workspace, manager.active_press,
                 manager.press_owner, manager.active_press_generation, manager.press_origin) = previous
                manager.generation += 1
                await _resume_workspace(manager)
        raise _refused(409, "package_install_failed")

    facts = await asyncio.to_thread(editor_state, workspace_path)
    if generation != manager.generation:
        return {"status": "cancelled"}
    background_tasks.add_task(_schedule_readiness, manager, workspace_path, generation=generation,
                              timeout=_SERVER_READY_TIMEOUT_S, bring_forward=facts["editor"] == "open",
                              scoped_focus=True)
    _remember_unity_intent(workspace_path, True)
    return {"status": "started" if started else "already_running", "generation": generation,
            "server_started": started, "port": manager.mcp_port, "package_installed": installed,
            "package_added": package_added, **facts}


async def start_mcp_for(workspace_path, background_tasks, language=None):
    if unity_mcp_disabled():
        # start_server refuses under the switch with no last_error, which surfaced as a bare 500.
        raise HTTPException(status_code=409,
                            detail="Unity MCP is disabled for this backend (GAMACHINE_NO_UNITY_MCP).")
    if language in ("tr", "en"):
        unity_mcp_manager.language = language
    # Unity açık değilse hemen hata dön
    if not unity_mcp_manager.is_unity_running():
        raise HTTPException(
            status_code=409,
            detail="Unity Editor açık değil. Lütfen önce Unity'yi açın."
        )

    if workspace_path:
        detail = await asyncio.to_thread(project_mismatch_detail, workspace_path)
        if detail is not None:
            raise HTTPException(status_code=409, detail=detail)

    if unity_mcp_manager.is_running():
        status = await unity_mcp_manager.get_status()
        return {"status": "already_running", **status}

    success = unity_mcp_manager.start_server(reason="toggle_on")
    if not success:
        # Sebebi olduğu gibi geçir: en sık vaka 8080'in başka bir süreçte
        # olması ve o süreci öldürmek artık seçenek değil, dolayısıyla
        # kullanıcının ne yapacağını bilmesi tek çıkış yolu.
        raise HTTPException(
            # Durum kodu bilerek 500'de bırakıldı: 409 bu uçta zaten "Unity
            # açık değil" anlamına geliyor ve frontend onu ayrı ele alıyor.
            status_code=500,
            detail=unity_mcp_manager.last_error or "Unity MCP sunucusu başlatılamadı."
        )

    unity_mcp_manager.enabled = True
    unity_mcp_manager.generation += 1
    generation = unity_mcp_manager.generation
    unity_mcp_manager.active_workspace = workspace_path
    unity_mcp_manager.active_press = None
    unity_mcp_manager.press_owner = None
    unity_mcp_manager.active_press_generation = None
    unity_mcp_manager.press_origin = None
    package_installed = False
    if workspace_path:
        # Copy the package now, but turn autoconnect on only once the server is ready.
        # Böylece Unity plugin bağlanmaya çalıştığında server zaten ayakta olur
        # ve Unity Console'da "Connection failed" hatası çıkmaz.
        # Off the event loop: the first copy took 2.8 s and an update 4.8 s (measured 2 Nov 2026).
        package_installed = await asyncio.to_thread(
            unity_mcp_manager.install_package, workspace_path, write_autoconnect=False)
        if not package_installed:
            # A refused install must be visible: stop the server again and say why.
            reason = unity_mcp_manager.last_install_error or "Gamachine could not install the Unity package."
            stop_mcp()
            raise HTTPException(status_code=409, detail=reason)
        # An editor that was not open yet loads the settings by itself; raising its window minutes
        # after the press would only take the user's focus away.
        background_tasks.add_task(unity_mcp_manager.write_autoconnect_when_ready,
                                  workspace_path, generation=generation)

    return {
        "status": "started",
        "port": unity_mcp_manager.mcp_port,
        "package_installed": package_installed,
    }


def stop_mcp(workspace_path=None):
    unity_mcp_manager.stop_server(reason="toggle_off")
    unity_mcp_manager.enabled = False
    unity_mcp_manager.generation += 1
    unity_mcp_manager.active_workspace = None
    unity_mcp_manager.active_press = None
    unity_mcp_manager.press_owner = None
    unity_mcp_manager.active_press_generation = None
    unity_mcp_manager.press_origin = None
    from tools.unity_mcp_tools import unload_unity_tools
    unload_unity_tools()
    # An isolated backend (GAMACHINE_NO_UNITY_MCP) must leave the project's autoconnect file alone.
    if workspace_path and not unity_mcp_disabled():
        unity_mcp_manager._write_autoconnect_settings(workspace_path, auto_start=False)
    return {"status": "stopped"}


@router.get("/unity/status")
async def get_unity_mcp_status(workspace: Optional[str] = None, x_session_token: str = Header(alias="X-Session-Token", default="")):
    """Unity MCP sunucusunun ve Unity Editor bağlantısının durumunu döner."""
    _check_token(x_session_token)
    if workspace:
        require_saved_workspace_when_remote(workspace, x_session_token)
    from tools.unity_mcp_tools import get_unity_tool_definitions, load_unity_tools_async
    generation = unity_mcp_manager.generation
    active = unity_mcp_manager.active_workspace
    status = dict(await unity_mcp_manager.get_status())
    facts = {}
    if workspace:
        facts.update(await asyncio.to_thread(project_facts, workspace))
        facts["editor_open"] = await asyncio.to_thread(unity_project_presence.editor_pid, workspace) is not None
        # An open editor answers the question; reading the process table costs a PowerShell call.
        loading, others, known = (None, [], True) if facts["editor_open"] else _editor_projects(workspace, _unity_editors())
        facts["editor_state_known"] = known or loading is not None
        if not facts["editor_open"] and others:
            facts["other_projects"] = others
        if not facts["editor_open"] and loading is not None:
            facts["editor_loading"] = True
            if loading["seconds"] is not None:
                facts["editor_loading_s"] = loading["seconds"]

    if generation != unity_mcp_manager.generation or active != unity_mcp_manager.active_workspace:
        return {"status": "unknown", "instances": [], "generation": None, **facts}

    status["generation"] = generation
    status.update(facts)
    if workspace:
        status["workspace_active"] = isinstance(active, str) and unity_project_presence._same_dir(active, workspace)
        if status["workspace_active"] and generation == unity_mcp_manager.auto_resume_generation:
            status["auto_resuming"] = True
        if not status["workspace_active"]:
            if status.get("reason_code") in ("bridge_compile_failed", "project_compile_failed"):
                status.pop("reason_code", None)
                status.pop("reason_lines", None)
            status.pop("dialog", None)
        if status["status"] == "connected":
            status["workspace_connected"] = _workspace_connected(workspace, status.get("instances"))

    if status["status"] == "connected" and not get_unity_tool_definitions():
        asyncio.create_task(load_unity_tools_async())
    return status


def _workspace_connected(workspace: str, instances) -> bool:
    # /api/instances includes Unity's identity for Application.dataPath. A
    # project name alone is shared by every checkout with the same basename.
    assets = os.path.join(os.path.abspath(workspace), "Assets").replace(os.sep, "/")
    identity = sha1(assets.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    for instance in instances if isinstance(instances, list) else ():
        if not isinstance(instance, dict):
            continue
        path = instance.get("project_path")
        if isinstance(path, str) and path:
            if unity_project_presence._same_dir(path, workspace):
                return True
        elif instance.get("hash") == identity:
            return True
    return False


@router.post("/unity/focus")
async def focus_unity_editor(req: MCPFocusRequest, x_session_token: str = Header(alias="X-Session-Token", default="")):
    """Raises the window of this project's editor; only the user's own button calls it."""
    _check_token(x_session_token)
    require_saved_workspace_when_remote(req.workspace_path, x_session_token)
    return {"focused": await asyncio.to_thread(focus_editor, req.workspace_path)}


@router.get("/unity/console")
async def get_unity_console(x_session_token: str = Header(alias="X-Session-Token", default="")):
    """Unity Editor Console loglarını döner (read_console MCP tool)."""
    _check_token(x_session_token)
    from tools.unity_mcp_tools import is_unity_tool, call_unity_tool
    if not is_unity_tool("read_console"):
        return {"logs": [], "connected": False}
    try:
        # Off the event loop and short: a UI poll must not hold the backend for
        # the agent-call budget.
        import asyncio
        result = await asyncio.to_thread(call_unity_tool, "read_console", {"count": 50}, 15.0)
        logs = result.get("logs") or result.get("result") or []
        return {"logs": logs, "connected": True}
    except Exception as e:
        return {"logs": [], "connected": False, "error": str(e)}


def create_mcp_router(settings_store):
    global _settings_store
    _settings_store = settings_store
    return router
