import os
import re
import sys
import shutil
import logging
import asyncio
import subprocess
import json
import process_tree
from contextvars import ContextVar
from typing import Dict, Any, Optional, List, AsyncGenerator

from providers.agy_model_ids import normalize_model
from .base import AIProvider, ThinkingResult, _strip_ansi
from .cli_tool_events import CLIToolEvents
from .text_blocks import block_break

logger = logging.getLogger(__name__)


class QueueReceipt:
    """One delivery attempt. A retry keeps queue_id but gets a new client_id."""

    def __init__(self, conversation_id, queue_id, client_id, publish):
        self.conversation_id = conversation_id
        self.queue_id = queue_id
        self.client_id = client_id
        self.publish = publish
        self.frame = None
        self.deferred = False
        self.carried = []

    @property
    def consumed(self):
        return self.frame is not None and self.frame["type"] == "queued_consumed"

    def settle(self, consumed: bool, stream=None):
        if self.frame is not None:
            return
        self.frame = {"type": "queued_consumed" if consumed else "queued_returned",
                      "queue_id": self.queue_id, "client_id": self.client_id}
        self.publish(self.conversation_id, self.frame)
        for item in self.carried:
            item.settle(consumed)
        if stream is not None:
            # AgentRunner pops type from session events.
            stream.put_nowait(dict(self.frame))


# Only the runner opening a queued turn owns this receipt. Concurrent turns
# (including those of the same conversation) cannot accept each other's input.
queued_turn: ContextVar[Optional[QueueReceipt]] = ContextVar("queued_turn", default=None)


def accept_queued_turn(conversation_id):
    receipt = queued_turn.get()
    if receipt is not None and receipt.conversation_id == conversation_id:
        receipt.settle(True)

# Windows: konsol subprocess'i (özellikle agy — her tur ephemeral spawn) açılınca kısa bir
# konsol penceresi yanıp söner. CREATE_NO_WINDOW ile gizlenir (non-Windows'ta 0 = etkisiz).
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ── Alt sürece geçen ortamın İZİN LİSTESİ ────────────────────────────────────
#
# Tanımların KENDİSİ `app/spawn_env.py`'de (taşındı 2026-07-29): bu filtreyi
# kullanan çağrı yerlerinin çoğu bir CLI sağlayıcısı değil (uvx torunu,
# config_routes, agent_runner, video_extract) ve bir dict filtresi için bu 1195
# satırlık modülü import etmek zorunda kalmaları altı ayrı fonksiyon-içi
# geç-import doğurmuştu. Gerekçenin tamamı spawn_env.py'nin başında.
#
# Aşağıdaki yeniden-dışavurum KASITLI ve kaldırılmayacak: `from
# providers.cli_base import build_spawn_env` yazan yedi çağrı yeri ve
# `tests/test_provider_env_allowlist.py` bu addan geçiyor.
from spawn_env import (  # noqa: F401  (yeniden dışa verim — bkz. yukarı)
    _BASE_ENV_ALLOWLIST,
    _PROVIDER_ENV_ALLOWLIST,
    _FAMILY_PREFIXES,
    env_family,
    build_spawn_env,
    conversation_env,
    read_only_env,
    script_tool_env,
)


def cli_job(process):
    """Pin even short-lived launchers' children to a Windows job."""
    transport = getattr(process, "_transport", None)
    if sys.platform == "win32" and hasattr(transport, "get_extra_info"):
        popen = transport.get_extra_info("subprocess")
        if popen is not None:
            return process_tree.new_job_object_for(popen)
    return None


class CliDescendants:
    """Remember descendants before the CLI exits. A later retry must never
    target an unrelated process that has been assigned the same PID."""

    def __init__(self):
        self.stamps = {}
        self.detached_root = None
        self.root_stamp = None
        self.job = None
        self.shell_work = False

    def sample_turn(self, pid):
        # Once the launcher exits the shells may be reparented. Keep the
        # last live observation, including across retries of job closure.
        busy = process_tree.has_running_shell_work(pid) is not False
        if self.capture(pid):
            self.shell_work = busy
        elif busy:
            self.shell_work = True

    def capture(self, pid, *, allow_partial=False):
        if not pid:
            return True
        try:
            parents = process_tree.process_table()
        except Exception:
            logger.warning("CLI process table unavailable", exc_info=True)
            return False
        if pid not in parents:
            return False
        root_stamp = process_tree.creation_time(pid)
        if root_stamp is None or (self.root_stamp is not None and root_stamp != self.root_stamp):
            return False
        self.root_stamp = root_stamp
        children = {}
        for child, parent in parents.items():
            children.setdefault(parent, []).append(child)
        pending = [(pid, root_stamp)]
        seen = {pid}
        complete = True
        while pending:
            parent, started = pending.pop()
            for child in children.get(parent, ()):
                if child in seen:
                    continue
                seen.add(child)
                stamp = process_tree.creation_time(child)
                if stamp is None:
                    # An unreadable parent cannot vouch for its subtree.
                    complete = False
                    continue
                # Windows retains stale parent IDs. Its numeric FILETIME
                # stamps are ordered, unlike the POSIX ps display strings.
                if isinstance(stamp, int) and isinstance(started, int) and stamp < started:
                    continue
                self.stamps[child] = stamp
                pending.append((child, stamp))
        return complete or allow_partial

    def _remaining(self):
        parents = process_tree.process_table()
        remaining = []
        for pid, stamp in list(self.stamps.items()):
            if parents and pid not in parents:
                del self.stamps[pid]
                continue
            current = process_tree.creation_time(pid)
            if current is None:
                continue  # unknown, neither safe to kill nor confirmed dead
            if current == stamp:
                remaining.append(pid)
            else:
                del self.stamps[pid]
        return remaining

    async def _finish(self):
        if self.shell_work:
            await asyncio.to_thread(self._remaining)
            if self.stamps:
                return False
        if self.job is not None:
            self.job.close()
            self.job = None
        if not self.stamps:
            return True
        remaining = await asyncio.to_thread(self._remaining)
        if remaining:
            await process_tree.kill_pids(remaining)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + process_tree.KILL_WAIT_S
        while self.stamps:
            await asyncio.to_thread(self._remaining)
            if not self.stamps or loop.time() >= deadline:
                break
            await asyncio.sleep(0.05)
        return not self.stamps

    async def confirm(self, cid):
        """A failed close remains visible to the next sweep and agent_close."""
        root = self.detached_root
        try:
            if self in UNREAPED.get(cid, ()) and root is not None and root.returncode is None:
                if (await asyncio.to_thread(process_tree.has_running_shell_work, root.pid) is False
                        and await asyncio.to_thread(self.capture, root.pid)):
                    root.kill()
                    await asyncio.wait_for(root.wait(), process_tree.KILL_WAIT_S)
                else:
                    return False
            exited = await self._finish() and (root is None or root.returncode is not None)
        except Exception:
            logger.exception("Could not verify CLI tree exit for chat %s", cid)
            exited = False
        if not exited:
            logger.warning("CLI tree exit unconfirmed for chat %s", cid)
            if cid is not None:
                UNREAPED.setdefault(cid, set()).add(self)
        elif cid in UNREAPED:
            UNREAPED[cid].discard(self)
            if not UNREAPED[cid]:
                del UNREAPED[cid]
        return exited


UNREAPED: Dict[int, set[CliDescendants]] = {}


def maskeli_cmd(cmd: list, prompt: str) -> str:
    """argv'yi log'a basılabilir hale getirir: prompt taşıyan her öğeyi maskeler.

    NEDEN VAR: `[CMD]` satırı prompt'un TAMAMINI basıyordu ve o satır uçucu
    değil — zincir 2026-08-01'de uçtan uca ölçüldü: backend stdout → Electron
    `console.log` → `fileLog` → `%TEMP%/gamachine.log` (appendFileSync,
    kalıcı). Yani kullanıcının sohbete yapıştırdığı her şey (kod, yol, sır)
    diskte birikiyordu. Şablon iki satır aşağıdaki `[ENV]`: değeri değil
    VARLIĞINI bas.

    ÖLÇÜT KİMLİK, pozisyon ya da uzunluk DEĞİL. Prompt sağlayıcıya göre farklı
    yerde duruyor (`-p`'den sonra, son pozisyonel, ya da bir hint'e yapışık),
    dolayısıyla "son argümanı maskele" kuralı yeni bir sağlayıcı eklendiğinde
    sessizce açılırdı. Uzunluk eşiği de aynı sınıf: eşik bir tahmindir.

    Kısa bir prompt bir bayrağın içinde geçerse o bayrak da maskelenir — bu yön
    bilinçli seçildi: fazla maskelemenin bedeli okunurluk, eksik maskelemenin
    bedeli kalıcı diske yazılmış kullanıcı içeriği.
    """
    if not prompt:
        # Boş prompt her metnin alt dizesi — maske her şeyi yerdi ve
        # maskelenecek kullanıcı içeriği de yok.
        return " ".join(str(p) for p in cmd)
    n = len(prompt)
    return " ".join(
        f"<prompt:{n} karakter>" if prompt in str(parca) else str(parca)
        for parca in cmd
    )


def _cli_value_to_text(value: Any) -> str:
    """CLI JSON event'lerindeki metin-benzeri değerleri güvenle string'e çevirir.

    OpenCode hata event'leri bazen ``{"name": ..., "data": {"message": ...}}``
    şeklinde yapılandırılmış nesne döndürür. Bu değer doğrudan ``str + dict`` ile
    biriktirilirse bridge çöker ve asıl hata görünmez.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        parts = [_cli_value_to_text(item).strip() for item in value]
        return "\n".join(part for part in parts if part)
    if isinstance(value, dict):
        # Önce kullanıcıya anlamlı mesaj taşıma ihtimali yüksek alanları ara.
        for key in ("message", "detail", "content", "text"):
            text = _cli_value_to_text(value.get(key)).strip()
            if text:
                name = _cli_value_to_text(value.get("name")).strip()
                return f"{name}: {text}" if name and name not in text else text
        for key in ("data", "error", "cause"):
            text = _cli_value_to_text(value.get(key)).strip()
            if text:
                name = _cli_value_to_text(value.get("name")).strip()
                return f"{name}: {text}" if name and name not in text else text
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


class BaseCLIProvider(AIProvider):
    """
    Claude Code, Codex ve agy CLI'larını UnityAI MCP Server üzerinden çalıştırır.
    """

    # The chat's language ("tr" or "en"); the runner sets it per turn.
    language = "en"

    # agy's spawn section (agy_session._start): the files every agy child
    # reads at start (.mcp.json, the agy MCP registration and trusted
    # workspaces, the gate state, .agents/hooks.json) are written and the
    # child created one spawn at a time. Not a turn lock: the model goes per
    # process via --model, and different chats' turns run at the same time.
    _AGY_LOCK = asyncio.Lock()
    # An agy turn is cut when the child is silent for _AGY_IDLE_LIMIT, and in
    # any case at _AGY_MAX_TOTAL. Measured 12 Nov 2026 (owner): both turns cut
    # at the old flat 1800 s were streaming steps the whole time (33 steps in
    # 32 min; 73 play steps of a finished job cut mid `git commit`), so a flat
    # 30 minutes stopped legitimate Unity play-to-end work. Silence is what a
    # hang looks like. The longest single silent tool wait the Unity MCP
    # allows is manage_build's 1800 s clamp (manage_build.py _wait_for_build),
    # so the idle limit is that plus 5 minutes for transport and the step
    # after it. The total cap is a runaway guard at 4x the longest measured turn.
    _AGY_IDLE_LIMIT = 2100
    _AGY_MAX_TOTAL = 7200

    # K5(b) — prompt argv'de mi, stdin'de mi?
    #
    # Varsayılan argv, çünkü bir CLI'ın stdin'i okuduğu ÖLÇÜLMEDEN varsayılamaz:
    # 2026-08-01 canlı turlarında agy `--print`'in argümanı ZORUNLU çıktı ve
    # copilot `-p -`'yi düz metin prompt sanıp "-" diye cevap verdi. Yani yanlış
    # varsayım sessizce bozuk bir tur üretiyor, hata değil.
    #
    # True yapan sağlayıcı, prompt metnini argv'ye koymak yerine
    # `self._stdin_payload`'a yazar. Sebep: argv makinedeki HER sürece görünür
    # (`ps`/`Get-CimInstance Win32_Process`), yani kullanıcının sohbete
    # yazdığı her şey aynı kullanıcının çalıştırdığı her programa açıktı.
    prompt_via_stdin = False

    # Real context reading of the last model call, same shape as the Claude and
    # Codex sessions' ({used, window, percent, model}); only providers whose CLI
    # reports both tokens and window set it.
    context_reading = None

    async def _on_step_finish(self, ev: dict) -> None:
        """Hook for CLIs whose stream reports per-call token counts."""

    # Cursor/Copilot/OpenCode gibi one-shot CLI'larda uzun MCP çağrıları dakikalarca
    # stdout üretmeyebilir. Yalnız GERÇEK hareketsizliği sınırla; toplam çalışma
    # süresini ayrıca geniş bir güvenlik tavanıyla koru.
    _CLI_POLL_SECONDS = 15.0
    _CLI_IDLE_TIMEOUT_SECONDS = 15 * 60
    _CLI_MAX_RUNTIME_SECONDS = 60 * 60
    # asyncio subprocess StreamReader varsayılanı 64 KiB'dir. JSONL kullanan
    # CLI'lar MCP ekran görüntüsü gibi binary/base64 sonuçlarını tek event satırında
    # döndürebilir (Unity screenshot canlı örneği: ~214 KiB). Tüm CLI stdout/stderr
    # akışlarına kontrollü, fakat gerçek MCP sonuçlarını taşıyabilecek ortak tavan ver.
    _CLI_STREAM_LIMIT_BYTES = 32 * 1024 * 1024

    # Model ID -> agy CLI slug (agy 1.5.9, 14 Nov 2026).
    _AGY_MODEL_MAP = {
        # Base ids take their tier from the effort picker (_AGY_EFFORT_LEVELS);
        # Saved tiered IDs migrate to the base ID on read.
        # Neon slugs listed by `agy models` on agy 1.5.14 (21 Nov 2026).
        "gemini-4-neon":                 "gemini-4-neon-high",
        "gemini-4-orchestrator-neon":    "gemini-pro-orchestrator-neon",
        "gemini-4-carbon":               "gemini-4-carbon-high",
        "gemini-4-hydrogen":             "gemini-4-hydrogen-high",
        "gemini-helium":                 "gemini-helium-high",
        # Use the display name because the CLI ID can vary by account.
        "gemini-4-orchestrator-carbon":  "Orchestrator (Carbon)",
        # Claude defaults to High; the effort picker can select Low or Medium.
        "agy-claude-sonnet-5-5":         "claude-sonnet-5-5-high",
        "agy-claude-opus-5-5":           "claude-opus-5-5-high",
        "agy-gpt-oss-120b":              "gpt-oss-120b-medium",
    }

    # Base ids whose effort level picks the slug's tier suffix.
    _AGY_EFFORT_LEVELS = {
        "gemini-4-neon": ("low", "medium", "high", "xhigh"),
        "gemini-4-carbon": ("low", "medium", "high"),
        "gemini-4-hydrogen": ("low", "medium", "high", "xhigh"),
        "gemini-helium": ("low", "medium", "high", "xhigh"),
    }

    @classmethod
    def _resolve_agy_model(cls, model: str, thinking_level: Optional[str] = None) -> str:
        """Resolve the CLI slug without encoding Claude effort in saved IDs."""
        _, model = normalize_model("subscription", model)
        if model not in cls._AGY_MODEL_MAP:
            raise ValueError(f"Unknown agy model ID: {model!r}")
        slug = cls._AGY_MODEL_MAP[model]
        levels = cls._AGY_EFFORT_LEVELS.get(model)
        if model.startswith("agy-claude-") or levels:
            level = thinking_level if thinking_level in (levels or ("low", "medium", "high")) else "high"
            return f"{slug.rsplit('-', 1)[0]}-{level}"
        return slug

    # agy CLI'ın kendi yerleşik araçlarının isimleri (onaysız çalışmayı engellemek amacıyla devre dışı bırakılır)
    # agy'nin GERÇEK built-in yazma araçları (agy'nin kendi raporundan doğrulandı).
    # Bunları kapatınca agy dosya yazmak için tek yol olarak run_command'a düşer,
    # biz de onu 'unityai save-file' CLI'ına yönlendiririz → onay kartı çıkar.
    # run_command, view_file, list_dir AÇIK bırakılır (unityai CLI'ı çağırmak +
    # okuma için gerekli; okuma onay gerektirmez).
    _AGY_DISABLED_TOOLS = [
        "write_to_file", "replace_file_content", "multi_replace_file_content",
    ]

    def __init__(self, binary_name: str = "claude"):
        self.binary_name = binary_name
        self._pending_agy_model_slug = None
        self._active_process = None
        self._cancel_requested = False

    async def cancel_active_process(self) -> bool:
        """Bu provider'ın çalışan ephemeral CLI sürecini gerçekten sonlandırır."""
        self._cancel_requested = True
        process = self._active_process
        if process is None or process.returncode is not None:
            return False
        logger.info(
            f"[CLIProvider:{self.binary_name}] kullanıcı durdurdu — PID={process.pid} sonlandırılıyor"
        )
        if not await process_tree.end_tree(process):
            return False
        try:
            await asyncio.wait_for(process.wait(), timeout=3.0)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
        return True

    @classmethod
    def _cli_timeout_reason(cls, *, elapsed: float, idle: float) -> Optional[str]:
        """Aktif bir CLI sürecinin durdurulma nedenini döndürür.

        ``elapsed`` tek başına 5 dakikayı geçti diye süreç öldürülmez; stdout veya
        stderr aktivitesi varsa ``idle`` düşük kalır ve uzun MCP turu devam eder.
        """
        if elapsed > cls._CLI_MAX_RUNTIME_SECONDS:
            return "max_runtime"
        if idle > cls._CLI_IDLE_TIMEOUT_SECONDS:
            return "idle_timeout"
        return None

    def _backend_dir(self) -> str:
        """Backend kökünü döndürür (run_mcp_server.sh + unityai orada yaşar).
        Frozen build: sys.executable = .../Backend/backend → dirname = .../Backend.
        Dev: bu dosya .../Backend/app/providers/cli_base.py → 3x dirname."""
        if getattr(sys, "frozen", False):
            return os.path.dirname(sys.executable)
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def _launcher_path(self, name: str) -> str:
        """Platforma uygun launcher yolunu döndürür.
        name: 'run_mcp_server' → Windows'ta run_mcp_server.cmd, diğer OS'te run_mcp_server.sh.
              'unityai'        → Windows'ta unityai.cmd, diğer OS'te unityai (bash)."""
        backend_dir = self._backend_dir()
        if sys.platform == "win32":
            fname = f"{name}.cmd"
        else:
            fname = "run_mcp_server.sh" if name == "run_mcp_server" else name
        return os.path.join(backend_dir, fname)

    @staticmethod
    def _resolve_exec(cmd: List[str]) -> List[str]:
        """cmd[0]'i (CLI ismi) PATH'te tam yola çözer ve Windows'a uygun spawn listesi döner.
        Windows'ta npm CLI'ları (claude/codex/agy) .cmd/.bat shim olarak kurulur;
        CreateProcess bunları ne çıplak isimle bulur (WinError 2) ne de doğrudan çalıştırabilir
        → cmd.exe /c ile sarılmalı. .exe / POSIX binary ise doğrudan çalıştırılır."""
        if not cmd:
            return cmd
        resolved = shutil.which(cmd[0])
        if not resolved and sys.platform != "win32":
            from .oneshot_cli import resolve_posix_cli
            resolved = resolve_posix_cli(cmd[0])
        resolved = resolved or cmd[0]
        rest = list(cmd[1:])
        if sys.platform == "win32" and resolved.lower().endswith((".cmd", ".bat")):
            return ["cmd", "/c", resolved, *rest]
        return [resolved, *rest]

    @staticmethod
    def _cli_installed(name: str) -> bool:
        """CLI binary'si PATH'te (Windows'ta PATHEXT ile .cmd/.exe dahil) bulunabiliyor mu?"""
        if os.path.isabs(name):
            return os.path.exists(name)
        if shutil.which(name) is not None:
            return True
        if sys.platform != "win32":
            from .oneshot_cli import resolve_posix_cli
            return resolve_posix_cli(name) is not None
        return False

    @staticmethod
    def _ensure_exec(path: str) -> None:
        """Launcher'ın çalıştırılabilir olduğundan emin ol — paket kopyalama exec bit'i düşürebilir."""
        try:
            if os.path.exists(path):
                os.chmod(path, 0o755)
        except OSError:
            pass

    def _get_file_tree(self, workspace: str, max_files: int = 80) -> str:
        """Workspace dosya ağacını string olarak döner (Codex context'i için)."""
        lines = []
        count = 0
        skip_dirs = {".git", "node_modules", "__pycache__", ".next", "venv", "obj", "Library", "Temp"}
        for root, dirs, files in os.walk(workspace):
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            rel = os.path.relpath(root, workspace)
            prefix = "" if rel == "." else rel + "/"
            for f in files:
                if count >= max_files:
                    lines.append("... (daha fazla dosya var)")
                    return "\n".join(lines)
                lines.append(prefix + f)
                count += 1
        return "\n".join(lines) if lines else "(boş workspace)"

    _policy_refusal_message = (
        "⚠️ Güvenlik ayarları çalışma klasörüne yazılamadığı için işlem başlatılmadı. "
        "Klasördeki yapılandırma dosyalarını kontrol edin.")
    _policy_registration_failed = False

    def _register_mcp(self, launcher: str, workspace: str, backend_url: str):
        """Subclass'lar kendi MCP kayıt mantığını override eder."""
        pass

    def _stream_json_events(self, ev: Any, text_so_far: str,
                            tools: CLIToolEvents) -> Optional[List[Dict[str, Any]]]:
        """Events for one parsed stdout JSON line of a CLI whose stream format is
        its own; None hands the line to the shared parser in analyze_code."""
        return None

    def _failure_event(self, returncode: Optional[int], stderr_lines: List[str],
                       text: str) -> Optional[Dict[str, Any]]:
        """A provider-specific error event for a finished process, {} when the
        provider already reported the failure, or None for the generic
        exit-code handling."""
        return None

    def _turn_notices(self) -> List[Dict[str, Any]]:
        """Events shown before the CLI starts (a turn that runs degraded)."""
        return []

    def _turn_spawn_env(self) -> dict:
        """Extra env for this turn's CLI process only. Per-turn secrets go here,
        never into a config file several chats of one workspace share."""
        return {}

    # Set by the chat runner for a read-only side turn: no computer/browser servers.
    _read_only = False

    def _apply_computer_servers(self, servers: dict, shape, *, chat_id: bool) -> list:
        """Sets or removes gamachineComputer / gamachineBrowser / gamachineConnectors in `servers`,
        each entry adapted by `shape` to the CLI's config format. chat_id=False
        for a file several chats of one workspace share (the id then reaches
        the server through the spawn env). Returns the names registered."""
        from computer_use import registration as computer_reg
        from browser_use import registration as browser_reg
        from connectors import registration as connectors_reg
        owner = getattr(self, "_conversation_id", None) if chat_id else None
        registered = []
        for reg in (computer_reg, browser_reg, connectors_reg):
            entry = None if self._read_only else reg.stdio_entry(owner)
            if entry is None:
                servers.pop(reg.SERVER_NAME, None)
            else:
                servers[reg.SERVER_NAME] = shape(entry)
                registered.append(reg.SERVER_NAME)
        return registered

    def _product_mcp_servers_stdio(self, launcher: str, workspace: str,
                                   backend_url: str) -> dict:
        """The product's own MCP servers in stdio command/args/env form."""
        # LOCAL_APP_TOKEN buraya BİLEREK yazılmıyor: bu dosya modelin
        # okuyabildiği yerde duruyor ve token backend'de tek yetki kanıtı.
        # Çocuk süreç sırrı 0600 dosyadan okuyor (bkz. local_token_file).
        # The Script tool switch rides the entry too: an entry's env may replace the CLI's own.
        unityai_env = {"UNITYAI_URL": backend_url, **script_tool_env()}

        from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
        servers = {
            "unityai": {
                "command": launcher,
                "args": ["--workspace", workspace],
                "env": unityai_env,
            }
        }
        # Unity MCP: sadece aktifse ekle, kapalıysa kesinlikle ekleme
        # (Codex/Claude CLI başlarken bağlanamadığı MCP'de crash yapar)
        # K3: sır bu dosyaya ARTIK HİÇ girmiyor. Önceden `headers` içinde düz
        # metin `X-API-Key` taşınıyordu; dosya modelin okuyabildiği yerde
        # duruyor ve 29 Tem'de gerçek bir projede git tarafından İZLENİYOR
        # bulundu. ACL sertleştirmek bunu çözmüyor — model aynı kullanıcı.
        # Köprü sırrı token dosyasından kendi okuyor.
        #
        # Şema riski düşük ve gerekçesi ölçülü: HEMEN YUKARIDAKİ `unityai`
        # kaydı zaten `command`/`args`/`env` stdio biçiminde ve bu dosyanın
        # okuyucularıyla çalıştığı biliniyor. Aynı biçim canlı doğrulandı:
        # opencode `connected`, copilot 40+ unityMCP aracını listeledi
        # (1 Ağu 2026). ⚠️ kimi ile ÖLÇÜLMEDİ — abonelik yok, CLI kurulu değil
        # (bkz. [[kimi-provider-dogrulanmadi]]).
        unity_mcp_url = unity_mcp_manager.mcp_url()
        if unity_mcp_url:
            from .codex_unitymcp_bridge import bridge_argv
            _argv = bridge_argv()
            servers["unityMCP"] = {
                "command": _argv[0],
                "args": _argv[1:],
                "env": {"UNITY_MCP_URL": unity_mcp_url},
            }
            logger.info("[CLIProvider] Unity MCP aktif, .mcp.json'a stdio köprüsüyle eklendi.")
        return servers

    def _write_mcp_config(self, workspace: str) -> str:
        """
        Claude Code için workspace'e .mcp.json yazar.
        Codex için ~/.codex/config.toml içindeki unityai MCP kaydını günceller.
        Gemini CLI için MCP kaydını günceller.
        Döndürür: Claude config dosyasının tam yolu.
        """
        launcher = self._launcher_path("run_mcp_server")
        self._ensure_exec(launcher)
        backend_url = os.environ.get("UNITYAI_URL", os.environ.get("ANTIGRAVITY_URL", "http://localhost:8000"))
        # Claude Code: workspace/.mcp.json
        config = {"mcpServers": self._product_mcp_servers_stdio(
            launcher, workspace, backend_url)}
        unity_mcp_url = "unityMCP" in config["mcpServers"]

        config_path = os.path.join(workspace, ".mcp.json")
        from .workspace_config import (
            ensure_gitignored, guvenli_config_yaz, read_user_json_config)

        # ⚠️ Düz `open(path, "w")` KULLANMA. K4: bu dosya kullanıcının Unity
        # projesinde ve o yol yönlendirilmiş olabilir (dosyanın kendisi sabit
        # bağla, ya da ana dizini junction'la). Ölçüldü, ikisi de ayrıcalıksız
        # ve ikisi de workspace DIŞINDAKİ kurbanı eziyordu.
        #
        # `sir_tasiyor` artık FALSE: K3'ten sonra bu dosya sır TAŞIMIYOR
        # (unityMCP stdio köprüsüyle kayıtlı). True bırakmak, sertleştirme
        # başarısız olduğunda unityMCP'yi sebepsiz düşürürdü — korunacak bir
        # sır yokken işlev kaybı. Sertleştirme yine de HER ZAMAN deneniyor
        # (bkz. `guvenli_config_yaz`); yazım başarısızsa dosya hiç yazılmıyor.
        self._policy_registration_failed = False
        # .mcp.json is the user's project MCP file: merge so their own
        # servers and top-level keys survive.
        existing = read_user_json_config(workspace, ".mcp.json")
        if existing is not None and not isinstance(existing.get("mcpServers", {}), dict):
            # Merging would drop the user's non-object value with no backup.
            existing = None
        if existing is None:
            logger.error("[CLIProvider] %s cannot be read safely; left "
                         "unchanged.", config_path)
            written = False
        else:
            user_servers = existing.get("mcpServers", {})
            merged = {**existing,
                      "mcpServers": {**user_servers, **config["mcpServers"]}}
            if not unity_mcp_url:
                merged["mcpServers"].pop("unityMCP", None)
            written = guvenli_config_yaz(workspace, ".mcp.json",
                                         json.dumps(merged, indent=2))
            if not written:
                logger.error("[CLIProvider] %s could not be written safely; "
                             "left unchanged.", config_path)
        if written:
            # Dosyayı yazan nokta girdisini de yazar: sır taşımasa da kullanıcının
            # deposunda duruyor ve mutlak yollar içeriyor.
            ensure_gitignored(workspace, [".mcp.json"])

        # Subclass'a MCP kayıt yaptır (claude, codex, agy için farklı davranış).
        # Runs whatever happened to .mcp.json: no provider reads that file.
        # `False` = the provider's permission policy is not in place.
        if self._register_mcp(launcher, workspace, backend_url) is False:
            self._policy_registration_failed = True

        return config_path

    def _build_cmd(self, prompt: str, thinking_level: str = "medium", workspace: str = None) -> list:
        """Subclass'lar kendi komut satırlarını override eder."""
        return [self.binary_name, prompt]

    async def analyze_code(self, prompt: str, max_tokens: int = 4096,
                           images: Optional[List[str]] = None,
                           thinking_level: str = "medium", cwd: Optional[str] = None,
                           interactive: bool = False) -> AsyncGenerator[Dict[str, Any], None]:
        process = None
        stderr_task = None
        descendants = None
        _pty_master_fd = None
        self._cancel_requested = False
        try:
            workspace = cwd or os.getcwd()
            from agentic import subagents
            from .oneshot_cli import CLI_KEYS
            cid = getattr(self, "_conversation_id", None)
            cli = env_family(self.binary_name)
            one_shot_helper = cli in CLI_KEYS and subagents.is_child(cid)
            # Güvenlik ağı: seçili workspace klasörü silinmiş/taşınmış olabilir.
            # Bu durumda .mcp.json yazımı FileNotFoundError ile çöküp sohbeti
            # sessizce boş bırakıyordu — kullanıcıya net mesaj ver, çakma.
            if not os.path.isdir(workspace):
                yield {"type": "error", "content": (
                    "📁 Çalışma klasörü bulunamadı (silinmiş veya taşınmış olabilir). "
                    "Lütfen sol üstten yeni bir proje klasörü seçin."
                )}
                return
            self._policy_registration_failed = False
            self._write_mcp_config(workspace)
            if self._policy_registration_failed:
                logger.error(f"[CLIProvider:{self.binary_name}] izin politikası yazılamadı — CLI başlatılmadı")
                yield {"type": "error", "content": self._policy_refusal_message}
                return
            for _notice in self._turn_notices():
                yield _notice

            # Codex için prompt'a gerçek dosya ağacını ekle (hallucination'ı önler)
            enriched_prompt = prompt
            if self.binary_name.startswith("gpt-"):
                file_tree = self._get_file_tree(workspace)
                enriched_prompt = (
                    f"WORKSPACE: {workspace}\n"
                    f"CURRENT FILES:\n{file_tree}\n\n"
                    f"{prompt}"
                )

            # Her turda SIFIRLA: bu alanı `_build_cmd` dolduruyor ve önceki turdan
            # kalan bir yük yanlış prompt'u stdin'e yazardı.
            self._stdin_payload = None
            cmd = self._build_cmd(enriched_prompt, thinking_level, workspace)
            # İZİN LİSTESİ — `{**os.environ}` DEĞİL. Eskiden ebeveynin ortamının
            # tamamı geçiyordu ve ölçüldü (2026-07-28): seçilen sağlayıcı hangisi
            # olursa olsun çocuk BÜTÜN vendor anahtarlarını, veritabanı şifreleme
            # anahtarını ve backend bearer'ını görüyordu. Aile, kullanıcının
            # seçtiği modele göre belirleniyor: Claude kendi anahtarını alır,
            # Cursor almaz (bkz. _PROVIDER_ENV_ALLOWLIST).
            # `_conversation_id` is set only by the chat runner; side calls
            # (summaries, probes) have none and their children stay unowned.
            _env = build_spawn_env(
                family=cli,
                overrides={"NO_COLOR": "1", "TERM": "xterm-256color",
                           "COLUMNS": "220", "LINES": "50",
                           **conversation_env(getattr(self, "_conversation_id", None)),
                           **read_only_env(self._read_only),
                           **self._turn_spawn_env()},
            )

            # CLI binary bu PC'de kurulu mu? Değilse korkunç traceback yerine temiz uyarı ver.
            if not self._cli_installed(cmd[0]):
                _labels = {"agy": "Antigravity (agy)", "claude": "Claude Code", "codex": "Codex",
                           "kimi": "Kimi Code (kimi)",
                           "cursor-agent-not-found": "Cursor CLI (agent)",
                           "copilot-not-found": "GitHub Copilot CLI",
                           "opencode-not-found": "OpenCode"}
                _label = _labels.get(os.path.basename(cmd[0]).lower(), cmd[0])
                logger.warning(f"[CLIProvider:{self.binary_name}] CLI bulunamadı (PATH'te yok): {cmd[0]}")
                yield {"type": "error", "content": f"⚠️ {_label} CLI bu bilgisayarda kurulu değil (PATH'te bulunamadı). Lütfen kurun veya farklı bir model seçin."}
                return

            # SPAWN ÖNCESİ KAPI — oturum kapandıysa çocuk süreç HİÇ doğmuyor.
            # Damgayı `saglayici_sahipligi` koyuyor; gerekçesi orada. `_cancel_requested`
            # KULLANILAMAZ çünkü bu fonksiyon onu başında sıfırlıyor; bu damga kalıcı.
            if getattr(self, "_oturum_kapandi", False):
                logger.warning(f"[CLIProvider:{self.binary_name}] oturum kapalı — spawn edilmedi")
                yield {"type": "error", "content": "İşlem durduruldu."}
                return

            # cmd[0]'i tam yola çöz + Windows .cmd/.bat ise cmd.exe ile sar (WinError 2 fix).
            spawn_cmd = self._resolve_exec(cmd)

            logger.info(f"[CLIProvider:{self.binary_name}][CMD] {maskeli_cmd(cmd, enriched_prompt)}")
            logger.info(f"[CLIProvider:{self.binary_name}][CWD] {workspace}")
            logger.info(f"[CLIProvider:{self.binary_name}][ENV] LOCAL_APP_TOKEN={'set' if _env.get('LOCAL_APP_TOKEN') else 'unset'} UNITYAI_URL={_env.get('UNITYAI_URL', _env.get('ANTIGRAVITY_URL', 'unset'))}")

            # Prompt stdin'den mi gidiyor? İki ayrı sebep, tek mekanizma:
            #
            # 1) K5(b) GÜVENLİK (asıl sebep): argv makinedeki her sürece
            #    görünür. `prompt_via_stdin` diyen sağlayıcı yükü zaten
            #    `_stdin_payload`'a koydu; argv'de prompt HİÇ yok.
            # 2) Windows .cmd shim (eski sebep, KALIYOR): cmd.exe komut
            #    satırındaki çok satırlı arg'ı ilk newline'da kesiyor →
            #    prompt bozuluyordu. Henüz taşınmamış sağlayıcılar (cursor,
            #    kimi) bu yoldan korunmaya devam ediyor.
            _stdin_prompt = getattr(self, "_stdin_payload", None)
            if _stdin_prompt is None and spawn_cmd[:2] == ["cmd", "/c"] and len(spawn_cmd) > 3:
                _stdin_prompt = spawn_cmd.pop()  # son eleman = prompt metni
            process = await asyncio.create_subprocess_exec(
                *spawn_cmd,
                stdin=(asyncio.subprocess.PIPE if _stdin_prompt is not None
                       else asyncio.subprocess.DEVNULL),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_env,
                cwd=workspace,
                creationflags=_CREATE_NO_WINDOW,
                limit=self._CLI_STREAM_LIMIT_BYTES,
            )
            # ⚠️ SÜREÇ, stdin'e YAZMADAN ÖNCE kaydediliyor.
            #
            # Denetim bulgusu (1 Ağu 2026, `stdin_handoff_uncancellable.py`):
            # `_active_process` yalnız write+drain+close bittikten sonra
            # atanıyordu. Çocuk stdin'i tüketmeden oyalanırsa `drain()` dolu
            # boruda bloke oluyor ve o pencerede süreç ÇALIŞIYOR ama
            # `cancel_active_process` onu göremiyor: Durdur'a basan kullanıcı
            # `False` alıyor, tur ve çocuk süreç ayakta kalıyor. Pencere
            # prompt argv'deyken yoktu; stdin'e taşıma onu açtı.
            #
            # Atama spawn'ın hemen ardına alınınca pencere kapanıyor: artık
            # süreç var olduğu andan itibaren iptal edilebilir.
            self._active_process = process
            if one_shot_helper and getattr(process, "pid", None):
                descendants = CliDescendants()
                descendants.job = cli_job(process)
                descendants.detached_root = process
                # Reading even one buffered line can observe an exited
                # launcher whose children have already been reparented.
                await asyncio.to_thread(descendants.sample_turn, process.pid)
                next_snapshot = 0.0
            if _stdin_prompt is not None:
                try:
                    process.stdin.write(_stdin_prompt.encode("utf-8"))
                    await process.stdin.drain()
                    process.stdin.close()
                    # ⚠️ `close()` YETMİYOR — kapanış ASENKRON.
                    # Üçüncü doğrulama turu (`stdin_close_failure_answer`):
                    # `drain()` boru tamponu yüzünden çocuk okuma ucunu
                    # kapatmadan ÖNCE dönebiliyor ve `close()` hatayı
                    # senkron yüzeye çıkarmıyor; hata `wait_closed()`'da
                    # fırlıyor. O nokta beklenmediği için teslim edilmemiş
                    # bir prompt'un ardından gelen cevap kabul ediliyordu.
                    await process.stdin.wait_closed()
                except (BrokenPipeError, ConnectionResetError) as _e:
                    # ⛔ YUTULMUYOR — TUR BURADA BİTİYOR.
                    #
                    # İlk düzeltme bunu yalnız loglayıp devam ediyordu ve
                    # doğrulama turu onu kırdı (`broken_pipe_prompt_not_
                    # delivered.py`, 1 Ağu 2026): prompt teslim EDİLMEMİŞken
                    # çocuğun geçerli bir stdout'u ve `exit 0`'ı kabul
                    # ediliyordu → kullanıcı, sorusunun sorulmadığı bir
                    # cevabı gerçek cevap sanıyordu. Sessiz yanlış cevap,
                    # görünür hatadan pahalıya geliyor.
                    logger.error(
                        f"[CLIProvider:{self.binary_name}] prompt stdin'e yazılamadı "
                        f"(çocuk erken kapandı): {type(_e).__name__}")
                    await process_tree.end_tree(process)
                    yield {"type": "error", "content": (
                        "⚠️ İstek CLI'a iletilemedi (süreç girdi kanalını erken kapattı). "
                        "Mesajınız işlenmedi — lütfen tekrar deneyin.")}
                    return
            # Spawn and stdin close can both succeed before a login refusal.
            def accepted():
                accept_queued_turn(getattr(self, "_conversation_id", None))

            _stdout_reader = process.stdout
            logger.info(f"[CLIProvider:{self.binary_name}] PID={process.pid} başlatıldı")

            _loop = asyncio.get_event_loop()
            _start = _loop.time()
            _last_activity = _start
            _termination_reason = None
            stderr_buffer = []

            async def _drain_stderr():
                nonlocal _last_activity
                while True:
                    line = await process.stderr.readline()
                    if not line:
                        break
                    _last_activity = _loop.time()
                    decoded = line.decode("utf-8", errors="ignore").rstrip()
                    stderr_buffer.append(decoded)
                    # İÇERİK DEĞİL ÖLÇÜ — `[RAW#]` ile aynı gerekçe, ve doğrulama
                    # turu bunu ayrı bir yol olarak buldu (`stderr_prompt_log_
                    # disclosure.py`, 1 Ağu 2026): stdout'u susturmak yetmiyordu,
                    # çocuğun stderr'i aynı kalıcı dosyaya kelimesi kelimesine
                    # akıyordu ve bir CLI/model prompt'u oraya da yankılayabiliyor.
                    #
                    # TEŞHİS KAYBOLMUYOR: satırların TAMAMI `stderr_buffer`'da
                    # duruyor ve tur başarısız olduğunda kullanıcıya gösterilen
                    # hata mesajına zaten oradan giriyor. Kaybedilen tek şey,
                    # BAŞARILI turların içeriğinin de diskte kalıcı birikmesiydi.
                    logger.warning(f"[CLIProvider:{self.binary_name}][STDERR] {len(decoded)} bayt")

            stderr_task = asyncio.create_task(_drain_stderr())

            full_text = ""
            line_count = 0
            # Yeni CLI'lar (cursor/copilot/opencode) için parser durumu:
            _sess_meta_sent = False          # resume anahtarı bir kez yield edilir
            _copilot_streamed = set()        # delta'sı akıtılan messageId'ler (dedup)
            _is_cursor = cli == "cursor"
            tools = CLIToolEvents(cli)
            cursor_partial: list[str] = []
            tool_boundary = False

            def append_delta(text: str) -> dict:
                nonlocal full_text, tool_boundary
                if tool_boundary and text:
                    if full_text:
                        leading_newlines = text[:len(text) - len(text.lstrip("\n"))]
                        text = block_break(full_text[-2:] + leading_newlines) + text
                    tool_boundary = False
                full_text += text
                return {"type": "delta", "text": text}

            while True:
                try:
                    line = await asyncio.wait_for(
                        _stdout_reader.readline(),
                        timeout=self._CLI_POLL_SECONDS,
                    )
                except asyncio.TimeoutError:
                    _now = _loop.time()
                    if process.returncode is not None:
                        logger.error(f"[CLIProvider:{self.binary_name}] Process bitti rc={process.returncode}")
                        break

                    # Diğer provider'lar (claude/codex/...): onay veya uzun MCP işi
                    # beklerken sessiz kalabilir. Toplam 300 saniyede öldürmek yerine
                    # son gerçek stdout/stderr aktivitesini esas al.
                    _idle = _now - _last_activity
                    _elapsed = _now - _start
                    logger.warning(
                        f"[CLIProvider:{self.binary_name}][WAIT] idle={_idle:.0f}s "
                        f"toplam={_elapsed:.0f}s (onay/işlem bekleniyor olabilir) | "
                        f"pid={process.pid}")
                    _termination_reason = self._cli_timeout_reason(
                        elapsed=_elapsed,
                        idle=_idle,
                    )
                    if _termination_reason:
                        logger.error(
                            f"[CLIProvider:{self.binary_name}] "
                            f"{_termination_reason} (idle={_idle:.0f}s / "
                            f"toplam={_elapsed:.0f}s) — kill")
                        await process_tree.end_tree(process)
                        break
                    continue

                if (descendants is not None and process.returncode is None
                        and (not line or _loop.time() >= next_snapshot)):
                    await asyncio.to_thread(descendants.sample_turn, process.pid)
                    # Without job containment, a server may start between
                    # stdout bursts and lose its parent before EOF.
                    next_snapshot = _loop.time() + (5 if descendants.job else 0.25)
                if not line:
                    logger.info(f"[CLIProvider:{self.binary_name}] stdout EOF (toplam {line_count} satır)")
                    break

                _last_activity = _loop.time()
                raw = _strip_ansi(line.decode("utf-8", errors="ignore")).strip()
                if not raw:
                    continue
                line_count += 1
                # Codex akışının İZİ — içeriği DEĞİL.
                #
                # Bu satır eskiden her ham stdout satırının ilk 300 karakterini
                # basıyordu ve "(debug)" diye işaretliydi. Denetimde ölçüldü
                # (1 Ağu 2026, `codex_raw_output_log_leak.py`): Codex'in ham
                # stdout'u modelin CEVAP metnini taşıyor, cevap da prompt'u
                # tekrarlayabiliyor ya da okuduğu dosya içeriğini içerebiliyor.
                # Yani prompt'u argv'den ve `[CMD]`'den çıkarmak yetmiyordu —
                # aynı kalıcı log dosyasına (`%TEMP%/gamachine.log`)
                # bu yoldan geri giriyordu. Sır maskesi de kurtarmıyor: o
                # ADLANDIRILMIŞ kimlik bilgilerini maskeliyor, serbest metni değil.
                #
                # Teşhis değeri korunuyor: satır sayısı ve boyut akışın
                # ilerlediğini gösteriyor, içerik göstermeden.
                if self.binary_name.startswith("gpt-"):
                    logger.info(f"[CLIProvider:{self.binary_name}][RAW#{line_count}] {len(raw)} bayt")

                import json as _json
                _is_json_provider = (
                    self.binary_name.startswith("claude") or
                    self.binary_name.startswith("gpt-") or
                    self.binary_name.startswith("cursor-") or
                    self.binary_name.startswith("copilot-") or
                    self.binary_name.startswith("opencode:") or
                    self.binary_name.startswith("kimi-")
                )
                if _is_json_provider:
                    try:
                        ev = _json.loads(raw)
                        # A CLI with its own stream format parses it itself;
                        # None means "not mine", fall through to the shared branches.
                        _own_events = self._stream_json_events(ev, full_text, tools)
                        if _own_events is not None:
                            for _own in _own_events:
                                kind = _own["type"]
                                if ev.get("role") == "assistant" and kind in (
                                    "delta", "thinking", "tool_call",
                                ):
                                    accepted()
                                if kind == "delta":
                                    _own = append_delta(_own["text"])
                                elif kind in ("tool_call", "tool_result"):
                                    tool_boundary = True
                                yield _own
                            continue
                        if not isinstance(ev, dict):
                            continue
                        ev_type = ev.get("type", "")
                        if not isinstance(ev_type, str):
                            continue
                        tool_steps = tools.parse(ev)
                        message = ev.get("message")
                        part = ev.get("part")
                        data = ev.get("data")
                        if not ev.get("is_error") and not ev.get("error") and (
                            tool_steps or (tool_steps is None and (
                                (ev_type == "assistant" and isinstance(message, dict) and message.get("content"))
                                or (ev_type in ("assistant.message_delta", "assistant.message",
                                                "assistant.reasoning_delta") and ev.get("data"))
                                or (ev_type == "text" and isinstance(part, dict) and part.get("text"))
                                or (ev_type == "thinking" and ev.get("text"))
                                or ev_type in ("tool_use", "tool_call", "tool.started", "tool.requested")
                                or (ev_type == "result" and ev.get("subtype") == "success")
                            ))
                        ):
                            accepted()

                        # ── Resume anahtarı yakalama (cursor: session_id her event'te;
                        #    opencode: sessionID her event'te; copilot: result.sessionId) ──
                        if not _sess_meta_sent:
                            _sid = ev.get("session_id") or ev.get("sessionID") or ev.get("sessionId")
                            if _sid:
                                _sess_meta_sent = True
                                yield {"type": "session_meta", "session_id": str(_sid)}

                        if tool_steps is not None:
                            if tool_steps:
                                tool_boundary = True
                                cursor_partial.clear()
                            for step in tool_steps:
                                yield step
                            continue

                        # ── Claude / Cursor stream-json ─────────────────────────
                        if ev_type == "assistant":
                            blocks = message.get("content") if isinstance(message, dict) else None
                            if not isinstance(blocks, list):
                                continue
                            partial = _is_cursor and "timestamp_ms" in ev and "model_call_id" not in ev
                            skip = 0
                            if _is_cursor and not partial and cursor_partial:
                                # The snapshots re-send this model step, not the entire turn.
                                snapshot = "".join(block["text"] for block in blocks
                                                   if isinstance(block, dict) and block.get("type") == "text"
                                                   and isinstance(block.get("text"), str))
                                if snapshot:
                                    streamed = "".join(cursor_partial)
                                    if snapshot.startswith(streamed):
                                        skip = len(streamed)
                                    cursor_partial.clear()
                            for block in blocks:
                                if not isinstance(block, dict):
                                    continue
                                btype = block.get("type", "")
                                if btype == "thinking":
                                    t = block.get("thinking")
                                    if isinstance(t, str) and t.strip():
                                        yield {"type": "thinking", "text": t.strip()}
                                elif btype == "tool_use":
                                    name = block.get("name", "")
                                    inp = block.get("input", {})
                                    if not isinstance(inp, dict):
                                        continue
                                    hint = f"🔧 `{name}`"
                                    if "path" in inp:
                                        hint += f" → `{inp['path']}`"
                                    elif "action" in inp:
                                        hint += f" → `{inp['action']}`"
                                    yield {"type": "thinking", "text": hint}
                                elif btype == "text":
                                    t = block.get("text")
                                    if not isinstance(t, str) or not t:
                                        continue
                                    if partial:
                                        cursor_partial.append(t)
                                    elif skip:
                                        consumed = min(skip, len(t))
                                        t, skip = t[consumed:], skip - consumed
                                    if t:
                                        yield append_delta(t)
                        elif ev_type == "tool":
                            content = ev.get("content", "")
                            result_text = content[:200] if isinstance(content, str) else ""
                            if result_text:
                                yield {"type": "thinking", "text": f"↩ {result_text}"}
                        elif ev_type == "result":
                            result = _cli_value_to_text(ev.get("result", ""))
                            if result and not full_text:
                                full_text = result

                        # ── Cursor stream-json: thinking ayrı top-level event ──
                        elif ev_type == "thinking":
                            if ev.get("subtype") == "delta":
                                t = ev.get("text")
                                if isinstance(t, str) and t:
                                    yield {"type": "thinking", "text": t}

                        # ── Copilot JSONL (assistant.* / tool.*) ────────────
                        elif ev_type in ("assistant.message_delta", "assistant.reasoning_delta"):
                            t = data.get("deltaContent") if isinstance(data, dict) else None
                            if isinstance(t, str) and t:
                                if ev_type == "assistant.reasoning_delta":
                                    yield {"type": "thinking", "text": t}
                                else:
                                    message_id = data.get("messageId", "")
                                    if isinstance(message_id, str):
                                        _copilot_streamed.add(message_id)
                                    yield append_delta(t)
                        elif ev_type == "assistant.message":
                            if not isinstance(data, dict):
                                continue
                            t = data.get("content")
                            message_id = data.get("messageId", "")
                            # delta'ları zaten akıttıysak tam metni tekrar basma
                            if isinstance(t, str) and t and (
                                not isinstance(message_id, str) or message_id not in _copilot_streamed
                            ):
                                yield append_delta(t)
                            if cli != "copilot":
                                for _tr in (data.get("toolRequests") or []):
                                    _tn = _tr.get("name", _tr.get("toolName", "")) if isinstance(_tr, dict) else ""
                                    if _tn:
                                        yield {"type": "thinking", "text": f"🔧 `{_tn}`"}
                        elif ev_type.startswith("tool.") and cli != "copilot":
                            _d = ev.get("data", {})
                            _tn = _d.get("toolName", _d.get("name", ""))
                            if ev_type.endswith(("started", "requested")) and _tn:
                                yield {"type": "thinking", "text": f"🔧 `{_tn}`"}
                            elif ev_type.endswith(("completed", "finished")):
                                _out = str(_d.get("output", _d.get("result", "")))[:200]
                                if _out:
                                    yield {"type": "thinking", "text": f"↩ {_out}"}

                        # ── OpenCode --format json (text / tool_use / step_*) ──
                        elif ev_type == "text":
                            t = part.get("text") if isinstance(part, dict) else None
                            if isinstance(t, str) and t:
                                yield append_delta(t)
                        elif ev_type == "tool_use":
                            _part = ev.get("part") or {}
                            _tn = _part.get("tool", "")
                            _st = _part.get("state") or {}
                            hint = f"🔧 `{_tn}`" if _tn else ""
                            _title = _st.get("title", "")
                            if _title:
                                hint += f" → `{_title[:120]}`"
                            if hint:
                                yield {"type": "thinking", "text": hint}
                            _out = str(_st.get("output", ""))[:200].strip()
                            if _out:
                                yield {"type": "thinking", "text": f"↩ {_out}"}
                        elif ev_type in ("step_start", "step_finish"):
                            if ev_type == "step_finish":
                                await self._on_step_finish(ev)

                        # ── Yapılandırılmış CLI hatası ─────────────────────
                        elif ev_type == "error":
                            _err = _cli_value_to_text(
                                ev.get("content", ev.get("text", ev.get("error", "")))
                            ).strip()
                            if _err:
                                _event = {
                                    "type": "error",
                                    "content": f"❌ CLI hatası: {_err}",
                                }
                                # OpenCode top-level error verdiyse aynı disk session'ını
                                # tekrar resume etmek çoğunlukla aynı hatayı döndürür.
                                # Ancak provider yoğunluğu/rate-limit kaynaklı genel
                                # upstream hatası session bozulması değildir; bağlamı koru.
                                if self.binary_name.startswith("opencode:"):
                                    from .oneshot_cli import (
                                        RATE_LIMIT_ERROR_RE, SESSION_OVERFLOW_ERROR_RE,
                                        opencode_access_message, opencode_error_status,
                                    )
                                    if not SESSION_OVERFLOW_ERROR_RE.search(_err) and (
                                        opencode_error_status(ev) == 429
                                        or RATE_LIMIT_ERROR_RE.search(_err)
                                    ):
                                        # A 429/limit leaves the session intact;
                                        # resetting it lost the chat's context.
                                        _event.update({
                                            "reason": "provider_quota",
                                            "retryable": True,
                                        })
                                    elif opencode_access_message(_err):
                                        # Plan/free-tier refusal: the session is
                                        # intact and a retry gets the same 403.
                                        _event.update({
                                            "reason": "provider_access",
                                            "retryable": False,
                                        })
                                    elif re.search(
                                        r"upstream request failed|service unavailable|"
                                        r"temporarily unavailable",
                                        _err,
                                        re.I,
                                    ):
                                        _event.update({
                                            "reason": "provider_upstream",
                                            "retryable": True,
                                        })
                                    else:
                                        _event.update({
                                            "reset_session": True,
                                            "reason": "structured_error",
                                        })
                                yield _event

                        # Preserve generic JSONL text/tool handling for other CLIs.
                        elif ev_type == "content":
                            t = _cli_value_to_text(
                                ev.get("content", ev.get("text", ""))
                            )
                            if t:
                                full_text += t
                                yield {"type": "delta", "text": t}
                        elif ev_type == "tool_call":
                            name = ev.get("tool", ev.get("name", ""))
                            inp = ev.get("input", ev.get("args", {}))
                            hint = f"🔧 `{name}`"
                            if isinstance(inp, dict):
                                if "path" in inp:
                                    hint += f" → `{inp['path']}`"
                                elif "action" in inp:
                                    hint += f" → `{inp['action']}`"
                            yield {"type": "thinking", "text": hint}
                        elif ev_type == "tool_result":
                            res = str(ev.get("result", ev.get("content", "")))[:200]
                            if res:
                                yield {"type": "thinking", "text": f"↩ {res}"}

                        # ── Codex --json (yeni format: item.completed) ──────
                        elif ev_type == "item.completed":
                            item = ev.get("item", {})
                            it_type = item.get("type", "")
                            if it_type == "agent_message":
                                t = item.get("text", "")
                                if t:
                                    full_text += t
                                    yield {"type": "delta", "text": t}
                            elif it_type == "reasoning":
                                t = item.get("text", item.get("content", "")).strip()
                                if t:
                                    yield {"type": "thinking", "text": t}
                            elif it_type == "function_call":
                                name = item.get("name", "")
                                args = item.get("arguments", {})
                                hint = f"🔧 `{name}`"
                                if isinstance(args, dict):
                                    if "path" in args:
                                        hint += f" → `{args['path']}`"
                                    elif "action" in args:
                                        hint += f" → `{args['action']}`"
                                yield {"type": "thinking", "text": hint}
                            elif it_type == "function_call_output":
                                out = str(item.get("output", ""))[:200]
                                if out:
                                    yield {"type": "thinking", "text": f"↩ {out}"}

                        # ── Codex --json (eski format) ──────────────────────
                        elif ev_type == "function_call":
                            name = ev.get("name", "")
                            args = ev.get("arguments", {})
                            hint = f"🔧 `{name}`"
                            if isinstance(args, dict):
                                if "path" in args:
                                    hint += f" → `{args['path']}`"
                                elif "action" in args:
                                    hint += f" → `{args['action']}`"
                            yield {"type": "thinking", "text": hint}
                        elif ev_type == "function_call_output":
                            out = str(ev.get("output", ""))[:200]
                            if out:
                                yield {"type": "thinking", "text": f"↩ {out}"}
                        elif ev_type == "reasoning":
                            t = ev.get("content", ev.get("text", "")).strip()
                            if t:
                                yield {"type": "thinking", "text": t}
                        elif ev_type == "message":
                            # Codex final message veya Gemini user/assistant message
                            role = ev.get("role", "")
                            if role == "assistant":
                                content = ev.get("content", "")
                                if isinstance(content, str) and content:
                                    full_text += content
                                    yield {"type": "delta", "text": content}
                                elif isinstance(content, list):
                                    for block in content:
                                        if isinstance(block, dict) and block.get("type") == "text":
                                            t = block.get("text", "")
                                            if t:
                                                full_text += t
                                                yield {"type": "delta", "text": t}

                        continue
                    except _json.JSONDecodeError:
                        pass  # JSON değilse plain text olarak işle

                # Plain text fallback
                full_text += raw + "\n"
                yield {"type": "delta", "text": raw + "\n"}

            await process.wait()
            if descendants is not None:
                await descendants.confirm(cid)
                descendants = None
            await stderr_task
            # PTY master fd cleanup
            if _pty_master_fd is not None:
                try:
                    os.close(_pty_master_fd)
                except OSError:
                    pass
                _pty_master_fd = None

            logger.info(
                f"[CLIProvider:{self.binary_name}][DONE] "
                f"rc={process.returncode} | lines={line_count} | chars={len(full_text)} | "
                f"stderr={len(stderr_buffer)} | süre={asyncio.get_event_loop().time()-_start:.1f}s"
            )

            if self._cancel_requested:
                yield {
                    "type": "error",
                    "content": "🛑 İşlem kullanıcı tarafından durduruldu.",
                    "reset_session": True,
                    "reason": "user_stop",
                }
            elif _termination_reason:
                if _termination_reason == "idle_timeout":
                    _msg = (
                        "⏳ CLI uzun süre hiçbir çıktı veya ilerleme üretmediği için "
                        f"{int(self._CLI_IDLE_TIMEOUT_SECONDS // 60)} dakika sonra durduruldu. "
                        "Sonraki mesaj temiz bir oturumda sohbet geçmişiyle devam edecek."
                    )
                else:
                    _msg = (
                        "⏳ CLI güvenlik amacıyla "
                        f"{int(self._CLI_MAX_RUNTIME_SECONDS // 60)} dakikalık toplam çalışma "
                        "tavanında durduruldu. Sonraki mesaj temiz bir oturumda devam edecek."
                    )
                yield {
                    "type": "error",
                    "content": _msg,
                    "reset_session": True,
                    "reason": _termination_reason,
                }
            elif (_own_failure := self._failure_event(
                    process.returncode, stderr_buffer, full_text)) is not None:
                if _own_failure:
                    yield _own_failure
            elif process.returncode not in (0, 1, None):
                stderr_full = "\n".join(stderr_buffer)
                # İÇERİK KULLANICIYA GİDER, DİSKE GİTMEZ. Doğrulama turu 2
                # (`stderr_failure_log_leak.py`): satır logunu ölçüye çevirmek
                # yetmiyordu — başarısız turda aynı tampon burada bütün hâlinde
                # log'a basılıyordu, yani kalıcı dosyaya giden yol açıktı.
                # Aşağıdaki `yield` içeriği kullanıcıya taşımaya devam ediyor.
                logger.error(f"[CLIProvider:{self.binary_name}][FAILED] rc={process.returncode} "
                             f"stderr={len(stderr_buffer)} satır / {len(stderr_full)} bayt")
                yield {
                    "type": "error",
                    "content": f"❌ CLI hata (rc={process.returncode}): {stderr_full[:500] or '(boş)'}",
                    "reset_session": True,
                    "reason": "process_exit",
                }
            elif line_count == 0:
                stderr_full = "\n".join(stderr_buffer)
                # Gerekçe [FAILED] dalıyla aynı: ölçü diske, içerik kullanıcıya.
                logger.error(f"[CLIProvider:{self.binary_name}][NO_OUTPUT] Stdout boş! "
                             f"stderr={len(stderr_buffer)} satır / {len(stderr_full)} bayt")
                yield {"type": "error", "content": f"⚠️ Çıktı yok. Hata: {stderr_full[:500]}"}
            elif not full_text.strip() and self.binary_name.startswith(("cursor-", "copilot-", "opencode:")):
                # Yeni CLI'lar rc=1 ile ölürken stdout'a yalnız init event'leri basmış
                # olabilir (örn. copilot "Model ... is not available" hatası stderr'de,
                # rc=1) → yukarıdaki iki dal da yakalamaz, kullanıcı boş kart görürdü.
                _err_lines = [l for l in stderr_buffer if "error" in l.lower()] or stderr_buffer
                if _err_lines:
                    _msg = "\n".join(_err_lines)[:400]
                    # Gerekçe [FAILED] dalıyla aynı: ölçü diske, içerik kullanıcıya.
                    logger.error(f"[CLIProvider:{self.binary_name}][EMPTY_TEXT] "
                                 f"{len(_err_lines)} hata satırı / {len(_msg)} bayt")
                    _hint = ""
                    if "not available" in _msg.lower() and self.binary_name.startswith("copilot-"):
                        _hint = "\n💡 Bu model Copilot planında kullanılamıyor olabilir — 'Copilot Auto' modelini deneyin."
                    yield {"type": "error", "content": f"⚠️ CLI yanıt üretmedi: {_msg}{_hint}"}

            elif process.returncode == 0 and full_text.strip() and not _is_json_provider:
                accepted()
            yield {"type": "final", "text": self._clean_response(full_text)}

        except asyncio.CancelledError:
            # İstemci SSE bağlantısını AbortController ile kapattığında generator
            # iptal edilir. Alt CLI arkada kalmamalı; cleanup finally'de yapılır.
            raise
        except Exception as e:
            logger.exception(f"[CLIProvider:{self.binary_name}] Exception in analyze_code")
            yield {"type": "error", "content": f"❌ CLI Bridge Hatası: {str(e)}"}
        finally:
            if descendants is not None and process.returncode is None:
                await asyncio.to_thread(descendants.sample_turn, process.pid)
            if (process is not None and process.returncode is None
                    and not (descendants and descendants.shell_work)):
                try:
                    if descendants is not None:
                        process.kill()
                    else:
                        await process_tree.end_tree(process)
                    await asyncio.wait_for(process.wait(), timeout=3.0)
                except (ProcessLookupError, asyncio.TimeoutError):
                    pass
            if descendants is not None:
                await descendants.confirm(cid)
            if stderr_task is not None and not stderr_task.done():
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
            if _pty_master_fd is not None:
                try:
                    os.close(_pty_master_fd)
                except OSError:
                    pass
            if self._active_process is process:
                self._active_process = None

    async def analyze_code_with_thinking(self, prompt: str, max_tokens: int = 4096,
                                         images: Optional[List[str]] = None,
                                         thinking_level: str = "medium", cwd: Optional[str] = None,
                                         interactive: bool = False) -> AsyncGenerator[Dict[str, Any], None]:
        async for ev in self.analyze_code(prompt, max_tokens, images, thinking_level, cwd, interactive):
            yield ev

# Backward-compat alias
CLIProvider = BaseCLIProvider
