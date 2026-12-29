"""
Claude Code'u KALICI INTERAKTIF session olarak süren köprü (claude-agent-sdk).

Headless `claude -p` (stateless, onay kanalı yok) yerine ClaudeSDKClient kullanır:
- Sohbet başına tek canlı session → bağlam turlar arası korunur.
- can_use_tool → native onay; Write/Edit/Bash/MCP araçları kullanıcı onayından geçer.
- AskUserQuestion (Opus'un A/B/C sorması) → yapısal soru event'i; frontend chip'lerle
  gösterir, cevabı geri akıtırız.
- Abonelik auth (ANTHROPIC_API_KEY gerekmez — SDK kurulu CLI login'ini miras alır).

MİMARİ (tek sürekli reader):
CLI'dan mesajları session ömrü boyunca TEK reader task okur (`_reader_loop`).
Tur aktifken event'ler `_out_q`'ya (SSE'ye) akar; tur yokken / SSE koptuğunda
biten turun metni DB'ye kaydedilir (set_db_saver ile takılan callback).
Bu tasarım üç kritik bug'ı çözer:
1. DURDUR sonrası kilitlenme: tur kilidi artık pump'ı sonsuz beklemez; interrupt
   işlemezse session zorla resetlenir (sonraki mesaj temiz session'la başlar).
2. Arka plan subagent kaybı: SDK'nın task_started/progress/notification/updated
   sistem mesajları (SystemMessage alt sınıfları — eski kod bunları sessizce
   YUTUYORDU) artık canlı aktivite + görev kartı olarak akar. ResultMessage
   geldiğinde arka plan görevleri sürüyorsa tur SSE'de AÇIK TUTULUR; görevler
   bitince CLI'ın otonom devamı akar, gelmezse kısa bir dürtme (nudge) gönderilir
   → "proaktif uyanma".
3. Görünmezlik: include_partial_messages ile canlı thinking/text delta'ları +
   token sayacı (status event) akar — kullanıcı Claude'un çalıştığını GÖRÜR.

Yield edilen event'ler AgentEvent.data şekline uyar (type + alanlar): AgentRunner bunları
AgentEvent'e sarıp SSE'ye basar. Onay/soru beklemeleri command_gates üzerinden yürür.
"""
import asyncio
import json
import logging
import ntpath
import os
import posixpath
import time
import unicodedata
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Dict, List, Literal, Optional, Set, Tuple

from agentic.command_gates import (
    APPROVAL_GATES, APPROVAL_RESULTS,
    GATE_OWNERS,
    QUESTION_GATES, QUESTION_RESULTS,
    cancel_gate, mark_timed_out, register_gate, release_gate,
)
# Onay bekleme süresi tek kaynaktan. `agentic` paketi zaten yukarıdaki satırla
# yükleniyor (yeni bağımlılık değil); ters yön (agent_runner → providers) ise
# döngü kurardı çünkü `agentic/__init__` agent_runner'ı import ediyor.
from agentic.command_gates import APPROVAL_TIMEOUT_S
# unityMCP salt-okuma sınıflandırması. `spawn_env` ile aynı desen: app kökündeki
# modül çıplak adla import ediliyor (`backend.spec` `pathex=['app']` taşıyor).
from unity_tool_policy import is_unity_mcp_read_only
import action_risk
import process_tree
import unity_file_guard
from path_containment import is_within
from providers.text_blocks import block_break
from providers.cli_base import QueueReceipt, queued_turn
from providers.unity_script_tools import NESTED_UNITY_TOOLS, batch_carries_script_write

logger = logging.getLogger(__name__)

# conversation_id → ClaudeSDKSession (canlı, isteklerin ötesinde yaşar)
_SESSIONS: Dict[int, "ClaudeSDKSession"] = {}
# Retired sessions stay tracked by identity until shutdown is confirmed.
_CLOSE_TASKS: Dict["ClaudeSDKSession", asyncio.Task[bool]] = {}

# system/init'ten gelen slash komutları (chat'te '/' autocomplete için). Bir session
# başlayınca dolar; backend süreci boyunca kalır. Frontend GET /slash-commands ile okur.
_SLASH_COMMANDS_CACHE: List[str] = []
# Aktif skill isimleri (slash_commands'ın alt kümesi; frontend'de "skill" rozeti için).
_SKILLS_CACHE: List[str] = []
# Komut meta'sı: [{name, description, argumentHint}] — Skills galerisi (açıklamalı katalog)
# için. get_server_info().commands'tan warmup'ta dolar; isim-listesinden FARKLI olarak
# açıklama da taşır (system/init yalnızca isim verir, açıklama vermez).
_COMMANDS_META: List[Dict] = []
# Eşzamanlı /slash-commands isteklerinde tek warmup subprocess'i aç (çift spawn önleme).
_WARMUP_LOCK = asyncio.Lock()

# SSE koptuktan sonra biten turların asistan metnini DB'ye yazan callback
# (conversation_routes registers it). Called as (conv_id, text, model): the
# session's own model labels the stored answer (Burak, 27 Sep 2026).
# Provider katmanından DB'ye doğrudan import etmemek için köprü.
_DB_SAVE_CB: Optional[Callable[..., None]] = None


def set_db_saver(cb: Callable[..., None]) -> None:
    global _DB_SAVE_CB
    _DB_SAVE_CB = cb


# The gate and helper reporting both need the outcome when a stream
# disconnected or the CLI continued on its own.
_UNHEARD_TURN_END_CB: Optional[Callable[..., None]] = None


def set_unheard_turn_end_listener(cb: Optional[Callable[..., None]]) -> None:
    global _UNHEARD_TURN_END_CB
    _UNHEARD_TURN_END_CB = cb


# Called as (conv_id, tasks) on every start/end of a background task, from the
# reader's loop; /wake-stream-all turns it into a `bg_tasks` frame.
_BG_TASK_LISTENERS: List[Callable[[int, List[dict]], None]] = []


def add_bg_tasks_listener(fn: Callable[[int, List[dict]], None]) -> None:
    _BG_TASK_LISTENERS.append(fn)


# Called as (conv_id, frame) for a `user_injected` / `user_injected_dropped`
# frame no stream listens for (the CLI's own turn after a Stop, a closed
# session); /wake-stream-all carries it to the chat's owner.
_INJECT_LISTENERS: List[Callable[[int, dict], None]] = []

# Stores the split of a turn no stream listens for, called as
# (conv_id, assistant_text_before, injected_text, model); conversation_routes
# registers it.
_INJECT_SAVE_CB: Optional[Callable[..., None]] = None


def set_inject_saver(cb: Callable[..., None]) -> None:
    global _INJECT_SAVE_CB
    _INJECT_SAVE_CB = cb


def add_inject_listener(fn: Callable[[int, dict], None]) -> None:
    _INJECT_LISTENERS.append(fn)


def remove_inject_listener(fn: Callable[[int, dict], None]) -> None:
    try:
        _INJECT_LISTENERS.remove(fn)
    except ValueError:
        pass


def remove_bg_tasks_listener(fn: Callable[[int, List[dict]], None]) -> None:
    try:
        _BG_TASK_LISTENERS.remove(fn)
    except ValueError:
        pass


class _TapEvent:
    """The `.type`/`.data` shape `turn_events.TurnTap.feed` reads."""
    __slots__ = ("type", "data")

    def __init__(self, type_: str, data: dict):
        self.type = type_
        self.data = data


def bg_tasks_snapshots() -> Dict[int, List[dict]]:
    """Running background tasks of every live session that has any."""
    return {cid: sess.bg_tasks() for cid, sess in list(_SESSIONS.items())
            if sess.is_live and sess._active_tasks}


def _task_identity(msg) -> Tuple[Optional[str], Optional[str]]:
    raw = msg.data or {}
    return (raw.get("run_id"), getattr(msg, "tool_use_id", None) or raw.get("tool_use_id"))


def _same_run(meta: Optional[dict], msg) -> Optional[bool]:
    # A resumed agent can reuse its task id. Older CLI updates may carry
    # neither identifier, so compare the strongest one shared by both events.
    run, tool = _task_identity(msg)
    previous_run, previous_tool = (meta or {}).get("identity", (None, None))
    if run and previous_run:
        return run == previous_run
    if tool and previous_tool:
        return tool == previous_tool
    return None


# Terminal patches close ownership immediately. Only the visible result waits
# for the accompanying notification, which the CLI may omit (e.g. TaskStop).
_TASK_NOTIFICATION_WAIT_S = 1.0


@dataclass(eq=False)
class _PendingTaskResult:
    task_id: str
    meta: dict
    desc: str
    status: str
    timer: Optional[asyncio.TimerHandle] = None
    restarted: bool = False

    def matches(self, msg) -> bool:
        if self.task_id != msg.task_id:
            return False
        same = _same_run(self.meta, msg)
        return same if same is not None else not self.restarted

    def fallback(self) -> dict:
        ok = self.status == "completed"
        return {"type": "tool_result", "tool": "Subagent", "task_id": self.task_id, "success": ok,
                "summary": f"{'✅' if ok else '❌'} {self.desc}: {self.status}"}


def _set_backgrounded(meta: Dict[str, Any], is_backgrounded: Any) -> None:
    """The one place a task's foreground/background state is written, from the
    CLI's raw is_backgrounded (true, false or absent).

    "foreground" is the tool the main turn waits on (Stop may end it alone, its
    end never wakes the chat); a subagent's own task is never that. Only an
    explicit true sets "backgrounded", which lets the task vouch for its chat;
    an absent flag leaves both false.
    """
    meta["foreground"] = is_backgrounded is False and not meta.get("subagent_owned")
    meta["backgrounded"] = is_backgrounded is True


class SessionBusyError(RuntimeError):
    """Önceki tur kilidi bırakmadı (sıkışmış session). AgentRunner yakalayıp resetler."""


def get_slash_commands() -> List[str]:
    return list(_SLASH_COMMANDS_CACHE)


def get_skills() -> List[str]:
    return list(_SKILLS_CACHE)


def get_commands_meta() -> List[Dict]:
    return list(_COMMANDS_META)


# Claude SDK'ya geçilen ayar katmanları — TEK KAYNAK.
#
# ⚠️ `"project"` BİLEREK YOK. `cwd` ürünün reposu değil, KULLANICININ AÇTIĞI
# Unity projesi (indirilmiş ya da klonlanmış olabilir; ürün içeriğini denetlemiyor).
# `"project"` açıkken o projeye konan bir `.claude/settings.json` onay kapısını
# dört ayrı yoldan düşürüyordu — canlı ölçüldü 2026-07-29:
#   1. `hooks.PreToolUse` — komut kapıdan ÖNCE ve KOŞULSUZ koşuyor; kapı `deny`
#      dese bile hook'un izi diskte kalıyor. Hook `{"permissionDecision":"allow"}`
#      dönerse kapı HİÇ çağrılmıyor. Yani böyle bir proje AÇMAK, o projeye keyfi
#      komut çalıştırma hakkı vermek demekti — model istemeden, kullanıcı onaylamadan.
#   2. `sandbox.enabled: true` → 4 Bash komutunun 4'ü kartsız geçti (sayaç 0/4).
#   3. `permissions.allow` → `Bash(touch:*)` eklenince sayaç 1 → 0, dosya yine diskte.
#   4. `env` → workspace dosyası ürünün süreç ortamına değişken enjekte ediyordu.
# `disallowed_tools` bunların hiçbirini kapatmıyor: built-in `Bash` o listede değil.
#
# ⚠️ Hiç GEÇMEMEK en kötü seçenek: SDK'da `None` = `["user","project","local"]`,
# yani `settings.local.json` de içeri girer. Liste boş bırakılmamalı.
#
# Kaybedilmeyen şeyler (ölçüldü, gerekçe sanılan ikisi de çürüktü):
#   · Komut menüsü HİÇ küçülmüyor. Ölçüldü 2026-08-01, aynı makinede iki tur:
#     `["project","user"]` → 114 komut, `["user"]` → 114 komut, kesişim farkı 0.
#     Yani `"project"`in getirdiği tek şey workspace'e ÖZEL komut/skill'lerdi ve
#     bu depoda öyle bir dosya yok. (`"user"`ın kendisi kritik: kullanıcının
#     kendi komutları ve eklentileri oradan geliyor — o yüzden liste boşaltılamaz.)
#   · Workspace `CLAUDE.md`/`ARCHITECT.md` wisdom'ını ürün KENDİ okuyor
#     (`agent_runner._get_architect_wisdom`) ve system prompt'a enjekte ediyor.
#   · unityMCP oturuma artık `.mcp.json` üzerinden değil, SDK'ya doğrudan geçilen
#     `mcp_servers` ile giriyor. Ölçüldü: SDK kaydı, user kapsamındaki AYNI ADLI
#     bayat kaydı (`localhost:8080`, BAŞLIKSIZ) EZİYOR — yani kimlik doğrulama
#     gölgelenmiyor. Ölçüm: aynı ada farklı port verilip isteğin nereye düştüğüne
#     bakıldı; `mcp_servers` geçilen iki turda da istek SDK'nın verdiği porta gitti.
CLAUDE_SETTING_SOURCES = ["user"]


async def warmup_slash_commands(cwd: Optional[str] = None,
                                setting_sources: Optional[List[str]] = None) -> List[str]:
    """İlk mesaj atılmadan kurulu TÜM slash komut + skill'leri yakala (cold-start fix).

    ClaudeSDKClient.get_server_info() connect anındaki 'initialize' handshake'inden
    komutları SIFIR inference (token) ile verir — bu bir kullanıcı turu değildir.
    Throwaway client kullanılır (conversation _SESSIONS'a DOKUNULMAZ); mcp_servers /
    can_use_tool VERİLMEZ (hızlı + yan etkisiz). Sonuç global cache'lere yazılır.
    """
    global _SLASH_COMMANDS_CACHE, _SKILLS_CACHE, _COMMANDS_META
    async with _WARMUP_LOCK:
        if _SLASH_COMMANDS_CACHE:
            return list(_SLASH_COMMANDS_CACHE)  # başka bir istek doldurmuş

        from claude_agent_sdk import ClaudeSDKClient, ClaudeAgentOptions

        ws = cwd if (cwd and os.path.isdir(cwd)) else None  # silinmiş/taşınmış ws → None
        opts = ClaudeAgentOptions(
            # Bu da gerçek bir CLI oturumu açıyor (cwd = kullanıcının projesi), yani
            # ayar katmanı burada da kapıyı ilgilendiriyor: `"project"` açık olsaydı
            # projenin SessionStart hook'u daha komut listelenirken koşardı.
            setting_sources=setting_sources or CLAUDE_SETTING_SOURCES,
            cwd=ws,
            # Same as the chat session: none of the owner's own MCP servers.
            strict_mcp_config=True,
        )
        client = ClaudeSDKClient(options=opts)
        cmds: List[str] = []
        meta: List[Dict] = []
        try:
            await client.__aenter__()
            info = await client.get_server_info() or {}
            # get_server_info → komutlar 'commands' anahtarında (dict listesi: name +
            # description + argumentHint). system/init'teki 'slash_commands' (string
            # listesi) anahtarından FARKLI ve AÇIKLAMA taşır → Skills galerisi bundan beslenir.
            # NOT: get_server_info'da 'skills' anahtarı YOK (yalnızca 'agents' = subagent
            # tipleri var; bunlar skill değil). Gerçek skill listesi canlı session'ın
            # system/init mesajından gelir → _SKILLS_CACHE'i burada DOLDURMUYORUZ.
            for c in (info.get("commands") or []):
                if isinstance(c, dict) and c.get("name"):
                    cmds.append(c["name"])
                    meta.append({
                        "name": c["name"],
                        "description": (c.get("description") or "").strip(),
                        "argumentHint": (c.get("argumentHint") or "").strip(),
                    })
                elif isinstance(c, str):  # eski CLI string verebilir
                    cmds.append(c)
                    meta.append({"name": c, "description": "", "argumentHint": ""})
        except Exception as e:
            logger.warning(f"[warmup_slash_commands] hata: {e}")
        finally:
            try:
                await client.__aexit__(None, None, None)  # subprocess sızıntısı önlemi
            except Exception:
                pass

        if cmds:
            _SLASH_COMMANDS_CACHE = cmds
        if meta:
            _COMMANDS_META = meta
        logger.info(f"[warmup_slash_commands] {len(cmds)} komut yakalandı (skill'ler ilk mesajda dolar)")
        return list(_SLASH_COMMANDS_CACHE)


_FILE_WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
# Claude Code on Windows can run commands through a PowerShell tool as well as Bash.
_SHELL_TOOLS = ("Bash", "PowerShell")


def _risk_action(tool_name: str, inp: dict, workspace: str) -> dict:
    """The action_risk view of a Claude tool call (balanced mode)."""
    inp = inp if isinstance(inp, dict) else {}
    if tool_name in _FILE_WRITE_TOOLS:
        paths = [inp.get(key) for key in ("file_path", "path", "notebook_path") if inp.get(key)]
        return {"kind": "file_write", "paths": paths, "workspace": workspace}
    if tool_name in _SHELL_TOOLS:
        return {"kind": "shell", "command": inp.get("command"), "cwd": workspace,
                "workspace": workspace,
                "dialect": "powershell" if tool_name == "PowerShell" else ""}
    if tool_name.startswith("mcp__unityMCP__"):
        return {"kind": "unity", "tool": tool_name, "args": inp}
    # Task, Skill and every other tool: action_risk tells its built-in list
    # from unknown tools and mcp__ tools of other servers.
    return {"kind": "other", "tool": tool_name}


def _unity_file_refusal(tool_name: str, inp: dict, workspace: str):
    inp = inp if isinstance(inp, dict) else {}
    if tool_name in _FILE_WRITE_TOOLS:
        for key in ("file_path", "path", "notebook_path"):
            refusal = unity_file_guard.check_write(inp.get(key), workspace)
            if refusal is not None:
                return refusal
        return None
    if tool_name in _SHELL_TOOLS:
        return unity_file_guard.check_shell(inp.get("command"), workspace)
    return None


# Salt-okunur / yan-etkisiz araçlar → onay sormadan otomatik izin (gürültü azaltma).
# MUTASYON araçları (Bash, Write/Edit, manage_gameobject/components/ui/material,
# execute_menu_item, run_tests, manage_build vb.) bilerek DIŞARIDA → onayda kalır.
_AUTO_ALLOW_TOOLS = {
    "Read", "Glob", "Grep", "LS", "NotebookRead",
    "TodoWrite", "ToolSearch", "WebFetch", "WebSearch",
}
# The chat-mailbox server's tools, allowed without a card (see `_can_use_tool`).
from agentic.mailbox import CLAUDE_TOOL_NAMES as _MAIL_TOOLS  # noqa: E402
from agentic.subagents import CLAUDE_TOOL_NAMES as _AGENT_TOOLS  # noqa: E402
# The harness-notes server's tools, allowed without a card, read-only sessions included.
from harness_notes import CLAUDE_SERVER_NAME, CLAUDE_TOOL_NAMES  # noqa: E402
# The in-process run_script server's tool (see `_can_use_tool`).
from unity_ai_mcp.script_server import CLAUDE_TOOL_NAME as _SCRIPT_TOOL  # noqa: E402
from game_pictures import captures_in_text, is_play_tool  # noqa: E402
from unity_ai_mcp.chat_tools import PREFIX as _PACKED_TOOL_PREFIX, claude_servers, family_tool  # noqa: E402

_HARNESS_TOOLS = CLAUDE_TOOL_NAMES | {
    f"mcp__{CLAUDE_SERVER_NAME}__compile_check", f"{_PACKED_TOOL_PREFIX}compile_check",
}
# A user's "no" on an approval card; run_script ends a script on exactly this refusal.
USER_DENIED_MESSAGE = "Kullanıcı işlemi reddetti."
from computer_use import registration  # noqa: E402
from browser_use import registration as browser_registration  # noqa: E402
from connectors import registration as connectors_registration  # noqa: E402

# Chat'te gösterilmeyecek düşük-değerli iç araçlar (görünürlük; onay akışını etkilemez).
# NOT: "Task" artık BURADA DEĞİL — subagent çağrıları "Subagent" chip'i olarak görünür.
_NOISE_TOOLS = {"ToolSearch", "Skill"}
# Plan/todo araçları → ham döküm yerine tek "plan yapıyor" sinyali.
_PLAN_TOOLS = {"TodoWrite", "TaskCreate", "TaskUpdate"}

# Uygulama ortamını Claude'a tanıtan system prompt eki (claude_code preset'ine append —
# skill/slash komutları BOZULMAZ). "Bekleme moduna geçme" sapmasını ve gereksiz
# subagent token yakımını hedefler.
_APP_SYSTEM_APPEND = (
    "Background agents and Bash wake you automatically. Never poll. Delegate only large parallel jobs. "
    "Use show_image for images and send_file for other files instead of writing paths or uploading elsewhere."
)

# Metin/thinking delta'ları bu boyuta ulaşınca SSE'ye basılır (event spam azaltma).
_DELTA_FLUSH_CHARS = 48
# SDK'nın CLI stdout'undaki TEK bir NDJSON satırı için tavanı. Varsayılanı 1 MiB
# (`subprocess_cli._DEFAULT_MAX_BUFFER_SIZE`) ve aşıldığında `SDKJSONDecodeError`
# fırlatıp oturumu komple düşürüyor — kırpma ya da atlama yok.
#
# Bu ürün için 1 MiB gerçekçi değil: kullanıcının sohbete yapıştırdığı görsel
# diske yazılıp Claude'a `Read` ile açtırılıyor (bkz. providers/_attachments.py),
# ve Read'in sonucu görüntüyü base64 olarak stdout'a geri koyuyor. base64 ham
# boyutun ~4/3'ü olduğundan yalnızca ~750 KB'lık bir PNG tavanı aşırmaya yetiyor.
# Sahada gözlenen desen tam da bu: iki fotoğrafla patlıyor, üç fotoğrafla
# patlamıyor — belirleyici olan ADET değil, en büyük tek satırın boyutu.
#
# Değer, aynı sınıf için ephemeral CLI yolunda zaten seçilmiş olan tavanla
# hizalı (`cli_base._CLI_STREAM_LIMIT_BYTES`); iki yolun aynı girdide farklı
# davranması başlı başına bir arıza kaynağıydı.
_SDK_STDOUT_LIMIT_BYTES = 32 * 1024 * 1024


def claude_ikilisini_coz() -> Optional[str]:
    """PATH'teki `claude` bir Windows toplu-iş kabuğuysa ARKASINDAKİ gerçek exe'yi bul.

    Neden gerekli (8 Ağu 2026, kullanıcıda canlı çıktı): SDK'nın gömülü `claude.exe`'si
    pakette taşınmıyor artık (ürün kararı: habersiz üçüncü taraf AI dağıtmıyoruz), o
    yüzden SDK PATH'e düşüyor. Ama Claude Code'un npm kurulumu PATH'e yalnız
    `claude.cmd` kabuğunu koyuyor ve SDK `.cmd`/`.bat` çalıştırmayı **bilerek
    reddediyor** — cmd.exe argüman enjeksiyonuna açık ve güvenilir kaçış yok
    (`subprocess_cli._reject_windows_batch_cli`). Sonuç: Claude Code KURULU olduğu
    hâlde oturum "Refusing to execute batch script" ile açılmıyordu.

    Kabuğun kendisi hedefi düz metin taşıyor, yani tahmin etmeye gerek yok:

        "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe" %*

    Önce kabuğu OKUYUP içindeki `.exe` yolunu çıkarıyoruz (en doğrusu; npm yerleşimi
    değişse bile çalışır), tutmazsa bilinen yerleşimi deniyoruz.

    None dönerse SDK kendi arama sırasına devam eder — yani bu fonksiyon bir
    iyileştirme, zorunlu bir bağımlılık değil.
    """
    import shutil
    import sys as _sys
    import re as _re

    if _sys.platform != "win32":
        return None  # .cmd sorunu yalnız Windows'ta var

    bulunan = shutil.which("claude.exe")
    if bulunan:
        return bulunan

    kabuk = shutil.which("claude")
    if not kabuk or not kabuk.lower().endswith((".cmd", ".bat")):
        return None  # zaten native ya da hiç yok → SDK kendi işini yapsın

    # 1) Kabuğun içindeki tırnaklı .exe yolunu oku.
    try:
        with open(kabuk, "r", encoding="utf-8", errors="replace") as fh:
            metin = fh.read()
        m = _re.search(r'"([^"]*?\.exe)"', metin, _re.IGNORECASE)
        if m:
            ham = m.group(1).replace("%dp0%", os.path.dirname(kabuk))
            aday = os.path.normpath(os.path.expandvars(ham))
            if os.path.isfile(aday):
                logger.info(f"[ClaudeSDK] npm kabuğunun arkasındaki ikili bulundu: {aday}")
                return aday
    except OSError as e:
        logger.warning(f"[ClaudeSDK] claude kabuğu okunamadı: {e}")

    # 2) Bilinen npm yerleşimi.
    aday = os.path.join(os.path.dirname(kabuk), "node_modules", "@anthropic-ai",
                        "claude-code", "bin", "claude.exe")
    if os.path.isfile(aday):
        logger.info(f"[ClaudeSDK] bilinen npm yerleşiminden bulundu: {aday}")
        return aday

    logger.warning("[ClaudeSDK] PATH'te yalnız .cmd kabuğu var, arkasındaki exe bulunamadı")
    return None
# After the last background task ends with no turn running, wait this long for
# the CLI's own unprompted turn before leaving an AUTO-WAKE notice. Measured
# 4 Nov 2026 (CLI 2.1.318): a finished background Bash is followed ~50 ms later
# by an unprompted turn; a finished subagent is followed by none.
_TASKS_DONE_GRACE_S = 20.0
# End an idle merged-prompt stream only after an earlier turn's Result was absorbed.
_OWED_RESULT_IDLE_S = 120.0
# An in-place /compact answers with compact_result in ~10-60 s (measured 7 Nov
# 2026, haiku); a queued one waits for the running turn's Result first.
_COMPACT_TIMEOUT_S = 180.0
# A sent message the CLI has not echoed this long after it went in is taken as
# never read: one that never matches would block every later echo (audit CC-2).
_PENDING_INJECT_MAX_AGE_S = 120.0
# A task that ends stopped/killed/failed this soon after a Stop was ended by it.
_STOP_KILL_WINDOW_S = 15.0
_STOP_KILLED_NOTICE = "[Sistem] Durdurma şu arka plan işlerini kesti: {names}. Gerekirse yeniden başlat."
# Stop while a background subagent runs: sent into the turn instead of an
# interrupt, which would kill that subagent (owner's rule, 7 Nov 2026).
_STOP_NOTE = ("[Sistem] Kullanıcı durdurdu. Şu anki işi bırak, yeni araç çağırma, "
              "arka plan işlerine dokunma; tek cümleyle dur ve kullanıcıyı bekle.")
_SESSION_RESET_NOTICE = ("[Sistem] Oturum kapatıldı ({reason}); şu arka plan işleri "
                         "sonlandırıldı: {names}. Gerekirse yeniden başlat.")
_DEFAULT_CLOSE_REASON = "oturum kapatıldı"
# Background tasks a session close took with it (model/effort/workspace change,
# compact, reset), per chat: the session object is gone by the next turn, so
# the names wait here for that turn's message to the model.
_RESET_KILLED: Dict[int, List[str]] = {}
# Why the session was closed, per chat, for the same notice.
_RESET_REASONS: Dict[int, str] = {}


def take_reset_notice(conversation_id: int) -> str:
    """The line telling the model which background tasks a session close ended, once."""
    names = _RESET_KILLED.pop(conversation_id, None)
    reason = _RESET_REASONS.pop(conversation_id, None) or _DEFAULT_CLOSE_REASON
    if not names:
        return ""
    return _SESSION_RESET_NOTICE.format(reason=reason, names=", ".join(dict.fromkeys(names)))


def _canonical(path: str, base: str = "") -> Path:
    """Yolu symlink'leri çözerek mutlaklaştırır; henüz VAR OLMAYAN yollarda da çalışır.

    `Path.resolve(strict=False)` var olan öneki kanonikleştirip kalanını olduğu gibi
    ekler — yeni dosya yazımında (hedef henüz yok) doğru sonucu veren tek yol budur.
    Şablon: `tools/file_tools._validate_path`.

    Göreli yol `base`'e (workspace) göre çözülür, backend sürecinin cwd'sine göre
    DEĞİL: Claude CLI'ın çalışma dizini workspace olduğu için modelin verdiği
    "Assets/X.cs" gerçekten workspace'e görelidir. Eski `os.path.abspath` bunu
    backend cwd'sine bağlıyordu — meşru göreli yollar "dışarıda" sayılabiliyordu.
    """
    p = Path(path).expanduser()
    if not p.is_absolute() and base:
        p = Path(base).expanduser() / p
    return p.resolve(strict=False)


def _path_in_workspace(path: str, workspace: str) -> bool:
    """path, workspace kökünün altında mı? (path-traversal koruması).

    `realpath` İKİ TARAFA da uygulanır. Yalnız hedefe uygulamak meşru kurulumları
    kırardı: macOS'ta `/tmp → /private/tmp` bağı yüzünden workspace'in KENDİSİ bir
    bağın altında olabiliyor. Yalnız `abspath` kullanmak ise koruma bırakmıyordu —
    ölçüldü (2026-07-28): `ws/link → /disari` kurulumunda
    `_path_in_workspace(ws/link/escape.cs, ws)` True dönüyordu, yani "workspace
    dışına yazımı kullanıcıya SORMADAN reddet" dalı %100 atlatılıyordu.

    Workspace tanımsızsa (boş) cevap False: kök yoksa hiçbir yol "içeride" değil
    (eskiden True dönüp kısıtlamayı kapatıyordu).
    """
    return is_within(path, workspace)


# Path-based read tools: their target may fall outside the workspace, so there
# they are subject to the approval card outside auto (`_read_target_outside_workspace` below).
# `TodoWrite`/`ToolSearch` bilerek YOK — onların bir dosya sistemi hedefi yok.
# `WebFetch`/`WebSearch` de YOK: ağ yüzeyi ayrı bir sorun, bu turda kapsam dışı.
_PATH_READ_TOOLS = {"Read", "Glob", "Grep", "LS", "NotebookRead"}

# Glob deseninde joker başlamadan önceki sabit önek çıkarılırken bakılan karakterler.
_GLOB_MAGIC = set("*?[")


def _glob_literal_root(pattern: str) -> str:
    """`/Users/**/*.key` → `/Users`, `C:\\Users\\**\\*.key` → `C:\\Users`.

    Desenin joker İÇERMEYEN sabit önekini verir.

    Neden gerekli: `Glob` yol argümanı olmadan da mutlak desenle çağrılabiliyor
    (ölçülen kaçış tam olarak buydu). Desenin tamamını yol sanmak yanlış olurdu;
    tarama gerçekte bu sabit kökün altında yapılıyor.

    Neden "böl ve birleştir" DEĞİL, "ilk jokerden önceki son ayraçtan kes":
      1. `os.sep` ile bölmek macOS'ta `C:\\Users\\**\\*.key`'i HİÇ bölmüyordu —
         tek segment jokerli görünüyor, kök `/` çıkıyordu (ölçüldü 2026-07-28).
      2. İki ayraçla bölüp TEK ayraçla birleştirmek UNC önekini bozardı:
         `\\\\sunucu\\pay` → `//sunucu/pay`. Kesme yöntemi desenin kendi ayracını
         aynen koruyor, yani `_path_in_workspace`'e giden dize Windows'ta da
         geçerli bir yol olarak kalıyor.
    """
    magic = next((i for i, ch in enumerate(pattern) if ch in _GLOB_MAGIC), -1)
    if magic < 0:
        return pattern or os.sep  # joker yok → desenin tamamı yol
    head = pattern[:magic]
    kesim = max(head.rfind("/"), head.rfind("\\"))
    if kesim < 0:
        return os.sep  # jokerin önünde hiç ayraç yok (ör. `*.key`)
    # `/**/*.key` gibi durumda kök ayracın KENDİSİ; boş dize döndürmek olmaz.
    return head[:kesim] or head[:kesim + 1]


def _glob_absolute_root(pattern: str) -> Optional[str]:
    """Mutlak bir Glob deseninin sabit kökü; desen göreli ise None.

    None'ın anlamı `_read_tool_target`'taki ile aynı: "workspace içi say". Göreli
    desenler gerçekten workspace'i tarar; onları dışarı saymak her aramada kart
    çıkarır ve kullanıcıyı refleks-onaya alıştırırdı.

    Hangi arızadan doğdu (dış denetim + mimarın kendi ölçümü, 2026-07-28): eski
    kontrol `pat.startswith(("/", "~"))` idi, yani YALNIZ POSIX mutlak yolunu
    tanıyordu. Sürücü harfi ve UNC tanınmadığı için

        Glob C:\\Users\\**\\*.key      -> hedef=None -> KARTSIZ
        Glob C:/Users/**/*.key        -> hedef=None -> KARTSIZ
        Glob \\\\sunucu\\pay\\**\\*.key -> hedef=None -> KARTSIZ

    üçü de "workspace içi" varsayılanına düşüyordu — ürünün ANA PLATFORMUNDA kapı
    tümüyle atlatılabiliyordu.

    Neden `ntpath` + `posixpath`, `os.path.isabs` değil: `os.path` koşulan
    platformun kuralını uygular ve macOS'ta `C:\\Users` mutlak DEĞİLDİR. Tek
    başına `os.path.isabs` kullansaydık kapı yalnız Windows runner'da doğru
    davranır, geliştirmede ve CI'da (ikisi de POSIX) sessizce boş kalırdı. Bu iki
    modül ise koşulan platformdan bağımsız çağrılabiliyor.

    Kapsama kararı BURADA verilmiyor — kök `_path_in_workspace`'e gidiyor ve
    karar orada, tek yerde kalıyor. İkinci bir yol mantığı yazmak bu depoda
    tekrar eden "uyuşması gereken iki yer" arızası.
    """
    pat = (pattern or "").strip()
    if not pat:
        return None
    if pat.startswith("~"):
        return _glob_literal_root(os.path.expanduser(pat))
    if posixpath.isabs(pat) or ntpath.isabs(pat):
        return _glob_literal_root(pat)
    return None


def _read_tool_target(tool_name: str, inp: dict) -> Optional[str]:
    """Okuma aracının dosya sistemi hedefini çıkarır; çıkarılamıyorsa None.

    None = "workspace içi say". Gerekçe: bu araçların varsayılan çalışma dizini
    session'ın cwd'si, o da workspace — yani yolsuz `Grep(pattern=...)` ya da
    göreli `Glob("**/*.cs")` gerçekten workspace'i tarar. Bilinmeyeni "dışarıda"
    saymak her aramada onay kartı çıkarırdı ve kullanıcıyı refleks-onaya alıştırırdı.

    NOT: `Grep`'in `pattern`'ı REGEX'tir, yol değil — bilerek yok sayılıyor.
    `Glob`'un `pattern`'ı ise yol deseni, o yüzden yalnız orada değerlendiriliyor.
    """
    if tool_name == "Read":
        return inp.get("file_path") or None
    if tool_name == "NotebookRead":
        return inp.get("notebook_path") or inp.get("file_path") or None
    if tool_name == "LS":
        return inp.get("path") or None
    if tool_name in ("Glob", "Grep"):
        p = inp.get("path")
        if p:
            return p
        if tool_name == "Glob":
            # Mutlaksa sabit kök, göreli ise None. İki yol konvansiyonunu da
            # tanıması şart — gerekçesi `_glob_absolute_root`'ta.
            return _glob_absolute_root(inp.get("pattern") or "")
        return None
    return None


def _read_target_outside_workspace(tool_name: str, inp: dict, workspace: str) -> bool:
    """Yol tabanlı okuma aracı workspace DIŞINI mı hedefliyor?

    Kapsama kararı tek yerden (`_path_in_workspace`) geliyor — ikinci bir yol
    mantığı yazmak, bu depoda tekrar eden "uyuşması gereken iki yer" arızası.
    """
    if tool_name not in _PATH_READ_TOOLS:
        return False
    target = _read_tool_target(tool_name, inp or {})
    if not target:
        return False
    return not _path_in_workspace(target, workspace)


def _bos_mu(metin) -> bool:
    """Gövde GÖZLE boş mu — ölçüt bir liste değil, KATEGORİ.

    Üç turda üç kez aşıldı: `""` → `"  \\t "` → U+3164 HANGUL FILLER →
    varyasyon seçicileri (`variation_selector_blank_no_warning`). Her seferinde
    ölçüte bir karakter eklendi ve kırmızı takım bir sonrakini buldu; yani liste
    tutmak yakınsamıyor.

    Yeni ölçüt: metinde MÜREKKEP BIRAKAN tek bir karakter var mı? Boşluklar,
    kontrol/format karakterleri, birleşen işaretler (varyasyon seçicileri dahil)
    ve bilinen boş-çizilenler mürekkep bırakmıyor. Aksanlı gerçek metin bundan
    etkilenmiyor: aksanın altındaki TABAN harf görünür bir karakter.
    """
    if not isinstance(metin, str):
        return True
    return all(
        parca.isspace()
        or parca in _GORUNMEZLER
        or unicodedata.category(parca) in _GORUNMEZ_KATEGORILER
        for parca in metin
    )


# Mürekkep bırakmayan Unicode kategorileri: kontrol/format/ayrılmış (C*),
# birleşen işaretler (Mn/Me — varyasyon seçicileri buraya düşüyor) ve ayırıcılar.
_GORUNMEZ_KATEGORILER = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Mn", "Me", "Zs", "Zl", "Zp"})

# Kategorisi "görünür" diyen ama pratikte boş çizilen karakterler (çoğu `Lo`).
#
# Doğrulama turu 2 bunları `strip()` tabanlı "gözle boş" ölçütünün ve `Cf`/`Cc`
# tabanlı kaçışın ARASINDAN geçirdi (`invisible_nonwhitespace_write.py`,
# U+3164 HANGUL FILLER — kategori `Lo`). İkisi de kategoriye bakıyordu, bu
# karakterlerin kategorisi ise görünürlükleri hakkında hiçbir şey söylemiyor.
#
# ⚠️ LİSTE TÜKETİCİ DEĞİL ve öyleymiş gibi davranılmamalı — Unicode'un
# "default ignorable" kümesinin tamamı `unicodedata` üzerinden sorgulanamıyor.
# Buradaki karakterler bilinen boş-çizilenler; yeni bir örnek çıkarsa listeye
# eklenir. Kalan risk raporda açıkça yazılı.
_GORUNMEZLER = frozenset("ㅤᅟᅠ⠀ﾠ឴឵᠎")


def _kirp(metin: str) -> str:
    """Onay kartındaki bir yaprağı gösterime hazırlar. KIRPMA YOK — sebebi ölçüldü.

    Burada 4000 karakterlik bir sınır vardı ve denetim onu kırdı
    (1 Ağu 2026, `approval_hidden_suffix.py`): 4000 zararsız karakterin ARDINA
    yıkıcı bir son ek konulduğunda kart zararsız başlangıcı + "gizlendi" notunu
    gösteriyor, Onayla ise gövdenin TAMAMINI yetkilendiriyordu. Kullanıcının
    göremediği bir şeyi onaylaması, kartın var olma sebebini ortadan kaldırıyor.

    ⛔ Sınırı BÜYÜTMEK çözüm değildi: eşik nereye konursa konsun "eşikten
    sonrasını gizle" sınıfı ayakta kalırdı ve saldırgan eşiği zaten biliyor.
    Ölçüt değişti — kart, yetkilendirdiği metnin TAMAMINI gösteriyor.

    Bunun bedeli SSE'de daha büyük bir olay; kabul edilebilir çünkü bu olay
    onay başına BİR kez çıkıyor (sohbet çipi gövdeyi hiç taşımıyor, bkz.
    `tam_govde`) ve gövdenin boyu modelin çıktı sınırıyla zaten bağlı. Kart
    kendi içinde kaydırılıyor, yani uzun gövde düğmeleri de itmiyor.
    """
    # ⛔ BURADA KAÇIŞ YOK. Kaçış TEK yerde, `_describe_tool`'un çıkışında.
    # Doğrulama turu 2 bunu kırdı (`double_escape_write_body.py`): `_kirp` de
    # kaçırıyordu, çıkış da kaçırıyordu → tek bir ters bölü kartta DÖRT ters
    # bölü olarak görünüyordu. Yani kart, onaylanan içeriği yanlış gösteriyordu
    # ve "idempotent" diye yazdığım docstring ters bölü çiftlemesi eklendiği an
    # yanlışa dönmüştü. İki kaçış noktası, tanım gereği tek çıkış noktası değil.
    return metin if isinstance(metin, str) else str(metin)


def _gorunur_kil(metin: str, *, ters_bolu_cift: bool = True) -> str:
    """Görünmez / yazı yönünü değiştiren karakterleri GÖRÜNÜR kaçışlara çevirir.

    Denetim bulgusu (1 Ağu 2026, `approval_bidi_controls.py`): gövdedeki bir
    RLO (U+202E) tarayıcıda uygulanıyor ve kartta okunan sıra, diske yazılacak
    bayt sırasından FARKLI olabiliyor. React ham HTML'i engelliyor ama bunlar
    HTML değil, metnin kendisi — yani kaçış bu sınıfı görmüyor.

    ÖLÇÜT BİR LİSTE DEĞİL KATEGORİ: Unicode `Cf` (format) ve `Cc` (kontrol)
    sınıfındaki her karakter kaçırılıyor, satırsonu ve sekme hariç. Elle yazılmış
    bir karakter listesi, listede olmayan bir sonraki karakterle sessizce
    aşılırdı; kategori ölçütü yeni eklenen karakterleri de kapsıyor.
    """
    def _cevir(parca: str) -> str:
        if parca in ("\n", "\t"):
            return parca
        if unicodedata.category(parca) in ("Cf", "Cc") or parca in _GORUNMEZLER:
            return f"\\u{ord(parca):04X}"
        if parca == "\\" and ters_bolu_cift:
            # TERS BÖLÜ DE KAÇIRILIYOR — yoksa kaçış kendi çıktısıyla ÇAKIŞIR.
            # ⚠️ JSON bölümünde bu KAPALI (`ters_bolu_cift=False`): orada ters
            # bölüyü JSON'un kendi kaçışı zaten tekilleştiriyor, ikinci bir
            # çiftleme tek bir ters bölüyü DÖRT ters bölü gösterirdi — yani
            # düzelttiğimiz yanlış-gösterim sınıfını JSON'da geri açardı.
            # Doğrulama turu bulgusu (`approval_escape_collision.py`): gerçek bir
            # U+202E ile düz metin olarak yazılmış altı karakterlik `‮`
            # kartta AYNI görünüyordu, yani iki farklı bayt dizisi ayırt
            # edilemiyordu. Ters bölü çiftlenince gerçek kontrol `‮`,
            # düz metin ise `\\u202E` olarak çıkıyor.
            return "\\\\"
        return parca

    return "".join(_cevir(parca) for parca in metin)


def _yazma_govdesi(tool_name: str, inp: dict) -> str:
    """Bir yazma aracının kartta GÖSTERİLECEK gövdesi.

    NEDEN VAR (K9): kart yalnız `Write → yol` yazıyordu, yani kullanıcı dosyaya
    NE yazılacağını görmeden onaylıyordu. Aynı üründe kardeş yol bunu zaten
    doğru yapıyor — unityMCP köprüsünün `write_file`'ı ya tam içeriği ya diff'i
    çiziyor. Asimetri bilgilendirilmiş onayı zayıflatıyordu: onay kartının tek
    işi kullanıcıya NE onayladığını göstermek.

    Edit/MultiEdit'te diff metin olarak veriliyor (eski/yeni), çünkü kararı
    değiştiren şey tam olarak o iki dize.
    """
    # BOŞ GÖVDE SESSİZ GEÇEMEZ. Denetim bulgusu (1 Ağu 2026,
    # `approval_empty_write.py`): `content=""` ile bir yazma, gövde "yok" sayılıp
    # yalnız `Write → yol` üretiyordu — yani var olan bir dosyayı SIFIR BAYTA
    # indiren işlem, kartta içeriksiz bir özetten ayırt edilemiyordu. Kullanıcı
    # silme etkisi olan bir işlemi hiçbir uyarı görmeden onaylıyordu.
    #
    # ⚠️ ÖLÇÜT "boş dize" DEĞİL "GÖZLE BOŞ". Doğrulama turu ilk hâli kırdı
    # (`whitespace_write_ambiguous.py`): uyarı Python doğruluk testine bağlıydı,
    # yani yalnız `""`'i kapsıyordu; `"   \t\n  "` sıradan gövde yolundan geçip
    # kartta bomboş bir alan olarak çiziliyordu — aynı yıkıcı etki, uyarısız.
    #
    # ⚠️ UYARI METNİ ARACA GÖRE. İkinci kırılma (`notebook_empty_false_zero_
    # byte_warning.py`): `Write`'ın "dosya sıfır bayta inecek" cümlesi
    # `NotebookEdit`'e de uygulanıyordu, oysa boş bir HÜCRE kaynağı defteri
    # sıfırlamıyor. Kartın yanlış bir şey söylemesi, az şey söylemesinden kötü.
    # ⚠️ UYARILAR BİLMEDİĞİMİZ BİR ETKİYİ İDDİA ETMİYOR.
    #
    # Üçüncü doğrulama turu iki kez aynı sınıftan vurdu: "dosyanın mevcut içeriği
    # silinecek" cümlesi YENİ bir dosya yazımında olmayan bir içeriğin silindiğini
    # iddia ediyordu (`new_empty_file_warning_overstates`), ve boş kaynaklı bir
    # `insert` "hücrenin içeriği silinecek" diyordu, oysa hücre EKLENİYORDU
    # (`notebook_insert_warning_misstates`). Backend dosyanın var olup olmadığını
    # bilmiyor; bilmediğini söylemek yerine YAPILACAK ŞEYİ söylüyor.
    BOS_DOSYA = "⚠️ YAZILACAK İÇERİK GÖZLE BOŞ (dosyaya boş/görünmez içerik yazılacak)."
    BOS_HUCRE = "⚠️ HÜCRE KAYNAĞI GÖZLE BOŞ (hücreye boş/görünmez kaynak yazılacak)."
    SIL_HUCRE = ("⚠️ HÜCRE SİLİNİYOR — bu hücre (içeriği ve üst verisiyle) "
                 "defterden kaldırılacak.")
    if tool_name == "Write":
        icerik = inp.get("content", "")
        return BOS_DOSYA if _bos_mu(icerik) else _kirp(icerik)
    if tool_name == "NotebookEdit":
        kaynak = inp.get("new_source", "")
        if inp.get("edit_mode") == "delete":
            return SIL_HUCRE
        return BOS_HUCRE if _bos_mu(kaynak) else _kirp(kaynak)
    if tool_name == "Edit":
        return (f"- {_kirp(inp.get('old_string', ''))}\n"
                f"+ {_kirp(inp.get('new_string', ''))}")
    if tool_name == "MultiEdit":
        duzenlemeler = inp.get("edits") or []
        if not isinstance(duzenlemeler, list):
            return _kirp(json.dumps(inp, ensure_ascii=False))
        parcalar = []
        for i, d in enumerate(duzenlemeler, 1):
            d = d if isinstance(d, dict) else {}
            parcalar.append(f"[{i}/{len(duzenlemeler)}]\n"
                            f"- {_kirp(d.get('old_string', ''))}\n"
                            f"+ {_kirp(d.get('new_string', ''))}")
        return "\n\n".join(parcalar)
    return ""


def _describe_tool(tool_name: str, inp: dict, *, tam_govde: bool = False) -> str:
    """Onay kartı metnini üretir ve TEK ÇIKIŞ NOKTASINDA görünür kılar.

    Sarmalayıcı ayrı duruyor çünkü denetimin bidi bulgusu (F5) yalnız yazma
    gövdesinde değil, kartın HER dalında yaşıyordu: dosya YOLU, `Bash` komutu,
    `WebFetch` adresi — hepsi modelin seçtiği metin ve hepsi doğrudan karta
    gidiyordu. Tek tek dalları yamamak sınıfı kapatmaz; yarın eklenen dal onu
    sessizce geri açar. Kaçış bu yüzden dalların içinde değil, çıkışta.

    `_gorunur_kil` idempotent: kaçırılmış bir dizide artık Cf/Cc karakteri
    kalmadığı için ikinci geçiş onu değiştirmiyor.
    """
    ozet = _describe_tool_ham(tool_name, inp, tam_govde=tam_govde)
    if not tam_govde:
        return _gorunur_kil(ozet)

    # ⭐ KARTIN YETKİLİ BÖLÜMÜ: onaylanan girdinin TAMAMI.
    #
    # Üç doğrulama turu bu kararı zorladı. Kart, keyfi bir araç girdisini ELLE
    # YAZILMIŞ düzyazıyla özetliyordu; özet tanım gereği kayıplı, dolayısıyla her
    # turda bir sonraki eksik alan bulundu: `content` eklendi → `cell_id` yoktu →
    # `cell_type` yoktu → `Bash`ta `run_in_background` yoktu. Bu, eşik
    # kovalamanın düzyazı hâli: vaka kapatıyor, SINIFI kapatmıyor.
    #
    # Ölçüt değişti. Düzyazı artık yalnızca BAŞLIK (okunurluk için); kartın
    # yetkilendirdiği şeyi gösteren bölüm ham girdinin kendisi. Böylece iki
    # özellik İNŞA GEREĞİ doğru oluyor:
    #   • kart, Onayla'nın yetkilendirdiği her alanı gösterir (alan atlanamaz),
    #   • iki farklı girdi asla aynı kartı üretemez (çakışma imkânsız).
    try:
        # ⚠️ `ensure_ascii=True` BİLİNÇLİ — kartın AYIRT ETME yeteneği buradan geliyor.
        #
        # Denge şu: okunabilir bölüm içeriği olduğu gibi göstermeli (bir yol
        # `C:\Assets` diye görünmeli), ama o zaman gerçek bir U+202E ile düz metin
        # olarak yazılmış `\u202E` aynı görünür. Ters bölüyü çiftleyerek ayırmak
        # denendi ve içerik gösterimini bozdu (`double_escape_write_body`).
        # `ensure_ascii=True` ikisini de bedelsiz çözüyor: gerçek kontrol JSON'da
        # `\u202e`, düz metin ise `\\u202E` olarak çıkıyor. Türkçe karakterler bu
        # bölümde kaçışlı görünür — okunacak yer YUKARIDAKİ bölüm, burası KESİN olan.
        tam = json.dumps(inp, ensure_ascii=True, indent=2, sort_keys=True, default=str)
    except (TypeError, ValueError):
        tam = repr(inp)
    # İki bölüm İKİ FARKLI kaçışla: düzyazı başlıkta ters bölü çiftleniyor
    # (orada tekilleştirecek başka bir katman yok), JSON'da çiftlenmiyor (JSON
    # zaten `\\` yazıyor). Görünmez/yön değiştiren karakterler İKİSİNDE DE
    # kaçırılıyor — `ensure_ascii=False` onları ham bırakıyor, yani JSON tek
    # başına yeterli bir savunma değil.
    # HİÇBİR BÖLÜMDE ters bölü çiftlenmiyor:
    #   • okunabilir başlık/gövde, içeriği OLDUĞU GİBİ göstermeli — bir C# yolu
    #     `C:\Assets` orada `C:\\Assets` diye görünürse kart, onaylanan içeriği
    #     yanlış gösterir (üçüncü tur bunu `double_escape_write_body` ile ölçtü);
    #   • JSON bölümünde zaten JSON'un kendi `\\` kuralı var, üstüne ikinci bir
    #     çiftleme binmesi aynı yanlış-gösterimi oraya taşırdı.
    # Ayırt etme işi (gerçek U+202E ile düz metin `\u202E`) JSON bölümüne ait:
    # orada ilki `\u202E`, ikincisi `\\u202E` olarak çıkıyor, yani kart iki
    # farklı bayt dizisini hâlâ ayırt ediyor — ama bunu okunurluğu bozmadan yapıyor.
    return (_gorunur_kil(ozet, ters_bolu_cift=False)
            + "\n\n── ONAYLANAN GİRDİ (tamamı) ──\n"
            + _gorunur_kil(tam, ters_bolu_cift=False))


def _describe_tool_ham(tool_name: str, inp: dict, *, tam_govde: bool = False) -> str:
    """Kart metninin ham hâli — kaçış YAPMAZ, çağıranı `_describe_tool`.

    `tam_govde` İKİ ÇAĞIRANI ayırıyor ve varsayılanı KAPALI:
      • ONAY KARTI (True) — kullanıcı burada karar veriyor, yazılacak içeriği
        görmek zorunda (K9).
      • SOHBET ÇİPİ (False) — burada karar yok, olan biteni özetleyen bir
        etiket var. Çip zaten `truncate` ile ~200 piksele kısılıyor, yani
        gövdeyi göndermek ekranda hiçbir şey kazandırmadan SSE akışını
        şişirirdi. Aynı gerekçeyle `_trim_args` argümanları 1200'de kesiyor;
        bu bayrak o kararı korumak için var.
    """
    try:
        if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            # ⚠️ `notebook_path` DA OKUNUYOR. Doğrulama turu bulgusu
            # (`notebook_approval_fields_omitted.py`): `NotebookEdit` hedefini bu
            # anahtarda taşıyor, biz yalnız `file_path`/`path`'e bakıyorduk →
            # kart `NotebookEdit → ?` yazıyordu. Üstelik hücre ve işlem türü de
            # yoktu, yani AYRI iki işlem (güvenli bir hücrede değiştirme vs
            # kritik bir hücreyi silme) birbirinin AYNI kartı üretiyordu.
            yol = inp.get("file_path", inp.get("path", inp.get("notebook_path", "?")))
            if tool_name == "NotebookEdit":
                # Hedefi tekilleştiren alanlar başlığa giriyor: kart, onayladığı
                # işlemi başka bir işlemden ayırt edilebilir kılmak zorunda.
                # `cell_type` de burada: doğrulama turu 2 ölçtü ki aynı kaynağı
                # `code` ya da `markdown` hücresi olarak eklemek FARKLI iki işlem
                # ama kartları birbirinin aynısıydı (`notebook_cell_type_collision`).
                _hucre = inp.get("cell_id", "?")
                _kip = inp.get("edit_mode", "replace")
                _tip = inp.get("cell_type", "?")
                yol = f"{yol} · hücre={_hucre} · işlem={_kip} · tür={_tip}"
            govde = _yazma_govdesi(tool_name, inp) if tam_govde else ""
            # Gövde gerçekten boşsa (ör. boş dosya yazımı) başlığın altına boş
            # satır koyup kartı yanıltıcı biçimde "içerik yok gibi" göstermeyelim.
            return f"{tool_name} → {yol}\n\n{govde}" if govde else f"{tool_name} → {yol}"
        if tool_name == "Bash":
            komut = inp.get("command", "")
            if not tam_govde:
                return komut
            # ONAY KARTINDA ÇALIŞTIRMA KİPİ DE GÖRÜNÜYOR. Doğrulama turu 2
            # (`bash_fields_omitted.py`): aynı komutu ön planda 1 sn zaman aşımıyla
            # ya da arka planda 10 dk ile çalıştırmak AYNI kartı üretiyordu, oysa
            # Onayla iki farklı sözlüğü yetkilendiriyor. Kullanıcı, onayladığı
            # çocuğun turdan sonra da yaşayıp yaşamayacağını göremiyordu.
            _ek = [f"{a}={inp[a]}" for a in ("timeout", "run_in_background",
                                             "description") if a in inp]
            return f"{komut}\n[{' · '.join(_ek)}]" if _ek else komut
        if tool_name == "Read":
            return inp.get("file_path", "")
        if tool_name in ("LS", "NotebookRead"):
            # Onay kartı workspace dışı okumada da çıkıyor → kullanıcının karar
            # verebilmesi için HEDEF YOL görünmeli, ham JSON değil.
            return inp.get("path", inp.get("notebook_path", inp.get("file_path", "")))
        if tool_name in ("Glob", "Grep"):
            pat = inp.get("pattern", "")
            path = inp.get("path", "")
            return f"{pat} @ {path}" if path else pat
        if tool_name == "WebFetch":
            return inp.get("url", "")
        if tool_name == "WebSearch":
            return inp.get("query", "")
        # MCP ve tanınmayan araçlar. 160 karakterlik kesme SADECE çip için:
        # doğrulama turu (`mcp_approval_suffix_truncated.py`) gösterdi ki onay
        # kartında bu kesme, C3'ün tam olarak aynı kusuruydu — 220 zararsız
        # karakterin ardındaki `operation=DESTRUCTIVE_...` alanı kartta hiç
        # görünmüyor ama Onayla sözlüğün TAMAMINI yetkilendiriyordu. Yazma
        # araçlarında kaldırdığım kesmenin bu daldaki ikizi.
        _yuk = json.dumps(inp, ensure_ascii=False)
        return f"{tool_name} {_yuk if tam_govde else _yuk[:160]}"
    except Exception:
        return tool_name


def _trim_args(inp: dict, cap: int = 1200) -> dict:
    """Tool girdisini chip'in 'PARAMETRELER' panelinde göstermek için kırpar
    (örn. Write'ın dosya içeriği devasa olabilir — SSE'yi şişirmesin)."""
    out: Dict[str, Any] = {}
    try:
        for k, v in (inp or {}).items():
            if isinstance(v, str) and len(v) > cap:
                out[k] = v[:cap] + f"… [+{len(v) - cap} karakter]"
            else:
                out[k] = v
    except Exception:
        return inp or {}
    return out


def _tool_result_event(name: str, tool_id: Optional[str], ok: bool, text: str) -> dict:
    """Build the result chip, finding play captures before cutting its output."""
    whole = text.strip()
    output = whole
    if len(whole) > 3000:
        output = whole[:3000] + "\n… [çıktı kırpıldı]"
    first_line = output.splitlines()[0][:120] if output else ("tamam" if ok else "hata")
    return {
        "type": "tool_result",
        "tool": "Subagent" if name in ("Task", "Agent") else name,
        "tool_id": tool_id,
        "success": ok,
        "summary": first_line,
        "output": output,
        # The newest pictures stand at the end, which is what the cut takes away.
        **({"captures": captures_in_text(whole)} if len(whole) > 3000 and is_play_tool(name) else {}),
    }


def _tool_result_text(block) -> str:
    """ToolResultBlock.content → düz metin (str | [{'type':'text',...}] | TextBlock listesi)."""
    c = getattr(block, "content", None)
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for item in c:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif hasattr(item, "text"):
                parts.append(getattr(item, "text") or "")
        return "\n".join(p for p in parts if p)
    return ""


class ClaudeSDKSession:
    """Tek bir sohbete ait kalıcı ClaudeSDKClient sarmalayıcısı."""

    def __init__(
        self,
        conversation_id: int,
        *,
        model: Optional[str] = None,
        cwd: Optional[str] = None,
        permission_mode: str = "default",
        setting_sources: Optional[List[str]] = None,
        mcp_servers: Optional[dict] = None,
        disallowed_tools: Optional[List[str]] = None,
        approval_timeout: float = APPROVAL_TIMEOUT_S,
        auto_approve: bool = False,
        effort: Optional[str] = None,
        resume_id: Optional[str] = None,
        read_only: bool = False,
        agent_guide: str = "",
    ):
        # Side chat session: only reads pass `_can_use_tool`, in every mode.
        self.read_only = bool(read_only)
        self.agent_guide = agent_guide
        # CLI'ın KENDİ diskindeki oturumu geri çağıran kimlik (DB'de saklanıyor).
        # Uygulama yeniden başladığında tam transcript bu sayede geri geliyor;
        # yoksa yalnız 20.000 karakterlik DB enjeksiyonu kalıyor (%71 kayıp ölçüldü).
        self.resume_id = resume_id
        self.conversation_id = conversation_id
        self.model = model
        self.cwd = cwd
        self.permission_mode = permission_mode
        # Reasoning effort (Claude-only): "low"|"medium"|"high"|"xhigh"|"max".
        # connect-time'da --effort olarak verilir; oturum ortasında DEĞİŞTİRİLEMEZ.
        self.effort = effort
        # Auto mode: True shows no tool approval card and allows (the
        # path-traversal guard still applies). False in balanced, where
        # approval_mode.needs_card decides per call.
        self.auto_approve = auto_approve
        # Varsayılan da güvenli tarafta: çağıran unutursa kapı yine düşmesin.
        self.setting_sources = setting_sources if setting_sources is not None else list(CLAUDE_SETTING_SOURCES)
        self.mcp_servers = mcp_servers or {}
        self.disallowed_tools = disallowed_tools or []
        self.approval_timeout = approval_timeout

        self._client = None
        self._started = False
        self._broken = False          # reader/transport öldü → get_session taze kurar
        self._turn_lock = asyncio.Lock()
        self._lock_waiters: int = 0
        self._out_q: Optional[asyncio.Queue] = None
        self.session_id: Optional[str] = None
        self._resumable: bool = False
        self.context_reading: Optional[dict] = None
        # İptal (Durdur) için: aktif tur boyunca bekleyen gate'ler + iptal sinyali
        self._cancel_event: Optional[asyncio.Event] = None
        self._active_gate_ids: Set[str] = set()

        # ── Sürekli reader + tur durum makinesi ──────────────────────────
        self._reader_task: Optional[asyncio.Task] = None
        self._turn_active = False
        self._turn_unprompted = False  # the running turn was begun by the CLI itself
        self._main_reply_started = False
        self._final_text = ""          # tur boyunca biriken asistan metni (TextBlock'lardan)
        self._last_result_text = ""    # son ResultMessage.result (slash komut çıktıları için)
        # Text after the turn's last tool call: what a mail reply forwards,
        # since `_final_text` also holds the interim narration.
        self.last_reply_text = ""
        # Whether `last_reply_text` was reset by a tool call this turn: then an
        # empty one means no answer, not "fall back to the whole text".
        self.turn_had_tool_call = False
        self._streamed_blocks: set[int] = set()
        self._stream_tail = ""         # last characters streamed this turn (block separator)
        self._saw_thinking_delta = False
        self._txt_buf = ""             # delta birleştirme tamponları (SSE spam azaltma)
        self._think_buf = ""
        self._turn_tokens = 0          # tur boyunca üretilen output token (canlı sayaç)
        self._msg_tokens_seen = 0      # aktif API mesajının son bilinen output_tokens'ı
        # Arka plan görevleri (session ömürlü — görev turlar arası sürebilir).
        # Background shells (`run_in_background`) and async subagents both land
        # here: measured 4 Nov 2026 (CLI 2.1.318), a local_bash task gets
        # TaskStarted, then TaskUpdated(completed) + TaskNotification when it
        # ends, like a subagent. A running task never holds a turn open.
        self._active_tasks: Dict[str, str] = {}   # task_id → açıklama
        # Tasks that already ended (task_id → desc): the CLI sends TaskUpdated
        # AND TaskNotification for one task, and only the first end counts.
        self._ended_tasks: Dict[str, str] = {}
        self._pending_task_results: List[_PendingTaskResult] = []
        self._task_meta: Dict[str, Dict[str, Any]] = {}  # task_id → {kind, started_at}
        # Bumped on every start/end; /wake-stream-all publishes the change.
        self.bg_tasks_version = 0
        # Names of finished tasks not yet answered by a turn. Kept so the AUTO-WAKE
        # notice can say "which task finished" — the name removed from
        # `_active_tasks` at completion time wasn't stored anywhere else.
        self._done_tasks: List[str] = []
        # Wake-once rule for finished tasks: None, "grace" (no turn: waiting for
        # the CLI's unprompted turn) or "after_turn" (a turn was running: apply
        # the grace once it ends).
        self._drain_state: Optional[str] = None
        # Out of the cache: its row was cleared once at retirement, and a later
        # publish would overwrite a replacement session's row.
        self._retired = False
        self._unclosed_process = None
        # Why this session is being closed (set by the closer, shown in the
        # reset notice), and whether background tasks were running when it was
        # retired: _retire clears them before close() runs.
        self.close_reason: Optional[str] = None
        self._tasks_at_close = False
        # Tasks a Stop ended; the next turn's message tells the model.
        self._stop_killed: List[str] = []
        # The last Stop of the current turn and the tasks running when it was
        # issued: only their ends within the window are the Stop's doing.
        self._cancel_at = 0.0
        self._cancel_tasks: Set[str] = set()
        # The ring record of a CLI turn without a stream listener.
        self._agent_tap: Any = None
        self._owed_results: int = 0    # CLI turns come from user queries or autonomous work.
        self._absorbed_result_at: float = 0.0
        self._turn_started_at = 0.0
        self._cancel_requested = False
        self._grace_task: Optional[asyncio.Task] = None
        self._usage_event: Optional[dict] = None
        # tool_use_id → araç adı: ToolResultBlock geldiğinde çıktıyı doğru chip'e
        # bağlamak için (frontend tool_id ile eşleştirir). pop-on-use → küçük kalır.
        self._tool_names: Dict[str, str] = {}
        # Open run_script steps of the main agent: tool_use_id -> the program (script_server.PlayProgress).
        self._open_scripts: Dict[str, Any] = {}
        # API stall teşhisi: CLI'dan son mesajın geldiği an + son bilinen limit durumu.
        # Heartbeat bunlarla "neden bekliyoruz"u kullanıcıya SÖYLER (kör bekleme yerine).
        self._last_cli_msg_at: float = time.time()
        # Son İÇERİK ilerlemesi (ping/keepalive HARİÇ). Fable derin düşünürken dakikalarca
        # içerik gelmez ama ping akar → iki zaman ayrışınca "derin düşünme" teşhisi konur.
        self._last_progress_at: float = time.time()
        self._rate_limit: Optional[Dict[str, Any]] = None
        # Messages sent into a running turn (inject), oldest first, until the
        # CLI echoes them: {"client_id", "text", "answered"}. `answered`: a
        # top-level Result came after the send, so the echo opens its own CLI
        # turn instead of riding the one it was sent into.
        self._pending_injects: List[Dict[str, Any]] = []
        # The opening query of the stream's turn: its echo is not an injection.
        self._opening_echo: Optional[str] = None
        self._opening_receipt = None
        self._early_result_ok = False  # the first Result before the echo may be an earlier turn's
        # The turn's text was split at an injected message: the Result text
        # (the whole turn's last block) is no fallback for the rest.
        self._injected_this_turn = False
        # An in-place /compact in flight: its compact_result resolves the
        # waiter, and its num_turns=0 Result is no chat turn's.
        self._compact_waiter: Optional[asyncio.Future] = None
        self._compact_result_owed = False

    # ── Yaşam döngüsü ────────────────────────────────────────────────────
    @property
    def is_live(self) -> bool:
        """Altındaki CLI süreci ŞU AN ayakta mı.

        Cache'te bir session NESNESİ olması sürecin var olduğu anlamına gelmiyor:
        nesne kurulur, süreç ancak ilk `start()` ile doğar. Salt-okunur uçlar bu
        ayrımı yapmak zorunda — yapmadıklarında `stream()`/`usage_card_text()`
        kendiliğinden `start()` çağırıyor ve bir GET süreç doğuruyordu
        (denetim, 30 Ağu 2026).
        """
        if not self._started or self._broken:
            return False
        transport = getattr(self._client, "_transport", None)
        if transport is None:
            return True
        process = getattr(transport, "_process", None)
        # Only an integer exit code proves the CLI is gone; anything else counts as alive.
        return process is not None and not isinstance(getattr(process, "returncode", None), int)

    async def start(self):
        if self._started:
            return
        from claude_agent_sdk import ClaudeSDKClient, ClaudeAgentOptions

        opts_kwargs: Dict[str, Any] = dict(
            permission_mode=self.permission_mode,
            setting_sources=self.setting_sources,
            # Only the MCP servers this app passes in `mcp_servers`. Without it
            # the "user" setting source loaded every server of the owner's own
            # Claude Code (measured 26 Sep 2026: ~60, among them a second Unity
            # server "UnityMCP", Gmail, Drive, Vercel). The model used that
            # UnityMCP, so its calls carried no X-Gamachine-Conversation header
            # (approval cards went unowned) and `mcp__UnityMCP__manage_script`
            # slipped past the `mcp__unityMCP__manage_script` ban.
            strict_mcp_config=True,
            can_use_tool=self._can_use_tool,
            cwd=self.cwd,
            # Canlı thinking/text delta'ları + token sayacı için şart.
            include_partial_messages=True,
            # claude_code preset'i korunur (skill/slash bozulmaz); ortam bilgisi eklenir.
            system_prompt={"type": "preset", "preset": "claude_code",
                           "append": _APP_SYSTEM_APPEND + ("\n\n" + self.agent_guide if self.agent_guide else "")},
            # Görsel taşıyan tek bir stdout satırı 1 MiB varsayılanını aşınca oturum
            # komple düşüyordu; gerekçe ve ölçüm _SDK_STDOUT_LIMIT_BYTES'ta.
            max_buffer_size=_SDK_STDOUT_LIMIT_BYTES,
            # The CLI echoes each user message when it takes it in; a message
            # sent mid-turn (inject) is matched by that echo (measured 7 Nov
            # 2026: a plain-string UserMessage right after the tool_result).
            extra_args={"replay-user-messages": None},
        )
        # Windows'ta npm kurulumu PATH'e yalnız `claude.cmd` koyuyor ve SDK toplu-iş
        # kabuğu çalıştırmayı reddediyor → gerçek exe'yi biz gösteriyoruz.
        # None ise anahtar HİÇ verilmiyor: SDK'nın kendi arama sırası bozulmasın.
        _cli = claude_ikilisini_coz()
        if _cli:
            opts_kwargs["cli_path"] = _cli
        # Kaldığın yerden devam: CLI kendi transcript'ini diskte tutuyor, biz yalnız
        # kimliği saklıyoruz. Kimlik geçersizse (dosya silinmiş, başka makine) SDK
        # hata verir ve `stream()` içindeki mevcut "session sıkışmış → reset + retry"
        # dalı temiz bir oturumla yeniden dener; yani başarısızlık ÖLÜMCÜL DEĞİL.
        if self.resume_id:
            opts_kwargs["resume"] = self.resume_id
            logger.info(f"[ClaudeSDKSession:{self.conversation_id}] resume={self.resume_id}")
        if self.model:
            opts_kwargs["model"] = self.model
        if self.effort:
            opts_kwargs["effort"] = self.effort  # ClaudeAgentOptions.effort → --effort
        if self.mcp_servers:
            opts_kwargs["mcp_servers"] = claude_servers(self.mcp_servers)
            # run_script is added here, not by the runner: it is bound to this session's
            # _can_use_tool, and it stays out of the mcp_servers that decide a rebuild
            # (so Settings > Agent > Script tool reaches a session at its next start).
            import agent_guide as _guides
            from unity_ai_mcp import script_server
            script_entry = (script_server.session_entry(self)
                            if _guides.script_tool_enabled() else None)
            if script_entry is not None:
                opts_kwargs["mcp_servers"][script_server.SERVER_NAME] = script_entry
                if self.agent_guide:
                    opts_kwargs["system_prompt"]["append"] = (
                        _APP_SYSTEM_APPEND + "\n\n" + _guides.with_script_tool(self.agent_guide))
            from agentic import subagents
            from claude_agent_sdk import HookMatcher
            import harness_notes

            if subagents.is_child(self.conversation_id):
                # Keep the CLI's built-in ToolSearch available even below its automatic threshold.
                opts_kwargs["env"] = {"ENABLE_TOOL_SEARCH": "true"}

            notes = _guides.native_helper_notes(
                unity="unityMCP" in self.mcp_servers, script=script_entry is not None,
                harness=harness_notes.CLAUDE_SERVER_NAME in self.mcp_servers)
            if notes:
                async def on_helper_start(_input, _tool_use_id, _context):
                    return {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": notes}}

                opts_kwargs["hooks"] = {"SubagentStart": [HookMatcher(hooks=[on_helper_start])]}
        if self.disallowed_tools:
            opts_kwargs["disallowed_tools"] = self.disallowed_tools

        self._client = ClaudeSDKClient(options=ClaudeAgentOptions(**opts_kwargs))
        await self._client.__aenter__()
        self._started = True
        self._broken = False
        self._reader_task = asyncio.create_task(self._reader_loop())
        logger.info(f"[ClaudeSDKSession:{self.conversation_id}] başlatıldı (model={self.model}, effort={self.effort or '-'})")

    async def close(self, reason: Optional[str] = None) -> bool:
        # Önce reader'ı durdur (transport kapanırken yarım okuma gürültüsü olmasın),
        # sonra client'ı kapat. Reader'ın KENDİ içinden çağrılırsa kendini iptal etmez.
        if reason:
            self.close_reason = reason
        self._cancel_grace()
        if getattr(self, "_opening_receipt", None):
            self._opening_receipt[1].settle(False)
            self._opening_receipt = None
        await self._drop_pending_injects()
        # Closing the session ends every card it opened. Without this the gate
        # and its owner outlived the session: the waiter sat out the full
        # approval timeout, and the stale owner entry kept blocking AUTO-WAKE
        # for the conversation it named. wake=True releases the waiter now.
        for gid in list(self._active_gate_ids):
            release_gate(gid, wake=True)
        self._active_gate_ids.clear()
        # A post-compact read waiting for a turn's lock would keep the closed session alive.
        crt = getattr(self, "_compact_read_task", None)
        self._compact_read_task = None
        if crt is not None and not crt.done() and crt is not asyncio.current_task():
            crt.cancel()
        rt = self._reader_task
        self._reader_task = None
        if rt is not None and rt is not asyncio.current_task():
            rt.cancel()
            try:
                await rt
            except BaseException:
                pass
        orphans: List[int] = []
        # SDK shutdown can clear the transport's process reference even if the
        # subprocess has not exited. Keep the handle until its exit is observed.
        transport = getattr(self._client, "_transport", None)
        sdk_process = getattr(transport, "_process", None)
        process = self._unclosed_process or sdk_process
        close_failed = False
        if self._client is not None:
            if process is not None and (self._active_tasks or self._tasks_at_close):
                # The SDK close ends claude.exe only; its background children
                # would be orphaned and keep running. Collect them while their
                # parent still lives (measured 7 Nov 2026).
                try:
                    orphans = await asyncio.to_thread(process_tree.collect_descendants, process.pid)
                except Exception as e:
                    logger.debug(f"[ClaudeSDKSession:{self.conversation_id}] süreç ağacı okunamadı: {e}")
            try:
                await asyncio.wait_for(self._client.__aexit__(None, None, None), timeout=10)
            except Exception as e:
                close_failed = True
                logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] kapatma hatası: {e}")
        if process is not None and process is not sdk_process and process.returncode is None:
            # A retry must reach the original process even after the SDK drops it.
            try:
                with suppress(ProcessLookupError):
                    process.kill()
                await asyncio.wait_for(process.wait(), timeout=3)
            except Exception:
                logger.warning("[ClaudeSDKSession:%s] detached CLI did not exit", self.conversation_id,
                               exc_info=True)
        if orphans:
            try:
                await process_tree.kill_pids(orphans)
            except Exception as e:
                logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] arka plan süreçleri sonlandırılamadı: {e}")
        exited = process.returncode is not None if process is not None else not close_failed
        if exited:
            self._client = None
            self._unclosed_process = None
        else:
            self._unclosed_process = process
        self._started = False
        self._turn_active = False
        self._owed_results = 0
        self._end_agent_tap("error")
        self._drop_tasks_for_close()
        return exited

    def _drop_tasks_for_close(self) -> None:
        """The CLI takes its background tasks with it: keep their names for the
        next turn's notice and clear the row. Tasks that already finished and
        wait for the wake-once rule wake the chat now: the grace timer dies with
        the session (audit B7, 4 Nov 2026)."""
        for pending in list(self._pending_task_results):
            self._expire_task_result(pending)
        if self._done_tasks:
            self._drain_state = None
            self._queue_wake("tasks_done")
        if not self._active_tasks:
            return
        _RESET_KILLED.setdefault(self.conversation_id, []).extend(self._active_tasks.values())
        _RESET_REASONS[self.conversation_id] = self.close_reason or _DEFAULT_CLOSE_REASON
        self._tasks_at_close = True
        self._active_tasks.clear()
        self._task_meta.clear()
        self._tasks_changed()

    def _retire(self) -> None:
        """Leaving the cache: record and clear its tasks now, synchronously,
        then publish nothing more. close() is awaited after this, and a
        replacement session may start and run tasks meanwhile (audit B9,
        4 Nov 2026)."""
        self._drop_tasks_for_close()
        self._retired = True

    # ── can_use_tool: native onay + AskUserQuestion köprüsü ──────────────
    async def _can_use_tool(self, tool_name: str, input_data: dict, context):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        from agentic import approval_mode

        out_q = self._out_q
        gate_id = uuid.uuid4().hex
        tool_name = family_tool(tool_name)
        # Read live on every call (not the session flag): a flip bites on the
        # next tool call of a running turn.
        mode = approval_mode.current_mode()

        nested_field = NESTED_UNITY_TOOLS.get(tool_name)
        if nested_field and batch_carries_script_write(input_data, field=nested_field):
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] refused {tool_name} carrying script write")
            return PermissionResultDeny(
                message=(
                    f"{tool_name.removeprefix('mcp__unityMCP__')} refused: one of its commands writes or deletes a C# script. "
                    "Write .cs files with Write/Edit; use batch_execute for scene, component, prefab and asset steps."
                )
            )

        # Yol tabanlı okuma araçları workspace DIŞINI hedefliyorsa auto-allow'dan
        # DÜŞÜRÜLÜR ve aşağıdaki normal onay kartı akışına girer.
        # Ölçüldü (2026-07-28): auto-allow dalı workspace kontrolünden ÖNCE geldiği
        # için kartlı modda Read("/etc/passwd"), Glob("/Users/**/*.key"), LS("/")
        # kartsız izin alıyordu.
        # Neden hard-deny DEĞİL: workspace dışı okuma meşru olabilir (Unity kurulum
        # dizini, paket önbelleği, log). Reddetmek çalışan kullanımı kırardı; karar
        # kullanıcıya bırakılıyor.
        # Why not in auto: leaving the workspace there is a trade-off the user
        # accepted (decision of 28 Jul 2026), so no card. Balanced counts it as
        # critical (read_outside_workspace).
        _outside_read = (
            mode != "auto"
            and _read_target_outside_workspace(tool_name, input_data, self.cwd or "")
        )

        # Salt-okunur araçlar → onay sormadan otomatik izin (gürültü azaltma)
        if tool_name in _AUTO_ALLOW_TOOLS and not _outside_read:
            return PermissionResultAllow(updated_input=input_data)
        # unityMCP salt-okuma sorguları (Unity'de hiçbir kalıcı iz bırakmaz) → otomatik izin.
        #
        # Liste burada DEĞİL, kütükte: `unity-mcp/Server/src/services/registry/
        # tool_actions.json`. Elle yazılmış hali üç yönden birden bozuktu ve
        # üçü de sessizdi (ölçüldü 2026-07-29):
        #   - ÖLÜ: `manage_scene` action'ı `get_info` diye bir şey yok, o muafiyet
        #     hiçbir zaman eşleşmedi.
        #   - DAR: gerçekten zararsız 9 araç (`unity_reflect`, `find_in_file`,
        #     `get_sha`, …) ve ~40 okuma action'ı listede yoktu; keşif araçları her
        #     turda kart çıkarıyordu, ki bu refleks-onaya alıştırır.
        #   - GENİŞ: `read_console` koşulsuz muaftı, oysa `action="clear"` konsolu siler.
        # Kütük kaynağa karşı bir ayrışma testiyle bağlı; buraya kopyalamak
        # kütüğün kapatmak için var olduğu sapma sınıfını geri getirirdi.
        if is_unity_mcp_read_only(tool_name, input_data):
            return PermissionResultAllow(updated_input=input_data)
        # harness_search / harness_read / harness_status only read notes and
        # state, so they pass in every mode and before the read-only branch.
        if tool_name in _HARNESS_TOOLS:
            return PermissionResultAllow(updated_input=input_data)
        # run_script itself does nothing outside its sandbox: every tool call inside it comes
        # back through this method (unity_ai_mcp/script_server.py), read-only branch included.
        if tool_name == _SCRIPT_TOOL:
            return PermissionResultAllow(updated_input=input_data)

        # Read-only (side chat): every other tool is denied here, BEFORE the
        # question card and the auto branch, so auto mode cannot let a write
        # through. No card either: the side panel shows none.
        if self.read_only:
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] read-only session denied {tool_name}")
            return PermissionResultDeny(message="Yan sohbet salt okunur; bu araç reddedildi.")

        # Chat mailbox tools: a note between chats is routine, and the
        # backend applies its own limits to it. After the read-only branch on
        # purpose, unlike `_AUTO_ALLOW_TOOLS`.
        if tool_name in _MAIL_TOOLS:
            return PermissionResultAllow(updated_input=input_data)
        # Sub-agent tools: the backend routes enforce depth 1 and ownership,
        # and each sub-agent's own actions are carded in its own chat.
        if tool_name in _AGENT_TOOLS:
            return PermissionResultAllow(updated_input=input_data)
        # The computer-use backend owns approval cards and denies outside auto mode.
        if tool_name.startswith((registration.CLAUDE_TOOL_PREFIX, browser_registration.CLAUDE_TOOL_PREFIX,
                                 connectors_registration.CLAUDE_TOOL_PREFIX)):
            return PermissionResultAllow(updated_input=input_data)

        # AskUserQuestion → A/B/C seçim kartı
        if tool_name == "AskUserQuestion":
            # gate'i emit'ten ÖNCE kaydet (yarış önleme)
            _questions = input_data.get("questions", [])
            _first = _questions[0] if isinstance(_questions, list) and _questions else {}
            payload = {"gate_id": gate_id, "questions": _questions}
            ev = register_gate(gate_id, self.conversation_id, kind="question",
                               tool=tool_name, params=input_data,
                               summary=_first.get("question") if isinstance(_first, dict) else None,
                               display_payload=payload, timeout_s=self.approval_timeout)
            self._active_gate_ids.add(gate_id)
            if out_q is not None:
                await out_q.put({"type": "question_needed", **payload})
            answers = await self._wait_gate(ev, QUESTION_GATES, QUESTION_RESULTS, gate_id, "soru")
            if answers is None:
                return PermissionResultDeny(message="Kullanıcı soruyu yanıtlamadı (zaman aşımı).")
            return PermissionResultAllow(updated_input={**input_data, "answers": answers})

        # Gamachine's own key and token files: refused in every mode. A write
        # outside the workspace is otherwise an ordinary approval decision
        # (owner decision, 4 Nov 2026): action_risk calls it critical
        # file_outside_workspace, so the card below asks in balanced and step
        # mode and auto mode lets it through, exactly like an outside shell write.
        if tool_name in _FILE_WRITE_TOOLS:
            for key in ("file_path", "path", "notebook_path"):
                fp = (input_data or {}).get(key)
                if action_risk.gamachine_secret_target(fp, self.cwd or "") is not None:
                    logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] secret file write refused: {fp}")
                    if out_q is not None:
                        await out_q.put({"type": "tool_result", "tool": tool_name, "success": False,
                                         "summary": f"🚫 Gizli dosyaya yazım engellendi: {fp}"})
                    return PermissionResultDeny(message=action_risk.secret_refusal(fp))

        refusal = _unity_file_refusal(tool_name, input_data, self.cwd or "")
        if refusal is not None:
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] Unity file rule refused {tool_name}: {refusal.path}")
            if out_q is not None:
                await out_q.put({"type": "tool_result", "tool": tool_name, "success": False,
                                 "summary": refusal.summary})
            return PermissionResultDeny(message=refusal.message)

        # Oto mod: onay kartı gösterme, otomatik izin ver (path güvenliği yukarıda uygulandı).
        # Balanced: only what action_risk calls critical gets the card below.
        if _outside_read:
            action = {"kind": "read_outside", "tool": tool_name,
                      "paths": [_read_tool_target(tool_name, input_data or {}) or ""]}
        else:
            # Gamachine's own Unity server asks for the same call, for every provider, and its card
            # names the project. A card here as well made the user approve twice (seen live, 21 Dec 2026).
            if tool_name.startswith("mcp__unityMCP__") and "unityMCP" in self.mcp_servers:
                return PermissionResultAllow(updated_input=input_data)
            action = _risk_action(tool_name, input_data, self.cwd or "")
        decision = approval_mode.needs_card(action, mode=mode)
        if not decision.card:
            return PermissionResultAllow(updated_input=input_data)

        # A call that needs a card -> approval card
        # gate'i emit'ten ÖNCE kaydet
        payload = {
            "gate_id": gate_id,
            "tool": tool_name,
            "title": getattr(context, "title", None) or getattr(context, "display_name", None),
            # Kart = kullanıcının karar verdiği yer → gövde TAM gider.
            "command": _describe_tool(tool_name, input_data, tam_govde=True),
            **({"risk_reason": decision.reason, "risk_detail": decision.detail}
               if decision.reason else {}),
        }
        ev = register_gate(gate_id, self.conversation_id, tool=tool_name,
                           summary=_describe_tool(tool_name, input_data),
                           params=input_data, risk=decision.reason,
                           display_payload=payload, timeout_s=self.approval_timeout)
        self._active_gate_ids.add(gate_id)
        if out_q is not None:
            await out_q.put({"type": "command_approval_needed", **payload})
        res = await self._wait_gate(ev, APPROVAL_GATES, APPROVAL_RESULTS, gate_id, "onay")
        if bool(res):
            return PermissionResultAllow(updated_input=input_data)
        return PermissionResultDeny(message=USER_DENIED_MESSAGE)

    async def _wait_gate(self, ev: asyncio.Event, gates: dict, results: dict,
                         gate_id: str, label: str):
        """Frontend cevabını bekler; sonucu (bool veya answers dict) döndürür, yoksa None."""
        try:
            await asyncio.wait_for(ev.wait(), timeout=self.approval_timeout)
            return results.pop(gate_id, None)
        except asyncio.TimeoutError:
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] {label} zaman aşımı gate={gate_id}")
            mark_timed_out(gate_id)
            return None
        finally:
            release_gate(gate_id)

    # ── İptal (Durdur) ───────────────────────────────────────────────────
    async def cancel_turn(self):
        """Kullanıcı 'Durdur' dediğinde aktif turu iptal eder.
        1) Bekleyen onay/soru gate'lerini 'reddedildi' ile çözer (yoksa can_use_tool
           300sn bloklu kalır). 2) SDK turunu interrupt() eder. 3) Tur makul sürede
           bitmezse session'ı ZORLA resetler — böylece sonraki mesaj asla eski kilide
           takılmaz. _turn_lock ALMAZ (deadlock önlemi — cancel ayrı request task'ından gelir).
        A running background subagent replaces 2-3: only the foreground tool is
        stopped and the model is told to stop; nothing in the background dies."""
        # No model turn: only background tasks may be running. interrupt() has
        # nothing to stop, no Result follows it, and the wait below ran out into
        # the hard reset that orphaned the background shells ("Background shell
        # command didn't finish before the previous session ended", measured
        # 10 Oct 2026). Stop is a no-op for the session then.
        if not self._turn_active:
            logger.info(f"[ClaudeSDKSession:{self.conversation_id}] Durdur: model turu yok; arka plan gorevleri ve session korunuyor")
            return
        if self._cancel_requested:
            # One Stop is in flight already (double click, a held Esc, two
            # clients): a second stop note would cost the CLI one more turn.
            logger.info(f"[ClaudeSDKSession:{self.conversation_id}] Durdur: zaten durduruluyor; tekrar yok sayıldı")
            return
        self._cancel_requested = True
        self._cancel_grace()
        for gid in list(self._active_gate_ids):
            cancel_gate(gid)
        if self._cancel_event is not None:
            self._cancel_event.set()

        # interrupt() kills every background subagent (measured 7 Nov 2026;
        # background Bash survives), and the owner's rule is that Stop never
        # kills background work. With one running, end only the foreground
        # tool and ask the model to stop; the turn then ends by itself and is
        # kept like any turn no stream listens to. No forced reset here.
        if self._bg_subagents_running():
            foreground = [tid for tid in self._active_tasks
                          if (self._task_meta.get(tid) or {}).get("foreground")]
            self._cancel_at = time.time()
            self._cancel_tasks = set(foreground)
            for tid in foreground:
                try:
                    if self._client is not None:
                        await asyncio.wait_for(self._client.stop_task(tid), timeout=8.0)
                except Exception as e:
                    logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] stop_task {tid} hatası: {e}")
            if self._turn_active and not self._broken:
                await self._send_inject(_STOP_NOTE, None)
            logger.info(f"[ClaudeSDKSession:{self.conversation_id}] Durdur: arka plan alt ajanı çalışıyor; "
                        f"interrupt yok, {len(foreground)} ön plan görevi durduruldu")
            return

        # The turn may have ended while the gates were released: nothing to
        # interrupt then, and an interrupt would only hit background work.
        if not self._turn_active:
            return
        interrupted = False
        self._cancel_at = time.time()
        self._cancel_tasks = set(self._active_tasks)
        try:
            if self._client is not None:
                await asyncio.wait_for(self._client.interrupt(), timeout=8.0)
                interrupted = True
        except Exception as e:
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] interrupt hatası: {e}")

        if interrupted:
            # Interrupt kabul edildi → CLI kısa sürede Result üretip turu bitirmeli.
            for _ in range(40):  # ≤10 sn
                if not self._turn_active:
                    logger.info(f"[ClaudeSDKSession:{self.conversation_id}] tur iptal edildi (interrupt)")
                    return
                await asyncio.sleep(0.25)

        if any(not (self._task_meta.get(tid) or {}).get("foreground") for tid in self._active_tasks):
            # A reset closes the CLI and every background task with it (a
            # background Bash survives interrupt, not close): end this turn's
            # stream instead and keep the session; the CLI's late Result is
            # absorbed as an ended turn's.
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] interrupt işlemedi; arka plan "
                           f"işleri çalıştığı için session korunuyor, yalnız akış bitiriliyor")
            await self._finish_turn()
            return
        # Interrupt başarısız ya da tur hâlâ aktif → sert reset. Sonraki mesaj taze
        # session açar (session_id None → DB transcript'i yeniden enjekte edilir).
        logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] interrupt işlemedi → session zorla resetleniyor")
        await self._drop_pending_injects()
        await self._finish_turn(error="⏹ Tur durduruldu (session resetlendi).")
        self.close_reason = "durdurma"
        _evict(self)
        await self.close()

    # ── Sürekli reader: CLI'dan gelen HER mesajı işler ───────────────────
    async def _reader_loop(self):
        try:
            async for msg in self._client.receive_messages():
                await self._on_message(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"[ClaudeSDKSession:{self.conversation_id}] reader koptu")
            self._broken = True
            await self._drop_pending_injects()
            await self._finish_turn(error=f"Claude session koptu: {e}")
            self.close_reason = "oturum koptu"
            _evict(self)
            # Kendi içinden tam close çağrılmaz (kendini iptal etmesin) — subprocess
            # zaten ölmüş; artıkları arka plan task'ı temizler (close, current_task
            # kontrolü sayesinde reader'ı kendi kendine iptal ettirmez).
            asyncio.create_task(self.close())

    async def _emit(self, ev: dict):
        self._publish(ev)

    def _publish(self, ev: dict) -> None:
        # The stream queue is unbounded. Timer and retirement callbacks must
        # choose the destination and deliver before a new session can take over.
        q = self._out_q
        if q is not None:
            q.put_nowait(ev)
            return
        if self._retired:
            return
        from agentic import turn_events
        tap = self._agent_tap
        if self.trusted_stream_turn:
            # The follow runner can finish before the CLI. Never nest a start
            # inside its markers: its end would close the continuation too.
            if not turn_events.RING.turn_open(self.conversation_id):
                self._start_agent_tap()
                tap = self._agent_tap
            elif tap is None:
                tap = turn_events.TurnTap(self.conversation_id, "claude", self.model or "", "agent")
        if tap is not None:
            tap.feed(_TapEvent(ev.get("type", ""), ev))
            if ev.get("type") == "text" and not self._turn_unprompted:
                # The SDK has already batched these deltas. Publish this block
                # now, including a complete reply with no following tool event.
                turn_events.RING.flush(self.conversation_id)
        elif ev.get("type") == "tool_result" and "task_id" in ev:
            self._publish_idle_result(ev)

    def _publish_idle_result(self, ev: dict) -> None:
        # A task can finish between turns. Do not invent a model turn (which
        # would also enable Stop and block the user's next message).
        if self._retired:
            return
        from agentic import turn_events
        turn_events.RING.append(self.conversation_id, "tool_result", name=ev["tool"],
                                success=ev["success"], summary=turn_events.summarize(ev["summary"]),
                                standalone=True)

    def _notify_inject(self, frame: dict) -> None:
        for fn in list(_INJECT_LISTENERS):
            try:
                fn(self.conversation_id, frame)
            except Exception:
                logger.exception("[ClaudeSDKSession] inject listener failed")

    async def inject(self, text: str, client_id: str, receipt: Optional[QueueReceipt] = None) -> bool:
        """Send a message into the running turn, as terminal Claude Code does
        with a message typed while it works: the CLI reads it at the next tool
        boundary of the same turn. Never interrupts, never takes `_turn_lock`
        (the running stream holds it). False when no listened turn runs."""
        if (not self._turn_active or self._out_q is None
                or self._cancel_requested or self._broken):
            return False
        # getattr: a session built without __init__ (tests) has no list yet.
        return await self._send_inject(text, client_id, receipt)

    async def _refresh_context_reading(self, after_compact: bool = False) -> bool:
        """Read the CLI's context usage into `context_reading`. False (old value
        kept) when the session is not live or the CLI does not answer; with
        `after_compact` a failure clears the stale pre-compact value instead.
        A read that started before the one already stored never overwrites it."""
        self._read_seq = seq = getattr(self, "_read_seq", 0) + 1
        reading = None
        if self.is_live and self._client is not None:
            try:
                # Query outside the reader: its control response needs that reader to avoid deadlock.
                usage = await asyncio.wait_for(self._client.get_context_usage(), 5.0)
                reading = {
                    "used": int(usage["totalTokens"]),
                    "window": int(usage.get("rawMaxTokens") or usage["maxTokens"]),
                    "percent": float(usage["percentage"]),
                    "model": str(usage.get("model") or ""),
                }
            except Exception:
                logger.debug("[ClaudeSDKSession:%s] context reading unavailable",
                             self.conversation_id, exc_info=True)
        if (reading is None and not after_compact) or seq < getattr(self, "_written_seq", 0):
            return reading is not None
        self.context_reading = reading
        self._written_seq = seq
        return reading is not None

    async def compact(self, timeout: Optional[float] = None) -> bool:
        """Compact the CLI's context in place, as terminal Claude Code's
        /compact: only the main agent's context shrinks, the session stays and
        background tasks keep running (measured 7 Nov 2026: status compacting,
        compact_result, compact_boundary, a summary user message, "Compacted",
        a Result with num_turns=0). Sent while a turn runs, the CLI queues it
        until that turn's Result. None of its messages is a chat turn: its echo
        and user messages match no sent message, and its Result is absorbed
        here. True when the CLI reports success."""
        if not self.is_live or self._client is None or self._broken:
            return False
        waiter = self._compact_waiter
        if waiter is None or waiter.done():
            waiter = self._compact_waiter = asyncio.get_running_loop().create_future()
            self._compact_result_owed = True
            try:
                await self._client.query("/compact")
            except Exception as e:
                logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] /compact gönderilemedi: {e}")
                self._compact_result_owed = False
                self._compact_waiter = None
                return False
        try:
            ok = await asyncio.wait_for(asyncio.shield(waiter),
                                        _COMPACT_TIMEOUT_S if timeout is None else timeout)
        except asyncio.TimeoutError:
            # Its Result may still come: it stays absorbed (_compact_result_owed).
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] /compact zaman aşımı")
            return False
        if not ok:
            return ok
        # The pre-compact reading is stale now: readings started from here on
        # are post-compact ones.
        self._read_seq = getattr(self, "_read_seq", 0) + 1
        self._compact_mark = self._read_seq
        if not self._turn_lock.locked():
            # Not under the lock: a turn sent meanwhile must not wait on this
            # read; the sequence number keeps that turn's newer reading.
            await self._refresh_context_reading(after_compact=True)
        else:
            # A running turn holds the lock and its reader; reading here could
            # wait on a reader that turn is using. Its stream() reads again at
            # its end; this task covers a stream whose end reading was cut off.
            self._schedule_post_compact_read()
        return ok

    def _post_compact_read_owed(self) -> bool:
        mark = getattr(self, "_compact_mark", 0)
        return mark > 0 and getattr(self, "_written_seq", 0) <= mark

    def _schedule_post_compact_read(self) -> None:
        task = getattr(self, "_compact_read_task", None)
        if task is not None and not task.done():
            return

        async def read_after_turn():
            async with self._turn_lock:
                if self._post_compact_read_owed():
                    await self._refresh_context_reading(after_compact=True)
        self._compact_read_task = asyncio.ensure_future(read_after_turn())

    async def hand_to_running_turn(self, text: str) -> bool:
        """A plain send that found the turn still running and its lock held (a
        Stop with a background subagent lets the turn finish by itself): give
        the message to that turn instead of resetting the session, which would
        kill the subagent (audit RL-1). Unlike `inject` it does not need a
        listening stream or an unstopped turn. The sending route has already
        stored the user's row, so the message travels like the app's own note:
        no user_injected frame, no second row. The CLI reads it in this turn or
        runs it as its own turn after the stop (measured 7 Nov 2026)."""
        if not self._turn_active or self._broken or self._client is None:
            return False
        receipt = queued_turn.get()
        if receipt and receipt.conversation_id == self.conversation_id:
            # On refusal the runner still tries a normal opening under the lock.
            receipt.deferred = await self._send_inject(text, None, receipt)
            return receipt.deferred
        return await self._send_inject(text, None)

    def _bg_subagents_running(self) -> bool:
        """A subagent runs that is not the tool the main turn waits on."""
        for tid in self._active_tasks:
            meta = self._task_meta.get(tid) or {}
            if meta.get("kind") == "agent" and not meta.get("foreground"):
                return True
        return False

    async def _query_with_id(self, text, message_id):
        # The SDK accepts a stream of user envelopes and exposes their UUIDs
        # on replay, even when the CLI rewrites the message content.
        async def messages():
            yield {"type": "user", "uuid": message_id, "parent_tool_use_id": None,
                   "message": {"role": "user", "content": text}}
        await self._client.query(messages())

    async def _send_inject(self, text: str, client_id: Optional[str],
                           receipt: Optional[QueueReceipt] = None) -> bool:
        """Queue `text` into the CLI's running turn, with the owed-Result
        accounting of a mid-turn message. client_id None: the app's own note
        (Stop), never shown or stored as the user's message."""
        pending = getattr(self, "_pending_injects", None)
        if pending is None:
            pending = self._pending_injects = []
        entry = {"client_id": client_id, "text": text, "answered": False, "at": time.time()}
        if receipt:
            entry.update(receipt=receipt, uuid=str(uuid.uuid4()))
        pending.append(entry)
        self._owed_results += 1
        try:
            if receipt:
                await self._query_with_id(text, entry["uuid"])
            else:
                await self._client.query(text)
        except Exception as e:
            logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] inject failed: {e}")
            if entry in self._pending_injects:
                self._pending_injects.remove(entry)
                self._owed_results = max(0, self._owed_results - 1)
                if receipt and client_id is not None:
                    receipt.settle(False, self._out_q)
            return False
        return True

    async def _drop_pending_injects(self, stale_only: bool = False) -> None:
        """Injected messages the CLI never took in go back to the sender's
        queue as unsent: the session goes away, the turn they went into ended
        owing nothing, or (stale_only) they waited past the age cap."""
        pending = getattr(self, "_pending_injects", None) or []
        if stale_only:
            cutoff = time.time() - _PENDING_INJECT_MAX_AGE_S
            gone = [e for e in pending if e.get("at", cutoff) < cutoff]
            self._pending_injects = [e for e in pending if e not in gone]
            # No Result came since it went in: none will come for it now.
            unanswered = sum(1 for e in gone if not e["answered"])
            self._owed_results = max(0, self._owed_results - unanswered)
            pending = gone
        else:
            self._pending_injects = []
        if not pending:
            return
        for entry in pending:
            if entry.get("receipt"):
                entry["receipt"].settle(False, self._out_q)
        ids = [e["client_id"] for e in pending if e["client_id"] is not None and not e.get("receipt")]
        if not ids:
            return
        frame = {"type": "user_injected_dropped", "client_ids": ids}
        if self._out_q is not None:
            await self._out_q.put(frame)
        else:
            self._notify_inject(frame)

    async def _on_user_echo(self, text: str, message_id=None) -> None:
        """The CLI took in a plain user message (replay-user-messages)."""
        opening = getattr(self, "_opening_receipt", None)
        if opening and message_id == opening[0]:
            opening[1].settle(True)
            self._opening_receipt = None
            self._opening_echo = None
            return
        pending = self._pending_injects
        entry = next((e for e in pending if message_id and e.get("uuid") == message_id), None)
        if entry is None:
            # Legacy callers and internal notes use string queries. Never let
            # an uncorrelated replay spend a UUID-bearing queue entry.
            key = text.strip()
            if self._opening_echo is not None and key == self._opening_echo.strip():
                self._opening_echo = None
                return
            if pending and pending[0]["text"].strip() != key:
                await self._drop_pending_injects(stale_only=True)
                pending = self._pending_injects
            if not pending or pending[0].get("uuid") or pending[0]["text"].strip() != key:
                return
            entry = pending[0]
        pending.remove(entry)
        if not self._turn_active:
            # A Stop ended the turn it was sent into: the CLI runs it as its
            # own turn (measured 7 Nov 2026), whose Result pays the inject.
            if self._owed_results == 0:
                self._owed_results = 1
            self._begin_turn(unprompted=True)
        elif not entry["answered"]:
            # Same turn: the CLI answers both with one Result.
            self._owed_results = max(0, self._owed_results - 1)
        if entry["client_id"] is None:
            if entry.get("receipt"):
                entry["receipt"].settle(True)
            return  # the Stop note: no user row, nothing for a queue
        await self._flush_deltas()
        before = self._final_text
        self._final_text = ""
        self._stream_tail = ""
        self.last_reply_text = ""
        self._injected_this_turn = True
        if entry.get("receipt"):
            entry["receipt"].settle(True, self._out_q)
        frame = {"type": "user_injected", "client_id": entry["client_id"], "text": entry["text"]}
        if self._out_q is not None:
            await self._out_q.put(frame)
            return
        # No stream listens: store the split now, and show the rest as a new
        # followed turn, so a follower re-reads the stored rows first.
        if _INJECT_SAVE_CB is not None:
            try:
                _INJECT_SAVE_CB(self.conversation_id, before, entry["text"], self.model)
            except Exception:
                logger.exception("[ClaudeSDKSession] injected message not stored")
        if before and self._agent_tap is not None:
            self._end_agent_tap("done")
            self._start_agent_tap()
        self._notify_inject(frame)

    def _start_agent_tap(self) -> None:
        try:
            from agentic import turn_events
            self._agent_tap = turn_events.TurnTap(self.conversation_id, "claude", self.model or "", "agent")
            self._agent_tap.start()
        except Exception:
            logger.exception("[ClaudeSDKSession] CLI turn not recorded")
            self._agent_tap = None

    def _end_agent_tap(self, status: str) -> None:
        tap, self._agent_tap = getattr(self, "_agent_tap", None), None
        if tap is not None:
            tap.end(status)

    def bg_tasks(self) -> List[dict]:
        """Snapshot of the running background tasks."""
        out = []
        for tid, desc in self._active_tasks.items():
            meta = self._task_meta.get(tid) or {}
            out.append({"task_id": tid, "desc": desc, "kind": meta.get("kind", "other"),
                        "started_at": meta.get("started_at")})
        return out

    def _tasks_changed(self) -> None:
        if self._retired:
            return
        self.bg_tasks_version += 1
        snapshot = self.bg_tasks()
        for fn in list(_BG_TASK_LISTENERS):
            try:
                fn(self.conversation_id, snapshot)
            except Exception:
                logger.exception("[ClaudeSDKSession] bg_tasks listener failed")

    def _task_kind(self, msg) -> str:
        task_type = (getattr(msg, "task_type", None) or "").lower()
        if "bash" in task_type or "shell" in task_type:
            return "bash"
        if "agent" in task_type:
            return "agent"
        tool = self._tool_names.get(getattr(msg, "tool_use_id", None) or "")
        if tool in ("Task", "Agent"):
            return "agent"
        if tool == "Bash":
            return "bash"
        return "other"

    def _take_task_result(self, pending: _PendingTaskResult) -> None:
        self._pending_task_results.remove(pending)
        if pending.timer is not None:
            pending.timer.cancel()

    def _expire_task_result(self, pending: _PendingTaskResult) -> None:
        self._take_task_result(pending)
        self._publish(pending.fallback())

    def _task_ended(self, task_id: str, status: Optional[str]) -> Tuple[str, bool]:
        """Drop a finished task; a Stop's casualty is kept apart from real finishes.

        Returns (desc, counted). Only the first end of a running task counts: a
        second one for the same id, or one for a task never seen, only names it.
        """
        if task_id not in self._active_tasks:
            return self._ended_tasks.setdefault(task_id, "Görev"), False
        desc = self._active_tasks.pop(task_id)
        self._ended_tasks[task_id] = desc
        can_wake = self._can_wake(task_id)
        self._task_meta.pop(task_id, None)
        if (status != "completed" and task_id in self._cancel_tasks
                and time.time() - self._cancel_at <= _STOP_KILL_WINDOW_S):
            self._stop_killed.append(desc)
        elif can_wake:
            # Only background work the main agent started can wake the chat;
            # a foreground tool call was reported in its own turn, and a
            # subagent's internal task belongs to that subagent.
            self._done_tasks.append(desc)
        self._tasks_changed()
        return desc, True

    def take_stop_notice(self) -> str:
        """The lines telling the model which background tasks a Stop or a session
        close ended, once."""
        lines = []
        if self._stop_killed:
            lines.append(_STOP_KILLED_NOTICE.format(names=", ".join(dict.fromkeys(self._stop_killed))))
            self._stop_killed = []
        reset = take_reset_notice(self.conversation_id)
        if reset:
            lines.append(reset)
        return "\n".join(lines)

    @property
    def background_pending(self) -> bool:
        """Work that can continue this chat after its stream ends."""
        return not self._retired and bool(
            self._done_tasks or self._drain_state or self.unprompted_turn_active
            or any(self._can_wake(tid) for tid in self._active_tasks))

    def _can_wake(self, task_id: str) -> bool:
        meta = self._task_meta.get(task_id) or {}
        return not (meta.get("foreground") or meta.get("subagent_owned"))

    @property
    def unprompted_turn_active(self) -> bool:
        """A CLI turn runs with no listener (unprompted, or its stream went away)."""
        return self._turn_active and self._out_q is None

    @property
    def trusted_unprompted_turn(self) -> bool:
        """A CLI-begun turn that is provably running: the reader is alive and
        the session unbroken. A stream() turn whose query raised, or a reader
        that hit EOF, leaves _turn_active set on an idle chat; those must not
        vouch for an approval claim."""
        rt = self._reader_task
        return (self._turn_active and self._out_q is None and self._turn_unprompted
                and not self._broken and rt is not None and not rt.done())

    @property
    def trusted_stream_turn(self) -> bool:
        """The main CLI has answered this stream's query and still owes its Result.

        A Stop can outlive both the listener and the runner following a new
        message. Neither a queued query nor traffic from a helper proves that
        the main model is running.
        """
        rt = self._reader_task
        return (self._turn_active and not self._turn_unprompted and self._main_reply_started
                and self._owed_results > 0 and self.is_live and not self._retired
                and rt is not None and not rt.done())

    @property
    def trusted_background_task(self) -> bool:
        """A background task of this session provably runs: the reader is alive,
        the session unbroken and not retired, and a task the CLI explicitly
        reported as backgrounded has not reported its end. Such a task keeps
        calling tools after its turn ended, with this chat's id in its
        environment. Fails closed: a task with no meta, a task that is not a
        subagent, or one whose start did not carry is_backgrounded=true (nor a
        later task_updated patch), does not count; a foreground task therefore
        never does."""
        rt = self._reader_task
        if not self._started or self._broken or self._retired or rt is None or rt.done():
            return False
        for tid in self._active_tasks:
            meta = self._task_meta.get(tid)
            # Only a subagent makes tool calls; a background shell (a dev
            # server) never vouches.
            if (isinstance(meta, dict) and meta.get("backgrounded") is True
                    and meta.get("kind") == "agent" and not meta.get("ended")):
                return True
        return False

    def _begin_turn(self, unprompted: bool = False):
        self._turn_unprompted = unprompted
        self._main_reply_started = False
        if self._drain_state == "grace":
            # Tasks finished with no turn running. The CLI continuing by itself
            # IS the continuation; a user/wake turn sees the notification
            # in-session and the rule is applied again once it ends.
            if unprompted:
                self._drain_state = None
                self._done_tasks = []
            else:
                self._drain_state = "after_turn"
        self._turn_active = True
        self._auth_failed = False
        self._final_text = ""
        self._last_result_text = ""
        self.last_reply_text = ""
        self.turn_had_tool_call = False
        self._streamed_blocks = set()
        self._saw_thinking_delta = False
        self._stream_tail = ""
        self._txt_buf = ""
        self._think_buf = ""
        self._turn_tokens = 0
        self._msg_tokens_seen = 0
        self._absorbed_result_at = 0.0
        self._turn_started_at = time.time()
        self._cancel_requested = False
        self._injected_this_turn = False
        if not unprompted:
            # A Stop's window ends when the next user or wake turn starts. The
            # CLI's own turn can start between two kill notices of the same Stop
            # (audit B5, 4 Nov 2026): wiping it there counted the second
            # casualty as a finish and woke the chat.
            self._cancel_at = 0.0
            self._cancel_tasks = set()
        self._usage_event = None
        self._cancel_grace()
        if unprompted:
            self._start_agent_tap()

    async def _flush_deltas(self):
        if self._think_buf:
            t, self._think_buf = self._think_buf, ""
            await self._emit({"type": "thinking", "text": t})
        if self._txt_buf:
            t, self._txt_buf = self._txt_buf, ""
            await self._emit({"type": "text", "content": t})

    async def _finish_turn(self, error: Optional[str] = None):
        """Turu kapat: usage + response + done + sentinel. SSE koptuysa metni DB'ye yaz."""
        if not self._turn_active:
            return
        self._turn_active = False
        auth_failed = getattr(self, "_auth_failed", False) and not self._cancel_requested
        if auth_failed:
            error = "Claude Code authentication failed. Sign in again."
        self._cancel_grace()
        await self._flush_deltas()
        if getattr(self, "_opening_receipt", None):
            self._opening_receipt[1].settle(False)
            self._opening_receipt = None
        if self._owed_results == 0:
            # The turn ended owing nothing: a message sent into it and never
            # echoed was not read, and must not wait into a later turn (audit
            # CC-2). With Results still owed (a Stop) the CLI runs it itself.
            await self._drop_pending_injects()
        final = self._final_text or ("" if getattr(self, "_injected_this_turn", False)
                                     else self._last_result_text)
        q = self._out_q
        if q is not None:
            if self._usage_event:
                await q.put(self._usage_event)
            if error:
                # ⚠️ Maskeleme BURADA, çağrı yerinde değil: oturumdan çıkan her
                # hata olayı bu boğazdan geçiyor ve buradan doğrudan SSE'ye,
                # yani tarayıcıya gidiyor. Oturum yapılandırması artık unityMCP
                # `X-API-Key`'ini taşıdığı için istisna metni sırrı taşıyabilir.
                # Denetim bulgusu: dış döngüde yapılan maskeleme reader
                # döngüsünden gelen hataları KAPSAMIYORDU — bir korumayı
                # çağrı yerine koymak, unutulan çağrı kadar koruma demek.
                from secret_redaction import redact_secrets as _redact
                # ONE terminal event per turn: on the error path the turn ends
                # with `error` and MUST NOT also send `done`. It used to send
                # both, and `_normalize_session_event` then stamped the `done`
                # with the default `stop_reason="complete"` — so a transport
                # failure reached the UI as a failure AND a successful
                # completion, and the user could not tell which was true
                # (audit, 30 Aug 2026).
                #
                # The partial text still goes out first: `response` carries
                # content, not termination, and dropping it would turn a
                # reporting bug into data loss. Ending the stream is the
                # sentinel's job, not `done`'s — see `stream()`, which breaks
                # on `None`.
                if final:
                    await q.put({"type": "response", "content": final})
                event = {"type": "error", "message": _redact(str(error))}
                if auth_failed:
                    event.update(code="cli_auth_failed", provider="claude")
                await q.put(event)
            else:
                await q.put({"type": "response", "content": final})
                if self.session_id:
                    self._resumable = True
                await q.put({"type": "done", "session_id": self.session_id})
            await q.put(None)  # sentinel → stream() biter
            # The consumer still owns its local queue until it reads None.
            # No later event can be consumed from that queue.
            if self._turn_lock.locked():
                self._out_q = None
        elif final and not error:
            # SSE kapalıyken biten tur (Durdur/kopma sonrası otonom devam) → kaybolmasın.
            # Its text lives only here: an unprompted turn's ring record carries
            # it live, and this is its one DB row.
            if _DB_SAVE_CB is not None:
                try:
                    _DB_SAVE_CB(self.conversation_id, final, self.model)
                    logger.info(f"[ClaudeSDKSession:{self.conversation_id}] otonom tur yanıtı DB'ye kaydedildi ({len(final)} kr)")
                except Exception:
                    logger.exception("[ClaudeSDKSession] otonom yanıt DB kaydı başarısız")
        self._end_agent_tap("error" if error else "done")
        if q is None:
            self._end_unprompted_computer_presence()
            if _UNHEARD_TURN_END_CB is not None:
                try:
                    from secret_redaction import redact_secrets
                    _UNHEARD_TURN_END_CB(
                        self.conversation_id, self.last_reply_text or ("" if self.turn_had_tool_call else final),
                        redact_secrets(str(error)) if error else None,
                        self._cancel_requested, self._turn_unprompted)
                except Exception:
                    logger.exception("[ClaudeSDKSession] unheard turn end not reported")
        # Tasks finished while this turn ran: the model saw the notification
        # in-session; give the CLI the same grace before waking, once.
        if self._drain_state == "after_turn" and not self._active_tasks:
            self._drain_state = "grace"
            self._schedule_grace(_TASKS_DONE_GRACE_S)

    def _end_unprompted_computer_presence(self):
        """An unprompted turn is not in ambient_turn, so nothing else ends its computer presence."""
        cid = self.conversation_id
        if type(cid) is not int or cid <= 0:
            return
        try:
            from agentic.approval_policy import _end_computer_activity, conversation_turn_in_flight
            if not conversation_turn_in_flight(cid):
                _end_computer_activity(cid)
        except Exception:
            logger.exception("[ClaudeSDKSession:%s] could not end computer presence", cid)

    # ── Wake-once timer for finished background tasks ───────────────────
    def _cancel_grace(self):
        gt = self._grace_task
        self._grace_task = None
        if gt is not None and not gt.done():
            gt.cancel()

    def _schedule_grace(self, delay: float):
        self._cancel_grace()
        self._grace_task = asyncio.create_task(self._grace_fire(delay))

    async def _grace_fire(self, delay: float):
        """No unprompted CLI turn came within the grace (a subagent, measured
        4 Nov 2026): leave ONE wake notice for the renderer to start the turn."""
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if self._drain_state != "grace" or self._broken:
            return
        if self._turn_active:
            self._drain_state = "after_turn"
            return
        self._drain_state = None
        logger.info(f"[ClaudeSDKSession:{self.conversation_id}] görevler bitti, CLI kendiliğinden devam etmedi → wake")
        self._queue_wake("tasks_done")

    def _queue_wake(self, reason: str) -> None:
        """Leave an AUTO-WAKE notice for work that finished with no turn to carry it.

        `/wake-stream-all` carries it to the client, and the client starts the
        next turn itself; the CLI's own unprompted turn, when there is one, is
        followed live through the turn-event ring instead.
        """
        names = ", ".join(self._done_tasks[-3:]) if self._done_tasks else "background work"
        self._done_tasks = []
        try:
            from agentic.wake_queue import enqueue as _wake_enqueue
            _wake_enqueue(self.conversation_id, f"{reason}|{names}")
        except Exception:
            logger.exception("[ClaudeSDKSession] failed to enqueue wake notification")

    def _maybe_tasks_drained(self) -> None:
        """The last running task ended: apply the wake-once rule.

        With no turn running, wait the grace for the CLI's unprompted turn (it
        comes for a background shell, not for a subagent); with a turn running,
        apply the same once that turn ends. Tasks a Stop ended wake nothing.
        """
        if self._active_tasks or not self._done_tasks:
            return
        if self._turn_active:
            self._drain_state = "after_turn"
            return
        self._drain_state = "grace"
        self._schedule_grace(_TASKS_DONE_GRACE_S)

    # ── Mesaj çevirici + tur durum makinesi ──────────────────────────────
    def _on_main_reply(self):
        # Both message_start and a complete AssistantMessage can be the first
        # evidence of a reply. Their callers filter out subagent traffic.
        self._opening_echo = None
        if self._owed_results == 0:
            self._owed_results = 1
        if not self._turn_active:
            self._begin_turn(unprompted=True)
        self._main_reply_started = True
        self._cancel_grace()

    async def _on_message(self, msg):
        from claude_agent_sdk import (
            AssistantMessage, RateLimitEvent, ResultMessage, StreamEvent, SystemMessage,
            TaskNotificationMessage, TaskProgressMessage, TaskStartedMessage,
            TaskUpdatedMessage, TERMINAL_TASK_STATUSES,
            TextBlock, ThinkingBlock, ToolResultBlock, ToolUseBlock, UserMessage,
        )

        self._last_cli_msg_at = time.time()
        # ping/keepalive stream-event'leri ilerleme SAYILMAZ (Fable düşünürken sırf ping akar)
        if not (isinstance(msg, StreamEvent) and (msg.event or {}).get("type") == "ping"):
            self._last_progress_at = time.time()

        # Kullanım limiti sinyali — eskiden sessizce düşüyordu; kullanıcı limit
        # yüzünden bekleyen turu "dondu" sanıyordu. Artık açıkça gösterilir.
        if isinstance(msg, RateLimitEvent):
            info = msg.rate_limit_info
            self._rate_limit = {"status": info.status, "resets_at": info.resets_at,
                                "type": info.rate_limit_type, "utilization": info.utilization}
            if info.status == "rejected":
                when = ""
                if info.resets_at:
                    try:
                        from datetime import datetime as _dt
                        when = " — " + _dt.fromtimestamp(info.resets_at).strftime("%H:%M") + "'de sıfırlanır"
                    except Exception:
                        pass
                await self._emit({"type": "status",
                                  "detail": (
                                      "🚦 Claude bu isteği kullanım penceresi sinyaliyle "
                                      f"bekletiyor ({info.rate_limit_type or 'pencere'}){when}. "
                                      "Bu, hesabındaki tüm Claude erişiminin kapandığı anlamına "
                                      "gelmeyebilir; CLI otomatik yeniden deniyor. Durdur ile "
                                      "başka modele geçebilirsin."
                                  ),
                                  "tokens": self._turn_tokens})
            elif info.status == "allowed_warning":
                pct = f" (%{int(info.utilization * 100)})" if isinstance(info.utilization, (int, float)) else ""
                await self._emit({"type": "status",
                                  "detail": f"⚠️ Claude kullanım limitine yaklaşılıyor{pct}",
                                  "tokens": self._turn_tokens, "heartbeat": True})
            return

        # Task yaşam döngüsü — SystemMessage ALT SINIFLARI, önce bunlar kontrol edilir.
        if isinstance(msg, TaskStartedMessage):
            desc = msg.description or "arka plan görevi"
            # Keep distinguishable runs separate even when their notifications
            # arrive out of order. Without ids, a restart is the last boundary.
            for pending in list(self._pending_task_results):
                if pending.task_id != msg.task_id:
                    continue
                if _same_run(pending.meta, msg) is False:
                    pending.restarted = True
                else:
                    self._take_task_result(pending)
                    await self._emit(pending.fallback())
            self._ended_tasks.pop(msg.task_id, None)
            self._active_tasks[msg.task_id] = desc
            # Raw CLI fields (measured 7 Nov 2026; SDK 0.2.163 keeps them only
            # in `data`): a Bash task says is_backgrounded, a subagent's own
            # task says owned_by_subagent. A foreground task is the tool the
            # main turn waits on; Stop may end it alone (stop_task).
            raw = getattr(msg, "data", None) or {}
            meta = {"kind": self._task_kind(msg), "started_at": time.time(),
                    "identity": _task_identity(msg),
                    "subagent_owned": bool(raw.get("owned_by_subagent"))}
            _set_backgrounded(meta, raw.get("is_backgrounded"))
            self._task_meta[msg.task_id] = meta
            self._tasks_changed()
            await self._emit({"type": "status", "scope": "subagent",
                              "detail": f"🤖 Görev başladı: {desc}",
                              "tokens": self._turn_tokens})
            return
        if isinstance(msg, (TaskProgressMessage, TaskUpdatedMessage)):
            if _same_run(self._task_meta.get(msg.task_id), msg) is False:
                return
        if isinstance(msg, TaskProgressMessage):
            u = msg.usage or {}
            detail = f"🤖 {msg.description or 'Görev sürüyor'}"
            if msg.last_tool_name:
                detail += f" · {msg.last_tool_name}"
            await self._emit({"type": "status", "scope": "subagent", "detail": detail,
                              "tokens": u.get("total_tokens") or self._turn_tokens})
            return
        if isinstance(msg, TaskNotificationMessage):
            pending = next((p for p in self._pending_task_results if p.matches(msg)), None)
            if pending is not None:
                self._take_task_result(pending)
                desc, counted = pending.desc, False
            else:
                if (msg.task_id in self._ended_tasks
                        or _same_run(self._task_meta.get(msg.task_id), msg) is False):
                    return
                desc, counted = self._task_ended(msg.task_id, msg.status)
            ok = msg.status == "completed"
            icon = "✅" if ok else ("🛑" if msg.status == "stopped" else "❌")
            await self._emit({"type": "tool_result", "tool": "Subagent", "task_id": msg.task_id, "success": ok,
                              "summary": f"{icon} {desc}: {(msg.summary or msg.status)[:200]}"})
            await self._emit({"type": "status",
                              "detail": f"{icon} Görev bitti: {desc}",
                              "tokens": self._turn_tokens})
            if counted:
                self._maybe_tasks_drained()
            return
        if isinstance(msg, TaskUpdatedMessage):
            patch = getattr(msg, "patch", None)
            meta = self._task_meta.get(msg.task_id)
            if (isinstance(patch, dict) and isinstance(patch.get("is_backgrounded"), bool)
                    and msg.task_id in self._active_tasks and isinstance(meta, dict)):
                # A later move to (or back from) the background arrives as this
                # patch (CLI's own field description): Stop, the wake rule and
                # the vouch all follow it.
                _set_backgrounded(meta, patch["is_backgrounded"])
            if (msg.status is None and isinstance(patch, dict) and isinstance(meta, dict)
                    and msg.task_id in self._active_tasks
                    and (patch.get("end_time") is not None or patch.get("error"))):
                # An end with no status (end_time or error alone) says the task
                # stopped working, not how it ended: it stops vouching for the
                # chat here, and the task's own end (a terminal status or its
                # notification, else the session's cleanup) reports the result.
                meta["ended"] = True
            if msg.status in TERMINAL_TASK_STATUSES and msg.task_id in self._active_tasks:
                desc, _ = self._task_ended(msg.task_id, msg.status)
                pending = _PendingTaskResult(msg.task_id, meta or {}, desc, msg.status)
                self._pending_task_results.append(pending)
                pending.timer = asyncio.get_running_loop().call_later(
                    _TASK_NOTIFICATION_WAIT_S, self._expire_task_result, pending)
                self._maybe_tasks_drained()
            return

        if isinstance(msg, StreamEvent):
            await self._on_stream_event(msg)
            return

        if isinstance(msg, SystemMessage):
            data = getattr(msg, "data", None) or {}
            if getattr(msg, "subtype", None) == "compact_boundary" or (
                    isinstance(data, dict) and data.get("compact_result") == "success"):
                # Manual or automatic: the summary may drop the notes (the guide
                # stays in the system prompt), so the next turn states them again.
                import agent_guide
                agent_guide.briefing_of(self).forget()
            if isinstance(data, dict) and data.get("compact_result"):
                waiter = getattr(self, "_compact_waiter", None)
                if waiter is not None and not waiter.done():
                    waiter.set_result(data.get("compact_result") == "success")
                return
            if getattr(msg, "subtype", None) == "init" and isinstance(data, dict):
                self.session_id = data.get("session_id") or self.session_id
                # Slash komutlarını + skill'leri cache'le ('/' autocomplete için).
                # Canlı session daha günceldir → warmup değerinin üzerine yazar.
                global _SLASH_COMMANDS_CACHE, _SKILLS_CACHE
                sc = data.get("slash_commands")
                if isinstance(sc, list) and sc:
                    _SLASH_COMMANDS_CACHE = sc
                sk = data.get("skills")
                if isinstance(sk, list) and sk:
                    _SKILLS_CACHE = list(sk)
            return

        if isinstance(msg, AssistantMessage):
            if getattr(msg, "parent_tool_use_id", None):
                return  # subagent iç trafiği ana transcript'e karışmasın
            _api_err = getattr(msg, "error", None)
            # Let the CLI finish retrying before emitting the turn's terminal error.
            self._auth_failed = _api_err == "authentication_failed"
            if _api_err:
                _err_tr = {
                    "rate_limit": "kullanım limiti", "server_error": "sunucu hatası (Anthropic)",
                    "billing_error": "faturalama sorunu", "authentication_failed": "oturum/auth hatası",
                    "invalid_request": "geçersiz istek",
                }.get(_api_err, _api_err)
                await self._emit({"type": "status",
                                  "detail": f"⚠️ Claude API: {_err_tr} — CLI otomatik yeniden deniyor…",
                                  "tokens": self._turn_tokens})
            self._on_main_reply()
            # The CLI can deliver a complete message or just the latest
            # block. Delta indices are scoped to one native message.
            covered, self._streamed_blocks = self._streamed_blocks, set()
            for index, b in enumerate(msg.content):
                if isinstance(b, TextBlock):
                    sep = block_break(self._final_text) if b.text else ""
                    self._final_text += sep + b.text
                    self.last_reply_text += b.text
                    if b.text and index not in covered and not (len(msg.content) == 1 and covered):
                        await self._flush_deltas()
                        self._stream_tail = (sep + b.text)[-2:]
                        await self._emit({"type": "text", "content": sep + b.text})
                elif isinstance(b, ThinkingBlock):
                    if not self._saw_thinking_delta and b.thinking:
                        await self._emit({"type": "thinking", "text": b.thinking})
                elif isinstance(b, ToolUseBlock):
                    self.last_reply_text = ""
                    self.turn_had_tool_call = True
                    await self._flush_deltas()  # sıra korunumu: metin → araç
                    inp = b.input or {}
                    tool_id = getattr(b, "id", None)
                    if tool_id:
                        self._tool_names[tool_id] = family_tool(b.name)
                        if self._tool_names[tool_id] == _SCRIPT_TOOL:
                            self._open_scripts[tool_id] = inp.get("code")
                    if b.name in ("Task", "Agent"):
                        desc = inp.get("description") or inp.get("prompt", "")[:80] or "subagent"
                        await self._emit({"type": "tool_call", "tool": "Subagent",
                                          "tool_id": tool_id,
                                          "arguments": _trim_args(inp),
                                          "summary": f"🤖 {desc}"})
                        await self._emit({"type": "status",
                                          "detail": f"🤖 Subagent çalışıyor: {desc}",
                                          "tokens": self._turn_tokens})
                    elif b.name in _PLAN_TOOLS:
                        # Plan/todo: ham döküm yerine tek "plan yapıyor" sinyali
                        await self._emit({"type": "tool_call", "tool": "TodoWrite", "summary": ""})
                    elif b.name in _NOISE_TOOLS:
                        continue  # düşük-değerli iç araçları gizle
                    else:
                        await self._emit({"type": "tool_call", "tool": family_tool(b.name),
                                          "tool_id": tool_id,
                                          "arguments": _trim_args(inp),
                                          "summary": _describe_tool(b.name, inp)})
            return

        if isinstance(msg, UserMessage):
            # Araç SONUÇLARI user-mesajı olarak döner (ToolResultBlock) → chip'in
            # "ÇIKTI" paneli buradan dolar. Subagent iç trafiği yine dışarıda.
            if getattr(msg, "parent_tool_use_id", None):
                return
            content = getattr(msg, "content", None)
            message_id = getattr(msg, "uuid", None)
            if isinstance(content, str) or (message_id and (
                    (getattr(self, "_opening_receipt", None) and self._opening_receipt[0] == message_id)
                    or any(e.get("uuid") == message_id for e in getattr(self, "_pending_injects", ())))):
                await self._on_user_echo(content if isinstance(content, str) else "", message_id)
                return
            if not isinstance(content, list):
                return
            for b in content:
                if not isinstance(b, ToolResultBlock):
                    continue
                name = self._tool_names.pop(getattr(b, "tool_use_id", ""), None)
                self._open_scripts.pop(getattr(b, "tool_use_id", ""), None)
                if not name or name in _NOISE_TOOLS or name in _PLAN_TOOLS:
                    continue
                await self._emit(_tool_result_event(
                    name, getattr(b, "tool_use_id", None), not bool(getattr(b, "is_error", False)),
                    _tool_result_text(b) or ""))
            return

        if isinstance(msg, ResultMessage):
            if getattr(msg, "parent_tool_use_id", None):
                return
            if getattr(self, "_compact_result_owed", False) and getattr(msg, "num_turns", None) == 0:
                # The /compact's own Result: it ends no turn and owes nothing.
                self._compact_result_owed = False
                return
            early, self._early_result_ok = self._early_result_ok, False
            if (getattr(self, "_opening_receipt", None) and self._turn_active
                    and self._out_q is not None and not self._cancel_requested
                    and self._owed_results <= 1):
                # Until the opening UUID replays, even a nonempty result may
                # belong to the previous turn. Keep the idle fallback armed.
                self._absorbed_result_at = time.time()
                return
            if (early and self._opening_echo is not None and self._out_q is not None
                    and self._turn_active and not self._cancel_requested
                    and self._owed_results <= 1
                    and not self._final_text and not getattr(msg, "result", None)
                    and not self._opening_echo.lstrip().startswith("/")):
                # The CLI has not echoed this stream's query yet, so this Result
                # closes an earlier CLI turn (a background-task notification
                # turn that was pending when the user sent). Only an empty Result
                # counts: one with text could be the answer of a CLI that does
                # not echo. Owed stays: the idle fallback in stream() bounds a
                # missing echo.
                self._absorbed_result_at = time.time()
                return
            for entry in getattr(self, "_pending_injects", None) or []:
                entry["answered"] = True
            if self._out_q is None and self._txt_buf:
                # A short final delta can arrive without content_block_stop.
                # Publish it while the main reply still owns the turn.
                await self._flush_deltas()
            self._owed_results = max(0, self._owed_results - 1)
            if self._owed_results > 0 and self._out_q is not None and not self._cancel_requested:
                # An earlier turn ended; this stream still awaits its own Result.
                self._absorbed_result_at = time.time()
                if getattr(msg, "is_error", False) and getattr(msg, "result", None):
                    text = block_break(self._final_text) + msg.result
                    self._final_text += text
                    self._stream_tail = (self._stream_tail + text)[-2:]
                    self._txt_buf += text
                await self._flush_deltas()
                return
            self._last_result_text = getattr(msg, "result", "") or ""
            self._usage_event = self._build_usage_event(msg)
            # Running background tasks never hold the turn: the renderer shows
            # them from the `bg_tasks` frame and the wake-once rule continues.
            await self._finish_turn()
            return

    async def _on_stream_event(self, msg):
        """Partial (canlı) akış: thinking/text delta'ları + token sayacı."""
        if getattr(msg, "parent_tool_use_id", None):
            return  # subagent delta'ları ana akışa karışmasın (TaskProgress zaten raporlar)
        e = msg.event or {}
        et = e.get("type")
        if et == "content_block_delta":
            d = e.get("delta") or {}
            dt = d.get("type")
            if dt == "thinking_delta":
                self._saw_thinking_delta = True
                self._think_buf += d.get("thinking", "")
                if len(self._think_buf) >= _DELTA_FLUSH_CHARS:
                    t, self._think_buf = self._think_buf, ""
                    await self._emit({"type": "thinking", "text": t})
            elif dt == "text_delta":
                txt = d.get("text", "")
                index = e.get("index", 0)
                if txt and index not in self._streamed_blocks:
                    self._streamed_blocks.add(index)
                    txt = block_break(self._stream_tail) + txt
                self._txt_buf += txt
                self._stream_tail = (self._stream_tail + txt)[-2:]
                if len(self._txt_buf) >= _DELTA_FLUSH_CHARS:
                    t, self._txt_buf = self._txt_buf, ""
                    await self._emit({"type": "text", "content": t})
        elif et in ("content_block_stop", "message_stop"):
            await self._flush_deltas()
        elif et == "message_start":
            self._on_main_reply()
            self._streamed_blocks.clear()
            self._msg_tokens_seen = 0
        elif et == "message_delta":
            out = ((e.get("usage") or {}).get("output_tokens"))
            if isinstance(out, int) and out > 0:
                self._turn_tokens += max(0, out - self._msg_tokens_seen)
                self._msg_tokens_seen = out
                await self._emit({"type": "status", "tokens": self._turn_tokens,
                                  "heartbeat": True})

    def _build_usage_event(self, msg) -> dict:
        u = getattr(msg, "usage", None) or {}
        inp = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) \
            + (u.get("cache_read_input_tokens") or 0)
        return {
            "type": "turn_usage",
            "input_tokens": inp,
            "output_tokens": u.get("output_tokens") or self._turn_tokens or 0,
            "cost_usd": getattr(msg, "total_cost_usd", None),
            "duration_ms": getattr(msg, "duration_ms", None)
                           or int((time.time() - self._turn_started_at) * 1000),
        }

    # ── Mesaj akışı: bir tur gönder, event dict'leri yield et ────────────
    async def stream(self, message: str, lock_timeout: float = 10.0) -> AsyncGenerator[dict, None]:
        if not self._started:
            await self.start()
        if self._broken:
            raise SessionBusyError("Claude session kopmuş (reader ölü).")

        self._lock_waiters += 1
        try:
            if lock_timeout <= 0:
                # `lock_timeout=0` = "meşguldür de bekleme". Yan kanallar (rapor ucu)
                # bunu kullanır: eskiden çağıran önce `session_busy()` sorup sonra
                # buraya giriyordu, ve iki işlem arasında başlayan bir tur "anında
                # busy" vaadini yalanlıyordu (denetim, 30 Ağu 2026).
                #
                # Kontrol ile alma arasında ASKIYA ALMA NOKTASI YOK: asyncio.Lock
                # serbestken `acquire()` hiç await etmeden döner, yani bu iki satır
                # event loop açısından bölünemez. (`wait_for(..., timeout=0)` burada
                # ÇALIŞMAZ: coroutine'i henüz koşmamış bir task'a sarıp hemen iptal
                # eder, yani kilit boşken bile TimeoutError üretirdi.)
                if self._turn_lock.locked():
                    raise SessionBusyError("Bir tur akıyor.")
                await self._turn_lock.acquire()
            else:
                # Kilidi SINIRLI bekle: önceki tur sıkıştıysa sonsuza dek "düşünüyor"da
                # kalınmaz — SessionBusyError fırlar, AgentRunner session'ı resetleyip dener.
                try:
                    await asyncio.wait_for(self._turn_lock.acquire(), timeout=lock_timeout)
                except asyncio.TimeoutError:
                    raise SessionBusyError("Önceki tur kilidi bırakmadı.")
        finally:
            self._lock_waiters -= 1

        out_q: asyncio.Queue = asyncio.Queue()
        try:
            await self._drop_pending_injects(stale_only=True)
            # Read before this stream installs its queue: a turn running with no
            # queue is an autonomous one.
            autonomous = self._turn_active and self._out_q is None
            self._out_q = out_q
            self._cancel_event = asyncio.Event()
            self._active_gate_ids.clear()
            # An autonomous turn (the CLI continuing after a background task, with no
            # one listening) may be in progress. Its Result comes before this
            # request's, and used to end this stream with the old answer while the
            # real one went nowhere (audit of 35057cf). Take that turn over: its text
            # is shown here and its Result does not count as this request's answer.
            carried = self._final_text if autonomous else None
            # The taken-over turn's ring record ends; this request records its own.
            self._end_agent_tap("done")
            self._begin_turn()
            if carried is not None:
                if carried:
                    self._final_text = carried
                    self._stream_tail = carried[-2:]
                    await out_q.put({"type": "text", "content": carried})
            try:
                self._owed_results += 1
                self._opening_echo = message
                self._early_result_ok = self._owed_results == 1
                receipt = queued_turn.get()
                if receipt and receipt.conversation_id == self.conversation_id:
                    self._opening_receipt = (str(uuid.uuid4()), receipt)
                    await self._query_with_id(message, self._opening_receipt[0])
                else:
                    await self._client.query(message)
            except BaseException:
                self._opening_receipt = None
                self._owed_results = max(0, self._owed_results - 1)
                raise
            while True:
                try:
                    ev = await asyncio.wait_for(out_q.get(), timeout=20.0)
                except asyncio.TimeoutError:
                    if (self._turn_active and self._owed_results > 0
                            and self._absorbed_result_at > 0
                            and time.time() - max(self._absorbed_result_at, self._last_cli_msg_at) >= _OWED_RESULT_IDLE_S
                            and not self._active_tasks
                            and not (self._rate_limit and self._rate_limit.get("status") == "rejected")):
                        logger.warning(f"[ClaudeSDKSession:{self.conversation_id}] idle CLI still owes "
                                       f"{self._owed_results} Result(s); finishing the stream")
                        self._owed_results = 0
                        await self._finish_turn()
                        continue
                    # Kalp atışı: SSE'yi canlı tut + kullanıcıya NEDEN beklediğini söyle.
                    hb: Dict[str, Any] = {"type": "status", "heartbeat": True,
                                          "tokens": self._turn_tokens}
                    stall = int(time.time() - self._last_cli_msg_at)
                    if self._rate_limit and self._rate_limit.get("status") == "rejected":
                        hb["detail"] = (
                            "🚦 Claude isteği kullanım penceresi nedeniyle bekliyor — "
                            "bu tüm hesap erişiminin kapandığı anlamına gelmeyebilir "
                            "(Durdur ile başka modele geçebilirsin)"
                        )
                    elif stall >= 90:
                        # CLI'dan uzun süredir hiç mesaj yok → model düşünüyor olabilir ama
                        # limit/yoğunluk backoff'u da olabilir. Kör "düşünüyor" yerine dürüst bilgi.
                        hb["detail"] = (f"⏳ Claude API {stall // 60} dk {stall % 60} sn'dir sessiz — "
                                        "uzun düşünme ya da limit/yoğunluk (otomatik yeniden deneniyor)")
                    yield hb
                    continue
                if ev is None:
                    break
                yield ev
        finally:
            # Detach the queue BEFORE the context reading below (up to 5 s):
            # anything the CLI sends after this request's Result (an echo, the
            # CLI's own turn after a Stop) is unprompted output then, shown
            # through the ring and stored, never put on a queue nobody reads
            # (audit CC-1). The lock stays held until the reading is done.
            self._out_q = None
            # Cancellation may have overtaken a queued result. Only recover
            # events the stream never yielded to the route's tap.
            while not out_q.empty():
                pending = out_q.get_nowait()
                if pending and pending.get("type") == "tool_result" and "task_id" in pending:
                    self._publish_idle_result(pending)
            try:
                await self._refresh_context_reading()
                if self._post_compact_read_owed():
                    # A /compact queued behind this turn ran while that reading
                    # was in flight: it is the pre-compact value.
                    await self._refresh_context_reading(after_compact=True)
            finally:
                # NOT: reader'ı BEKLEMEYİZ/iptal etmeyiz (eski 'await task' kilidi burdaydı).
                # SSE koptuysa tur CLI'da sürer; reader biten turun metnini DB'ye kaydeder.
                self._cancel_event = None
                self._active_gate_ids.clear()
                self._turn_lock.release()


def _identity_mismatch(sess: "ClaudeSDKSession", kwargs: dict) -> Optional[str]:
    """Cache'li session istenen CONNECT-TIME kimliğiyle uyuşuyor mu? Uyuşmuyorsa sebep.

    `cwd`, `model` ve `effort` SDK'ya bağlanma anında verilir ve oturum ortasında
    değiştirilemez. Ölçüldü (2026-07-28): cache anahtarı yalnız `conversation_id`
    olduğu için workspace A ile açılan session B istendiğinde aynen dönüyordu
    (etkin cwd = A), model ve effort de sessizce düşüyordu. Yani kullanıcının
    seçimi kabul ediliyormuş gibi görünüp uygulanmıyordu.

    `auto_approve` bilerek DIŞARIDA: o canlı olarak her turda güncelleniyor
    (`session.auto_approve = ...`), kimliğin parçası değil.

    cwd karşılaştırması canonical: `abspath` ile karşılaştırmak aynı dizinin
    symlink alias'ında yanlışlıkla "değişti" der ve session'ı boşuna sıfırlardı.
    """
    if "cwd" in kwargs:
        want = _canonical(kwargs.get("cwd") or ".")
        have = _canonical(sess.cwd or ".")
        if want != have:
            return f"workspace {have} → {want}"
    if "model" in kwargs and kwargs.get("model") != sess.model:
        return f"model {sess.model} → {kwargs.get('model')}"
    if "effort" in kwargs and kwargs.get("effort") != sess.effort:
        return f"effort {sess.effort} → {kwargs.get('effort')}"
    if "read_only" in kwargs and bool(kwargs.get("read_only")) != sess.read_only:
        return f"read_only {sess.read_only} → {bool(kwargs.get('read_only'))}"
    if "agent_guide" in kwargs and (kwargs.get("agent_guide") or "") != (sess.agent_guide or ""):
        return "agent guide changed"
    return None


def _evict(sess: "ClaudeSDKSession") -> None:
    """The one way a session leaves the cache: retire it (record and clear its
    tasks now, so the reset notice is complete and its slow close() cannot
    publish over a replacement's row), then drop it. Every close path calls
    this before awaiting close() (audit B11, 4 Nov 2026)."""
    sess._retire()
    if _SESSIONS.get(sess.conversation_id) is sess:
        _SESSIONS.pop(sess.conversation_id, None)


def _discard(conversation_id: int, sess: "ClaudeSDKSession") -> None:
    """Session'ı cache'ten düşür ve artıklarını arka planda kapat."""
    _evict(sess)
    try:
        asyncio.create_task(sess.close())
    except RuntimeError:
        # Çalışan bir event loop yok (senkron bağlam/test). Kapatmayı sessizce
        # atlamak subprocess sızdırırdı; en azından görünür kılıyoruz.
        logger.warning(f"[ClaudeSDKSession:{conversation_id}] loop yok — kapatma atlandı")


def get_session(conversation_id: int, **kwargs) -> ClaudeSDKSession:
    """conversation_id için canlı session'ı getir; yoksa (veya kopmuşsa) oluştur."""
    sess = _SESSIONS.get(conversation_id)
    if sess is not None and sess._broken:
        sess.close_reason = "oturum koptu"
        _discard(conversation_id, sess)
        sess = None
    if sess is not None:
        reason = _identity_mismatch(sess, kwargs)
        if reason:
            logger.info(f"[ClaudeSDKSession:{conversation_id}] {reason}; session yeniden kuruluyor")
            sess.close_reason = reason
            _discard(conversation_id, sess)
            sess = None
    if sess is None:
        sess = ClaudeSDKSession(conversation_id, **kwargs)
        _SESSIONS[conversation_id] = sess
    return sess


def peek_session(conversation_id: int) -> Optional["ClaudeSDKSession"]:
    """Canlı session'ı getir ama YOKSA KURMA.

    `get_session` eksik session'ı kuruyor, ve kurmak bir CLI süreci doğurmak
    demek. Kullanıcının bir düğmeye basması bunu tetiklememeli: rapor
    isteyen bir uç, raporlayacağı şeyi var etmemeli.

    "Canlı" = nesne var VE süreci ayakta. Başlatılmamış bir nesneyi döndürmek de
    süreç doğurmaya davetiyeydi: çağıran onu canlı sanıp `stream()` çağırıyor,
    `stream()` de `start()` ediyordu. Codex tarafındaki eşi aynı ölçütü
    kullanıyor — denetim ikisinin AYRIŞTIĞINI bulmuştu (30 Ağu 2026): burada
    `_broken` eleniyordu, orada hiçbir şey elenmiyordu.
    """
    sess = _SESSIONS.get(conversation_id)
    if sess is None or not sess.is_live:
        return None
    return sess


def session_busy(conversation_id: int) -> bool:
    """Bir tur akıyor mu.

    `stream()` tur kilidini 10 saniye bekleyip `SessionBusyError` atıyor.
    Yan kanal bunu beklememeli: kullanıcı düğmeye bastığında ya cevap ya da
    "şu an meşgul" görmeli, 10 saniyelik bir donma değil.
    """
    sess = peek_session(conversation_id)
    return bool(sess and sess._turn_lock.locked())


async def close_session(conversation_id: int):
    sess = _SESSIONS.get(conversation_id)
    if sess is None:
        return
    _evict(sess)
    await sess.close()


def live_session_ids() -> list:
    return list(_SESSIONS.keys() | {sess.conversation_id for sess in _CLOSE_TASKS})


def _close_retired_session(sess: ClaudeSDKSession) -> asyncio.Task[bool]:
    task = _CLOSE_TASKS.get(sess)
    if task is not None and not task.done():
        return task

    async def _close() -> bool:
        try:
            return await sess.close()
        except Exception as e:
            logger.warning(f"[ClaudeSDKSession:{sess.conversation_id}] idle release close failed: {e}")
            return False

    def forget_after_exit(task: asyncio.Task[bool]) -> None:
        if _CLOSE_TASKS.get(sess) is task and not task.cancelled() and task.result():
            _CLOSE_TASKS.pop(sess)

    task = asyncio.create_task(_close())
    _CLOSE_TASKS[sess] = task
    task.add_done_callback(forget_after_exit)
    return task


async def release_idle_session(
    conversation_id: int, idle_s: float = 0.0,
) -> asyncio.Task[bool] | Literal[False]:
    """Close and evict a live Claude session when it is idle and has no active work.

    All checks and `_evict` run synchronously before any `await` so a new turn
    cannot slip in between the check and eviction. The transport close itself
    runs on a tracked background task. Its result confirms whether the CLI exited.
    """
    retiring = [sess for sess in _CLOSE_TASKS if sess.conversation_id == conversation_id]
    sess = peek_session(conversation_id)
    if sess is not None:
        if sess._turn_lock.locked() or sess._lock_waiters > 0 or sess._turn_active:
            return False
        if sess._active_tasks or sess._pending_injects or not sess.session_id or not sess._resumable:
            return False
        if idle_s > 0 and time.time() - sess._last_cli_msg_at < idle_s:
            return False
        _evict(sess)
        retiring.append(sess)

    if not retiring:
        return False
    tasks = [_close_retired_session(sess) for sess in retiring]
    if len(tasks) == 1:
        return tasks[0]

    async def _all_exited() -> bool:
        return all(await asyncio.gather(*tasks))

    return asyncio.create_task(_all_exited())


async def close_all_sessions():
    for cid in list(_SESSIONS.keys()):
        await close_session(cid)
    pending = [task for task in _CLOSE_TASKS.values() if not task.done()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for sess in list(_CLOSE_TASKS):
        await asyncio.shield(_close_retired_session(sess))
