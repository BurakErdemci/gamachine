import asyncio
import inspect
import json
import os
import re
import threading
import types
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional
import logging
from collections import defaultdict
from time import time
from typing import Literal
from contextlib import asynccontextmanager

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

import chat_files
import unity_tool_policy
from unity_lane_paths import scope_workspace
from ai_providers import AIProviderManager
from auth_utils import require_conversation_owner, require_user, get_current_user, _check_token
from error_i18n import localize_sse, translate_detail
from schemas import ChatRequest, HiddenRequest, NewConversationRequest, RenameRequest, SideChatRequest

from agentic.agent_runner import AgentEvent, AgentRunner, _is_slash_command
from agentic import api_compaction
from agentic import approval_mode
from agentic import cards as _cards
from agentic import chat_model
from agentic import chat_titles
from agentic import mailbox, team_inbox
from agentic import scene_ownership, subagents
from agentic import turn_events
from agentic import turn_replies
from agentic import turn_runner
from computer_use import activity as computer_activity
from computer_use import gate as computer_gate
from computer_use import policy as computer_policy
from computer_use import settings as computer_settings
from browser_use import gateway as browser_gateway
from browser_use import settings as browser_settings
from connectors import launcher as connector_launcher
from computer_use import platform as computer_platform
from computer_use.platform import valid_app_id as valid_bundle_id
from unity_ai_mcp import unity_project_presence
from providers.agy_provider import AgyStepGateError
from agentic import turn_input

logger = logging.getLogger(__name__)


from agentic.command_gates import (
    APPROVAL_GATES as _APPROVAL_GATES, APPROVAL_RESULTS as _APPROVAL_RESULTS,
    QUESTION_GATES as _QUESTION_GATES, QUESTION_RESULTS as _QUESTION_RESULTS,
    GATE_OWNERS as _GATE_OWNERS,
    UNKNOWN_OWNER as _UNKNOWN_OWNER,
    register_gate as _register_gate, release_gate as _release_gate,
)

# Oturum raporu (`/usage`, `/context`) YALNIZ bu iki ailede var: kalıcı bir CLI
# oturumu tutan sağlayıcılar. Kimi/Copilot/Cursor/OpenCode tek atımlık koşuyor,
# Gemini/agy'de böyle bir komut yok.
_REPORT_FAMILIES_WITH_SESSIONS = {"claude", "codex"}


def _report_family(model_name: str) -> Optional[str]:
    """Abonelik modeli → sağlayıcı ailesi; TANINMAYAN ad için None.

    Aile çözümü `chat_model.subscription_family`den geliyor (koşucunun gerçekten
    sevk ettiği CLI); burada ikinci bir önek tablosu YOK.

    Tek fark bilerek: o fonksiyon bilinmeyen adı "claude"a düşürüyor (koşucu da
    öyle yapıyor). Rapor ucunda aynı düşüş zararlı: denetim (30 Ağu 2026)
    `kimi-k3`, `copilot-auto`, `cursor-auto`, `opencode:auto` seçiliyken ucun
    sohbette CACHE'TE KALMIŞ eski Claude oturumunu sorguladığını ve başka
    sağlayıcının kullanım raporunu `status: ok` ile döndürdüğünü ölçtü. Bu yüzden
    "claude" cevabı ancak ad gerçekten `claude` ile başlıyorsa kabul ediliyor;
    gerisi tanınmamıştır.
    """
    m = (model_name or "").lower()
    family = chat_model.subscription_family(m)
    if family == "claude" and not m.startswith("claude"):
        return None
    return family


scope_plan_store: dict = {}        # conversation_id → {plan, original_prompt}
continuation_store: dict = {}      # conversation_id → {plan, all_files, next_start, original_prompt}
BATCH_SIZE = 10
_COMPACT_TASKS: set[asyncio.Task] = set()

# --- RATE LIMITING: Kullanıcı başına dakikada max istek ---
CHAT_RATE_LIMIT: defaultdict = defaultdict(list)
# One budget for every chat of the local user, auto-wake turns included: 15
# could 429 a user message while a few parallel chats and branches were busy.
# It stays as a runaway-loop brake, not a provider quota (owner, 26 Sep 2026).
CHAT_RATE_LIMIT_MAX = 60           # dakikada max istek
CHAT_RATE_LIMIT_WINDOW = 60        # saniye


def _build_handoff_context(memory: str, history_messages: list,
                           budget_chars: int = 20000, per_msg_cap: int = 4000,
                           history_header: Optional[str] = None) -> str:
    """CLI'lar arası 'kaldığı yerden devam' için TAM sohbet transcript'i kurar (her iki rol).

    Bu text, yeni provider'ın session'ının ilk turunda enjekte edilir; CLI değişince
    (Claude↔Codex↔agy) yeni CLI tüm geçmişi görüp kaldığı yerden devam edebilsin diye.
    - Bütçe (budget_chars) aşılırsa en ESKİ mesajlar düşürülür, en yeniler korunur.
    - Tek tek çok uzun mesajlar per_msg_cap'e kırpılır.
    - Son mesaj (o anki kullanıcı girdisi) ayrı gönderildiği için hariç tutulur.
    Lossy özet (yalnız asistan + 300 char) yerine geçer."""
    parts = []
    if memory:
        parts.append(f"[ÖNCEKİ SOHBET HAFIZASI]\n{memory}")
    msgs = history_messages[:-1] if history_messages else []
    lines: list = []
    used = 0
    dusen = 0          # bütçeye sığmayan (yani modelin HİÇ görmediği) mesaj sayısı
    for m in reversed(msgs):
        role = (m.get("role") or "").upper()
        content = (m.get("content") or "").strip()
        if not content:
            continue
        # AUTO-WAKE notices are stored with the `system` role and do NOT enter
        # the transcript. This is a deliberate design choice for this feature:
        # carrying a wake text into a new CLI as "USER: ..." would attribute to
        # the user an instruction they never wrote, and later turns would keep
        # copying that fake instruction, poisoning the history.
        # Mail notes are the exception: their text came from the DB, not the
        # client, and a new CLI needs them to follow the chat. The label says
        # whose they are, so they cannot pass for the user's words.
        if role == "SYSTEM":
            # The terminal-import divider is a UI row, not conversation.
            if content.startswith("⌨️"):
                continue
            if subagents.is_result_message(content):
                role = "SUB-AGENT RESULT (your sub-agent, not the user)"
            elif not mailbox.is_mail_message(content):
                continue
            else:
                role = "MAIL (another chat's AI, not the user)"
        if len(content) > per_msg_cap:
            content = content[:per_msg_cap] + " …[kısaltıldı]"
        line = f"{role}: {content}"
        if used + len(line) > budget_chars and lines:
            dusen = len([x for x in msgs if (x.get("content") or "").strip()]) - len(lines)
            break
        lines.append(line)
        used += len(line)
    lines.reverse()
    if lines:
        # ⚠️ KIRPMA İŞARETLENMEK ZORUNDA. Eskiden bütçe dolunca sessizce `break`
        # ediliyordu ve model transcript'in ORTASINDAN başladığını bilmiyordu —
        # yani eksik olduğunu söyleyemiyor, hiç konuşulmamış gibi davranıyordu.
        # Kullanıcıya bu "model aptallaştı" diye görünüyor. Ölçüldü (8 Ağu 2026,
        # gerçek sohbet): 48 mesajın 17'si geçiyordu, %71 karakter kaybı.
        # Aynı deponun diğer iki yolu (agent_runner'daki agy ve one-shot CLI
        # dalları) bu işareti zaten koyuyordu; eksik olan yalnız bu yoldu.
        bas = ""
        if dusen > 0:
            bas = (f"…[bu sohbetin daha ESKİ {dusen} mesajı bağlam sınırına sığmadı ve "
                   "aşağıda YOK. Gerekirse kullanıcıya sor, hatırlıyormuş gibi yapma.]\n")
        # `history_header`: a side question must not be told to continue.
        parts.append(
            (history_header or "[SOHBET GEÇMİŞİ]") + "\n" + bas + "\n".join(lines)
        )
    return "\n\n".join(parts)


def _stored_turn_addition(event) -> str:
    """Metni bu olaydan kaydedilecek asistan turuna ne ekliyor.

    `response` modelin cevabını taşır. `done.stop_message` ise kesilen bir
    koşumun sebebini taşır: o text sohbete AKIŞ olarak basılmıyor (arayüz kendi
    kartında gösteriyor), ve döngülerin ara çıktısı `text` olayıyla gidip hiç
    kaydedilmediği için buraya eklenmezse o tur geçmişte BOŞ kalır.

    Tek fonksiyon olmasının sebebi ölçülü (30 Ağu 2026 denetimi): ilk sürümde
    yalnız `/chat-stream` `stop_message`'ı öğrenmişti, `/chat` ise kesilen her
    koşumda boş cevap döndürüp hiçbir şey kaydetmiyordu.
    """
    if event.type == "response" and "content" in event.data:
        return event.data.get("content") or ""
    if event.type == "done":
        return ((event.data or {}).get("stop_message") or "")
    return ""


def _append_turn_text(full_response: str, addition: str) -> str:
    if not addition:
        return full_response
    return full_response + ("\n\n" if full_response else "") + addition


class _TurnRecord:
    """What the stored assistant turn should contain, accumulated as events pass.

    Why the streamed `text` is buffered SEPARATELY instead of being appended
    like everything else: a normal turn streams its answer as `text` events and
    then repeats the whole answer in one final `response`, so counting both
    would store the answer twice. Only a turn that never reaches `response` —
    the fuse tripping, the progress guard firing, a provider dying mid-stream —
    needs the buffer, and that is exactly the turn that used to be stored as
    nothing but its warning line (audit, 30 Aug 2026: the user watched work
    appear on screen, then reopened the conversation and found only "the run
    was stopped").

    So the rule is a fallback, not a merge: a `response` that CARRIES SOMETHING
    wins. The content test is not decoration: a provider can emit an empty
    response envelope after streaming work (cancellation racing finalisation is
    the measured case), and an empty envelope has nothing to replace the
    streamed text with — treating it as authoritative reintroduced exactly the
    data loss this record exists to prevent (audit, 30 Aug 2026).
    """

    def __init__(self):
        self.saved = ""          # response content + done.stop_message
        self._streamed = ""      # text events, used only if no response arrived
        self._had_response = False

    def add(self, event) -> None:
        if event.type == "text":
            self._streamed += (event.data or {}).get("content") or ""
            return
        addition = _stored_turn_addition(event)
        if event.type == "response" and addition.strip():
            self._had_response = True
        self.saved = _append_turn_text(self.saved, addition)

    def value(self) -> str:
        if self._had_response or not self._streamed.strip():
            return self.saved
        return _append_turn_text(self._streamed.strip(), self.saved)

    def split(self) -> str:
        """The text so far, then start over: a message sent into the running
        turn (user_injected) is stored between the two parts."""
        part = self.value()
        self.saved, self._streamed, self._had_response = "", "", False
        return part


class QueueRequest(ChatRequest):
    conversation_id: Optional[int] = None
    user_id: Optional[int] = None
    client_id: str = Field(min_length=1, max_length=128)
    kind: Literal["message", "command"] = "message"
    when: Literal["next", "now"] = "next"
    origin: Literal["user"] = "user"
    browser_context: Any = None
    model_config = {"extra": "allow"}


class _TurnReply:
    """The turn's last assistant message: the text after its last tool call.

    A reply forwarded to another chat carries this, not the interim narration
    (`response` holds every text block of the turn, run together). A turn with
    no tool call that streams no `text` falls back to its last non-empty
    `response`; a turn that called a tool never does, so a turn ending right
    after a tool call forwards nothing.
    """

    _RESETS = ("tool_call", "tool_result", "command_approval_needed")

    def __init__(self):
        self._streamed = ""
        self._response = ""
        self._after_tool = False

    def add(self, event) -> None:
        if event.type == "user_injected":
            self._streamed = self._response = ""
            self._after_tool = False
        elif event.type == "text":
            self._streamed += (event.data or {}).get("content") or ""
        elif event.type in self._RESETS:
            self._streamed = ""
            self._after_tool = True
        elif event.type == "response":
            content = (event.data or {}).get("content") or ""
            if content.strip():
                self._response = content

    def value(self) -> str:
        if self._after_tool:
            # Codex nightaudit, 28 Sep 2026: after a tool call `response`
            # still holds the pre-tool narration ("I will inspect the
            # file."), which was forwarded as the answer.
            return self._streamed.strip()
        return self._streamed.strip() or self._response.strip()


def _sse_event(frame: Any) -> Optional[types.SimpleNamespace]:
    """A turn body's SSE frame as an event (`type`, `data`); None for anything else."""
    if not isinstance(frame, str) or not frame.startswith("data: {"):
        return None
    try:
        payload = json.loads(frame[6:])
    except ValueError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
        return None
    return types.SimpleNamespace(type=payload["type"],
                                 data={k: v for k, v in payload.items() if k != "type"})


# Kaba tahminin paydası. Bu sayı bir ÖLÇÜM DEĞİL, 4 May 2026'dan beri kodda
# duran bir sabit; yüzdeyi üreten formülün kalibrasyonu hiç doğrulanmadı.
# 30 Ağu 2026'da tek kaynağa indirilirken bilerek DEĞİŞTİRİLMEDİ: kalibrasyonu
# aynı anda oynatmak, taşımanın bir şeyi bozup bozmadığını ölçülemez yapardı.
_MAX_CONTEXT_CHARS = 200_000


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".removesuffix(".0") + "M"
    if n >= 1000:
        return f"{n / 1000:.1f}".removesuffix(".0") + "k"
    return str(n)


def _live_context_reading(conv_id: int, family: str | None, provider_type: str | None = None,
                          model_name: str | None = None) -> dict | None:
    """Reading of the session the chat runs on NOW, without starting a CLI.

    A CLI switch leaves the old provider's session alive with its last reading,
    so only the current family's session may answer; an unknown family gets
    None (the estimate) rather than a guess. An API chat's reading answers only
    for the provider and model that recorded it.
    """
    try:
        if family == "claude":
            from providers.claude_sdk_session import peek_session
            session = peek_session(conv_id)
        elif family == "codex":
            from providers.codex_session import peek_session
            session = peek_session(conv_id)
        elif family == "opencode":
            from providers.oneshot_cli import peek_session
            session = peek_session(conv_id, family)
        elif family is None:
            # API-key chats: the provider's usage of the chat's last request.
            from agentic.agent_runner import api_context_reading
            reading = api_context_reading(conv_id)
            if (isinstance(reading, dict) and provider_type
                    and reading.get("provider") == provider_type
                    and reading.get("model") == model_name):
                return reading
            return None
        else:
            return None
        reading = getattr(session, "context_reading", None)
        return reading if isinstance(reading, dict) else None
    except Exception:
        return None


def _helper_context_reading(db, row: dict) -> dict | None:
    child = row["child_conv"]
    from agentic.agent_runner import api_context_reading

    # Rows keep the model chosen at spawn. Only read the child's current choice
    # from the DB when a provider has a reading that could actually be displayed.
    if api_context_reading(child) is None and not any(
            _live_context_reading(child, family) is not None
            for family in ("claude", "codex", "opencode")):
        return None

    try:
        pair = db.get_conversation_model(child)
    except Exception:
        logger.debug("[subagents] context model of chat %s unavailable", child, exc_info=True)
        return None
    if pair is None:
        return None
    provider, model = pair
    return _live_context_reading(child, chat_model.cli_family(provider, model), provider, model)


def _current_pair(db, user_id, conv_id: int) -> tuple:
    """The chat's current (provider_type, model_name), (None, None) when unresolved."""
    try:
        chat = chat_model.chat_model(db, user_id, conv_id)
        return chat["provider_type"], chat["model_name"]
    except Exception:
        return None, None


def _current_family(db, user_id, conv_id: int) -> str | None:
    """CLI family of the chat's current model, None when it cannot be resolved."""
    provider_type, model_name = _current_pair(db, user_id, conv_id)
    if provider_type is None:
        return None
    try:
        return chat_model.cli_family(provider_type, model_name)
    except Exception:
        return None


def _context_usage_payload(db, conv_id: int, last_usage: dict | None = None,
                           reading: dict | None = None) -> dict:
    """Use CLI context occupancy when available, otherwise estimate stored text.

    The estimate misses tool calls, tool outputs, and the system prompt. Only
    a CLI reading supplies a measured context window; last_usage describes a
    single turn and remains separate from the gauge.
    """
    all_msgs = db.get_conversation_messages(conv_id)
    total_chars = sum(len(m.get("content", "") or "") for m in all_msgs)
    percent = min(100, int((total_chars / _MAX_CONTEXT_CHARS) * 100))
    payload = {
        "type": "context_usage",
        "percent": percent,
        "total_chars": total_chars,
        "max_chars": _MAX_CONTEXT_CHARS,
        "should_compact": percent >= subagents.CONTEXT_WARNING_PERCENT,
        "message_count": len(all_msgs),
        "estimated": True,
    }
    if last_usage:
        payload["last_turn"] = {
            "input_tokens": last_usage.get("input_tokens"),
            "output_tokens": last_usage.get("output_tokens"),
            "cost_usd": last_usage.get("cost_usd"),
        }
    if isinstance(reading, dict) and reading.get("window", 0) > 0:
        percent = min(100, round(reading["percent"]))
        payload.update({
            "percent": percent,
            "should_compact": percent >= subagents.CONTEXT_WARNING_PERCENT,
            "estimated": False,
            "real": {
                "used": _fmt_tokens(reading["used"]),
                "total": _fmt_tokens(reading["window"]),
                "model": reading.get("model") or None,
            },
        })
    return payload


# Text of the last SUCCESSFUL `/usage` report, keyed by (user_id, family).
#
# Why a cache: the report is produced by sending `/usage` into the live CLI
# session, and that session serialises turns — while a turn runs the report is
# UNREACHABLE (turn lock, see `claude_sdk_session.stream`). What the user saw
# during a run was therefore an empty box, even though the numbers `/usage`
# carries belong to the ACCOUNT (weekly / session quota), not to the turn, and
# having been read one turn ago does not make them wrong. So the last reading is
# served WITH ITS AGE and never dressed up as fresh — that is what the `stale`
# and `age_s` fields exist for.
#
# The key is NOT the conversation: the report is account-level, so a quota read
# in chat A is the same quota in chat B. Keying by conversation would force the
# same number to be measured again in every chat.
_USAGE_CACHE: Dict[tuple, tuple] = {}
_USAGE_CACHE_MAX = 32
# Not served past this age: quota windows can roll over hourly, and a reading
# from yesterday would be read as "current usage".
_USAGE_CACHE_TTL_S = 2 * 60 * 60


def _usage_cache_write(user_id: int, family: str, text: str) -> None:
    if not text:
        return
    if len(_USAGE_CACHE) >= _USAGE_CACHE_MAX:
        _USAGE_CACHE.pop(next(iter(_USAGE_CACHE)), None)
    _USAGE_CACHE[(user_id, family)] = (time(), text)


def _usage_cache_read(user_id: int, family: str, empty: dict) -> dict:
    """Return the last reading WITH ITS AGE when no live report is available."""
    entry = _USAGE_CACHE.get((user_id, family))
    if not entry:
        return empty
    ts, text = entry
    age = int(time() - ts)
    if age > _USAGE_CACHE_TTL_S:
        _USAGE_CACHE.pop((user_id, family), None)
        return empty
    return {"status": "ok", "kind": "usage", "text": text,
            "stale": True, "age_s": age, "reason": empty.get("reason") or empty.get("status")}


def _context_fallback(db, conv_id: int, empty: dict) -> dict:
    """Derive the context reading from the STORED conversation when `/context` is
    unreachable.

    The context section used to show data in NO state at all: the Codex family
    has no `/context` command (`unsupported`), and on the Claude side an absent
    or busy session produced an empty box. Yet the conversation's own stored
    messages are always at hand, and `_context_usage_payload` already counts
    them — it is the source the composer gauge is fed from.

    What the number is NOT is preserved: the payload carries its own
    `estimated: True` stamp and the UI draws it as a separate "estimate" state,
    not as `ok`. Real token counts exist on only 4 of the 8 run paths, so no
    token is invented here — only the character count and the message count
    travel.
    """
    try:
        payload = _context_usage_payload(db, conv_id)
    except Exception:
        # If the count cannot be produced, the real empty state goes out
        # rather than an invented number.
        logger.exception("Context estimate could not be computed")
        return empty
    if not payload.get("message_count"):
        return {"status": "no_data", "kind": "context",
                "reason": empty.get("reason") or empty.get("status")}
    return {"status": "estimate", "kind": "context",
            "reason": empty.get("reason") or empty.get("status"),
            "context_usage": payload}


_COMPACT_FAILED_KEPT = ("Claude oturumu yerinde özetlenemedi; arka plan işleri çalıştığı "
                       "için oturum yenilenmedi, bağlamı küçülmedi.")
# Provider-neutral twin of the line above (EN entry in error_i18n.EN).
_COMPACT_FAILED_KEPT_BG = ("Oturum yerinde özetlenemedi; arka plan işleri çalıştığı için "
                           "oturum yenilenmedi, bağlamı küçülmedi.")


async def _cli_baglamini_kucult(db, conv_id: int) -> Optional[str]:
    """Compaction's CLI side. A live Claude session compacts in place
    (/compact, as in terminal Claude Code): it is never closed and its
    background subagents keep running (Burak, 7 Nov 2026). With no live
    session, or a failed in-place compaction and no background task, the
    old reset runs. A failed one with background tasks keeps the session
    and returns the line that tells the user."""
    from providers.claude_sdk_session import peek_session as _peek_claude
    sess = _peek_claude(conv_id)
    if sess is not None:
        try:
            ok = await sess.compact()
        except Exception:
            logger.exception(f"[Compact] conv={conv_id} yerinde özetleme hatası")
            ok = False
        if ok:
            logger.info(f"[Compact] conv={conv_id}: Claude oturumu yerinde özetlendi")
            return None
        if sess._active_tasks:
            logger.warning(f"[Compact] conv={conv_id}: yerinde özetleme başarısız; arka plan işleri için oturum korunuyor")
            return _COMPACT_FAILED_KEPT
    # Codex: same rule. close_session kills the app-server's whole process
    # tree, its background commands and subagents included.
    from providers.codex_session import peek_session as _peek_codex
    codex = _peek_codex(conv_id)
    if codex is not None:
        try:
            ok = await codex.compact()
        except Exception:
            logger.exception(f"[Compact] conv={conv_id} Codex yerinde özetleme hatası")
            ok = False
        if ok:
            logger.info(f"[Compact] conv={conv_id}: Codex oturumu yerinde özetlendi")
            return None
        if codex.running_work() or codex.turn_live:
            logger.warning(f"[Compact] conv={conv_id}: Codex yerinde özetleme başarısız; çalışan iş için oturum korunuyor")
            return _COMPACT_FAILED_KEPT_BG
    await _cli_bagalamini_sifirla(db, conv_id)
    return None


async def _cli_bagalamini_sifirla(db, conv_id: int) -> None:
    """Compact'in ASIL işi: CLI tarafındaki bağlamı gerçekten düşür.

    İki adım ve ikisi de şart:
    1. `clear_cli_session` — resume kimliği kalırsa sonraki tur `resume=` ile
       açılır, CLI kendi diskindeki TAM transcript'i geri yükler ve kapattığımız
       oturum kapatılmamış gibi geri gelir.
    2. `close_session` — canlı (RAM'deki) oturumu kapat.

    ⚠️ Bu, "özetlenecek mesaj var mı" sorusundan BAĞIMSIZ çalışmak zorunda.
    Canlı ölçüm (9 Ağu 2026): bir önceki compact DB'yi zaten temizlemişti, geriye
    tek özet mesajı kalmıştı — yani DB kısaydı, ama Claude Code oturumu %77
    doluydu. Kısa-devre dalı erken dönünce kullanıcı compact'e basıyor,
    "sohbet çok kısa" toast'ı görüyor ve bağlam hiç düşmüyordu.
    ⭐ "Özetlenecek bir şey yok" ile "sıfırlanacak bir şey yok" AYNI ŞEY DEĞİL.
    """
    db.clear_cli_session(conv_id)
    try:
        from providers.claude_sdk_session import close_session as _close_claude
        await _close_claude(conv_id)
    except Exception as e:
        # A failed close must not prevent the remaining providers from resetting.
        logger.warning(f"[Compact] session reset hatası (kritik değil) [Claude close]: {e}")
    try:
        from providers.codex_session import close_session as _close_codex
        await _close_codex(conv_id)
    except Exception as e:
        logger.warning(f"[Compact] session reset hatası (kritik değil) [Codex close]: {e}")
    try:
        from providers.agy_session import close_session as _close_agy
        await _close_agy(conv_id)
    except Exception as e:
        logger.warning(f"[Compact] session reset hatası (kritik değil) [agy close]: {e}")
    try:
        from agentic.agent_runner import _LAST_SUB_PROVIDER
        _LAST_SUB_PROVIDER.pop(conv_id, None)
    except Exception as e:
        logger.warning(f"[Compact] session reset hatası (kritik değil) [_LAST_SUB_PROVIDER.pop]: {e}")
    from agentic import wake_queue
    wake_queue.reset(conv_id)


def _oturum_saglayici_anahtari(provider_type: str, model_name: str) -> str:
    """`cli_sessions` tablosundaki `provider` sütununun değeri.

    Abonelik yolunda anahtar SAĞLAYICI TİPİ değil CLI AİLESİ olmalı: aynı sohbette
    Claude'dan Codex'e geçildiğinde ikisinin oturum kimlikleri ayrı ayrı saklanmalı,
    yoksa biri diğerinin kimliğiyle resume edilmeye çalışılır. Aile eşlemesi
    koşucunun sevk ettiği CLI ile aynı (`chat_model.subscription_family`).
    """
    if provider_type != "subscription":
        return provider_type
    return chat_model.cli_family(provider_type, model_name)


def _message_agent(provider_type: str, model_name: str) -> str:
    """The agent a stored assistant message is labelled with (Burak, 27 Sep 2026).

    Subscription turns name the CLI family the runner dispatches to; API loops
    are `api-<provider>`. No turn reports a resolved model, so the model stored
    beside this is the configured one the turn ran with.
    """
    return chat_model.agent_label(provider_type, model_name)


def _check_chat_rate_limit(user_id: int):
    """Per-user rate limit check shared by /chat-stream and the side-stream route."""
    now = time()
    attempts = CHAT_RATE_LIMIT[user_id]
    # Eski kayıtları temizle
    CHAT_RATE_LIMIT[user_id] = [t for t in attempts if now - t < CHAT_RATE_LIMIT_WINDOW]
    if len(CHAT_RATE_LIMIT[user_id]) >= CHAT_RATE_LIMIT_MAX:
        raise HTTPException(429, "Çok fazla istek gönderdiniz. Lütfen bir dakika bekleyin.")
    CHAT_RATE_LIMIT[user_id].append(now)


# `/wake-stream-all` polls the in-memory queue (a per-chat Event cannot be
# awaited for "any chat") and re-arms queued notes from the DB.
WAKE_ALL_POLL_S = 1.0
WAKE_ALL_REQUEUE_S = 5.0

# The startup sweep of notes left `queued` by a previous run, once per process
# per database: re-running it on a router rebuild marked this process's live
# notes undelivered (Codex queueaudit, 28 Sep 2026); the refusal of notes left
# on a card is gated the same way. Resolved DB path -> {"done", "cutoff":
# highest mail id when the process first built a router over it, None if
# unreadable, "failures", "cards_cleared"}.
_MAIL_SWEEPS: Dict[str, dict] = {}
_MAIL_SWEEPS_LOCK = threading.Lock()


def _mail_sweep_key(db) -> Optional[str]:
    path = getattr(db, "db_path", None)
    if not isinstance(path, (str, os.PathLike)):
        return None
    return os.path.normcase(os.path.realpath(path))


# ── Side chat (read-only side question over a main chat) ─────────────────────
# The renderer's copy of the main chat's latest answer is capped to this many
# characters before it enters the side prompt; the tail is kept, since a
# streaming answer's newest part is what the user is asking about.
SIDE_LIVE_CONTEXT_CAP = 8000
# Previous questions and answers of the same side chat, for the providers
# that keep no session between turns (the API loops).
SIDE_HISTORY_CAP = 8000
SIDE_IDLE_TTL_S = 30 * 60
SIDE_SWEEP_INTERVAL_S = 5 * 60

_SIDE_REFUSED = "Bu bir yan sohbet; bu işlem yan sohbete uygulanamaz."
# Only while an agy turn runs; one text for this refusal and agy_session's.
from providers.agy_session import SIDE_BUSY_MESSAGE as _SIDE_AGY_REFUSED  # noqa: E402


def _is_agy_model(provider_type: str, model_name: str) -> bool:
    """Same prefixes as AgentRunner's subscription routing for agy."""
    return provider_type == "subscription" and (model_name or "").lower().startswith(("gemini", "agy-"))


def _side_history_block(side_messages: list) -> str:
    lines = []
    for m in side_messages:
        content = (m.get("content") or "").strip()
        if not content:
            continue
        label = "YAN SORU" if m.get("role") == "user" else "CEVAP"
        lines.append(f"{label}: {content}")
    text = "\n".join(lines)
    if not text:
        return ""
    if len(text) > SIDE_HISTORY_CAP:
        text = "…[daha eski yan sorular kısaltıldı]\n" + text[-SIDE_HISTORY_CAP:]
    return "[BU YAN SOHBETTEKİ ÖNCEKİ SORU-CEVAPLAR]\n" + text


def _side_live_block(live_context: str, in_flight: bool) -> str:
    live = (live_context or "").strip()
    if not live:
        return ""
    if len(live) > SIDE_LIVE_CONTEXT_CAP:
        live = "…[başı kısaltıldı]\n" + live[-SIDE_LIVE_CONTEXT_CAP:]
    label = ("[ANA SOHBETİN ŞU AN YAZILMAKTA OLAN (YARIM) CEVABI]" if in_flight
             else "[ANA SOHBETİN EKRANDAKİ SON CEVABI]")
    return f"{label}\n{live}"


def _build_side_turn(question: str, memory: str, main_messages: list, in_flight: bool,
                     live_context: str, side_messages: list):
    """The parts of one side turn; `agentic.side_prompt` fixes their order."""
    from agentic.side_prompt import SideTurn, MAIN_TRANSCRIPT_LABEL
    msgs = list(main_messages)
    request = ""
    if in_flight and msgs and msgs[-1].get("role") == "user":
        # The main chat stores its request before the turn starts, so while it
        # runs the request is the last row. Left in the history it was the last
        # line the model saw and got answered instead of the side question
        # (live test 27 Sep 2026); it goes out labelled instead.
        request = (msgs[-1].get("content") or "").strip()
        history_src = msgs  # the builder drops the last element
    else:
        history_src = msgs + [{"role": "user", "content": ""}]
    history = _build_handoff_context(memory, history_src, history_header=MAIN_TRANSCRIPT_LABEL)
    return SideTurn(question=question, main_history=history, in_flight_request=request,
                    live_answer=_side_live_block(live_context, in_flight),
                    side_history=_side_history_block(side_messages))


def _tag_sse_frame(frame: str, conversation_id: int) -> str:
    """Append `conversation_id` to one `data: {...}` frame.

    Parallel chats: a client running several turns at once drops any event
    whose conversation is not its stream's. Appended as text rather than
    re-serialised so every existing field keeps its exact bytes; a frame that
    already names a conversation is left alone.
    """
    if not frame.startswith("data: {") or not frame.endswith("}\n\n"):
        return frame
    body = frame[6:-2]
    try:
        payload = json.loads(body)
    except ValueError:
        return frame
    if not isinstance(payload, dict) or "conversation_id" in payload:
        return frame
    sep = ", " if payload else ""
    return f'data: {body[:-1]}{sep}"conversation_id": {int(conversation_id)}}}\n\n'


def _single_frame(frame: str):
    """The stream of a turn that ends at its opening (one terminal frame)."""
    async def stream():
        yield frame
    return stream


class _Accepted:
    """The request-time part of an HTTP turn (`_accept_turn`); `early` is the
    stream of a turn that ends there."""

    def __init__(self, early=None, ticketed_wake=False, wake_notices=None, turn_message="",
                 mail_note="", mail_depth=0, mail_rows=None, user_row=None, own_rows=None):
        self.early = early
        self.turn_id = None
        self.ticketed_wake = ticketed_wake
        self.wake_notices = wake_notices or []
        self.turn_message = turn_message
        self.mail_note = mail_note
        self.mail_depth = mail_depth
        self.mail_rows = mail_rows
        self.user_row = user_row
        # The rows this turn's request stored as its input.
        self.own_rows = own_rows or []


class _TurnResponse(StreamingResponse):
    """A turn's SSE response that ends its turn however the response ends.

    An ASGI send disconnect ends the response with the body iterator still
    suspended, and only closing it releases the chat's gate; a response that
    never streamed hands its accepted input back (turn_runner.abandon)."""

    def __init__(self, turn, content, **kwargs):
        super().__init__(content, **kwargs)
        self._turn = turn

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                turn_runner.abandon(self._turn)


async def _tag_sse_stream(frames, conversation_id: int):
    # Closing the wrapper must close the turn's generator now, not at GC time:
    # the runner's cleanup (sessions, approval counters) runs in its finally.
    try:
        async for frame in frames:
            yield _tag_sse_frame(frame, conversation_id)
    finally:
        await frames.aclose()


def _stream_language(body, header):
    if body is not None and "language" in body.model_fields_set:
        return body.language
    return header


BROWSER_GRANT_TTL = 600
_BROWSER_CRITICAL_OPS = frozenset({"click", "fill", "select", "press"})
BROWSER_HALTED_REASON = ("The user stopped the browser for this turn; "
                         "do not use browser tools again until the user's next message.")
BROWSER_NAVIGATION_REASON = "The page changed, so this browser approval no longer applies."
BROWSER_RESTART_REASON = "The agent browser restarted, so this browser approval no longer applies."
BROWSER_CLEARED_REASON = "The browser data was cleared, so this browser approval no longer applies."
BROWSER_INACTIVE_REASON = "The agent browser is turned off in Settings."
CARDS_OFF_REASON = "approval cards are off"

# execute_blender_code follows the global approval mode (owner decision, Burak, 2 Nov 2026). The
# card wait plus the upstream call (connectors/mcp_server.py _CALL_TIMEOUT_S, 110 s) must fit in the
# 180 s the providers give one MCP call (Codex tool_timeout_sec, the API loop's CALL_TIMEOUT_S), or the
# agent gives up on a call that may still run after it.
BLENDER_CODE_TOOL = "execute_blender_code"
BLENDER_CARD_TOOL = "blender_execute_code"
BLENDER_CARD_WAIT_S = 60.0
_BLENDER_CARD_POLL_S = 0.25
BLENDER_CARD_CODE_MAX = 20_000
BLENDER_DECLINED_REASON = ("The user declined this Blender code, so it did not run. Do not run it again "
                           "unchanged; ask the user what they want instead.")
BLENDER_UNANSWERED_REASON = (f"The user did not answer the approval card for this Blender code within "
                             f"{int(BLENDER_CARD_WAIT_S)} s, so the time ran out and it did not run. Do not "
                             "retry it on your own; tell the user it needs their approval.")
CONNECTOR_HALTED_REASON = "The user pressed Stop in this chat. Do not call connector tools again until the user asks."


def create_conversation_router(db, progress_store=None):  # Kept only for call compatibility.
    @asynccontextmanager
    async def resume_inputs(app):
        for cid in db.restart_inputs():
            turn_runner.kick(cid)
        yield

    router = APIRouter(lifespan=resume_inputs)
    queue_listeners = set()

    def publish_queue(cid, frame):
        if frame["type"] == "context_usage":
            if not queue_listeners:
                return
            frame = _context_usage_payload(db, cid, reading=frame["reading"])
        for listener in tuple(queue_listeners):
            listener(cid, frame)

    turn_input.configure(db, publish_queue)

    def visible_messages(conv):
        messages = db.get_conversation_messages(conv)
        if not isinstance(messages, list):
            return messages
        hidden = set(db.pending_turn_input_ids(conv))
        return [m for m in messages if m.get("id") not in hidden]

    _mcp_pending: dict = {}   # gate_id → {tool, params, workspace_path}
    _computer_session_grants: set[tuple[int, str]] = set()
    _computer_runtime = {"running": False, "driver_path": None, "socket_path": None}
    # Conversations whose user pressed Stop on computer use: every computer_*
    # call they make is denied until the user's next message starts a turn.
    # In memory on purpose: a restart ends every turn anyway.
    _computer_halted: set[int] = set()
    # chat -> its newest message when Stop or the halt was pressed. Only a message written after
    # that lifts it, and only once the agent reads it: until then the stopped turn may still be ending.
    _stop_marks: dict[int, float] = {}

    def _mark_stop(conv_id: int) -> None:
        """Never let a failed lookup end a Stop halfway. Without the newest id no waiting
        message can lift it; the next one sent straight from the message box still does."""
        try:
            _stop_marks[conv_id] = db.last_message_id(conv_id)
        except Exception:
            logger.exception("[chat-stop] conv=%s newest message not read", conv_id)
            _stop_marks[conv_id] = float("inf")

    def _lift_stop(conv_id: int, row_ids) -> int:
        """The user's own rows reached the agent. Returns the helper results this released."""
        if max(row_ids) <= _stop_marks.get(conv_id, 0):
            return 0
        _stop_marks.pop(conv_id, None)
        _computer_halted.discard(conv_id)
        return subagents.on_user_message(conv_id)
    # Where Electron's agent-browser host listens; reported by the app, never persisted.
    _browser_runtime = {"running": False, "port": None, "token": None}
    # One-time approvals of critical browser steps: (chat, op, url, fingerprint, value_hash) -> expiry.
    _browser_grants: dict[tuple, float] = {}
    # gate_id -> grant key of an open browser card, so the gateway's in-wait delivery can consume its approval.
    _browser_gate_keys: dict[str, tuple] = {}
    # Page generation = (global count, that chat's count). The global one moves on a switch-off, a
    # browser restart or cleared browsing data; a chat's own moves when its tab changes page. An
    # approval given under an older pair grants nothing and runs nothing. A Stop or a chat deletion
    # is one chat's business and leaves the generations alone.
    _browser_global_gen = [0]
    _browser_page_gen: dict[int, int] = {}

    def _browser_gen(owner: int) -> tuple:
        return (_browser_global_gen[0], _browser_page_gen.get(owner, 0))

    # chat id -> count of that chat's Stops: a step that was already waiting when its chat was stopped
    # must not run, even after the next user message cleared the halt.
    _browser_stop_gen: dict[int, int] = {}
    _mcp_results: dict = {}   # gate_id → {approved, ...}
    _mcp_result_ts: dict = {}  # gate_id → oluşturulma zamanı (TTL süpürmesi için)

    # Süreç ömrü boyunca yaşayan sözlükler: okunmadan kalan girdiler için üst sınır.
    # 600 sn, approval_bridge'in 180 sn'lik polling zaman aşımının 3 katı — yani
    # süpürülen bir gate'i bekleyen kimse kalmadığı garanti. Sebep: gate kaydı
    # yalnızca çözülüp okunduğunda düşüyordu; hiç okunmayanlar (bridge'in timeout
    # ettiği, auto-approve'da POST yanıtıyla dönüp bir daha sorulmayan gate'ler)
    # sözlükte kalıcı birikiyordu.
    MCP_RESULT_TTL = 600

    # Kart, KİMSE BEKLEMİYORKEN ekranda kalmamalı. Her iki istemci de bekleme
    # bütçesi dolunca pes edip reddediyor; kayıt 600 sn yaşadığı için arada bir
    # pencere vardı ve orada (denetim bulgusu, 31 Tem 2026):
    #   • `/mcp-pending` kartı sunmaya devam ediyordu,
    #   • kullanıcı onaylayabiliyor ve "komut başlatılıyor" yazısını görüyordu,
    #   • ama toplayacak istemci kalmadığı için hiçbir şey çalışmıyordu,
    #   • ve tek-kart kuyruğu tıkalı kaldığı için YENİ kartlar da gelmiyordu.
    # Both clients now give up at 150 s (agy cuts every MCP call at 180 s).
    # 170 s = 10 s POST budget + 150 s wait + margin, so the sweep does not race
    # the client's last poll.
    MCP_PENDING_TTL = 170

    # Every card close writes its ledger row here (agentic/cards.py).
    _cards.set_ledger(getattr(db, "record_card_resolution", None))

    def _mcp_resolver(gate_id: str):
        """What an answer does to an MCP / note card; `agentic.cards` calls it
        once, for the answer that won."""
        def resolve(result) -> None:
            approved = result is True
            _mcp_results[gate_id] = {"status": "resolved", "approved": approved}
            # Sonuç henüz bridge'e teslim edilmedi; kayıt orada duruyor ama TTL
            # saati yeniden başlar ki teslim edilmezse süpürülebilsin.
            _mcp_result_ts[gate_id] = time()
            _mcp_pending.pop(gate_id, None)
            _release_gate(gate_id)
        return resolve

    def _computer_use_request(body, x_session_token):
        gate_id = body["gate_id"]
        tool = body.get("tool")
        params = body.get("params")
        if not isinstance(params, dict):
            params = {}
        owner, why_unowned = _verified_mcp_owner(body.get("conversation_id"), x_session_token,
                                                 allow_background_task=True)
        bundle_id = params.get("bundle_id")
        session_key = ((owner, bundle_id.casefold()) if owner is not _UNKNOWN_OWNER
                       and valid_bundle_id(bundle_id) else None)
        claimed = body.get("conversation_id")
        if ((owner is not _UNKNOWN_OWNER and owner in _computer_halted)
                or (type(claimed) is int and claimed in _computer_halted)):
            # A claimed id is honoured even unverified: it can only deny more.
            decision = computer_gate.Decision("deny", computer_gate.HALTED_REASON)
        else:
            decision = computer_gate.decide(
                tool, params, enabled=computer_settings.enabled(db),
                granted=computer_settings.is_granted(db, bundle_id)
                or (session_key is not None and session_key in _computer_session_grants))
        log_path = os.path.join(os.path.dirname(db.db_path), "computer_use_actions.jsonl")

        def log(outcome, reason):
            computer_gate.actions_log_append(log_path, {
                "conversation_id": body.get("conversation_id"), "tool": tool,
                "bundle_id": params.get("bundle_id"), "pid": params.get("pid"),
                "decision": outcome, "reason": reason,
            })

        # Only a verified chat with a turn in flight skips its card: a request nobody can be tied to
        # keeps the card the user can refuse. Resolved before a card opens, so no grant is ever written.
        if decision.kind == "card" and owner is not _UNKNOWN_OWNER and computer_settings.cards_off(db):
            decision = computer_gate.Decision("allow", CARDS_OFF_REASON)
        log(decision.kind, decision.reason)
        computer_activity.record(None if owner is _UNKNOWN_OWNER else owner, tool, params, decision.kind)
        if decision.kind != "card":
            result = {"status": "resolved", "approved": decision.kind == "allow", "gate_id": gate_id}
            if decision.kind == "deny":
                result["error"] = decision.reason
            return result
        _register_gate(gate_id, owner, kind="external")
        summary = params.get("summary") or params.get("app_name") or params.get("bundle_id")
        _mcp_pending[gate_id] = {
            "tool": tool, "params": params, "workspace_path": body.get("workspace_path", ""),
            "conversation_id": None if owner is _UNKNOWN_OWNER else owner,
            # An unverified card still names the chat it claims; Stop of that chat must reject it.
            "claimed_conversation_id": claimed if type(claimed) is int and claimed > 0 else None,
            "computer_use": True, "risk_reason": decision.reason, "summary": summary,
        }
        _mcp_results[gate_id] = {"status": "pending"}
        _mcp_result_ts[gate_id] = time()
        base_resolver = _mcp_resolver(gate_id)
        entry = _mcp_pending[gate_id]

        def resolve(result):
            base_resolver(result)
            if (result is True and decision.grant and not params.get("risky")
                    and owner is not _UNKNOWN_OWNER):
                card = _cards.get(gate_id)
                if entry.get("remember") is True and card is not None and card.by == "desktop":
                    try:
                        if (str(bundle_id).casefold() == computer_policy.CLIPBOARD_BUNDLE_ID.casefold()
                                and tool != "computer_clipboard_read"):
                            raise ValueError("clipboard id is reserved")
                        computer_settings.add_grant(db, bundle_id, params.get("app_name"))
                    except ValueError:
                        logger.warning("Computer-use application grant refused")
                elif session_key is not None:
                    _computer_session_grants.add(session_key)
            log("approved" if result is True else "rejected", decision.reason)
            computer_activity.record(None if owner is _UNKNOWN_OWNER else owner, tool, params,
                                     "approved" if result is True else "rejected")

        _cards.open_card(gate_id, conversation_id=_mcp_pending[gate_id]["conversation_id"],
                         kind="mcp", tool=tool, summary=summary, params=params,
                         risk=decision.reason, resolver=resolve)
        if owner is _UNKNOWN_OWNER:
            logger.warning("[computer-use] gate %s is unowned (%s)", gate_id, why_unowned)
        return {"status": "ok", "gate_id": gate_id}

    def _reject_computer_use_pending(conversation_id: Optional[int] = None,
                                     reason: str = computer_gate.INACTIVE_REASON,
                                     decision: str = "mode_switch", flag: str = "computer_use",
                                     keep_tool: Optional[str] = None):
        """Reject open computer (or, with flag="browser_use", browser) cards: all of them, or one conversation's;
        a card for keep_tool stays open."""
        rejected = 0
        for gate_id, entry in list(_mcp_pending.items()):
            if not entry.get(flag) or (keep_tool is not None and entry.get("tool") == keep_tool):
                continue
            if (conversation_id is not None and entry.get("conversation_id") != conversation_id
                    and entry.get("claimed_conversation_id") != conversation_id):
                continue
            if not _cards.close_card(gate_id, "rejected", decision=decision,
                                     device="desktop", resolve=False) and _cards.get(gate_id) is not None:
                continue
            _mcp_results[gate_id] = {
                "status": "resolved", "approved": False, "error": reason,
            }
            _mcp_result_ts[gate_id] = time()
            _mcp_pending.pop(gate_id, None)
            _release_gate(gate_id)
            rejected += 1
        return rejected

    def _browser_card(owner: int, tool: str, params: dict) -> dict:
        """The gateway's card for a critical browser step of a verified chat: denied, allowed by
        consuming a one-time grant, or an open card ({"status": "ok", "gate_id"})."""
        gate_id = f"browser-{uuid.uuid4().hex[:10]}"
        op = tool[len("browser_"):]
        url, fingerprint = params.get("page_url"), params.get("fingerprint")
        value_hash = params.get("value_hash", "")
        # An agent download's card: one paused file, answered once; it leaves no grant behind.
        download = op == "download"
        if download:
            valid = isinstance(url, str) and isinstance(params.get("filename"), str) and bool(params["filename"])
        else:
            valid = (op in _BROWSER_CRITICAL_OPS
                     and isinstance(url, str) and isinstance(fingerprint, str)
                     and isinstance(value_hash, str) and re.fullmatch(r"[0-9a-f]{64}|", value_hash) is not None)
        key = (owner, op, url, fingerprint, value_hash) if valid and not download else None
        now = time()
        for stale in [k for k, expiry in _browser_grants.items() if expiry <= now]:
            del _browser_grants[stale]
        granted = key is not None and _browser_grants.pop(key, None) is not None
        side_refusal = _side_chat_claim_refusal(owner)
        if not valid:
            decision = computer_gate.Decision("deny", "Invalid browser approval request.")
        elif side_refusal is not None:
            decision = computer_gate.Decision("deny", side_refusal)
        elif owner in _computer_halted:
            decision = computer_gate.Decision("deny", BROWSER_HALTED_REASON)
        elif not browser_settings.enabled(db):
            decision = computer_gate.Decision("deny", BROWSER_INACTIVE_REASON)
        elif browser_settings.cards_off(db):
            decision = computer_gate.Decision("allow", CARDS_OFF_REASON)
        elif granted:
            decision = computer_gate.Decision("allow")
        else:
            decision = computer_gate.Decision("card", params.get("risk_reason") or f"browser {op}")
        log_path = os.path.join(os.path.dirname(db.db_path), "browser_actions.jsonl")

        def log(outcome, reason):
            computer_gate.actions_log_append(log_path, {
                "conversation_id": owner, "tool": tool, "url": url,
                "fingerprint": fingerprint, "decision": outcome, "reason": reason,
                "granted": granted,
            })

        log(decision.kind, decision.reason)
        if decision.kind != "card":
            result = {"status": "resolved", "approved": decision.kind == "allow", "gate_id": gate_id}
            if decision.kind == "deny":
                result["error"] = decision.reason
            return result
        # The agent retried while its card is still open: that card stays the only one.
        for open_gate, open_entry in _mcp_pending.items():
            if (key is not None and open_entry.get("grant_key") == key and _cards.is_open(open_gate)
                    and open_entry.get("page_gen") == _browser_gen(owner)):
                return {"status": "ok", "gate_id": open_gate}
        opened_gen = _browser_gen(owner)
        _register_gate(gate_id, owner, kind="external")
        summary = (f"browser download: {params['filename']}" if download
                   else f"browser {op}: {params.get('element_name') or 'element'}")
        _mcp_pending[gate_id] = {
            "tool": tool, "params": params, "workspace_path": "", "conversation_id": owner,
            "browser_use": True, "grant_key": key, "page_gen": opened_gen, "risk_reason": decision.reason, "summary": summary,
        }
        _mcp_results[gate_id] = {"status": "pending"}
        _mcp_result_ts[gate_id] = time()
        if key is not None:
            _browser_gate_keys[gate_id] = key
        base_resolver = _mcp_resolver(gate_id)

        def resolve(result):
            # The grant exists before the result becomes visible, or the gateway's poll could run the step
            # on the result and miss the grant that its delivery has to consume.
            # A card from an older generation touches no grant: a fresh card may hold the same key.
            card = _cards.get(gate_id)
            # One-time grant for the approved step: any answerer (desktop or a
            # paired device) earns it, unlike the persistent computer-use grant.
            if key is not None and _browser_gen(owner) == opened_gen:
                if result is True and card is not None and card.by:
                    _browser_grants[key] = time() + BROWSER_GRANT_TTL
                else:
                    _browser_grants.pop(key, None)
            base_resolver(result)
            log("approved" if result is True else "rejected", decision.reason)

        _cards.open_card(gate_id, conversation_id=_mcp_pending[gate_id]["conversation_id"],
                         kind="mcp", tool=tool, summary=summary, params=params,
                         risk=decision.reason, resolver=resolve)
        return {"status": "ok", "gate_id": gate_id}

    def _browser_card_result(gate_id) -> Optional[dict]:
        """A browser card's result once answered (its gate is then dropped, as
        /mcp-approval-result does on delivery), else None."""
        result = _mcp_results.get(gate_id)
        if result is None or result.get("status") == "pending":
            return None
        key = _browser_gate_keys.get(gate_id)
        _drop_mcp_gate(gate_id)
        if key is not None and result.get("approved") is True:
            _browser_grants.pop(key, None)  # the waiting call runs the step: that approval is spent
        return result

    def _forget_browser_approvals(conversation_id: Optional[int] = None) -> None:
        """Drop the one-time browser grants and open-card keys of one chat, or of all; for all, also
        bump the global page generation so no approval given before this moment allows or runs anything."""
        if conversation_id is None:
            _browser_global_gen[0] += 1
        for key in [k for k in _browser_grants if conversation_id in (None, k[0])]:
            del _browser_grants[key]
        for gate_id in [g for g, k in _browser_gate_keys.items() if conversation_id in (None, k[0])]:
            del _browser_gate_keys[gate_id]

    def _stop_browser_for_chat(conversation_id: int) -> None:
        """One chat's Stop: its open browser cards close, its grants and keys go, its stop count moves.
        The shared page generation stays: other chats' approvals are theirs."""
        _browser_stop_gen[conversation_id] = _browser_stop_gen.get(conversation_id, 0) + 1
        _reject_computer_use_pending(conversation_id, BROWSER_HALTED_REASON, "computer_halt", flag="browser_use")
        _forget_browser_approvals(conversation_id)

    def _drop_browser_grants(conversation_id: int) -> None:
        """The gateway's report that this chat's tab changed page: this chat's browser cards and
        grants belonged to the old page; other chats' tabs are untouched. A download card stays: the
        paused file does not belong to a page, and a download often moves the page itself."""
        _browser_page_gen[conversation_id] = _browser_page_gen.get(conversation_id, 0) + 1
        _reject_computer_use_pending(conversation_id, BROWSER_NAVIGATION_REASON, "browser_navigation", flag="browser_use",
                                     keep_tool="browser_download")
        _forget_browser_approvals(conversation_id)

    def _chat_workspace(conversation_id: int) -> Optional[str]:
        """The project an agent turn of this chat works in (the same lookup the turn itself makes)."""
        user_id = db.get_conversation_owner(conversation_id)
        return db.get_last_workspace(user_id) if user_id is not None else None

    _browser_gateway = browser_gateway.BrowserGateway(
        browser_gateway.post_cmd, _browser_card, _browser_card_result, _drop_browser_grants,
        workspace=_chat_workspace)

    def _sweep_mcp_gates() -> None:
        """İki aşamalı süpürme: önce bekleyeni kalmayan KART, sonra kayıt.

        `_mcp_results` daha uzun yaşıyor çünkü `mcp_approval_respond` kararı
        onun üyeliğine bakıyor; yalnız results süpürülürse ekranda kalan kart
        sonsuza dek "gate_not_found" alır ve `_mcp_pending` hiç boşalmaz.
        """
        now = time()
        for gate_id, created in list(_mcp_result_ts.items()):
            age = now - created
            # 1. aşama: kartı geri çek ve REDDEDİLMİŞ olarak işaretle. Kararın
            # kendisi yazılıyor, çünkü kartı sessizce kaldırmak kullanıcıya
            # "bir şey oldu ama ne" sorusu bırakırdı.
            if age >= MCP_PENDING_TTL and gate_id in _mcp_pending:
                _cards.close_card(gate_id, "timed_out")
                _mcp_pending.pop(gate_id, None)
                _release_gate(gate_id)
                if _mcp_results.get(gate_id, {}).get("status") == "pending":
                    _mcp_results[gate_id] = {
                        "status": "resolved",
                        "approved": False,
                        "error": "Onay süresi doldu; isteği bekleyen taraf kalmadı.",
                    }
            if age < MCP_RESULT_TTL:
                continue
            _cards.close_card(gate_id, "timed_out")
            _mcp_result_ts.pop(gate_id, None)
            _mcp_results.pop(gate_id, None)
            _mcp_pending.pop(gate_id, None)
            _browser_gate_keys.pop(gate_id, None)
            _release_gate(gate_id)

    def _sweep_card_gate(gate_id: str, device: str) -> Optional[dict]:
        """Sweep like /mcp-approval-respond, in the same order: another device's
        answer first, then the route's gate_expired body when the sweep already
        rejected this gate, else None. Used by remote answers."""
        _sweep_mcp_gates()
        won = _won_elsewhere(gate_id, device)
        if won is not None:
            return won
        card = _cards.get(gate_id)
        if card is not None and not card.open:
            # The device's own resend keeps the reply it got before the sweep existed.
            if card.by == device:
                return _cards.already_answered(card)
        resolved = _mcp_results.get(gate_id, {})
        # Timed out by the sweep: the result record may already be gone.
        timed_out = card is not None and card.by == _cards.SYSTEM and card.outcome == "timed_out"
        if resolved.get("status") == "resolved" or timed_out:
            return {"status": "gate_expired",
                    "error": resolved.get("error") or "Bu onay isteği artık geçerli değil."}
        return None

    from remote import ui_dispatch as _ui_dispatch
    _ui_dispatch.set_card_sweeper(_sweep_card_gate)

    def _drop_mcp_gate(gate_id: str) -> None:
        """Sonucu teslim edilmiş bir gate'in tüm izlerini siler."""
        _mcp_results.pop(gate_id, None)
        _mcp_result_ts.pop(gate_id, None)
        _mcp_pending.pop(gate_id, None)
        _browser_gate_keys.pop(gate_id, None)
        _release_gate(gate_id)

    def _side_main_of(conv_id: Any) -> Optional[int]:
        """The main chat of a side chat, else None. The column is an INTEGER,
        so anything else the DB layer hands back is not a side marker."""
        side_of = db.get_side_of(conv_id)
        return side_of if type(side_of) is int else None

    def _refuse_side_chat(conv_id: int) -> None:
        """A side chat must never be turned into, or handled as, a normal chat."""
        if _side_main_of(conv_id) is not None:
            raise HTTPException(status_code=400, detail=_SIDE_REFUSED)

    def _with_mentions(conv_id: int, user_id: int, message: str) -> str:
        """A user turn's text with the framing of its `@<id>` chat mentions.

        Only the turn gets it; the stored user message stays what the user
        typed. The user names the target, so the model never has to guess
        between chats that share a title.
        """
        if not mailbox.parse_mentions(message):
            return message
        try:
            chats = db.list_mail_chats(user_id)
        except Exception:
            logger.exception("[mailbox] mention lookup failed")
            return message
        block = mailbox.mention_block(message, conv_id, chats if isinstance(chats, list) else [])
        return f"{message}\n\n{block}" if block else message

    def _abort_pending_mcp_approvals(conversation_id: int) -> int:
        """Durdur sırasında subprocess'in beklediği MCP gate'lerini reddet.

        Scoped by owner. Unscoped, Stop in one conversation denied every pending
        card, including cards another conversation was still waiting on - and
        that conversation's caller got a rejection nobody asked for.

        UNKNOWN OWNER is denied together with the stopping conversation's own
        cards. Deliberate: several carriers still send no `conversation_id`, and
        `/mcp-approval-request` stores a claim it cannot verify as unowned, so
        sparing them would leave Stop unable to release the very cards it
        exists to release, and the caller would block for its full wait. The
        only conversation this can affect is one that has no owner recorded
        either - the same blind spot `_wake_blocked` already fails
        safe on - whereas skipping an owned foreign gate is now guaranteed.
        """
        rejected = [
            gate_id for gate_id in _mcp_pending
            if _GATE_OWNERS.get(gate_id) in (None, conversation_id)
        ]
        for gate_id in rejected:
            _cards.close_card(gate_id, "cancelled")
            _mcp_results[gate_id] = {"status": "resolved", "approved": False}
            # TTL saati burada da sıfırlanır: bridge çoktan timeout etmişse bu red
            # kaydını kimse okumayacak, süpürme onu yine de toplasın.
            _mcp_result_ts[gate_id] = time()
            _mcp_pending.pop(gate_id, None)
            _release_gate(gate_id)
        return len(rejected)

    # ── Chat mailbox: wake re-arming ─────────────────────────────────────────
    _sweep_key = _mail_sweep_key(db)
    with _MAIL_SWEEPS_LOCK:
        _sweep = _MAIL_SWEEPS.get(_sweep_key) if _sweep_key else None
        if _sweep is None:
            _sweep = {"done": False, "cutoff": None, "failures": 0, "cards_cleared": False}
            try:
                cutoff = db.max_mail_id()
                _sweep["cutoff"] = cutoff if type(cutoff) is int else None
            except Exception:
                logger.exception("[mailbox] highest note id not read at startup")
            if _sweep_key:
                _MAIL_SWEEPS[_sweep_key] = _sweep

    def _startup_sweep_done() -> bool:
        """True once the startup sweep has succeeded; retried on every call
        until then. A failed sweep leaves the previous run's notes `queued`,
        and treating them as live re-armed their wakes (Codex queueaudit,
        28 Sep 2026), so callers hold every note up to the startup cutoff."""
        if _sweep["done"]:
            return True
        with _MAIL_SWEEPS_LOCK:
            if _sweep["done"]:
                return True
            # Bounded by the cutoff: a retry must not sweep notes this
            # process queued after startup.
            bound = {} if _sweep["cutoff"] is None else {"up_to_id": _sweep["cutoff"]}
            try:
                if not team_inbox.auto_wake_enabled(db):
                    bound["include_team"] = False
                moved = db.sweep_undelivered_mail(
                    mailbox.format_undelivered_recipient_note,
                    mailbox.format_undelivered_sender_note, **bound)
            except Exception:
                _sweep["failures"] += 1
                if _sweep["failures"] == 1:
                    logger.exception("[mailbox] notes left queued by the previous run not swept; "
                                     "they are held (not woken, not claimed) until a retry succeeds")
                else:
                    logger.warning("[mailbox] startup note sweep failed again (attempt %d); "
                                   "the previous run's notes stay held", _sweep["failures"])
                return False
            _sweep["done"] = True
        if type(moved) is int and moved:
            logger.info("[mailbox] %d note(s) left queued from the previous run were "
                        "marked undelivered", moved)
        return True

    def _held_mail_cutoff() -> Optional[int]:
        """0 when every queued note is live; else the id up to which notes are
        held, or None when that id is unknown and nothing may be touched."""
        if _startup_sweep_done():
            return 0
        if _sweep["cutoff"] is None:
            logger.warning("[mailbox] startup note sweep pending and the startup note id "
                           "unknown; no queued note is woken or claimed")
        return _sweep["cutoff"]

    def _claim_mail(conv_id: int, *, team_only: bool = False,
                    include_team: bool = True) -> Optional[List[dict]]:
        """The queued notes of `conv_id`, now marked delivered and stored as one
        system message in it; [] when there are none, None when the claim
        failed (the notes then stay queued). Callers must tell the two apart:
        read as "no mail", a failed claim ran the wake turn on the client's
        text (Codex mailverify, 27 Sep 2026)."""
        held = _held_mail_cutoff()
        if held is None:
            return None
        try:
            filters = {"after_id": held} if held else {}
            if team_only:
                filters["team_only"] = True
            if not include_team:
                filters["include_team"] = False
            rows = db.claim_queued_mail(conv_id, note_of=mailbox.stored_text, **filters)
        except Exception:
            logger.exception("[mailbox] notes of %s not claimed", conv_id)
            return None
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def _mail_target_ok(conv_id: Any, user_id: int) -> bool:
        """A chat that may be woken for this user: exists, theirs, not a side chat."""
        if type(conv_id) is not int or conv_id <= 0:
            return False
        try:
            return db.get_conversation_owner(conv_id) == user_id and _side_main_of(conv_id) is None
        except Exception:
            logger.warning("[mailbox] lookup of %s failed; not woken", conv_id)
            return False

    def _requeue_queued_mail(user_id: int, only: Optional[int] = None) -> List[int]:
        """Arm a wake for every chat holding queued notes and nothing to wake it.

        Wake notices are in memory: a restart, a real user message (it drains
        the queue) or a wake frame the client could not act on (its ticket
        expires) drops them, while the notes stay `queued` in the DB. A chat at
        its consecutive-wake limit is left alone until the user writes in it,
        or this would spin wake -> refused -> wake.
        """
        from agentic import wake_queue
        held = _held_mail_cutoff()
        if held is None:
            return []
        try:
            filters = {"after_id": held} if held else {}
            if not team_inbox.auto_wake_enabled(db):
                filters["include_team"] = False
            targets = db.queued_mail_targets(**filters)
        except Exception:
            logger.exception("[mailbox] queued notes not read")
            return []
        armed = []
        for conv_id in (targets if isinstance(targets, list) else []):
            if only is not None and conv_id != only:
                continue
            if not _mail_target_ok(conv_id, user_id):
                continue
            if (wake_queue.pending(conv_id) or wake_queue.ticket_outstanding(conv_id)
                    or wake_queue.chain_exhausted(conv_id)):
                continue
            wake_queue.enqueue(conv_id, mailbox.notice())
            armed.append(conv_id)
        return armed

    # ── Owed replies: a woken chat that answered only in its own chat ───────
    # receiver chat -> the mail wake turn running in it that claimed notes
    # expecting a reply. #111 answered #113's question only in its own chat,
    # which #113 cannot see (27 Sep 2026); so when such a turn ends normally
    # without writing to its sender, its last message goes there instead
    # (Burak, 27 Sep 2026).
    _reply_owed: Dict[int, dict] = {}

    def _owe_reply(conv_id: int, rows: List[dict], user_id: int, agent: str) -> Optional[dict]:
        senders = list(dict.fromkeys(int(r["from_conv"]) for r in rows
                                    if r.get("expects_reply") and not r.get("remote_uuid")))
        if not senders:
            return None
        entry = {"senders": senders, "start_id": db.max_mail_id(), "user_id": user_id,
                 "agent": agent, "stopped": False}
        _reply_owed[conv_id] = entry
        return entry

    def _drop_owed_reply(conv_id: int, entry: Optional[dict]) -> bool:
        """Remove `entry` if it is still this chat's; a newer turn's stays."""
        if entry is None or _reply_owed.get(conv_id) is not entry:
            return False
        _reply_owed.pop(conv_id, None)
        return True

    def _settle_owed_reply(conv_id: int, entry: Optional[dict], text: str,
                           ended_normally: bool) -> Optional[int]:
        """Forward the turn's last message to the one sender it owes a reply;
        the new note's id, or None when nothing was forwarded."""
        if not _drop_owed_reply(conv_id, entry):
            return None
        body = (text or "").strip()
        if not ended_normally or entry["stopped"]:
            return None
        if not body:
            logger.info("[mailbox] conv=%s reply not forwarded: no final message "
                        "(nothing after the last tool call)", conv_id)
            return None
        # Any row to the sender counts, rejected or pending included: an
        # automatic copy must never go around a card the user refused.
        owed = [s for s in entry["senders"]
                if not db.mail_sent_after(conv_id, s, entry["start_id"])]
        if len(owed) != 1:
            if len(owed) > 1:
                # One final text may answer several notes; it cannot be split.
                logger.info("[mailbox] conv=%s reply not forwarded: %d senders owed %s",
                            conv_id, len(owed), owed)
            return None
        if len(body) > mailbox.MAX_BODY_CHARS:
            body = body[:mailbox.MAX_BODY_CHARS - 1] + "…"
        try:
            # Depth 2: a reply, which never expects one back.
            res = _record_mail(conv_id, owed[0], body, 2, entry["user_id"], auto_forwarded=True)
        except _MailRefused as exc:
            logger.info("[mailbox] conv=%s reply to #%s not forwarded: %s",
                        conv_id, owed[0], exc.message)
            return None
        logger.info("[mailbox] conv=%s last message forwarded to #%s (note %s)",
                    conv_id, owed[0], res.get("mail_id"))
        return res.get("mail_id")

    # ── Turn replies: which assistant row answered a user row (agent bridge) ─
    # A Claude turn whose stream went away without a terminal event keeps
    # running in its session and stores its reply through
    # `_save_detached_claude_turn`; its user row id waits here until then, or
    # until the chat's next turn or its sessions close (agentic/turn_replies).
    _turn_reply_detached: Dict[int, List[int]] = {}

    # chat -> input rows of its turns accepted and not finished (waiting or
    # running): an earlier turn opening first must not read them as already
    # said, and compaction must not delete them (they have no pending mark).
    _waiting_rows: Dict[int, set] = {}

    def _inflight_keep(conv_id: int) -> dict:
        """Compaction's protection for the chat's running and waiting turns'
        rows; nothing when the chat is idle (the call stays as it always was)."""
        rows = _waiting_rows.get(conv_id)
        return {"keep_ids": set(rows)} if rows else {}

    def _forget_waiting(conv_id: int, rows) -> None:
        waiting = _waiting_rows.get(conv_id)
        if waiting is not None:
            waiting.difference_update(rows)
            if not waiting:
                _waiting_rows.pop(conv_id, None)

    def _begin_turn_reply(conv_id: int, user_row_id: Optional[int]) -> None:
        if user_row_id is None:
            return
        try:
            turn_replies.begin(conv_id, user_row_id)
        except Exception:
            logger.exception("[turn-replies] conv=%s begin not recorded", conv_id)

    def _end_turn_reply(conv_id: int, user_row_id: Optional[int],
                        assistant_row_id: Optional[int], status: str) -> None:
        if user_row_id is None:
            return
        try:
            turn_replies.end(conv_id, user_row_id, assistant_row_id, status)
        except Exception:
            logger.exception("[turn-replies] conv=%s end not recorded", conv_id)

    def _finish_detached(conv_id: int, row=None, status="stopped") -> None:
        for mid in _turn_reply_detached.pop(conv_id, []):
            _end_turn_reply(conv_id, mid, row, status)

    def _abandon_detached_turn_reply(conv_id: int) -> None:
        _finish_detached(conv_id)

    # Claude session'ı: SSE koptuktan sonra (Durdur / pencere kapatma) biten turun
    # asistan metnini kaybetmemek için DB'ye yazma köprüsü (provider→DB tek yönlü).
    def _save_detached_claude_turn(cid, text, model=None):
        row_id = db.add_message(cid, "assistant", text, provider="claude", model=model)
        turn_events.RING.agent_reply_saved(cid, row_id)
        from providers.claude_sdk_session import peek_session
        stopped = getattr(peek_session(cid), "_cancel_requested", False)
        _finish_detached(cid, row_id, "stopped" if stopped else "done")
        # A mail wake turn whose stream closed ends here, not in chat-stream.
        entry = _reply_owed.get(cid)
        if entry is None or entry.get("agent") != "claude":
            return
        try:
            from providers.claude_sdk_session import _SESSIONS as _claude_sessions
            sess = _claude_sessions.get(cid)
            stopped = bool(getattr(sess, "_cancel_requested", False))
            last = getattr(sess, "last_reply_text", "")
            # Codex nightaudit, 28 Sep 2026: after a tool call `text` still
            # holds the pre-tool narration; only a tool-free turn (a slash
            # command's result text) may fall back to it.
            if not getattr(sess, "turn_had_tool_call", False):
                last = last or text
            _settle_owed_reply(cid, entry, last, not stopped)
        except Exception:
            logger.exception("[mailbox] conv=%s detached reply not forwarded", cid)

    def _save_injected_split(cid, before, text, model=None, provider="claude", row_ids=None,
                             reply_rows=None):
        """A message sent into a running turn: the assistant text so far, then
        the user message, so a reload shows them in the order they happened."""
        if row_ids:
            row_id = db.record_injection(cid, row_ids, before or "", provider, model)
            if reply_rows is None:
                reply_rows = _turn_reply_detached.setdefault(cid, [])
            for mid in row_ids:
                _begin_turn_reply(cid, mid)
                reply_rows.append(mid)
            if row_id:
                turn_events.RING.agent_reply_saved(cid, row_id)
            turn_input.changed(cid)
        elif before and before.strip():
            row_id = db.add_message(cid, "assistant", before, provider=provider, model=model)
            turn_events.RING.agent_reply_saved(cid, row_id)
        if not row_ids:
            db.add_message(cid, "user", text)
            released = subagents.on_user_message(cid)
        else:
            # A helper also gets messages from its parent agent, which must not count as the user's.
            released = 0 if subagents.is_child(cid) else _lift_stop(cid, row_ids)
        if released:
            turn_runner.kick(cid)

    def _unheard_turn_end(cid, reply="", error=None, cancelled=False, unprompted=False,
                          *, background_lost=False):
        if background_lost:
            # Retirement is not itself a turn. Leave any new turn's gate alone.
            if subagents.is_child(cid):
                subagents.background_failed(cid, "background work was lost when the session closed")
            return
        _finish_detached(cid, status="error" if error else "stopped" if cancelled else "done")
        try:
            if subagents.is_child(cid):
                subagents.unheard_turn_ended(cid, reply, error, cancelled, unprompted)
        finally:
            turn_input.cleanup(cid)
            turn_runner.end_detached(cid)
            turn_runner.kick(cid)

    try:
        from providers.claude_sdk_session import (set_db_saver, set_inject_saver,
                                                  set_unheard_turn_end_listener)
        set_db_saver(_save_detached_claude_turn)
        set_inject_saver(_save_injected_split)
        set_unheard_turn_end_listener(_unheard_turn_end)
    except Exception as e:
        logger.warning(f"[conversation_routes] db saver kaydedilemedi: {e}")

    def _pending_gate(conv_id: int) -> Optional[str]:
        def blocks(gate_id: str) -> bool:
            # An unowned card may belong to this chat.
            return _GATE_OWNERS.get(gate_id) in (None, conv_id)

        if any(map(blocks, _APPROVAL_GATES)) or any(map(blocks, _QUESTION_GATES)):
            return "approval_pending"
        if any(map(blocks, _mcp_pending)):
            return "mcp_pending"
        return None

    def _wake_limit_reached(conv_id: int) -> bool:
        from agentic import wake_queue
        if not wake_queue.chain_exhausted(conv_id):
            return False
        if subagents.is_child(conv_id):
            turns = wake_queue.chain(conv_id)
            if turns < wake_queue.MAX_HELPER_CHAIN:
                return False
            subagents.background_failed(
                conv_id, f"stopped after {turns} self-started turns without a commit or a new message")
        return True

    def _wake_blocked(conv_id: int) -> Optional[str]:
        """Would waking up RIGHT NOW be wrong? Returns the reason if so, else None.

        There are three blockers and all three are the same class: the screen
        is waiting on a decision from the user, or a turn is already running.
        Starting a new turn on top of either orphans the pending card
        (`stream()` waits 10s for the turn lock then raises `SessionBusyError`)
        or asks for approval in the middle of a second turn. Since a blocker is
        transient, the caller WAITS AND ASKS AGAIN rather than dropping the
        notice.
        """
        pending = _pending_gate(conv_id)
        if pending:
            return pending
        # Every provider's turn is counted in AgentRunner.run; the Claude
        # checks below only saw the Claude session, so mail to a busy Codex or
        # OpenCode chat would have started a second turn on top of the first.
        from agentic.approval_policy import conversation_turn_in_flight
        # The gate also covers a turn still opening and a backend-started one.
        if conversation_turn_in_flight(conv_id) or turn_runner.busy(conv_id):
            return "turn_running"
        try:
            from providers.claude_sdk_session import peek_session, session_busy
            if session_busy(conv_id):
                return "turn_running"
            sess = peek_session(conv_id)
            if sess is not None and sess._active_gate_ids:
                return "gate_pending"
            # The CLI's own unprompted turn (no listener, no lock) is the
            # continuation of finished background work: a wake on top of it
            # would continue twice.
            if sess is not None and sess.unprompted_turn_active:
                return "turn_running"
        except Exception:
            logger.exception("[wake] block check failed")
            # If we can't measure it, don't wake: a silent false trigger would
            # mean starting a turn the user never sees.
            return "unknown"
        if _wake_limit_reached(conv_id):
            return "chain_exhausted"
        return None

    @router.get("/conversations/{conv_id}/wake-stream")
    async def wake_stream(conv_id: int, x_session_token: str = Header(alias="X-Session-Token"),
                          x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        """AUTO-WAKE channel: ONE `wake` frame to the client once a background job finishes.

        In this backend one run is exactly one HTTP request (`/chat-stream`);
        once the response closes there is no server-side loop left to resume
        the turn. This endpoint fills that gap: while the provider's SSE is
        closed, a finished job is left in `wake_queue`, and this endpoint
        carries it to the client, which then starts the turn itself.

        The frame is single and COALESCED: if N tasks finished, that's one
        wake, not N. The stream closes once the frame is sent; the client
        reconnects once its turn ends.
        """
        user_id, _ = require_conversation_owner(db, x_session_token, conv_id)
        from agentic import wake_queue
        # Notices live in memory and die with a restart; the queued notes do not.
        _requeue_queued_mail(user_id, only=conv_id)

        async def gen():
            try:
                while True:
                    try:
                        await asyncio.wait_for(wake_queue.wait(conv_id), timeout=25.0)
                    except asyncio.TimeoutError:
                        # A comment line = keepalive; the client sees nothing but
                        # `wake` frames, but intermediary proxies don't think the
                        # connection is dead.
                        yield ": keepalive\n\n"
                        continue
                    blocked_reason = _wake_blocked(conv_id)
                    if blocked_reason is not None:
                        # The notice STAYS in the queue (not drained) — once the
                        # blocker clears, the same notice is reconsidered.
                        await asyncio.sleep(2.0)
                        continue
                    if wake_queue.ticket_outstanding(conv_id):
                        # One wake at a time per conversation; keep notices queued
                        # until the outstanding frame's ticket is consumed or expires.
                        await asyncio.sleep(2.0)
                        continue
                    notices = wake_queue.drain(conv_id)
                    if mailbox.TEAM_NOTICE in notices and not team_inbox.auto_wake_enabled(db):
                        notices = [n for n in notices if n != mailbox.TEAM_NOTICE]
                    if not notices:
                        continue
                    wake_queue.issue_ticket(conv_id, notices)
                    yield "data: " + json.dumps({
                        "type": "wake",
                        "conversation_id": conv_id,
                        "count": len(notices),
                        "notices": notices,
                        "text": " · ".join(notices),
                    }) + "\n\n"
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[wake] stream error")
            finally:
                wake_queue.release(conv_id)

        return StreamingResponse(localize_sse(gen(), x_ui_lang), media_type="text/event-stream")

    # main.py sets it to the web remote's subscribed_channels (remote/ui_dispatch.py).
    router.remote_subscriptions = None

    @router.get("/wake-stream-all")
    async def wake_stream_all(x_session_token: str = Header(alias="X-Session-Token"),
                              x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang"),
                              x_gamachine_remote: str = Header(default="", alias="X-Gamachine-Remote")):
        """AUTO-WAKE for EVERY chat of the local user, on one connection.

        `/conversations/{id}/wake-stream` serves only the chat on screen, so a
        note to a chat in the background would wait until the user opened it.
        Frames name their chat; the client starts that chat's wake turn in its
        background runtime. Unlike the per-chat stream this one stays open:
        one frame per chat at a time is still enforced by the ticket.

        A paired browser's copy (the remote dispatcher sets X-Gamachine-Remote)
        is no desktop renderer: it does not make phone requests "accepted" and
        it takes no wake ticket, which the desktop renderer must run.
        """
        user_id, _ = get_current_user(db, x_session_token)
        from agentic import wake_queue
        from remote import desktop_channel, ui_dispatch
        remote_copy = x_gamachine_remote == "1"
        subscriptions = router.remote_subscriptions
        _requeue_queued_mail(user_id)

        async def gen():
            last_frame = time()
            last_requeue = time()
            title_seq = chat_titles.stream_start_seq()
            # Phone messages for the renderer (remote/desktop_channel.py); a
            # listening stream is what makes send_message "accepted".
            remote_q = desktop_channel.CHANNEL.listen()
            if remote_copy:
                ui_dispatch.mark_remote_listener(remote_q)
            pending_remote = None
            # Turns another client started on this user's chats: ids only, the
            # renderer reads the content through GET /turn-events, which checks
            # ownership itself (desktop_channel.TURN_LIVE_TYPE).
            loop = asyncio.get_running_loop()
            owners: Dict[int, Any] = {}

            # Also carries `bg_tasks` frames: the same owner check, same queue.
            def offer_turn_live(frame: dict) -> None:
                conv_id = frame["conversation_id"]
                if conv_id not in owners:
                    try:
                        owners[conv_id] = db.get_conversation_owner(conv_id)
                    except Exception:
                        logger.warning("[wake] owner lookup of %s failed; turn_live dropped", conv_id)
                        return
                if owners[conv_id] != user_id:
                    return
                desktop_channel.offer(remote_q, frame)

            def frame_owned(frame: dict) -> bool:
                try:
                    return db.get_conversation_owner(frame["conversation_id"]) == user_id
                except Exception:
                    logger.warning("[wake] owner lookup failed; %s frame dropped", frame.get("type"))
                    return False

            def ring_listener(conv_id: int, event: dict) -> None:
                # Called from the ring's _push, possibly off this loop's thread
                # (the TEXT flush timer).
                kind = event.get("kind")
                if kind not in desktop_channel.TURN_LIVE_KINDS:
                    return
                frame = {"type": desktop_channel.TURN_LIVE_TYPE, "conversation_id": conv_id,
                         "kind": kind, "seq": event.get("seq")}
                if event.get("turn_id"):
                    frame["turn_id"] = event["turn_id"]
                if "final_message_id" in event:
                    frame["final_message_id"] = event["final_message_id"]
                try:
                    loop.call_soon_threadsafe(offer_turn_live, frame)
                except RuntimeError:
                    pass  # the loop is closed: the stream is gone

            def offer_bg_tasks(conv_id: int, tasks: list) -> None:
                offer_turn_live({"type": desktop_channel.BG_TASKS_TYPE,
                                 "conversation_id": conv_id, "tasks": tasks})

            def bg_tasks_listener(conv_id: int, tasks: list) -> None:
                try:
                    loop.call_soon_threadsafe(offer_bg_tasks, conv_id, list(tasks))
                except RuntimeError:
                    pass  # the loop is closed: the stream is gone

            # A message sent into a turn no stream listens for (the CLI's own
            # turn after a Stop): the renderer takes it out of its queue.
            def inject_listener(conv_id: int, frame: dict) -> None:
                try:
                    loop.call_soon_threadsafe(offer_turn_live, {**frame, "conversation_id": conv_id})
                except RuntimeError:
                    pass  # the loop is closed: the stream is gone

            from providers import claude_sdk_session as _claude_sessions
            turn_events.RING.add_listener(ring_listener)
            _claude_sessions.add_bg_tasks_listener(bg_tasks_listener)
            _claude_sessions.add_inject_listener(inject_listener)
            queue_listeners.add(inject_listener)
            # A stream that connects while tasks run learns them at once.
            for _conv, _tasks in _claude_sessions.bg_tasks_snapshots().items():
                offer_bg_tasks(_conv, _tasks)
            try:
                # A reloaded desktop renderer lost the event listeners browsers
                # still want; it fetches /remote/ui-ipc-subscriptions on this.
                if not remote_copy and subscriptions is not None and subscriptions():
                    yield "data: " + json.dumps({"type": "remote_ipc_resync"}) + "\n\n"
                while True:
                    while pending_remote is not None or not remote_q.empty():
                        frame = pending_remote if pending_remote is not None else remote_q.get_nowait()
                        pending_remote = None
                        # CHANNEL is shared by every stream: a chat's image goes only to its owner's.
                        if frame.get("type") in (chat_files.FRAME_TYPE, "queue_changed",
                                                "context_usage", "user_injected") and not frame_owned(frame):
                            continue
                        last_frame = time()
                        yield "data: " + json.dumps(frame) + "\n\n"
                    # AI chat titles ride this stream too: it is the one
                    # server->renderer channel that stays open for every chat.
                    title_seq, titles = chat_titles.updates_after(title_seq, user_id)
                    for item in titles:
                        # A replayed or queued title the user has renamed
                        # over since must not reach the screen.
                        if db.get_conversation_title(item["conversation_id"]) != item["title"]:
                            continue
                        last_frame = time()
                        yield "data: " + json.dumps({"type": "title", **item}) + "\n\n"
                    if not remote_copy:
                        # A declined frame's ticket is the chat's only state:
                        # its expiry puts the notices back for this same tick.
                        wake_queue.expire_due_tickets()
                    for conv_id in ([] if remote_copy else wake_queue.pending_conversations()):
                        if not _mail_target_ok(conv_id, user_id):
                            continue
                        if _wake_blocked(conv_id) is not None:
                            continue
                        if wake_queue.ticket_outstanding(conv_id):
                            continue
                        notices = wake_queue.drain(conv_id)
                        if mailbox.TEAM_NOTICE in notices and not team_inbox.auto_wake_enabled(db):
                            notices = [n for n in notices if n != mailbox.TEAM_NOTICE]
                        wake_queue.release(conv_id)
                        if not notices:
                            continue
                        wake_queue.issue_ticket(conv_id, notices)
                        last_frame = time()
                        yield "data: " + json.dumps({
                            "type": "wake",
                            "conversation_id": conv_id,
                            "count": len(notices),
                            "notices": notices,
                            "text": " · ".join(notices),
                        }) + "\n\n"
                    now = time()
                    if now - last_requeue >= WAKE_ALL_REQUEUE_S:
                        last_requeue = now
                        _requeue_queued_mail(user_id)
                    if now - last_frame >= 25.0:
                        last_frame = now
                        yield ": keepalive\n\n"
                    pending_remote = await desktop_channel.next_frame(remote_q, WAKE_ALL_POLL_S)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[wake] all-chats stream error")
            finally:
                turn_events.RING.remove_listener(ring_listener)
                _claude_sessions.remove_bg_tasks_listener(bg_tasks_listener)
                _claude_sessions.remove_inject_listener(inject_listener)
                queue_listeners.discard(inject_listener)
                desktop_channel.CHANNEL.unlisten(remote_q)

        return StreamingResponse(localize_sse(gen(), x_ui_lang), media_type="text/event-stream")

    @router.post("/conversations")
    async def create_conversation(req: NewConversationRequest, x_session_token: str = Header(alias="X-Session-Token")):
        user_id, _ = require_user(db, x_session_token, req.user_id)
        conv_id = db.create_conversation(user_id, req.title, workspace=req.workspace)
        return {"id": conv_id, "title": req.title, "status": "success"}

    @router.get("/conversations/{user_id}")
    async def get_conversations(user_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        require_user(db, x_session_token, user_id)
        return db.get_user_conversations(user_id)

    @router.get("/conversations/{conv_id}/messages")
    async def get_messages(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        require_conversation_owner(db, x_session_token, conv_id)
        return visible_messages(conv_id)

    @router.post("/conversations/{conv_id}/queue")
    async def enqueue(conv_id: int, body: QueueRequest, x_session_token: str = Header(alias="X-Session-Token"),
                      x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        owner = db.get_conversation_owner(conv_id)
        if body.conversation_id not in (None, conv_id) or body.user_id not in (None, owner):
            raise HTTPException(403, "Mismatched chat or user")
        request = body.model_dump()
        request.update(conversation_id=conv_id, user_id=owner, ui_language=_stream_language(body, x_ui_lang))
        if body.message.lstrip().startswith(("/", "!")):
            request["kind"] = "command"
        mid, fresh = db.enqueue_request(conv_id, request, lambda: _check_chat_rate_limit(owner))
        state = "waiting"
        if fresh:
            turn_input.changed(conv_id)
            from providers.claude_sdk_session import peek_session
            session = peek_session(conv_id)
            live = session is not None and getattr(session, "_turn_active", False) is True
            from providers.codex_session import peek_session as peek_codex
            codex = peek_codex(conv_id)
            if not live and not (codex and codex.turn_live) and not turn_runner.busy(conv_id):
                state = "started" if turn_runner.start_pending_turn(conv_id) == "started" else "waiting"
            elif request["kind"] == "message" and body.when == "now":
                if live:
                    await session.deliver_waiting("now")
                else:
                    # Only this turn gives way: helpers, held results and computer control stay as they are.
                    await _cut_turn(conv_id)
                    # A card of the turn that is gone must not be approved into the next one.
                    _abort_pending_mcp_approvals(conv_id)
                    _release_chat_gates(conv_id)
        elif mid not in db.pending_turn_input_ids(conv_id):
            state = "started"
        return {"id": mid, "client_id": body.client_id, "state": state}

    @router.get("/conversations/{conv_id}/queue")
    async def get_turn_queue(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        return {"items": db.list_queued_user_inputs(conv_id)}

    def withdraw(conv_id, token, mid=None):
        require_conversation_owner(db, token, conv_id)
        _refuse_side_chat(conv_id)
        outcome, rows = db.withdraw_inputs(conv_id, mid)
        if outcome == "missing":
            raise HTTPException(404, "Queued message not found.")
        if outcome == "claimed":
            return JSONResponse({"code": "claimed"}, status_code=409)
        if outcome == "not_user":
            raise HTTPException(409, detail={"code": outcome})
        for row, _ in rows:
            _end_turn_reply(conv_id, row, None, "stopped")
        if rows:
            turn_input.changed(conv_id)
        return {"items": [item for _, item in rows]} if mid is None else {"item": rows[0][1]}

    @router.delete("/conversations/{conv_id}/queue/{input_id}")
    async def withdraw_turn_input(conv_id: int, input_id: int,
                                  x_session_token: str = Header(alias="X-Session-Token")):
        return withdraw(conv_id, x_session_token, input_id)

    @router.delete("/conversations/{conv_id}/queue")
    async def withdraw_all(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        return withdraw(conv_id, x_session_token)

    @router.post("/mcp-waiting/{conv_id}")
    async def attach_waiting(conv_id: int, offer: str | None = None, x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        owner, why = _verified_mcp_owner(conv_id, x_session_token, allow_unprompted=False)
        if owner != conv_id:
            raise HTTPException(403, why)
        if offer:
            return {"confirmed": turn_input.confirm(conv_id, offer)}
        return await turn_input.attach(conv_id)

    @router.get("/conversations/{conv_id}/model")
    async def get_conversation_model(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        """The chat's provider/model, read fresh each time a window opens the
        chat: another window or the phone may have changed it meanwhile."""
        user_id, _ = require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        chat = chat_model.chat_model(db, user_id, conv_id)
        has_key = (chat["provider_type"] not in chat_model.LOCAL_PROVIDERS
                   and bool(db.get_api_key(user_id, chat["provider_type"])))
        return {**chat, "has_key": has_key}

    @router.get("/conversations/{conv_id}/context-usage")
    async def get_context_usage(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        """Sohbet açılışında göstergenin doldurulduğu uç.

        Var olma sebebi ayrı bir uç olması: frontend bu değeri kendi
        hesaplıyordu, yani aynı formülün ikinci bir kopyası vardı. Mesaj
        ucuna alan eklemek de olurdu ama o uç düz bir dizi döndürüyor ve
        tüketicisi öyle bekliyor.
        """
        user_id, _ = require_conversation_owner(db, x_session_token, conv_id)
        provider_type, model_name = _current_pair(db, user_id, conv_id)
        family = chat_model.cli_family(provider_type, model_name) if provider_type else None
        return _context_usage_payload(
            db, conv_id, reading=_live_context_reading(conv_id, family, provider_type, model_name))

    @router.get("/session-report/{conv_id}/{kind}")
    async def session_report(conv_id: int, kind: str,
                             x_session_token: str = Header(alias="X-Session-Token")):
        """`/usage` ve `/context` raporunu SOHBETE YAZMADAN getir.

        Var olma sebebi: bu iki rapor bugün ancak sohbete `/usage` yazılarak
        alınabiliyor, yani her bakış geçmişe bir mesaj çifti bırakıyor. Kullanıcı
        bunları akış sürerken, geçmişi kirletmeden görebilmek istiyor.

        Dört ayrı sonuç ve hiçbiri diğerinin yerine geçmiyor:
          ok         — text geldi
          no_session — bu sohbetin canlı bir CLI oturumu yok (henüz mesaj
                       gönderilmemiş). Oturum BURADA KURULMUYOR: rapor isteyen
                       bir uç, raporlayacağı süreci var etmemeli.
          busy       — bir tur akıyor. `stream()` tur kilidini 10 sn bekleyip
                       hata atıyor; kullanıcıyı 10 sn dondurmak yerine söylüyoruz.
          unsupported— bu sağlayıcıda böyle bir rapor yok (Codex'te `/context`
                       yok, Gemini/agy ve tek-atımlık CLI'larda ikisi de yok).

        5 Sep 2026: those four are no longer the LAST WORD, only the name of why
        a live report was unavailable. The user's measured complaint was that the
        panel empties out completely while a run streams, and that the context
        section never fills in any state. Two data sources cover that, and
        neither INVENTS anything:
          • usage   -> the last successful reading (`_usage_cache_read`), stamped
                       `stale` + `age_s`. The numbers are account-level, not
                       turn-level, so a reading one turn old is still true.
          • context -> an estimate derived from the conversation's stored
                       messages (`_context_fallback`), carried as
                       `status: "estimate"` — never put in the same box as `ok`.
        When there truly is no data, `no_data` or the original empty state comes
        back.
        """
        require_conversation_owner(db, x_session_token, conv_id)
        if kind not in ("usage", "context"):
            raise HTTPException(status_code=400, detail="kind: usage | context")

        user_id, _ = get_current_user(db, x_session_token)
        _chat = chat_model.chat_model(db, user_id, conv_id)
        provider_type, model_name = _chat["provider_type"], _chat["model_name"]
        family = _report_family(model_name) if provider_type == "subscription" else None

        def _fallback(status: str, reason: Optional[str] = None, **ek) -> dict:
            """No live report -> whatever is on hand; the empty state otherwise.

            The empty answer is passed in DELIBERATELY: spelling the four empty
            states out separately is this endpoint's contract, and collapsing
            them into a single "no data" would show the user "broken" and
            "not yet" as the same thing.
            """
            empty = {"status": status}
            if reason:
                empty["reason"] = reason
            empty.update(ek)
            if kind == "context":
                return _context_fallback(db, conv_id, empty)
            return _usage_cache_read(user_id, family or "-", empty)

        if provider_type != "subscription":
            reading = (_live_context_reading(conv_id, None, provider_type, model_name)
                       if kind == "context" else None)
            if isinstance(reading, dict) and reading.get("window", 0) > 0:
                # Measured from the provider's own usage of the last request.
                return {"status": "ok", "kind": "context",
                        "text": (f"Context: {_fmt_tokens(reading['used'])} / "
                                 f"{_fmt_tokens(reading['window'])} tokens "
                                 f"({round(reading['percent'])}%) · {reading.get('model') or model_name}"),
                        "context_usage": _context_usage_payload(db, conv_id, reading=reading)}
            return _fallback("unsupported", "cloud")
        if family not in _REPORT_FAMILIES_WITH_SESSIONS:
            return _fallback("unsupported", "provider")

        if family == "codex":
            if kind == "context":
                return _fallback("unsupported", "codex_no_context")
            from providers.codex_session import peek_session as _peek_codex
            sess = _peek_codex(conv_id)
            # `is_live` ŞART: `peek` yalnız cache'e bakar, cache'teki nesnenin
            # süreci olmayabilir ve `usage_card_text()` o durumda kendiliğinden
            # `start()` ediyor — yani salt-okunur bir GET app-server doğuruyordu.
            if sess is None or not getattr(sess, "is_live", True):
                return _fallback("no_session")
            try:
                # Model turu YOK: app-server'dan doğrudan okuyor, sıfır token.
                text = await sess.usage_card_text()
                _usage_cache_write(user_id, family, text)
                return {"status": "ok", "kind": kind, "text": text}
            except Exception:
                logger.exception("Codex kullanım raporu alınamadı")
                return _fallback("error")

        from providers.claude_sdk_session import (
            peek_session as _peek_claude, session_busy, SessionBusyError,
        )
        sess = _peek_claude(conv_id)
        if sess is None or not getattr(sess, "is_live", True):
            return _fallback("no_session")
        if session_busy(conv_id):
            # Yalnız ucuz bir kısa yol. Asıl cevap aşağıdaki `lock_timeout=0`dan
            # geliyor: bu kontrol ile kilidin kullanıldığı an arasında başlayan
            # bir tur, buradaki "meşgul değil" cevabını yalanlıyordu (denetim,
            # 30 Ağu 2026 — kontrol-anı/kullanım-anı yarışı).
            return _fallback("busy")
        try:
            parcalar: list[str] = []
            # lock_timeout=0: tur kilidi alınamıyorsa BEKLEME, `busy` de.
            async for ev in sess.stream(f"/{kind}", lock_timeout=0):
                t = ev.get("type")
                if t in ("text", "response"):
                    parcalar.append(ev.get("content") or "")
                elif t in ("done", "error"):
                    break
            text = "".join(parcalar).strip()
            if not text:
                # An empty `ok` meant an empty box in the context section again.
                # The server worked but produced nothing to show; with an
                # estimate on hand, showing it is strictly more informative than
                # showing the void — the estimate stamp still travels with it.
                return _fallback("ok", reason="empty", kind=kind, text="")
            if kind == "usage":
                _usage_cache_write(user_id, family, text)
            return {"status": "ok", "kind": kind, "text": text}
        except SessionBusyError:
            return _fallback("busy")
        except Exception:
            logger.exception("Claude oturum raporu alınamadı")
            return _fallback("error")

    def _purge_conversation_state(conv_id: int) -> None:
        """Synchronous cleanup of a chat whose DB rows are already gone."""
        # Memory store'ları temizle (unbounded growth önlemi)
        scope_plan_store.pop(conv_id, None)
        continuation_store.pop(conv_id, None)
        # A deleted halted chat otherwise stops every unowned batch.
        _computer_halted.discard(conv_id)
        _stop_marks.pop(conv_id, None)
        # Deny, never leave: an open card of a deleted chat was approved by a
        # later switch to auto (Codex branchaudit, 26 Sep 2026). MCP cards go
        # the way Stop sends them; in-process gates are woken with no result,
        # which every waiter reads as a rejection.
        _abort_pending_mcp_approvals(conv_id)
        # Its browser approvals go too; a step already approved is stopped by the gateway's state
        # read, which reports the chat as deleted.
        _forget_browser_approvals(conv_id)
        for gate_id in [g for g in (*_APPROVAL_GATES, *_QUESTION_GATES)
                        if _GATE_OWNERS.get(g) == conv_id]:
            _release_gate(gate_id, wake=True)
        # After the cards close above, so their card_closed events do not
        # outlive the chat; later writes for this id are ignored.
        turn_events.drop(conv_id)
        turn_runner.forget(conv_id)
        _waiting_rows.pop(conv_id, None)
        subagents.forget_progress(conv_id)
        scene_ownership.release_chat(conv_id)

    async def _close_conversation_sessions(conv_id: int) -> None:
        # Canlı Claude/Codex session'ı varsa kapat (subprocess sızdırma önlemi).
        # Each provider on its own: one failing close used to skip the rest
        # (Codex verifyb). One-shot = Cursor/Copilot/OpenCode/Kimi, whose
        # running child of a deleted chat otherwise keeps working.
        # Background shell jobs too: they otherwise ran until backend shutdown.
        from providers import agy_session, claude_sdk_session, codex_session, oneshot_cli
        from agentic import shell_jobs

        async def _stop_jobs(cid: int) -> None:
            await asyncio.to_thread(shell_jobs.stop_conversation, cid)

        for name, close in (("claude", claude_sdk_session.close_session),
                            ("codex", codex_session.close_session),
                            ("agy", agy_session.close_session),
                            ("oneshot", oneshot_cli.close_conversation_sessions),
                            ("shell_jobs", _stop_jobs)):
            try:
                await close(conv_id)
            except Exception as e:
                logger.warning(f"[delete] {name} session kapatma hatası: {e}")
        from agentic import wake_queue
        from agentic.agent_runner import _API_CONTEXT_READINGS
        _API_CONTEXT_READINGS.pop(conv_id, None)
        wake_queue.reset(conv_id)
        _reply_owed.pop(conv_id, None)
        _abandon_detached_turn_reply(conv_id)

    @router.delete("/conversations/{conv_id}")
    async def delete_conversation(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        require_conversation_owner(db, x_session_token, conv_id)
        # A side chat is closed through DELETE /conversations/{id}/side: the
        # purge below denies unowned cards, which may be the main chat's.
        _refuse_side_chat(conv_id)
        # A root takes its branches with it; a branch goes alone. Every row and
        # every card is gone BEFORE the first await: deleting one id at a time
        # let a branch request copy a not-yet-deleted branch under the deleted
        # root, an orphan that survived (Codex branchaudit, 26 Sep 2026).
        ids, side_ids = db.delete_conversation_family_and_sides(conv_id)
        for cid in ids:
            _purge_conversation_state(cid)
            # Its sub-agents' turns (and a result turn of its own) have no
            # chat left to answer in.
            turn_runner.cancel_background_turns(cid)
        for cid in ids:
            await _close_conversation_sessions(cid)
        # Side chats of the deleted ids: sessions only. Their purge would repeat
        # the Stop-style denial of unowned cards for nothing.
        for cid in side_ids:
            await _close_side_sessions(cid)
        return {"status": "success", "deleted_ids": ids}

    async def _close_side_sessions(side_id: int) -> None:
        """Close a side chat's provider sessions; no purge (see `delete_conversation`)."""
        await _close_conversation_sessions(side_id)
        try:
            from agentic.agent_runner import _LAST_SUB_PROVIDER
            _LAST_SUB_PROVIDER.pop(side_id, None)
        except Exception:
            logger.debug("[side] provider memo not cleared", exc_info=True)

    async def sweep_idle_side_chats(older_than_s: float = SIDE_IDLE_TTL_S) -> List[int]:
        """Delete side chats idle that long with no turn in flight, then close their sessions."""
        from agentic.approval_policy import conversations_with_turn_in_flight
        ids = db.sweep_side_chats(older_than_s, conversations_with_turn_in_flight())
        for cid in ids:
            await _close_side_sessions(cid)
        if ids:
            logger.info("[side] swept %d idle side chat(s): %s", len(ids), ids)
        return ids

    # main.py's lifespan runs this every SIDE_SWEEP_INTERVAL_S.
    router.sweep_idle_side_chats = sweep_idle_side_chats

    @router.post("/conversations/{conv_id}/side")
    async def open_side_chat(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        """Open (or return the open) read-only side chat of a main chat."""
        user_id, _ = require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        side_id = db.create_side_chat(conv_id, user_id)
        if side_id is None:
            raise HTTPException(status_code=404, detail="Sohbet bulunamadı.")
        return {"side_id": side_id, "side_of": conv_id}

    @router.delete("/conversations/{side_id}/side")
    async def close_side_chat(side_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        """Discard a side chat: its row first, then its provider sessions.

        Not `_purge_conversation_state`: its Stop-style MCP abort denies every
        UNOWNED card, and one of those may be the main chat's.
        """
        require_conversation_owner(db, x_session_token, side_id)
        if _side_main_of(side_id) is None:
            raise HTTPException(status_code=404, detail="Yan sohbet bulunamadı.")
        # Row before the first await, as in `delete_conversation`: a request
        # still naming this id is refused as a deleted chat's from here on.
        db.delete_side_chat(side_id)
        await _close_side_sessions(side_id)
        return {"status": "success", "side_id": side_id}

    @router.post("/conversations/{side_id}/side-stream")
    async def side_stream(side_id: int, req: SideChatRequest,
                          x_session_token: str = Header(alias="X-Session-Token"),
                          x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        """One read-only side question over the main chat, streamed as SSE.

        Writes nothing about the main chat: no message, title, memory or CLI
        session of it. The side chat's own question/answer and CLI session are
        kept on the side row, so follow-up questions continue the side session.
        """
        require_conversation_owner(db, x_session_token, side_id)
        main_id = _side_main_of(side_id)
        if main_id is None:
            raise HTTPException(status_code=404, detail="Yan sohbet bulunamadı.")
        user_id, _ = require_conversation_owner(db, x_session_token, main_id)
        _check_chat_rate_limit(user_id)

        # A side question runs on the main chat's model.
        _main = chat_model.chat_model(db, user_id, main_id)
        provider_type, model_name = _main["provider_type"], _main["model_name"]
        if _is_agy_model(provider_type, model_name):
            # A side question runs only while no agy turn runs in any chat
            # (Burak, 27 Sep 2026): its read-only gate state is the one file
            # every agy child reads. agy_session refuses the same way if a
            # turn starts before the side turn begins.
            from providers import agy_session
            if agy_session.agy_turn_busy():
                raise HTTPException(status_code=409, detail=_SIDE_AGY_REFUSED)
        api_key = (db.get_api_key(user_id, provider_type) or "")
        workspace_path = db.get_last_workspace(user_id) or ""

        from agentic.approval_policy import conversation_turn_in_flight
        # The runner assembles the turn text from these parts on every
        # provider path; it decides which parts a resumed side session needs.
        side_turn = _build_side_turn(
            req.message, db.get_memory(main_id), visible_messages(main_id),
            conversation_turn_in_flight(main_id), req.live_context,
            db.get_conversation_messages(side_id))

        db.add_message(side_id, "user", req.message)

        _oturum_anahtari = _oturum_saglayici_anahtari(provider_type, model_name)
        _resume_id = db.get_cli_session(side_id, _oturum_anahtari, workspace_path)

        runner = AgentRunner(
            provider_type=provider_type,
            api_key=api_key,
            model_name=model_name,
            workspace_path=workspace_path,
            language=req.language,
            context="",
            thinking_level=req.thinking_level,
            conversation_id=side_id,
            images=None,
            videos=None,
            generation_mode=approval_mode.current_mode(),
            effort_level=req.effort_level,
            ultracode=False,
            resume_id=_resume_id,
            # From the DB row, never from the request.
            read_only=main_id is not None,
            side_turn=side_turn,
        )

        async def event_generator():
            entry = _TurnRecord()
            terminal_gitti = False
            try:
                async for event in runner.run(req.message):
                    entry.add(event)
                    if event.type == "done":
                        _sid = event.resume_id
                        # Only while the side row exists: a closed side chat
                        # must not leave a cli_sessions row behind.
                        if _sid and _side_main_of(side_id) is not None:
                            db.save_cli_session(side_id, _oturum_anahtari, _sid, workspace_path)
                    if event.type in ("done", "error"):
                        terminal_gitti = True
                    yield event.to_sse()
                full_response = entry.value()
                if full_response and _side_main_of(side_id) is not None:
                    try:
                        db.add_message(side_id, "assistant", full_response,
                                       provider=_message_agent(provider_type, model_name),
                                       model=model_name)
                    except Exception:
                        logger.exception("[side] answer not stored on the side row")
            except Exception:
                logger.exception("[side] streaming error")
                if not terminal_gitti:
                    yield f"data: {json.dumps({'type': 'error', 'message': 'Yan soru akışı sırasında bir hata oluştu. Ayrıntı sunucu loglarında.'})}\n\n"

        return StreamingResponse(
            localize_sse(_tag_sse_stream(event_generator(), side_id), _stream_language(req, x_ui_lang)),
            media_type="text/event-stream")

    @router.put("/conversations/{conv_id}")
    async def rename_conversation(conv_id: int, req: RenameRequest, x_session_token: str = Header(alias="X-Session-Token")):
        require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        db.rename_conversation(conv_id, req.title)
        return {"status": "success"}

    @router.post("/conversations/{conv_id}/branch")
    async def branch_conversation(conv_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        """New tab = full copy of the chat from now, then independent.

        Known limits: the copy is text-only (tool activity is not in the DB),
        and the branch starts without a CLI session, so its first turn sees the
        history only through the handoff transcript, which is capped (20000
        chars total, 4000 per message; oldest messages drop first).
        """
        require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        from agentic.approval_policy import conversation_turn_in_flight
        # No await between this check and the copy: a turn cannot start or
        # finish in between on this event loop.
        if conversation_turn_in_flight(conv_id):
            raise HTTPException(
                status_code=409,
                detail="Bu sohbette yanıt hâlâ sürüyor; dal açmak için turun bitmesini bekle.",
            )
        branch = db.create_branch(conv_id)
        if branch is None:
            raise HTTPException(status_code=404, detail="Sohbet bulunamadı.")
        return branch

    @router.put("/conversations/{conv_id}/hidden")
    async def set_conversation_hidden(conv_id: int, req: HiddenRequest,
                                      x_session_token: str = Header(alias="X-Session-Token")):
        require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)
        if db.get_conversation_parent(conv_id) is None:
            raise HTTPException(
                status_code=400,
                detail="Ana sohbet gizlenemez; yalnız dallar kapatılıp yeniden açılabilir.",
            )
        db.set_conversation_hidden(conv_id, req.hidden)
        return {"id": conv_id, "hidden": req.hidden}

    @router.post("/conversations/{conv_id}/compact")
    async def compact_conversation(conv_id: int, x_session_token: str = Header(alias="X-Session-Token"),
                                   x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        """Sohbeti özetle ve hafızaya kaydet (Claude Code /compact muadili).

        Sağlamlık garantileri (buton ASLA sessizce takılmaz):
        - AI özetleme 120 sn ile sınırlı; başarısız/boş dönerse mekanik özet fallback'i
          devreye girer → compact her koşulda tamamlanır.
        - DB compact'lendikten sonra bu sohbetin CANLI CLI session'ları (Claude/Codex/agy)
          resetlenir → bir sonraki turda küçük (özetlenmiş) bağlam enjekte edilir; yani
          bağlam Claude Code'daki /compact gibi GERÇEKTEN küçülür (yalnız app DB'si değil).
        """
        import time as _time
        user_id, _ = require_conversation_owner(db, x_session_token, conv_id)
        _refuse_side_chat(conv_id)

        async def _run():
            messages = visible_messages(conv_id)
            msg_count = len(messages)
            logger.info(f"[Compact] conv_id={conv_id} | {msg_count} mesaj bulundu")

            if msg_count <= 6:
                # ⚠️ ERKEN DÖNMEDEN ÖNCE oturum yine de sıfırlanır. DB'nin kısa olması
                # CLI bağlamının da küçük olduğu ANLAMINA GELMİYOR: bir önceki compact
                # DB'yi temizlemiş olabilir ve CLI oturumu tıka basa dolu kalabilir —
                # canlı ölçülen arıza tam buydu (bkz `_cli_bagalamini_sifirla`).
                _kept = await _cli_baglamini_kucult(db, conv_id)
                if _kept:
                    db.add_message(conv_id, "system", _kept)
                logger.info(f"[Compact] Sohbet çok kısa ({msg_count} mesaj), "
                            "özet üretilmedi; CLI oturumu yine de sıfırlandı.")
                return {"status": "success",
                        "message": translate_detail("Sohbet zaten kısaydı; özet üretilmedi ama bağlam sıfırlandı.", x_ui_lang)}

            through_id = messages[-1]["id"]
            prior = db.get_memory(conv_id) or ""
            if not isinstance(prior, str):
                prior = ""

            _chat = chat_model.chat_model(db, user_id, conv_id)
            provider_type, model_name = _chat["provider_type"], _chat["model_name"]
            api_key = (db.get_api_key(user_id, provider_type) or "")
            workspace_path = db.get_last_workspace(user_id) or ""
            logger.info(f"[Compact] Provider: {provider_type}/{model_name}")

            history_text = "\n".join(
                f"{'Kullanıcı' if m['role'] == 'user' else 'AI'}: {m['content'][:500]}"
                for m in messages[-20:]
            )

            prior_block = (f"ÖNCEKİ ÖZET (kararlarını ve önemli detaylarını yeni özete taşı):\n{prior}\n\n"
                           if prior else "")
            compact_prompt = f"""Aşağıdaki sohbeti kısa ve öz bir şekilde özetle.
Kullanıcının ne istediğini, hangi konularda konuşulduğunu, alınan kararları ve önemli teknik detayları belirt.
Max 300 kelime. Türkçe yaz.

{prior_block}SOHBET:
{history_text}

ÖZET:"""

            async def _ai_summary() -> str:
                if provider_type in api_compaction.API_PROVIDERS:
                    # API chats: the loop's own summariser over the whole history, on
                    # the chat's model (the one auto-compaction uses), not the last
                    # 20 messages cut to 500 chars.
                    from providers import model_catalog
                    prompt = api_compaction.summary_prompt(
                        api_compaction.render_turns(api_compaction.history_turns(messages, drop_last=False)),
                        prior=prior,
                        budget_chars=2 * model_catalog.context_window(provider_type, model_name))
                    return await api_compaction.summarize(provider_type, api_key, model_name, prompt)
                provider = AIProviderManager.get_provider(
                    {"provider_type": provider_type, "model_name": model_name, "api_key": api_key}
                )
                if inspect.isasyncgenfunction(provider.analyze_code):
                    s = ""
                    _events = provider.analyze_code(compact_prompt, 800, cwd=workspace_path or None)
                    try:
                        async for ev in _events:
                            if not isinstance(ev, dict):
                                continue
                            if ev.get("type") == "error":
                                raise RuntimeError(ev.get("content") or ev.get("message") or "provider error")
                            if ev.get("type") == "final":
                                return ev.get("text", "") or s
                            elif ev.get("type") == "delta":
                                s += ev.get("text", "")
                        return s
                    finally:
                        await _events.aclose()
                return await asyncio.to_thread(provider.analyze_code, compact_prompt, 800)

            t0 = _time.time()
            summary = ""
            try:
                summary = (await asyncio.wait_for(_ai_summary(), timeout=120)) or ""
                logger.info(f"[Compact] AI özeti: {len(summary)} kr | {round(_time.time() - t0, 1)}s")
            except Exception as exc:
                logger.warning(f"[Compact] AI özetleme başarısız ({exc}) → mekanik özete düşülüyor")

            if not summary.strip():
                # Mekanik fallback: AI'sız kaba özet — compact yine de çalışsın.
                tail = [
                    f"- {'Kullanıcı' if m['role'] == 'user' else 'AI'}: {(m.get('content') or '')[:220]}"
                    for m in messages[-12:] if (m.get("content") or "").strip()
                ]
                summary = ("(Otomatik kayıt — AI özeti alınamadı)\n"
                           + (f"Önceki özet:\n{prior}\n" if prior else "")
                           + "Sohbetin son mesajları:\n"
                           + "\n".join(tail))

            if db.compact_conversation(conv_id, summary, through_id=through_id,
                                       **_inflight_keep(conv_id)) is False:
                logger.info("[Compact] A newer compaction already covered this snapshot.")

            # The stored API reading measured the uncompacted history; until the next
            # request measures again, the gauge falls back to the estimate.
            from agentic.agent_runner import _API_CONTEXT_READINGS
            _API_CONTEXT_READINGS.pop(conv_id, None)

            # Sonraki tur, özetlenmiş küçük bağlamla başlar: canlı Claude oturumu
            # yerinde özetlenir, yoksa TEMİZ bir CLI oturumu açılır.
            _kept = await _cli_baglamini_kucult(db, conv_id)
            if _kept:
                # The client re-reads the messages after a summary: the row shows now.
                db.add_message(conv_id, "system", _kept)
                return {"status": "success", "summary": summary, "notice": _kept}

            logger.info("[Compact] DB güncellendi + CLI bağlamı küçültüldü.")
            return {"status": "success", "summary": summary}

        task = asyncio.ensure_future(_run())
        _COMPACT_TASKS.add(task)
        task.add_done_callback(_COMPACT_TASKS.discard)
        return await asyncio.shield(task)

    @router.post("/chat-stream")
    async def chat_stream(request: ChatRequest, x_session_token: str = Header(alias="X-Session-Token"),
                          x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        """
        Agentic Architecture (Phase 3) için SSE tabanlı akış endpoint'i.
        """
        user_id, _ = require_user(db, x_session_token, request.user_id)
        require_conversation_owner(db, x_session_token, request.conversation_id)
        _refuse_side_chat(request.conversation_id)

        _check_chat_rate_limit(user_id)

        conv = request.conversation_id
        turn = turn_runner.TurnInput(
            conversation_id=conv, message=request.message,
            origin=request.origin, http=True, user_id=user_id, language=request.language,
            ui_language=_stream_language(request, x_ui_lang), editor_code=request.editor_code,
            thinking_level=request.thinking_level, images=request.images, videos=request.videos,
            files=request.files,
            effort_level=request.effort_level, ultracode=request.ultracode)
        _remember_turn_settings(turn)
        # Accepting stores this turn's input now, inside the request (its row,
        # wake ticket, mail claim; their errors stay HTTP errors). The turn
        # opens (history, runner) only once it holds the chat's gate.
        accepted = _accept_turn(turn)
        accepted.turn_id = request.turn_id
        if accepted.early is not None:
            return StreamingResponse(
                localize_sse(_tag_sse_stream(accepted.early(), conv), turn.ui_language),
                media_type="text/event-stream")
        _waiting_rows.setdefault(conv, set()).update(accepted.own_rows)

        def _abandoned() -> None:
            _forget_waiting(conv, accepted.own_rows)
            if accepted.user_row is not None:
                # The window closed while this message waited: a background
                # turn answers it instead of it going unanswered (nothing is
                # marked when the chat was deleted meanwhile).
                body = request.model_dump()
                body.update(ui_language=turn.ui_language, kind="command" if turn.message.lstrip().startswith(("/", "!")) else "message")
                db.queue_turn_input(conv, accepted.user_row, "user", body)
                turn_input.changed(conv)
        turn.on_abandon = _abandoned
        turn.queued_frame = _queued_frame(user_id, conv)
        frames = turn_runner.run_turn(turn, lambda t: _routed_turn(t, accepted))
        return _TurnResponse(turn, localize_sse(_tag_sse_stream(frames, conv), turn.ui_language),
                             media_type="text/event-stream")

    def _remember_turn_settings(turn: turn_runner.TurnInput) -> None:
        """The chat's last turn settings, for its background turns."""
        try:
            db.save_turn_settings(turn.conversation_id, turn.user_id, turn.language,
                                  turn.ui_language, turn.thinking_level, turn.effort_level,
                                  turn.ultracode)
        except Exception:
            logger.exception("[turn-gate] conv=%s turn settings not stored", turn.conversation_id)

    def _apply_turn_settings(turn: turn_runner.TurnInput, user_id: int) -> None:
        try:
            saved = db.get_turn_settings(turn.conversation_id, user_id)
        except Exception:
            logger.exception("[turn-gate] conv=%s turn settings not read", turn.conversation_id)
            return
        if not isinstance(saved, dict):
            return
        turn.language = saved.get("language") or turn.language
        turn.ui_language = saved.get("ui_language") or turn.ui_language
        turn.thinking_level = saved.get("thinking_level") or turn.thinking_level
        turn.effort_level = saved.get("effort_level") or turn.effort_level
        turn.ultracode = bool(saved.get("ultracode"))

    def _queued_frame(user_id: int, conv_id: int) -> str:
        """What a turn waiting at the gate tells the renderer: agy's own queued
        status in an agy chat (the renderer words it), else a coded status."""
        event = {"type": "status", "code": "turn_queued",
                 "detail": "Sırada — bu sohbetin önceki turu bitince başlayacak"}
        try:
            provider_type, model_name = chat_model.turn_model(db, user_id, conv_id)
            if _is_agy_model(provider_type, model_name):
                from providers.agy_session import _QUEUED_EVENT
                event = dict(_QUEUED_EVENT)
        except Exception:
            logger.debug("[turn-gate] conv=%s queued frame falls back", conv_id, exc_info=True)
        return f"data: {json.dumps(event)}\n\n"

    def _accept_input(conv_id: int, text: str, origin: str) -> None:
        """turn_runner's accept hook: store a background input and its mark."""
        if _side_main_of(conv_id) is not None:
            raise ValueError(f"conversation {conv_id} is a side chat")
        if db.get_conversation_owner(conv_id) is None:
            raise ValueError(f"conversation {conv_id} does not exist")
        db.add_turn_input(conv_id, "user" if origin == "user" else "system", text, origin)
        if origin == "user":
            turn_input.changed(conv_id)
        # Helpers also receive agent-authored briefs with the user role.
        if origin == "user" and not subagents.is_child(conv_id):
            subagents.on_user_message(conv_id)

    def _has_pending_inputs(conv_id: int) -> bool:
        return db.count_turn_inputs(conv_id) > 0

    def _store_background_error(turn: turn_runner.TurnInput) -> None:
        # Nobody may be watching a backend-started turn: the chat keeps a row.
        try:
            db.add_message(turn.conversation_id, "system",
                           "Arka planda başlayan tur bir hatayla bitti. Ayrıntı sunucu loglarında.")
        except Exception:
            logger.exception("[turn-gate] conv=%s background error not stored",
                             turn.conversation_id)

    async def _turn_stream(turn: turn_runner.TurnInput, accepted: Optional[_Accepted]):
        """A whole turn as SSE frames, opened once its caller holds the gate."""
        claimed: List[dict] = []
        # This turn's rows stay in `_waiting_rows` until it ends.
        inflight: List[int] = list(accepted.own_rows) if accepted is not None else []
        frames = _turn_frames(turn, accepted, claimed, inflight)
        try:
            async for frame in frames:
                yield frame
        finally:
            try:
                await frames.aclose()
            finally:
                _forget_waiting(turn.conversation_id, inflight)

    async def _turn_frames(turn: turn_runner.TurnInput, accepted: Optional[_Accepted],
                           claimed: List[dict], inflight: List[int]):
        try:
            stream = _open_turn(turn, accepted, claimed, inflight)
        except Exception:
            logger.exception("[turn-gate] conv=%s turn not opened", turn.conversation_id)
            if claimed:
                # Nothing ran on them: they wait for the chat's next turn.
                try:
                    db.restore_turn_inputs(turn.conversation_id, claimed)
                    turn_input.changed(turn.conversation_id)
                    turn.claimed = False
                except Exception:
                    logger.exception("[turn-gate] conv=%s claimed inputs not restored",
                                     turn.conversation_id)
            turn.open_failed = True
            if accepted is not None:
                _end_turn_reply(turn.conversation_id, accepted.user_row, None, "error")
            if not turn.http and turn.claimed:
                _store_background_error(turn)
            yield f"data: {json.dumps({'type': 'error', 'message': 'Yanıt akışı sırasında bir hata oluştu. Ayrıntı sunucu loglarında.'})}\n\n"
            return
        if stream is None:
            return
        frames = stream()
        try:
            async for frame in frames:
                yield frame
        finally:
            await frames.aclose()

    def _routed_turn(turn: turn_runner.TurnInput, accepted: Optional[_Accepted] = None):
        stream = _turn_stream(turn, accepted)
        if subagents.is_child(turn.conversation_id):
            return _subagent_turn(turn, stream)
        return stream

    async def _subagent_turn(turn: turn_runner.TurnInput, stream):
        """A sub-agent chat's turn: its last reply (or error) goes to the
        chat that started it when the turn ends (agentic/subagents.py)."""
        conv = turn.conversation_id
        floor = subagents.max_message_id(conv)
        reply = _TurnReply()
        errors: List[str] = []
        ran = cancelled = deferred = terminal = False
        progress_failed = False

        def _note(hook, *args):
            # The progress record is for watching: its failure never ends the
            # turn or holds back the result (logged once per turn).
            nonlocal progress_failed
            try:
                return hook(conv, *args)
            except Exception:
                if not progress_failed:
                    logger.exception("[subagents] conv=%s progress not recorded", conv)
                progress_failed = True

        record = _note(subagents.note_turn_start)
        try:
            async for frame in stream:
                event = _sse_event(frame)
                if event is not None:
                    ran = True
                    reply.add(event)
                    if event.type in ("done", "error"):
                        terminal = True
                        deferred = event.data.get("stop_reason") == "wake_deferred"
                    _note(subagents.note_event, event)
                    if event.type == "error":
                        errors.append(str(event.data.get("message") or "error"))
                yield frame
        except (asyncio.CancelledError, GeneratorExit):
            # The window can close just after consuming the terminal frame.
            cancelled = not terminal
            raise
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            await stream.aclose()
            _note(subagents.note_turn_end)
            if deferred and record:
                record["phase"] = subagents.WAITING_BACKGROUND
            if ran and not deferred:
                subagents.child_turn_ended(conv, reply.value(), errors[-1] if errors else None,
                                           cancelled, floor,
                                           # Restored inputs: the gate retries it.
                                           open_failed=not turn.http and turn.open_failed and not turn.claimed)
            if record:
                subagents.flush_unheard(conv, record)

    turn_runner.set_executor(_routed_turn, accept=_accept_input,
                             has_pending=_has_pending_inputs, waiting_user=lambda cid: db.waiting_user(cid))

    def _accept_turn(turn: turn_runner.TurnInput) -> _Accepted:
        """The request-time part of an HTTP turn: wake ticket and mail claim,
        the user row and the human-presence bookkeeping."""
        from agentic import wake_queue

        user_id = turn.user_id
        ticketed_wake = turn.origin == "wake" and wake_queue.consume_ticket(
            turn.conversation_id)
        wake_notices = (wake_queue.take_ticket_notices(turn.conversation_id)
                        if turn.origin == "wake" else [])
        if ticketed_wake and subagents.is_child(turn.conversation_id):
            helper = db.get_subagent_by_child(turn.conversation_id)
            if not helper or helper["status"] == subagents.STOPPED:
                ticketed_wake = False
        if turn.origin == "wake" and not ticketed_wake:
            # No ticket (expired or already claimed): the notices stay queued
            # and are offered again. The client's text is not a user message.
            logger.info("[wake] conv=%s unticketed wake claim -> no turn",
                        turn.conversation_id)
            return _Accepted(early=_single_frame(f"data: {json.dumps({'type': 'done', 'stop_reason': 'wake_stale'})}\n\n"))
        # The text this turn runs on. A mail wake replaces it with the notes
        # from the DB: the client's text is never what gets delivered.
        turn_message = turn.message
        mail_note = ""
        mail_depth = 0
        mail_rows: Optional[List[dict]] = None
        # The user row this turn began with (agentic/turn_replies); wakes have none.
        _turn_user_row: Optional[int] = None
        _wake_row: Optional[int] = None

        if ticketed_wake:
            # Consecutive-wake safety valve: a wake starts a turn, a turn can
            # start new background work, and that work can wake again when it
            # finishes. Without a limit this loop spends the user's quota while
            # nobody is there. Once the limit is exceeded the turn does NOT
            # start at all; the client learns this from a single `done` frame.
            if _wake_limit_reached(turn.conversation_id):
                logger.info("[wake] conv=%s consecutive-wake limit reached -> turn not started",
                            turn.conversation_id)
                # The ticket took the notices out of the queue: put them back so
                # the next wake after a user message still delivers them. Mail
                # notes are DB rows and stay queued on their own.
                if not subagents.is_child(turn.conversation_id):
                    for _n in wake_notices:
                        wake_queue.enqueue(turn.conversation_id, _n)
                return _Accepted(early=_single_frame(f"data: {json.dumps({'type': 'done', 'stop_reason': 'wake_chain_exhausted'})}\n\n"))
            include_team = team_inbox.auto_wake_enabled(db)
            mail_rows = _claim_mail(turn.conversation_id, include_team=include_team)
            if (not include_team and mail_rows == [] and wake_notices
                    and all(mailbox.is_mail_notice(n) for n in wake_notices)):
                return _Accepted(early=_single_frame(f"data: {json.dumps({'type': 'done', 'stop_reason': 'wake_stale'})}\n\n"))
            # A wake that only carries notes from turns the user started
            # (depth 1) has a human active in the sender chat, so it is not
            # counted; replies (depth 2), task notices and a failed claim are.
            # A failed claim must count: a failure that repeats (a note whose
            # write always fails) is otherwise re-armed and refused every few
            # seconds for as long as it lasts. The per-pair rate still bounds
            # depth-1 notes. #111's counter was full of #113's reminders, so
            # the next one never ran (27 Sep 2026).
            _human_driven = (bool(mail_rows)
                             and all(not r.get("remote_uuid") and int(r.get("depth") or 0) <= 1
                                     for r in mail_rows)
                             and not any(n and not mailbox.is_mail_notice(n)
                                         for n in wake_notices))
            if not _human_driven:
                wake_queue.bump_chain(turn.conversation_id)
            if mail_rows is None:
                # No turn and no row: this wake may be carrying mail that is
                # still queued, and the client's text is not what it says
                # (Codex mailverify, 27 Sep 2026). The next wake claims again.
                logger.info("[wake] conv=%s mail claim failed -> turn not started",
                            turn.conversation_id)
                return _Accepted(early=_single_frame(f"data: {json.dumps({'type': 'done', 'stop_reason': 'mail_claim_failed'})}\n\n"))
            if mail_rows:
                mail_note = mailbox.stored_text(mail_rows)
                # The note names the send tool as the receiving model sees it.
                _mail = chat_model.chat_model(db, user_id, turn.conversation_id)
                turn_message = mailbox.turn_text(mail_rows, wake_notices,
                                                 _mail["provider_type"], _mail["model_name"])
                mail_depth = max(int(r.get("depth") or 0) for r in mail_rows)
            else:
                # Role `system`: the user did not write this sentence. Writing
                # `user` would both draw a bubble attributed to them in the UI
                # and turn into a fake user instruction during a CLI handoff
                # (see `_build_handoff_context`). Mail notes are stored the same
                # way, inside the claim.
                _wake_text = wake_queue.notice_turn_text(wake_notices)
                if _wake_text:
                    turn_message = _wake_text
                _wake_row = db.add_message(turn.conversation_id, "system",
                                           _wake_text or turn.message)
        else:
            # A real user message CANCELS pending mail wakes: the human is back
            # in the loop and decides the next step. Queued notes stay in the
            # DB and are re-armed once this turn is over. Background-task
            # notices stay: that work finished and still needs its continuation.
            wake_queue.drop_mail_notices(turn.conversation_id)
            wake_queue.reset_chain(turn.conversation_id)
            _turn_user_row = db.add_message(turn.conversation_id, "user", turn.message)
            # Sub-agent results: the fuse resets, held results ride this turn.
            try:
                subagents.on_user_message(turn.conversation_id)
            except Exception:
                logger.exception("[subagents] conv=%s held results not queued",
                                 turn.conversation_id)
            # The user's next message ends a computer-use Stop; a wake that lost its ticket is not one.
            if turn.origin != "wake":
                _computer_halted.discard(turn.conversation_id)
                _stop_marks.pop(turn.conversation_id, None)
            _begin_turn_reply(turn.conversation_id, _turn_user_row)
            try:
                turn_message = _with_mentions(turn.conversation_id, user_id, turn.message)
            except Exception:
                _end_turn_reply(turn.conversation_id, _turn_user_row, None, "error")
                raise


        return _Accepted(ticketed_wake=ticketed_wake, wake_notices=wake_notices,
                         turn_message=turn_message, mail_note=mail_note, mail_depth=mail_depth,
                         mail_rows=mail_rows, user_row=_turn_user_row,
                         own_rows=[r for r in (_turn_user_row, _wake_row) if r is not None])

    def _open_turn(turn: turn_runner.TurnInput, accepted: Optional[_Accepted],
                   claimed: List[dict], inflight: List[int]):
        """Open one turn of a chat with its gate held: pending inputs (claimed
        into `claimed`), history, the runner. Returns its `stream()`, or None
        when there is nothing to run."""
        from agentic import wake_queue

        conv = turn.conversation_id
        if turn.http:
            user_id = turn.user_id
            if db.get_conversation_owner(conv) is None:
                # Deleted while this turn waited: nothing runs, nothing is stored.
                _end_turn_reply(conv, accepted.user_row, None, "stopped")
                return _single_frame(f"data: {json.dumps({'type': 'done', 'stop_reason': 'conversation_deleted'})}\n\n")
            ticketed_wake = accepted.ticketed_wake
            wake_notices = accepted.wake_notices
            turn_message = accepted.turn_message
            mail_note = accepted.mail_note
            mail_depth = accepted.mail_depth
            mail_rows = accepted.mail_rows
            _turn_user_row = accepted.user_row
            if _turn_user_row is not None:
                db.open_http_input(conv, _turn_user_row)
        else:
            if _side_main_of(conv) is not None:
                raise HTTPException(status_code=400, detail=_SIDE_REFUSED)
            user_id = db.get_conversation_owner(conv)
            if user_id is None:
                raise ValueError(f"conversation {conv} has no owner")
            if not _has_pending_inputs(conv):
                # Nothing left to answer: settle nothing an earlier turn owes.
                return None
            _apply_turn_settings(turn, user_id)
            ticketed_wake, wake_notices = False, []
            turn_message, mail_note, mail_depth, mail_rows = "", "", 0, None
            _turn_user_row = None
        # A reply still owed by an earlier turn of this chat (its stream went
        # away and it never stored) is not this turn's to settle. Only a turn
        # that really starts settles it: a stale wake above starts none.
        _reply_owed.pop(turn.conversation_id, None)
        _abandon_detached_turn_reply(turn.conversation_id)
        # Inputs accepted for this chat and not yet answered ride this turn:
        # a background turn runs on them, a user turn carries them after the
        # user's message. A wake turn leaves them for their own turn, and a
        # slash command must reach the CLI bare.
        carried: List[dict] = []
        # This turn's own input rows. Inputs are stored when accepted, so a
        # row stored later (the previous turn's answer) may follow them; the
        # history readers below take the LAST row as the turn's own input.
        _own_ids = list(accepted.own_rows) if accepted is not None else []
        if turn.origin != "wake" and not (turn.http and (
                _is_slash_command(turn_message) or turn_message.lstrip().startswith("!"))):
            carried = db.claim_turn_inputs(conv, opening=True, http=turn.http)
            claimed.extend(carried)
            turn.claimed = True
            if carried:
                turn_input.changed(conv)
            _own_ids += [r["message_id"] for r in carried]
        if not turn.http:
            if not carried:
                return None
            origins = {r["origin"] for r in carried}
            turn.origin = origins.pop() if len(origins) == 1 else "background"
            turn_message = "\n\n".join(r["content"] for r in carried)
            _turn_user_row = next((r["message_id"] for r in carried if r["role"] == "user"), None)
            body = carried[0]["request"]
            if body:
                for key in ("language", "ui_language", "editor_code", "thinking_level", "images",
                            "videos", "files", "effort_level", "ultracode"):
                    if key in body:
                        setattr(turn, key, body[key])
                turn.user_id = user_id
                turn.message = turn_message
                _remember_turn_settings(turn)
                wake_queue.drop_mail_notices(conv)
                wake_queue.reset_chain(conv)
                _lift_stop(conv, [carried[0]["message_id"]])
                turn_message = _with_mentions(conv, user_id, turn_message)
                if body.get("browser_context"):
                    turn_message += "\n\n" + json.dumps(body["browser_context"], ensure_ascii=False)
            _begin_turn_reply(conv, _turn_user_row)
            carried = []

        command = _is_slash_command(turn_message) or turn_message.lstrip().startswith("!")
        # Background tasks a Stop or a session close ended: one line in front
        # of this turn's message tells the model; the chat shows it as a system row.
        # A slash command must reach the CLI bare: the notice stays pending for
        # the next ordinary message.
        try:
            if not command:
                from providers.claude_sdk_session import (peek_session as _peek_claude,
                                                          take_reset_notice as _take_reset_notice)
                _claude = _peek_claude(turn.conversation_id)
                _stop_notice = (_claude.take_stop_notice() if _claude is not None
                                else _take_reset_notice(turn.conversation_id))
                if _stop_notice:
                    db.add_message(turn.conversation_id, "system", _stop_notice)
                    turn_message = f"{_stop_notice}\n\n{turn_message}"
        except Exception:
            logger.exception("[bg-tasks] conv=%s stop notice not stored", turn.conversation_id)

        # A turn that fails before its stream starts still ends its record.
        try:
            if (not ticketed_wake and _turn_user_row is not None
                    and not command):
                team_rows = _claim_mail(conv, team_only=True)
                if team_rows:
                    mail_note = mailbox.stored_text(team_rows)
                    turn_message = f"{mail_note}\n\n{turn_message}"
            # Eğer varsa kod düzenleyicisinden gelen kodu ekle
            if turn.editor_code:
                combined_msg = f"{turn_message}\n\n```csharp\n{turn.editor_code}\n```"
            else:
                combined_msg = turn_message

            # The chat's own model, whatever any window shows (per-chat model).
            provider_type, model_name = chat_model.turn_model(db, user_id, turn.conversation_id)
            api_key = (db.get_api_key(user_id, provider_type) or "")
            workspace_path = db.get_last_workspace(user_id) or ""
            if subagents.is_child(turn.conversation_id):
                subagents.forget_released(turn.conversation_id)
                # A sub-agent works in the folder its parent had at start, not
                # in whatever project the user opened since.
                workspace_path = db.get_conversation_workspace(turn.conversation_id) or workspace_path

            # CLI'lar arası "kaldığı yerden devam": tam transcript (her iki rol). Yeni
            # provider'ın ilk turunda enjekte edilir (agent_runner switch'te session'ı resetler).
            memory = db.get_memory(turn.conversation_id)
            history_messages = visible_messages(conv)
            if isinstance(history_messages, list):
                # Inputs are stored when accepted, so this turn's own rows need
                # not be last, and rows of later turns (still pending, or of
                # HTTP turns still waiting) may already be there. History is
                # everything else, then one empty row in place of this turn's
                # input: both readers drop the LAST row as the current input.
                if mail_note:
                    _own_ids += [m.get("id") for m in history_messages
                                 if m.get("role") == "system" and m.get("content") == mail_note][-1:]
                _skip = (set(_own_ids) | set(db.pending_turn_input_ids(conv))
                         | _waiting_rows.get(conv, set()))
                inflight.extend(_own_ids)
                _waiting_rows.setdefault(conv, set()).update(_own_ids)
                history_messages = ([m for m in history_messages if m.get("id") not in _skip]
                                    + [{"id": None, "role": "user", "content": ""}])
            context_summary = _build_handoff_context(
                memory, history_messages,
                history_header=mailbox.MAIL_WAKE_HISTORY_HEADER if ticketed_wake and mail_note else None)

            # Kaldığın yerden devam: CLI kendi tam transcript'ini diskte tutuyor, biz
            # yalnız kimliği saklıyoruz. Workspace değişmişse `None` döner (yanlış
            # projenin geçmişini açmamak için) → eski transcript enjeksiyonuna düşülür.
            _oturum_anahtari = _oturum_saglayici_anahtari(provider_type, model_name)
            _resume_id = db.get_cli_session(turn.conversation_id, _oturum_anahtari, workspace_path)
            _turn_agent = _message_agent(provider_type, model_name)
            reply_entry = (_owe_reply(turn.conversation_id, mail_rows, user_id, _turn_agent)
                           if mail_note and mail_rows else None)

            runner = AgentRunner(
                provider_type=provider_type,
                api_key=api_key,
                model_name=model_name,
                workspace_path=workspace_path,
                language=turn.language,
                context=context_summary,
                thinking_level=turn.thinking_level,
                conversation_id=turn.conversation_id,
                images=turn.images,
                videos=turn.videos,
                files=turn.files,
                # The global mode decides; `request.generation_mode` is still
                # accepted for old clients but no longer trusted for approval.
                generation_mode=approval_mode.current_mode(),
                effort_level=turn.effort_level,
                ultracode=turn.ultracode,
                resume_id=_resume_id,
                mail_depth=mail_depth,
                team_depth=max((r.get("remote_depth") or 0 for r in mail_rows or ()), default=0),
                task_wake=bool(ticketed_wake and not mail_rows),
                api_history=api_compaction.history_turns(history_messages),
                api_memory=memory if isinstance(memory, str) else "",
            )
            _conv = turn.conversation_id

            def _store_compaction(summary: str, through_id) -> None:
                # Auto-compaction of an API turn: the same storage as the button.
                if through_id is None:
                    db.save_memory(_conv, summary)
                else:
                    db.compact_conversation(_conv, summary, through_id=through_id,
                                            **_inflight_keep(_conv))
            runner.compaction_store = _store_compaction
        except Exception:
            _end_turn_reply(turn.conversation_id, _turn_user_row, None, "error")
            raise

        async def stream():
            _msg = "\n\n".join([combined_msg] + [r["content"] for r in carried])
            entry = _TurnRecord()
            turn_reply = _TurnReply()
            # Only a `done` that says `complete`, with no `error`, forwards an
            # owed reply: a stopped or failed turn's text is not an answer.
            ended_normally = False
            reply_settled = False
            last_usage: dict | None = None
            # Was a terminal event (`done`/`error`) already sent to the client?
            # The turn contract is exactly one, and everything after the stream
            # loop — persisting the turn, computing the gauge — can still raise.
            # Before this flag, a failing `db.add_message` was caught below and
            # turned into a second terminal AFTER a successful `done`, telling
            # the UI both that the turn completed and that it failed
            # (audit, 30 Aug 2026).
            terminal_gitti = False
            # This turn's turn_replies record: its outcome, and whether it ended.
            _tr_status: Optional[str] = None
            _tr_ended = False
            reply_rows = [_turn_user_row] if _turn_user_row is not None else []

            def record_injection(data):
                _save_injected_split(conv, entry.split(), data.get("text") or "",
                                     model=model_name, provider=_turn_agent,
                                     row_ids=data.get("row_ids"), reply_rows=reply_rows)

            def finish_replies(row, status):
                for mid in reply_rows:
                    _end_turn_reply(conv, mid, row, status)

            _bg_error_stored = False
            # The body ran to its end (normally or into `except`), as opposed
            # to its stream being closed under it.
            _body_done = False
            # Every provider path runs through `runner.run` below, so this one
            # tap feeds the turn-event ring for all of them.
            tap = turn_events.TurnTap(turn.conversation_id, _turn_agent, model_name,
                                      "wake" if ticketed_wake else ("user" if turn.http else turn.origin),
                                      turn_id=accepted.turn_id if accepted else
                                      ((claimed[0].get("request") or {}).get("turn_id") if claimed else None))
            stop_reason = None
            runner_events = None
            api = _turn_agent.startswith("api-")
            check_commit = None
            try:
                check_commit = await subagents.watch_commits(
                    conv, workspace_path, can_continue=_turn_agent == "claude")
                tap.start()
                if api:
                    _api_turns[conv] = None
                # Labels the answer being streamed with the agent that runs it,
                # not with whatever the selector shows later.
                yield f"data: {json.dumps({'type': 'turn_meta', 'turn_id': tap.turn_id, 'provider': _turn_agent, 'model': model_name})}\n\n"
                if mail_note:
                    # The client drew its own text for this row; this is the
                    # stored one, so the screen shows what the chat really got.
                    yield f"data: {json.dumps({'type': 'wake_message', 'content': mail_note})}\n\n"
                runner_events = runner.run(_msg)
                if api:
                    runner_events = _interruptible_api(conv, runner_events)
                else:
                    runner_events = turn_input.with_boundaries(
                        conv, runner_events, mcp=_turn_agent != "claude", on_close=record_injection)
                async for event in runner_events:
                    if event.type in ("done", "error") and tap.stop_requested():
                        if event.type == "error":
                            event = AgentEvent("done", {"iterations": 1})
                        event.data.update(stop_reason="cancelled", max_reached=True)
                    if event.type == "user_injected":
                        # A message sent into this turn reached the agent:
                        # the text so far, then that message, then the rest.
                        try:
                            record_injection(event.data)
                        except Exception:
                            logger.exception("[chat-stream] injected message not stored")
                    entry.add(event)
                    turn_reply.add(event)
                    # The stream can finish before storage. Publish the ring
                    # terminal only once the final row is available to readers.
                    if event.type == "done":
                        stop_reason = (event.data or {}).get("stop_reason") or "complete"
                    elif event.type != "error":
                        tap.feed(event)
                    if event.type == "done" and (event.data or {}).get("stop_reason") == "wake_deferred":
                        # The session was busy: no turn ran and nothing reset it.
                        if not wake_queue.requeue_deferred(turn.conversation_id, wake_notices):
                            logger.info("[wake] conv=%s deferred twice -> notices dropped",
                                        turn.conversation_id)
                    elif ticketed_wake and event.type != "status":
                        wake_queue.wake_ran(turn.conversation_id)
                    if event.type == "done":
                        ended_normally = stop_reason == "complete"
                        _tr_status = "done" if ended_normally else "stopped"
                    elif event.type == "error":
                        ended_normally = False
                        _tr_status = "error"
                    # Turun gerçek token'ları yalnız akışta geçiyor, DB'ye
                    # yazılmıyor: sondaki context_usage'a iliştirmezsek gösterge
                    # elimizdeki tek ÖLÇÜLMÜŞ sayıyı hiç görmüyor.
                    if event.type == "turn_usage":
                        last_usage = event.data or None
                    if event.type == "tool_result" and _turn_agent != "claude":
                        reading = _live_context_reading(conv, chat_model.cli_family(provider_type, model_name),
                                                        provider_type, model_name)
                        if reading:
                            turn_input.context_changed(conv, reading)
                    # Tur biterken CLI'ın oturum kimliğini SAKLA — bir sonraki
                    # açılışta transcript'i yeniden enjekte etmek yerine resume
                    # edebilmenin tek koşulu bu.
                    if event.type == "done":
                        _sid = event.resume_id
                        if _sid:
                            db.save_cli_session(turn.conversation_id, _oturum_anahtari,
                                                _sid, workspace_path)
                        elif command and _resume_id and context_summary:
                            # A previous id must not bypass a pending handoff.
                            db.clear_cli_session(conv, _oturum_anahtari)
                    if event.type in ("done", "error"):
                        terminal_gitti = True
                    yield event.to_sse()

                # Akış bitince final sonucu DB'ye kaydet. KENDİ try'ı var: bu
                # noktada terminal olay çoktan gitti, yani buradan çıkan bir
                # istisna dıştaki `except`e düşerse ikinci bir terminal üretir.
                # Kayıt başarısızlığı kullanıcıdan da GİZLENMEZ — cevabı ekranda
                # duruyor ama kaydedilmedi, bunu bilmesi gerek; `warning`
                # terminal olmayan bir olay, o yüzden sözleşmeyi bozmuyor.
                # The runner replaced the Claude session mid-turn and that
                # killed background tasks; its message to the model said so.
                # A settings change that waits for background tasks (audit AD-2):
                # the user gets the same kind of row, once per reason set.
                for _notice in (getattr(runner, "session_reset_notice", ""),
                                getattr(runner, "session_defer_notice", "")):
                    if _notice:
                        try:
                            db.add_message(turn.conversation_id, "system", _notice)
                        except Exception:
                            logger.exception("[bg-tasks] conv=%s notice not stored",
                                             turn.conversation_id)
                full_response = entry.value()
                _tr_row: Optional[int] = None
                if full_response:
                    try:
                        _tr_row = db.add_message(turn.conversation_id, "assistant", full_response,
                                                 provider=_turn_agent, model=model_name)
                        if ended_normally and not ticketed_wake:
                            db.record_activity("turn_done", turn.conversation_id,
                                               provider=_turn_agent, model=model_name)

                        # İlk mesajsa başlığı otomatik değiştir
                        # Not from a note: its framed text is no title. Not
                        # over a name the user gave the empty chat either.
                        if len(history_messages) <= 1 and not mail_note:
                            _title_src = turn.message if turn.http else turn_message
                            auto_title = _title_src[:40].strip()
                            if len(_title_src) > 40:
                                auto_title += "..."
                            db.set_auto_title(turn.conversation_id, auto_title)
                        chat_titles.after_reply(db, turn.conversation_id,
                                                provider_type, model_name, api_key,
                                                language=turn.ui_language)
                    except Exception:
                        logger.exception("Asistan turu DB'ye yazılamadı")
                        if not turn.http:
                            # No one saw this answer: the turn did not succeed.
                            _tr_status = "error"
                        _w = {"type": "warning", "code": "turn_not_saved",
                              "message": "Bu yanıt sohbet geçmişine kaydedilemedi; "
                                         "pencereyi kapatırsan kaybolur.",
                              "detail": "aşama: kayıt"}
                        yield f"data: {json.dumps(_w)}\n\n"

                _tr_ended = True
                finish_replies(_tr_row, _tr_status or "error")
                if not turn.http and _tr_status in (None, "error"):
                    _bg_error_stored = True
                    _store_background_error(turn)

                if _tr_status == "error" or (full_response and _tr_row is None):
                    tap.end("error", final_message_id=_tr_row)
                elif stop_reason:
                    tap.end("stopped" if stop_reason == "cancelled" else "done",
                            stop_reason=stop_reason, final_message_id=_tr_row)
                else:
                    tap.end("stopped", final_message_id=_tr_row)

                if reply_entry is not None:
                    reply_settled = True
                    try:
                        _settle_owed_reply(turn.conversation_id, reply_entry,
                                           turn_reply.value() if full_response else "",
                                           ended_normally)
                    except Exception:
                        logger.exception("[mailbox] conv=%s reply not forwarded",
                                         turn.conversation_id)

                # Context usage hesapla ve frontend'e ilet
                _usage = _context_usage_payload(db, turn.conversation_id, last_usage,
                                                _live_context_reading(turn.conversation_id, chat_model.cli_family(provider_type, model_name),
                                                                      provider_type, model_name))
                yield f"data: {json.dumps(_usage)}\n\n"
                _body_done = True

            except Exception:
                _body_done = True
                # Ham istisna metni artık istemciye GİTMİYOR: içinde iç yol adları
                # ve kütüphane detayları taşıyabiliyor. Tanı için tam traceback
                # log'a yazılır, istemci sabit/anlaşılır bir mesaj görür.
                logger.exception("Streaming hatası")
                tap.end("error")
                if not turn.http and not _bg_error_stored:
                    _store_background_error(turn)
                if not _tr_ended:
                    _tr_ended = True
                    finish_replies(None, "error")
                # json.dumps şart: elle kurulan JSON'da hata metnindeki bir tırnak
                # ya da satır sonu SSE event framing'ini bozuyor ve istemci akışın
                # geri kalanını kaybediyordu (3 satır yukarıdaki kalıpla aynı).
                #
                # Terminal olay zaten gittiyse İKİNCİSİ GÖNDERİLMEZ: tur bir kez
                # biter. Bu daldaki sessizlik bilgi kaybı değil — buraya ancak
                # akıştan SONRAKİ bir adım patlarsa düşülür ve o adımların kendi
                # bildirimi var (yukarıdaki `turn_not_saved`).
                if not terminal_gitti:
                    error_data = {
                        "type": "error",
                        "message": "Yanıt akışı sırasında bir hata oluştu. Ayrıntı sunucu loglarında.",
                    }
                    yield f"data: {json.dumps(error_data)}\n\n"
                # Gösterge hata turunda da güncellenmeli: kullanıcı mesajı DB'ye
                # zaten yazıldı, yani bağlam BÜYÜDÜ. Yalnız başarılı turda
                # göndermek, doluluğa en çok yaklaşıldığı anda göstergeyi
                # dondurur — sigortanın en çok gerektiği an tam olarak orası.
                try:
                    _usage = _context_usage_payload(db, turn.conversation_id, last_usage,
                                                    _live_context_reading(turn.conversation_id, chat_model.cli_family(provider_type, model_name),
                                                                      provider_type, model_name))
                    yield f"data: {json.dumps(_usage)}\n\n"
                except Exception:
                    logger.exception("Context usage hesaplanamadı (hata yolu)")
            finally:
                # The client may close the stream before the API cut reaches
                # its terminal event. Keep the same partial answer in that case.
                partial = None
                if api and not _tr_ended and entry.value():
                    try:
                        partial = db.add_message(conv, "assistant", entry.value(),
                                                 provider=_turn_agent, model=model_name)
                    except Exception:
                        logger.exception("Could not store partial API answer for chat %s", conv)
                tap.end("stopped", final_message_id=partial)
                # A closed window's Claude turn runs on in its SDK session:
                # the chat's gate waits for it (turn_runner.end_detached).
                turn.detached = (not _body_done and not terminal_gitti
                                 and _turn_agent == "claude")
                # A failed turn owes nothing. A Claude turn whose stream went
                # away keeps running in its session and stores (and forwards)
                # through `_save_detached_claude_turn`; any other provider's
                # turn ends with its stream, so its entry goes now.
                if reply_entry is not None and not reply_settled and (
                        terminal_gitti or _turn_agent != "claude"):
                    _drop_owed_reply(turn.conversation_id, reply_entry)
                # The same split for this turn's record: a detached Claude turn
                # ends when `_save_detached_claude_turn` stores its reply.
                _api_turns.pop(conv, None)
                if turn.detached:
                    _turn_reply_detached[conv] = reply_rows
                try:
                    if runner_events is not None:
                        await runner_events.aclose()
                finally:
                    if turn.detached:
                        # The reader can finish and queue its terminal just as
                        # the client leaves. No later detached callback is due.
                        from providers.claude_sdk_session import peek_session
                        if getattr(peek_session(conv), "_turn_active", None) is False:
                            turn.detached = False
                            _finish_detached(conv)
                    elif not _tr_ended:
                        finish_replies(partial, "stopped")
                if not turn.detached:
                    turn_input.cleanup(conv)
                if check_commit and not turn.detached:
                    await check_commit()

        return stream


    def _answering_device() -> str:
        """Who sends this answer: the paired device when the web remote's
        dispatcher runs the request (remote/ui_dispatch.py), else the desktop."""
        from remote import ui_dispatch
        return ui_dispatch.REMOTE_DEVICE.get() or "desktop"

    def _desktop_answer(gate_id: str, decision: str, choice: Any = None,
                        device: str = "desktop") -> Optional[dict]:
        """The answer through the shared first-answer-wins gate, recorded as
        `device`; None for a gate with no registered card (then the old direct
        path). A paired device's answer also closes the desktop's copy."""
        card = _cards.get(gate_id)
        if card is None:
            return None
        if device == "desktop":
            res = _cards.answer_card(gate_id, decision, choice, device="desktop")
        else:
            from remote import rpc
            res = rpc.answer_card_as(device, card, decision, choice)
        return None if res.get("status") == "not_found" else res

    def _answered_elsewhere(res: dict, decision: str, device: str = "desktop") -> bool:
        """A later answer that lost. The same device repeating its own answer
        is not one: the renderer may resend after an uncertain delivery, and
        that keeps getting the reply it always got."""
        return res.get("status") == "already_answered" and not (
            res.get("by") == device and res.get("decision") == decision)

    def _won_elsewhere(gate_id: str, device: str = "desktop") -> Optional[dict]:
        """`already_answered` when another device closed this card. Needed
        where the live gate dicts no longer know it: once the winner's waiter
        releases its gate, a late answer would read the other device's
        decision as a missing or expired gate. A close by the answering device
        itself or by the system (timeout, Stop) keeps the reply the renderer knows."""
        card = _cards.get(gate_id)
        if card is not None and not card.open and card.by not in (device, _cards.SYSTEM):
            return _cards.already_answered(card)
        return None

    @router.get("/conversations/{conv_id}/turn-events")
    async def get_turn_events(conv_id: int, since: int = Query(0, ge=0),
                              x_session_token: str = Header(alias="X-Session-Token")):
        """The chat's turn events after `since` (docs/remote-control.md)."""
        require_conversation_owner(db, x_session_token, conv_id)
        return turn_events.since(conv_id, since)

    @router.post("/command-approval/{gate_id}")
    async def command_approval(gate_id: str, body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """
        Frontend'in tehlikeli komut onayını bildirdiği endpoint.
        AgentRunner, _APPROVAL_GATES[gate_id] event'ini beklemektedir.
        """
        _check_token(x_session_token)
        # `bool()` DEĞİL kimlik karşılaştırması: ölçüldü (31 Tem 2026),
        # `bool("false")`, `bool("no")` ve `bool([0])` hepsi True dönüyor,
        # yani bozuk bir onay yükü olumlu karar olarak saklanıyordu.
        # Kapının sözleşmesi "bozuk yanıt = RED" diyor; doğruluk (truthiness)
        # o sözleşmeyi sessizce tersine çeviriyordu.
        approved = body.get("approved") is True
        device = _answering_device()
        if gate_id in _APPROVAL_GATES:
            decision = "approve" if approved else "reject"
            res = _desktop_answer(gate_id, decision, device=device)
            if res is None:
                _APPROVAL_RESULTS[gate_id] = approved
                _APPROVAL_GATES[gate_id].set()
            elif _answered_elsewhere(res, decision, device):
                return res
            return {"status": "ok", "approved": approved}
        return _won_elsewhere(gate_id, device) or {"status": "gate_not_found"}

    @router.post("/question-answer/{gate_id}")
    async def question_answer(gate_id: str, body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """
        Frontend'in AskUserQuestion (A/B/C) seçimini bildirdiği endpoint.
        body: {"answers": {"<soru metni>": "<seçilen label>"}}
        ClaudeSDKSession.can_use_tool, _QUESTION_GATES[gate_id]'i beklemektedir.
        """
        _check_token(x_session_token)
        answers = body.get("answers")
        if not isinstance(answers, dict):
            return {"status": "invalid", "error": "answers (dict) gerekli."}
        device = _answering_device()
        if gate_id in _QUESTION_GATES:
            res = _desktop_answer(gate_id, "answer", answers, device=device)
            if res is None:
                _QUESTION_RESULTS[gate_id] = answers
                _QUESTION_GATES[gate_id].set()
            elif _answered_elsewhere(res, "answer", device):
                return res
            return {"status": "ok"}
        return _won_elsewhere(gate_id, device) or {"status": "gate_not_found"}

    @router.post("/chat-stop/{conversation_id}")
    async def chat_stop(conversation_id: int, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """
        Frontend 'Durdur' butonu: aktif SDK veya ephemeral CLI turunu iptal eder.
        OpenCode/Cursor/Copilot/Kimi/Antigravity'de alt process'i öldürür ve yarım
        resume durumunu temizler; sonraki mesaj temiz bağlamla devam eder.
        """
        _check_token(x_session_token)
        return await stop_chat(conversation_id)

    def _is_ordinary_chat(conversation_id: int) -> bool | None:
        """True for a chat with a row that is not a side chat; None when the lookup fails."""
        try:
            return (db.get_conversation_owner(conversation_id) is not None
                    and _side_main_of(conversation_id) is None)
        except Exception:
            return None

    def _release_chat_gates(conv_id: int) -> None:
        """Reject what the chat's stream still asks the user."""
        for gate_id in [g for g in (*_APPROVAL_GATES, *_QUESTION_GATES) if _GATE_OWNERS.get(g) == conv_id]:
            _release_gate(gate_id, wake=True)

    # A deadline exists only while the runner owns the task. Between SSE
    # frames a cut removes the entry so the next read closes the runner.
    _api_turns = {}

    async def _interruptible_api(cid, events):
        try:
            while cid in _api_turns:
                async with asyncio.timeout(None) as deadline:
                    _api_turns[cid] = deadline
                    event = await anext(events, None)
                if event is None:
                    return
                if event.type in ("done", "error"):
                    _api_turns.pop(cid, None)
                    yield event
                    return
                if cid in _api_turns:
                    _api_turns[cid] = None
                yield event
        except TimeoutError:
            if not deadline.expired():
                raise
        finally:
            _api_turns.pop(cid, None)
            await events.aclose()
        yield AgentEvent("done", {"iterations": 1, "stop_reason": "cancelled", "max_reached": True})

    async def _cut_turn(conversation_id: int) -> bool:
        """End the chat's running provider turn, nothing else."""
        from providers.claude_sdk_session import _SESSIONS as _CLAUDE_SESSIONS
        from providers.codex_session import _SESSIONS as _CODEX_SESSIONS
        from providers.oneshot_cli import _SESSIONS as _ONESHOT_SESSIONS, close_conversation_sessions
        from providers.agy_session import (
            _SESSIONS as _AGY_SESSIONS,
            close_session as close_agy_session,
        )
        if conversation_id in _api_turns:
            deadline = _api_turns.pop(conversation_id)
            if deadline is not None:
                deadline.reschedule(0)
            return True
        stopped = False
        sess = _CLAUDE_SESSIONS.get(conversation_id)
        codex = _CODEX_SESSIONS.get(conversation_id)
        if codex and (not sess or codex.turn_live):
            sess = codex
        if sess is not None:
            # An idle session has no turn to mark, but may still hold open gates.
            if getattr(sess, "turn_live", False) if sess is codex else getattr(sess, "_turn_active", True):
                turn_events.note_stop(conversation_id)
            await sess.cancel_turn()
            stopped = True
        if any(cid == conversation_id for _, cid in _ONESHOT_SESSIONS):
            # Before the await: closing ends the turn, and the next one may
            # start before it returns and would inherit a later mark.
            turn_events.note_stop(conversation_id)
            await close_conversation_sessions(conversation_id)
            stopped = True
        if conversation_id in _AGY_SESSIONS:
            turn_events.note_stop(conversation_id)
            await close_agy_session(conversation_id)
            stopped = True
        return stopped

    async def stop_chat(conversation_id: int) -> dict:
        """The desktop Stop, shared with the phone's `stop` (remote bridge)."""
        _mark_stop(conversation_id)
        scene_ownership.release_play(conversation_id)
        # Sub-agent results queued for this chat must not start a turn after
        # a Stop: they wait for the user's next message.
        try:
            subagents.pause_results(conversation_id)
        except Exception:
            logger.exception("[subagents] conv=%s queued results not held", conversation_id)
        # A side chat, a deleted chat or an id that never existed gets no user message to lift a halt,
        # and one stale id would halt every unowned computer-use batch; only an ordinary chat is halted.
        # A failed lookup is unknown: the halt fails closed (added, a user message lifts it) and the card rule
        # below keeps its old fallback.
        ordinary = _is_ordinary_chat(conversation_id)
        if ordinary is None:
            logger.warning("[chat-stop] chat lookup failed for %s", conversation_id)
        if ordinary is not False:
            _computer_halted.add(conversation_id)
        _stop_browser_for_chat(conversation_id)
        # A stopped mail wake turn's text is not its answer: nothing is forwarded.
        _owed = _reply_owed.get(conversation_id)
        if _owed is not None:
            _owed["stopped"] = True
        try:
            stopped = await _cut_turn(conversation_id)
            # A side chat's cards are refused before they exist, so its Stop
            # has none to deny; the Stop-style denial of UNOWNED cards would
            # hit the main chat's. A chat with no row (a swept side chat, a
            # deleted one) had its own cards purged already: its Stop must
            # not reach anyone's unowned cards either (Codex sideaudit).
            # Unknown keeps the Stop rule that held before side chats, or an ordinary chat's own pending card outlives its Stop.
            if ordinary is not False and _abort_pending_mcp_approvals(conversation_id):
                stopped = True
            # A main agent's Stop stops the sub-agents it started.
            if await subagents.stop_children(conversation_id):
                stopped = True
            return {"status": "ok" if stopped else "no_session"}
        except Exception as e:
            logger.warning(f"[chat-stop] iptal hatası: {e}")
            return {"status": "error", "error": str(e)}

    router.stop_chat = stop_chat

    async def _stop_subagent_chat(child_id: int) -> None:
        """Stop a sub-agent chat: its provider turn and cards as a Stop does,
        the in-stream gates it waits on (a rejection), and its background turn."""
        await stop_chat(child_id)
        _release_chat_gates(child_id)
        turn_runner.cancel_background_turns(child_id)

    def _resume_subagent_chat(child_id: int) -> None:
        # The main agent continues it: the Stop's computer-use halt is lifted,
        # as a user message lifts it in an ordinary chat.
        _computer_halted.discard(child_id)

    async def _release_subagent_chat(child_id: int, idle_s: float = 0.0) -> subagents.ReleaseAttempt:
        """Release an idle sub-agent's live CLI sessions without touching
        shell jobs, wake_queue, or stored CLI session ids."""
        from agentic.approval_policy import conversation_turn_in_flight
        from providers import manager

        def blocked() -> bool:
            row = db.get_subagent_by_child(child_id)
            return (row is None or row["status"] == subagents.RUNNING
                    or turn_runner.busy(child_id) or conversation_turn_in_flight(child_id)
                    or bool(_waiting_rows.get(child_id)) or db.count_turn_inputs(child_id) > 0
                    or _pending_gate(child_id) is not None)

        if blocked():
            return False
        return await manager.release_idle_session(child_id, idle_s, blocked)

    subagents.configure(db, stop_child=_stop_subagent_chat, resume_child=_resume_subagent_chat,
                        release_child=_release_subagent_chat,
                        read_context=lambda row: _helper_context_reading(db, row))

    async def list_slash_commands(provider: str = "claude") -> dict:
        """Chat'te '/' autocomplete + Skills galerisi için komut/skill kataloğu.
        Provider'a göre kaynak değişir (sıfır-inference warmup, mesaj gerektirmez):
          • claude → Claude Code slash komutları + skill'ler (get_server_info)
          • codex  → Codex app-server skills/list (defaultPrompt ile çağrılır)
          • agy    → headless --print modunda slash komutu YOK → boş
        Dönen meta öğeleri: {name, description, argumentHint?, insert?, displayName?}.
        Shared by `GET /slash-commands` and the phone's `list_slash_commands`
        (remote bridge); the token gate is the caller's."""
        try:
            ws = None
            try:
                ws = db.get_last_workspace(1)
            except Exception:
                ws = None

            if provider == "codex":
                from providers.codex_session import get_codex_skills_meta, fetch_codex_skills
                meta = get_codex_skills_meta()
                if not meta:
                    meta = await fetch_codex_skills(ws)
                names = [m["name"] for m in meta]
                # /usage Codex'te de çalışıyor (app-server rateLimits kartı) → "/" menüsünde
                # görünsün. /context şimdilik yalnız Claude (Codex'te context-token metni yok).
                return {"commands": ["usage"], "skills": names, "meta": meta}

            if provider == "agy":
                # agy --print (headless): slash komutları yalnızca interaktif TUI'de, listelenemez
                return {"commands": [], "skills": [], "meta": []}

            # claude (varsayılan)
            from providers.claude_sdk_session import (
                get_slash_commands, get_skills, get_commands_meta, warmup_slash_commands,
            )
            cmds = get_slash_commands()
            if not cmds:
                cmds = await warmup_slash_commands(ws)
            # meta: [{name, description, argumentHint}] — Skills galerisi açıklamalı katalog için
            return {"commands": cmds, "skills": get_skills(), "meta": get_commands_meta()}
        except Exception as e:
            logger.warning(f"[slash-commands] {e}")
            return {"commands": [], "skills": [], "meta": []}

    router.list_slash_commands = list_slash_commands

    @router.get("/slash-commands")
    async def slash_commands(
        provider: str = "claude",
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        # Kimliksizken CLI keşfi yapıyordu (hangi sağlayıcılar kurulu,
        # hangi komutları var). Kapı işten ÖNCE — sıra önemli, sonrasına
        # konan bir kontrol kontrol değildir.
        _check_token(x_session_token)
        return await list_slash_commands(provider)

    # ── MCP Approval Endpoints ────────────────────────────────────────────────
    # MCP server (ayrı process) → bu endpoint'e POST atar → kayıt _mcp_pending'e
    # girer → frontend /mcp-pending'i 1 sn'de bir YOKLAYARAK alır (SSE DEĞİL;
    # eski yorum öyle diyordu ve yanlıştı) → kullanıcı karar verir →
    # /mcp-approval-respond/{gate_id} → köprü /mcp-approval-result ile öğrenir.

    def _verified_mcp_owner(claimed: Any, token: str, lookup_failed: Optional[list] = None,
                            allow_unprompted: bool = True,
                            allow_background_task: bool = False) -> tuple:
        """(owner, "") when the claimed chat can be trusted, else (_UNKNOWN_OWNER, why).

        The claim arrives from another process, and a card shown in the wrong
        chat is worse than an unowned one (Stop in that chat would deny it, in
        this chat it would never show). So the chat must exist, be the local
        user's, and have a turn in flight now: a card only comes out of a
        running turn, and a claim naming an idle chat is stale or wrong.
        A caller that must tell a failed lookup from a missing chat passes a list
        and finds it non-empty after the call. A caller that needs the turn's
        mail depth passes allow_unprompted=False: the CLI's own continuation
        turn has no registry entry, so its depth would read as 0.
        Only the computer-use card and a Unity MCP tool's card pass
        allow_background_task=True: there a live background task of the chat's
        Claude session also vouches. Every other gate (browser, connectors,
        batch-step, mail, unityai bridge tools) keeps the turn rule.
        allow_background_task has no effect when allow_unprompted is False.
        """
        if claimed is None:
            return _UNKNOWN_OWNER, "no conversation_id in the body"
        if type(claimed) is not int or claimed <= 0:
            return _UNKNOWN_OWNER, f"conversation_id {claimed!r} is not a positive int"
        try:
            owner = db.get_conversation_owner(claimed)
        except Exception as exc:
            if lookup_failed is not None:
                lookup_failed.append(exc)
            return _UNKNOWN_OWNER, f"conversation {claimed} lookup failed ({type(exc).__name__})"
        local_user, _ = get_current_user(db, token)
        if type(owner) is not int or owner != local_user:
            return _UNKNOWN_OWNER, f"conversation {claimed} does not exist or is not the local user's"
        from agentic.approval_policy import conversation_turn_in_flight
        if conversation_turn_in_flight(claimed):
            return claimed, ""
        if allow_unprompted:
            # The CLI's own continuation turn never enters AgentRunner.run, so the
            # registry above does not know it; the session does. Neither does it
            # know a background task the chat's CLI keeps running after the turn
            # ended (measured 15 Dec 2026: every computer call of such a task
            # opened a new unknown-source card and no approval stuck).
            try:
                from providers.claude_sdk_session import peek_session
                sess = peek_session(claimed)
                if sess is not None and (
                        sess.trusted_unprompted_turn is True
                        or (allow_background_task and sess.trusted_background_task is True)):
                    return claimed, ""
            except Exception:
                pass
        return _UNKNOWN_OWNER, f"conversation {claimed} has no turn in flight"

    def _names_missing_chat(claimed: Any, fail_closed: bool = False) -> bool:
        if type(claimed) is not int or claimed <= 0:
            return False
        try:
            return db.get_conversation_owner(claimed) is None
        except Exception:
            # A failed lookup proves nothing; the card stays unowned instead. A browser step about to
            # run cannot take that chance and counts the chat as gone.
            return fail_closed

    def _side_chat_claim_refusal(claimed: Any) -> Optional[str]:
        """Refusal text when the claimed chat is (or may be) a side chat, else None."""
        if type(claimed) is not int or claimed <= 0:
            return None
        try:
            side_of = _side_main_of(claimed)
        except Exception as exc:
            # Cannot tell whether the write comes from a read-only chat.
            logger.warning("[mcp-approval] side lookup for %s failed (%s): refused",
                           claimed, type(exc).__name__)
            return "Sohbet türü doğrulanamadı; yazma reddedildi."
        if side_of is not None:
            return "Yan sohbet salt okunur; yazma reddedildi."
        return None

    def _mcp_action(tool: Any, params: Any, workspace_path: Any) -> dict:
        """The action_risk view of a bridge request (tool + params).

        The unityai bridges send write_file / delete_file / bash; everything
        else comes from the Unity MCP server under its bare tool name, and an
        unknown name is critical there (unity_unknown_tool).
        """
        params = params if isinstance(params, dict) else {}
        workspace = workspace_path if isinstance(workspace_path, str) else ""
        if tool == "write_file":
            return {"kind": "file_write", "paths": [params.get("path")], "workspace": workspace}
        if tool == "delete_file":
            return {"kind": "file_delete", "paths": [params.get("path")], "workspace": workspace}
        if tool == "bash":
            # The bridge runs the command with cwd = its workspace.
            return {"kind": "shell", "command": params.get("command"),
                    "cwd": workspace, "workspace": workspace}
        return {"kind": "unity", "tool": tool, "args": params}

    def _is_unity_mcp_tool(tool: Any) -> bool:
        """A tool the Unity MCP ledger knows by name. The unityai bridge tools
        (bash, write_file, delete_file), unknown names, a missing or incomplete
        ledger and any ledger error answer False."""
        if not isinstance(tool, str) or not tool:
            return False
        try:
            bare = unity_tool_policy.strip_prefix(tool) or tool
            # Asked of the ledger itself: unity_action_risk answers "critical"
            # on a ledger error, which would pass here as a known tool.
            ledger = unity_tool_policy._load()
            if ledger is None or not hasattr(ledger, "is_critical"):
                return False
            return isinstance(ledger.tool_entry(bare), dict)
        except Exception:
            return False

    def _mcp_summary(tool: Any, params: Any) -> Any:
        p = params if isinstance(params, dict) else {}
        if tool == "bash":
            return p.get("command")
        if tool in ("write_file", "delete_file"):
            return p.get("path")
        return params

    @router.post("/mcp-project-check")
    async def mcp_project_check(body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """Whether the Unity editor an MCP call targets is the project Gamachine has open."""
        _check_token(x_session_token)
        conversation_id = body.get("conversation_id")
        project_path = body.get("project_path")
        user_id = None
        if type(conversation_id) is int and conversation_id > 0:
            try:
                user_id = db.get_conversation_owner(conversation_id)
            except Exception:
                user_id = None
        if user_id is None:
            return {"ok": False, "detail": "Bu sohbet bulunamadı; Unity'ye istek gönderilmedi."}
        tool = body.get("tool")
        tool = tool if isinstance(tool, str) else ""
        if (tool not in scene_ownership.EDITORLESS_TOOLS
                and db.get_agent_of(conversation_id) is not None and db.lane_operation(conversation_id)):
            return {"ok": False, "detail": "Editorless helper: use compile_check in the lane."}
        workspace = scope_workspace(db, conversation_id, user_id, tool)
        detail = await asyncio.to_thread(
            unity_project_presence.project_scope_detail, workspace or "",
            project_path if isinstance(project_path, str) else "")
        if detail is not None or not tool:
            return {"ok": detail is None, "detail": detail}
        if db.get_conversation_owner(conversation_id) != user_id:
            return {"ok": False, "detail": "This chat was deleted. No Unity command was sent."}
        args = body.get("args")
        if not isinstance(args, dict):
            args = {key: body.get(key) for key in ("action", "target", "scene", "mode") if key in body}
        ticket = body.get("operation_id")
        receipts = body.get("receipts")
        detail, receipt_expected = scene_ownership.admit(
            db, project_path, conversation_id, tool, args,
            ticket=ticket if isinstance(ticket, str) else None,
            playing=body.get("playing"), receipts=receipts if isinstance(receipts, dict) else None,
        )
        return {"ok": detail is None, "detail": detail, "receipt_expected": receipt_expected,
                "receipts_applied": True}

    @router.post("/mcp-chat-workspace")
    async def mcp_chat_workspace(body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """The workspace folder of a chat, so the MCP server can pick its Unity editor."""
        _check_token(x_session_token)
        conversation_id = body.get("conversation_id")
        user_id = None
        if type(conversation_id) is int and conversation_id > 0:
            try:
                user_id = db.get_conversation_owner(conversation_id)
            except Exception:
                user_id = None
        if user_id is None:
            return {"workspace": None}
        tool = body.get("tool")
        return {"workspace": scope_workspace(db, conversation_id, user_id,
                                             tool if isinstance(tool, str) else None) or None}

    @router.post("/mcp-approval-request")
    async def mcp_approval_request(body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """MCP server'dan gelen onay isteğini saklar. Frontend /mcp-pending ile yoklar."""
        _check_token(x_session_token)
        gate_id = body.get("gate_id")
        if not gate_id:
            raise HTTPException(status_code=400, detail="gate_id gerekli")
        # Only _browser_card makes browser- gates, and a taken id is never overwritten: a replaced
        # entry would drop the browser flag that /mcp-approval-respond checks the UI secret on.
        if str(gate_id).startswith("browser-") or gate_id in _mcp_pending or gate_id in _mcp_results:
            raise HTTPException(status_code=409, detail="gate_id already in use")
        # A deleted chat's child can still be alive between the row delete and
        # its session close; its request would otherwise become an unowned card
        # the user could approve, or be auto-approved (Codex verifyb). Ids are
        # AUTOINCREMENT and never reused, so a well-formed id with no row is a
        # deleted chat's (or a made-up one): refused, in either mode.
        if _names_missing_chat(body.get("conversation_id")):
            return {
                "status": "resolved",
                "approved": False,
                "gate_id": gate_id,
                "error": "Bu sohbet silindi; isteği reddedildi.",
            }
        # A side chat is read-only in every mode, so this comes before the
        # automatic approvals below. Refused on the raw claim: refusing is the
        # safe direction, and a false claim can only cost its sender a write.
        side_refusal = _side_chat_claim_refusal(body.get("conversation_id"))
        if side_refusal is not None:
            return {
                "status": "resolved",
                "approved": False,
                "gate_id": gate_id,
                "error": side_refusal,
            }
        # Mail tools never go through this gate (they have /mailbox/*), so a
        # mail tool name here came from the Unity MCP server: the model called
        # it on the wrong server. No card in any mode (approving would still
        # fail inside Unity); the reason reaches the model as the tool result.
        if body.get("tool") in mailbox.MAIL_TOOLS | mailbox.TEAM_TOOLS:
            return {
                "status": "resolved",
                "approved": False,
                "gate_id": gate_id,
                "error": mailbox.wrong_server_refusal(body.get("tool")),
            }
        if str(body.get("tool")).startswith("computer_"):
            return _computer_use_request(body, x_session_token)
        # Global auto mode (owner decision, 25 Sep 2026): no card for anyone,
        # with or without a conversation - external MCP clients included.
        # Nothing is registered, so an auto request leaves no pending entry.
        #
        # The per-turn exemptions that used to live here (OpenCode turn token,
        # "every running turn is auto") are gone on purpose: every turn now
        # takes its mode from this same global value, so in steady state they
        # were equal to it, and after a flip to step they would have kept
        # approving the rest of a turn that started in auto.
        #
        # Balanced mode (Burak, 27 Sep 2026): the same, for the calls
        # action_risk calls routine; a critical one gets the card below,
        # which carries the reason.
        decision = approval_mode.needs_card(
            _mcp_action(body.get("tool"), body.get("params"), body.get("workspace_path")))
        if not decision.card:
            return {
                "status": "resolved",
                "approved": True,
                "automatic": True,
                "gate_id": gate_id,
            }
        # A background subagent vouches for Unity tool calls only; a bridge
        # tool (shell, file write/delete) keeps the running-turn rule.
        mcp_owner, why_unowned = _verified_mcp_owner(
            body.get("conversation_id"), x_session_token,
            allow_background_task=_is_unity_mcp_tool(body.get("tool")))
        _register_gate(gate_id, mcp_owner, kind="external")
        _mcp_pending[gate_id] = {
            "tool": body.get("tool"),
            "params": body.get("params", {}),
            "workspace_path": body.get("workspace_path", ""),
            "conversation_id": None if mcp_owner is _UNKNOWN_OWNER else mcp_owner,
        }
        if decision.reason:
            _mcp_pending[gate_id]["risk_reason"] = decision.reason
            _mcp_pending[gate_id]["risk_detail"] = decision.detail
        _mcp_results[gate_id] = {"status": "pending"}
        _mcp_result_ts[gate_id] = time()
        _cards.open_card(gate_id, conversation_id=_mcp_pending[gate_id]["conversation_id"],
                         kind="mcp", tool=body.get("tool"),
                         summary=_mcp_summary(body.get("tool"), body.get("params")),
                         params=body.get("params", {}), risk=decision.reason,
                         resolver=_mcp_resolver(gate_id))
        if mcp_owner is _UNKNOWN_OWNER:
            # Not papered over with a guessed owner: an unowned card blocks
            # AUTO-WAKE for EVERY conversation until it resolves, and Stop in
            # any chat denies it. Logged with the reason so a carrier that
            # should have named its chat shows up.
            logger.warning(
                "[mcp-approval] gate %s is unowned (%s): it blocks AUTO-WAKE in "
                "every conversation until it resolves.",
                gate_id, why_unowned,
            )
        return {"status": "ok", "gate_id": gate_id}

    @router.get("/mcp-approval-result/{gate_id}")
    async def mcp_approval_result(gate_id: str, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """MCP server'ın polling ile sonucu aldığı endpoint.

        Çözülmüş sonuç teslim edildiği anda düşürülür: bridge (approval_bridge.py)
        "pending değil" gördüğü ilk yanıtta polling'i bırakıp döndüğü için ikinci
        kez okunmuyor, kayıt sözlükte kalırsa sonsuza dek birikiyor. Yanıt yolda
        kaybolursa bridge kaydı bulamayıp 180 sn sonunda reddediyor — fail-closed,
        yani kaybın yönü güvenli taraf.
        """
        _check_token(x_session_token)
        _sweep_mcp_gates()
        # await yok: tek event-loop içinde okuma+silme bölünmez, iki eşzamanlı
        # poll aynı sonucu iki kez teslim edemez.
        result = _mcp_results.get(gate_id, {"status": "pending"})
        if result.get("status") != "pending":
            _drop_mcp_gate(gate_id)
        return result

    @router.post("/mcp-approval-respond/{gate_id}")
    async def mcp_approval_respond(
        gate_id: str, body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
    ):
        """Frontend'in onay/red kararını bildirdiği endpoint."""
        _check_token(x_session_token)
        # `bool()` DEĞİL kimlik karşılaştırması: ölçüldü (31 Tem 2026),
        # `bool("false")`, `bool("no")` ve `bool([0])` hepsi True dönüyor,
        # yani bozuk bir onay yükü olumlu karar olarak saklanıyordu.
        # Kapının sözleşmesi "bozuk yanıt = RED" diyor; doğruluk (truthiness)
        # o sözleşmeyi sessizce tersine çeviriyordu.
        approved = body.get("approved") is True
        decision = "approve" if approved else "reject"
        _sweep_mcp_gates()
        # Another device answered first; the checks below would call that
        # expired and hide who decided.
        won = _won_elsewhere(gate_id)
        if won is not None:
            return won
        # Süpürme bu gate'i çoktan REDDETMİŞ olabilir (200 sn: bekleyen kalmadı).
        # Kararı yine de yazmak o reddi eziyordu ve kullanıcıya "komut
        # başlatılıyor" deniyordu — oysa toplayacak istemci yok, hiçbir şey
        # çalışmayacak (doğrulama turu bulgusu, 31 Tem 2026). Geç gelen karar
        # artık kabul edilmiyor ve kullanıcıya SEBEBİ söyleniyor: sessizce
        # "ok" dönmek, olmayan bir şeyi olmuş gibi göstermekti.
        cozulmus = _mcp_results.get(gate_id, {})
        if gate_id in _mcp_results and cozulmus.get("status") == "resolved":
            return {
                "status": "gate_expired",
                "error": cozulmus.get("error") or "Bu onay isteği artık geçerli değil.",
            }
        if gate_id in _mcp_results:
            entry = _mcp_pending.get(gate_id, {})
            if entry.get("computer_use") or entry.get("browser_use"):
                if approved and not approval_mode.check_ui_secret(x_ui_secret):
                    raise HTTPException(status_code=403, detail="Bilgisayar kullanımı yalnız uygulama arayüzünden onaylanabilir.")
                entry["remember"] = body.get("remember") is True
            try:
                res = _desktop_answer(gate_id, decision)
            finally:
                entry.pop("remember", None)
            if res is None:
                _mcp_resolver(gate_id)(approved)
            elif _answered_elsewhere(res, decision):
                return res
            return {"status": "ok"}
        return {"status": "gate_not_found"}

    def _approve_all_pending() -> int:
        """Switching to auto approves ordinary pending approval cards.

        Both kinds: MCP gates the frontend polls (`_mcp_pending`) and in-process
        gates an agent is awaiting (Claude/Codex/cloud cards). Question gates
        are not approvals and stay open. Computer-use cards require an answer.
        """
        approved = 0
        for gate_id in list(_mcp_pending):
            if _mcp_pending[gate_id].get("computer_use") or _mcp_pending[gate_id].get("browser_use"):
                continue
            _cards.close_card(gate_id, "approved", decision="mode_switch", device="desktop")
            _mcp_results[gate_id] = {"status": "resolved", "approved": True, "automatic": True}
            _mcp_result_ts[gate_id] = time()
            _mcp_pending.pop(gate_id, None)
            _release_gate(gate_id)
            approved += 1
        for gate_id, event in list(_APPROVAL_GATES.items()):
            if event.is_set():
                continue
            # A card someone already answered keeps that answer.
            if not _cards.close_card(gate_id, "approved", decision="mode_switch",
                                     device="desktop") and _cards.get(gate_id) is not None:
                continue
            _APPROVAL_RESULTS[gate_id] = True
            event.set()
            approved += 1
        return approved

    def _approve_routine_pending() -> int:
        """Switching to balanced re-classifies the MCP cards the frontend polls
        (they keep tool + params): routine ones are approved as a switch to
        auto would, critical ones stay and gain their reason. In-process gates
        (Claude/Codex/API loop cards) hold only display text, so they cannot
        be re-classified and stay pending.
        """
        approved = 0
        for gate_id, entry in list(_mcp_pending.items()):
            if entry.get("computer_use") or entry.get("browser_use"):
                continue
            if "blender_code" in entry:
                action = {"kind": "blender_code", "code": entry["blender_code"]}
            else:
                action = _mcp_action(entry.get("tool"), entry.get("params"),
                                     entry.get("workspace_path"))
            decision = approval_mode.needs_card(action, mode="balanced")
            if decision.card:
                entry["risk_reason"] = decision.reason
                entry["risk_detail"] = decision.detail
                continue
            _cards.close_card(gate_id, "approved", decision="mode_switch", device="desktop")
            _mcp_results[gate_id] = {"status": "resolved", "approved": True, "automatic": True}
            _mcp_result_ts[gate_id] = time()
            _mcp_pending.pop(gate_id, None)
            _release_gate(gate_id)
            approved += 1
        return approved

    def apply_approval_mode(mode: str, source: str = "ui") -> dict:
        """Set the global mode, then settle the cards the new mode makes moot.

        The one place a flip and its drain happen together: `POST /approval-mode`
        (after its token, maintenance and UI-secret checks) and the phone's
        `set_approval_mode` (remote bridge, no UI secret by owner decision) both
        end here. Raises AgyStepGateError when the flip is refused. Runs on the
        event loop: the drains resolve gates that set asyncio events. The
        legacy "step" an old client sends is applied, and reported, as
        balanced.
        """
        requested = mode
        mode = approval_mode.normalize_mode(mode)
        if mode is None:
            raise ValueError(f"unknown approval mode: {requested!r}")
        previous = approval_mode.set_mode(mode, source=source)
        # Computer use is independent of the mode (owner decision, 15 Oct
        # 2026): a switch leaves its cards and session grants alone.
        drained = _approve_all_pending() if mode == "auto" else _approve_routine_pending()
        if drained:
            logger.warning("[approval-mode] %d pending card(s) approved by the switch to %s",
                           drained, mode)
        return {"mode": mode, "previous": previous, "approved_pending": drained}

    router.apply_approval_mode = apply_approval_mode

    @router.get("/computer-use/settings")
    async def get_computer_use_settings(
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        _check_token(x_session_token)
        on = computer_settings.enabled(db)
        # `mode` stays for older readers; it no longer affects `active`.
        return {"enabled": on, "mode": approval_mode.current_mode(), "active": on,
                "grants": computer_settings.grants(db), "runtime": dict(_computer_runtime),
                "halted": sorted(_computer_halted), "cards_off": computer_settings.cards_off(db)}

    @router.post("/computer-use/runtime")
    async def set_computer_use_runtime(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan bilgisayar kullanımı değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Bilgisayar kullanımı çalışma durumu yalnız uygulama arayüzünden bildirilebilir.")
        running = body.get("running")
        driver_path = body.get("driver_path")
        socket_path = body.get("socket_path")
        if (type(running) is not bool
                or (driver_path is not None and not isinstance(driver_path, str))
                or (socket_path is not None and not isinstance(socket_path, str))):
            raise HTTPException(status_code=400, detail="Bilgisayar kullanımı çalışma durumu geçersiz.")
        if running and (not driver_path or not os.path.isabs(driver_path) or not os.path.isfile(driver_path)
                        or not socket_path or not computer_platform.current().valid_socket(socket_path)):
            raise HTTPException(status_code=400, detail="Bilgisayar kullanımı sürücü ve soket yolları geçersiz.")
        _computer_runtime.update(running=running, driver_path=driver_path if running else None,
                                 socket_path=socket_path if running else None)
        return dict(_computer_runtime)

    @router.post("/computer-use/settings")
    async def set_computer_use_settings(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan bilgisayar kullanımı değiştirilemez.")
        on = body.get("enabled")
        if type(on) is not bool:
            raise HTTPException(status_code=400, detail="enabled true ya da false olmalı.")
        if on:
            if not approval_mode.check_ui_secret(x_ui_secret):
                raise HTTPException(status_code=403, detail="Bilgisayar kullanımı yalnız uygulama arayüzünden açılabilir.")
        computer_settings.set_enabled(db, on)
        if not on:
            _computer_session_grants.clear()
        rejected = _reject_computer_use_pending() if not on else 0
        result = await get_computer_use_settings(x_session_token=x_session_token)
        return {**result, "rejected_computer_use": rejected}

    @router.post("/computer-use/settings/cards")
    async def set_computer_use_cards_off(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan bilgisayar kullanımı değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Bilgisayar kullanımı onay kartları yalnız uygulama arayüzünden değiştirilebilir.")
        off = body.get("cards_off")
        if type(off) is not bool:
            raise HTTPException(status_code=400, detail="cards_off true ya da false olmalı.")
        computer_settings.set_cards_off(db, off)
        return await get_computer_use_settings(x_session_token=x_session_token)

    @router.post("/computer-use/batch-step")
    async def computer_use_batch_step(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        _check_token(x_session_token)
        claimed = body.get("conversation_id")
        lookup_failed: list = []
        input_event = body.get("input")
        input_id = input_event.get("id") if isinstance(input_event, dict) else None
        if isinstance(input_id, str) and re.fullmatch(r"[0-9a-f]{32}", input_id):
            phase = input_event.get("phase")
            if phase == "end" and type(claimed) is int:
                computer_activity.finish_input(claimed, input_id)
                return {"stop": None}
            if phase != "start":
                input_id = None
        else:
            input_id = None
        owner, _ = _verified_mcp_owner(claimed, x_session_token, lookup_failed,
                                       allow_background_task=input_id is not None)
        params = body.get("params")
        if not isinstance(params, dict):
            params = {}
        halted = ((owner is not _UNKNOWN_OWNER and owner in _computer_halted)
                  or (type(claimed) is int and claimed in _computer_halted)
                  or (claimed is None and bool(_computer_halted)))
        if not halted and type(claimed) is int:
            # An approval granted before Stop can arrive after the chat was deleted; nothing may run for it.
            # A lookup that raised stays a refusal even when a later lookup recovers.
            halted = bool(lookup_failed) or _names_missing_chat(claimed, fail_closed=True)
        enabled = computer_settings.enabled(db)
        if enabled and not halted and input_id is not None:
            tool = input_event.get("tool")
            if isinstance(tool, str) and tool in computer_activity.SCREEN_TOOLS:
                step_tool = input_event.get("step_tool")
                if not isinstance(step_tool, str) or step_tool not in computer_activity.SCREEN_TOOLS:
                    step_tool = tool
                computer_activity.record(None if owner is _UNKNOWN_OWNER else owner,
                                         tool, {**params, "foreground": True}, "allow",
                                         input_id=input_id, input_tool=step_tool)
        elif enabled and not halted and body.get("check") is not True:
            computer_activity.record(None if owner is _UNKNOWN_OWNER else owner,
                                     "computer_run_steps", params, "allow")
        return {"stop": "halted" if halted else "disabled" if not enabled else None}

    @router.get("/browser/settings")
    async def get_browser_settings(
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        _check_token(x_session_token)
        # Never the host port or token: those stay between Electron main and the gateway.
        return {"enabled": browser_settings.enabled(db), "running": _browser_runtime["running"],
                "halted": sorted(_computer_halted), "cards_off": browser_settings.cards_off(db)}

    @router.post("/browser/command")
    async def browser_command(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        """Every agent-browser command: navigation check, critical-step card and grant, then the host."""
        _check_token(x_session_token)
        tool, args = body.get("tool"), body.get("args")
        if not isinstance(tool, str) or not tool.startswith("browser_"):
            raise HTTPException(status_code=400, detail="tool must be a browser_* tool.")
        owner, why_unowned = _verified_mcp_owner(body.get("conversation_id"), x_session_token)
        if owner is _UNKNOWN_OWNER:
            logger.warning("[browser-use] command refused (%s)", why_unowned)
            return {"ok": False, "error": "The agent browser only works for a chat whose turn is running."}
        return await _browser_gateway.call(owner, tool[len("browser_"):], args, lambda: {
            "enabled": browser_settings.enabled(db), "halted": owner in _computer_halted,
            "deleted": _names_missing_chat(owner, fail_closed=True),
            "runtime": dict(_browser_runtime), "page_gen": _browser_gen(owner),
            "stop_gen": _browser_stop_gen.get(owner, 0)})

    def _connector_refusal(body: dict, token: str, tool) -> "tuple[Optional[str], Any]":
        """(refusal or None, owner): the chat, Stop, the switch and the install, checked before a
        connector call and again after its approval card."""
        owner, why_unowned = _verified_mcp_owner(body.get("conversation_id"), token)
        if owner is _UNKNOWN_OWNER:
            logger.warning("[connectors] call refused (%s)", why_unowned)
            return "Connectors only work for a chat whose turn is running.", owner
        if owner in _computer_halted:
            return CONNECTOR_HALTED_REASON, owner
        if _names_missing_chat(owner, fail_closed=True):
            return "This chat was deleted.", owner
        return connector_launcher.refusal(body.get("connector"), tool, db), owner

    def _connector_gate(body: dict, token: str, tool) -> "tuple[Optional[str], Optional[dict]]":
        """(refusal, card) for an agent connector call (CONTRACT.md section 5): a refusal; or the
        approval card execute_blender_code needs in the current mode, for the caller to open on the
        event loop; or (None, None) to go ahead."""
        refusal, owner = _connector_refusal(body, token, tool)
        if refusal or tool != BLENDER_CODE_TOOL:
            return refusal, None
        args = body.get("args")
        action = {"kind": "blender_code", "code": args.get("code") if isinstance(args, dict) else None}
        decision = approval_mode.needs_card(action)
        if not decision.card:
            return None, None
        return None, {"owner": owner, "connector": body.get("connector"), "code": action["code"],
                      "mode": decision.mode, "reason": decision.reason}

    def _blender_card(owner: int, connector: Any, code: Any, mode: str, reason: str) -> str:
        """Open execute_blender_code's card through the MCP card machinery; returns its gate id."""
        gate_id = f"blender-{uuid.uuid4().hex[:10]}"
        text = code if isinstance(code, str) else ""
        params = {"code": text[:BLENDER_CARD_CODE_MAX], "code_chars": len(text),
                  "truncated": len(text) > BLENDER_CARD_CODE_MAX, "reason": reason,
                  "connector": connector if isinstance(connector, str) else "", "mode": mode}
        first = next((line.strip() for line in text.splitlines() if line.strip()), "")
        summary = f"blender code: {first[:80]}"
        _register_gate(gate_id, owner, kind="external")
        # blender_code keeps the full text: a switch to balanced re-classifies it, never the shown part.
        _mcp_pending[gate_id] = {
            "tool": BLENDER_CARD_TOOL, "params": params, "workspace_path": "", "conversation_id": owner,
            "blender_code": text, "risk_reason": reason, "summary": summary,
        }
        _mcp_results[gate_id] = {"status": "pending"}
        _mcp_result_ts[gate_id] = time()
        _cards.open_card(gate_id, conversation_id=owner, kind="mcp", tool=BLENDER_CARD_TOOL,
                         summary=summary, params=params, risk=reason or None,
                         resolver=_mcp_resolver(gate_id))
        return gate_id

    async def _blender_card_answer(gate_id: str, owner: int) -> Optional[str]:
        """Wait for the card: None when approved, else the refusal the agent reads. Unanswered
        within BLENDER_CARD_WAIT_S, or Stop in the chat, closes it as rejected."""
        deadline = time() + BLENDER_CARD_WAIT_S
        while True:
            result = _mcp_results.get(gate_id)
            if result is not None and result.get("status") != "pending":
                _drop_mcp_gate(gate_id)
                return None if result.get("approved") is True else BLENDER_DECLINED_REASON
            halted = owner in _computer_halted
            if halted or result is None or time() >= deadline:
                closed = _cards.close_card(gate_id, "rejected" if halted else "timed_out",
                                           decision="computer_halt" if halted else None, resolve=False)
                # Not closed while the card is open elsewhere: an answer won the race; read it next round.
                if closed or result is None or (not _cards.is_open(gate_id) and time() >= deadline + 5):
                    _drop_mcp_gate(gate_id)
                    return CONNECTOR_HALTED_REASON if halted else BLENDER_UNANSWERED_REASON
            await asyncio.sleep(_BLENDER_CARD_POLL_S)

    @router.post("/connectors/gate")
    async def connectors_gate(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        """Asked by the connectors MCP server before every upstream tool call."""
        _check_token(x_session_token)
        refusal, card = await asyncio.to_thread(_connector_gate, body, x_session_token, body.get("tool"))
        if card is not None:
            refusal = await _blender_card_answer(_blender_card(**card), card["owner"])
            if refusal is None:
                # The switch, the install or the chat may have changed while the card was open.
                refusal, _ = await asyncio.to_thread(_connector_refusal, body, x_session_token, body.get("tool"))
        return {"ok": False, "error": refusal} if refusal else {"ok": True}

    @router.post("/connectors/{cid}/open")
    async def connectors_open(
        cid: str,
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        """Starts the connector's app with its add-on for the agent, or attaches to the one already listening."""
        _check_token(x_session_token)
        refusal, _ = await asyncio.to_thread(_connector_gate, {**body, "connector": cid}, x_session_token, "open")
        if refusal:
            return {"ok": False, "error": refusal}
        return await asyncio.to_thread(connector_launcher.open_app, cid, db)

    @router.put("/browser/settings")
    async def set_browser_settings(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan tarayıcı kullanımı değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Tarayıcı kullanımı yalnız uygulama arayüzünden değiştirilebilir.")
        on = body.get("enabled")
        if type(on) is not bool:
            raise HTTPException(status_code=400, detail="enabled true ya da false olmalı.")
        browser_settings.set_enabled(db, on)
        if not on:
            _forget_browser_approvals()
        rejected = _reject_computer_use_pending(reason=BROWSER_INACTIVE_REASON, flag="browser_use") if not on else 0
        result = await get_browser_settings(x_session_token=x_session_token)
        return {**result, "rejected_browser_use": rejected}

    @router.put("/browser/settings/cards")
    async def set_browser_cards_off(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan tarayıcı kullanımı değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Tarayıcı onay kartları yalnız uygulama arayüzünden değiştirilebilir.")
        off = body.get("cards_off")
        if type(off) is not bool:
            raise HTTPException(status_code=400, detail="cards_off true ya da false olmalı.")
        browser_settings.set_cards_off(db, off)
        # An open card stays for the user to answer; only new steps skip cards.
        return await get_browser_settings(x_session_token=x_session_token)

    @router.post("/browser/runtime")
    async def set_browser_runtime(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan tarayıcı durumu değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Tarayıcı çalışma durumu yalnız uygulama arayüzünden bildirilebilir.")
        running, port, token = body.get("running"), body.get("port"), body.get("token")
        if type(running) is not bool:
            raise HTTPException(status_code=400, detail="Tarayıcı çalışma durumu geçersiz.")
        if running and (type(port) is not int or not 1 <= port <= 65535
                        or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token)):
            raise HTTPException(status_code=400, detail="Tarayıcı portu ve anahtarı geçersiz.")
        previous = dict(_browser_runtime)
        _browser_runtime.update(running=running, port=port if running else None,
                                token=token if running else None)
        cleared = body.get("cleared") is True
        if _browser_runtime != previous or cleared:
            # Another host (or none), or cleared browsing data, means other pages and logins: nothing
            # approved before carries over.
            _reject_computer_use_pending(None, BROWSER_CLEARED_REASON if cleared else BROWSER_RESTART_REASON,
                                         "browser_cleared" if cleared else "browser_restart", flag="browser_use")
            _forget_browser_approvals()
        return dict(_browser_runtime)

    async def halt_computer(conversation_id: int) -> dict:
        """The desktop's computer-use halt, shared with the phone's `halt_computer` (remote bridge)."""
        # Only a definitely non-ordinary id (side, deleted, unknown) is skipped: it could never be un-halted by a
        # user message. A failed lookup fails closed.
        if _is_ordinary_chat(conversation_id) is not False:
            _mark_stop(conversation_id)
            _computer_halted.add(conversation_id)
        computer_activity.end(conversation_id)
        _reject_computer_use_pending(conversation_id, computer_gate.HALTED_REASON, "computer_halt")
        _stop_browser_for_chat(conversation_id)
        return {"halted": True, "conversation_id": conversation_id}

    router.halt_computer = halt_computer

    @router.post("/computer-use/halt/{conversation_id}")
    async def halt_computer_use(
        conversation_id: int,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        """Stop computer use for the rest of this conversation's turn.

        The turn itself keeps running; the user's next message lifts the halt.
        """
        _check_token(x_session_token)
        if x_maintenance:
            raise HTTPException(status_code=403, detail="Bu kanaldan bilgisayar kullanımı değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Bilgisayar kullanımı yalnız uygulama arayüzünden durdurulabilir.")
        if conversation_id <= 0:
            raise HTTPException(status_code=400, detail="Sohbet kimliği pozitif bir tam sayı olmalı.")
        return await halt_computer(conversation_id)

    @router.delete("/computer-use/grants/{bundle_id}")
    async def delete_computer_use_grant(
        bundle_id: str,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
    ):
        _check_token(x_session_token)
        if not approval_mode.check_ui_secret(x_ui_secret):
            raise HTTPException(status_code=403, detail="Uygulama izni yalnız uygulama arayüzünden kaldırılabilir.")
        removed = computer_settings.remove_grant(db, bundle_id)
        _computer_session_grants.difference_update(
            {key for key in _computer_session_grants if key[1].casefold() == bundle_id.casefold()})
        return {"removed": removed}

    @router.get("/chat-title-setting")
    async def get_chat_title_setting(x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        return {"enabled": chat_titles.enabled(db)}

    @router.post("/chat-title-setting")
    async def set_chat_title_setting(body: dict,
                                     x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        on = body.get("enabled")
        if not isinstance(on, bool):
            raise HTTPException(status_code=400, detail="enabled true ya da false olmalı.")
        chat_titles.set_enabled(db, on)
        return {"enabled": on}

    @router.get("/approval-mode")
    async def get_approval_mode(x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        return {"mode": approval_mode.current_mode(), "stored": approval_mode.is_stored()}

    @router.post("/approval-mode")
    async def set_approval_mode(
        body: dict,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
        x_ui_secret: str = Header(alias="X-Gamachine-UI-Secret", default=""),
        x_maintenance: str = Header(alias="X-UnityAI-Maintenance", default=""),
    ):
        """Only the app UI may flip the mode (renderer -> Electron main -> here).

        LOCAL_APP_TOKEN alone is refused: the Unity MCP server and model-run
        children can read it. The UI secret reaches only Electron main and this
        process (see `approval_mode`). The maintenance header marks the product's
        own MCP maintenance calls, never a UI action, so it is refused outright.
        """
        _check_token(x_session_token)
        if x_maintenance:
            logger.warning("[approval-mode] write refused: maintenance header present")
            raise HTTPException(status_code=403, detail="Mod bu kanaldan değiştirilemez.")
        if not approval_mode.check_ui_secret(x_ui_secret):
            logger.warning("[approval-mode] write refused: UI secret missing or wrong")
            raise HTTPException(
                status_code=403,
                detail="Çalışma modu yalnız uygulama arayüzünden değiştirilebilir.",
            )
        # An old desktop may still send "step": it is applied as balanced.
        mode = approval_mode.normalize_mode(body.get("mode"))
        if mode is None:
            raise HTTPException(status_code=400,
                                detail="mode 'auto' ya da 'balanced' olmalı.")
        source = body.get("source") if body.get("source") in ("settings", "chat", "migrate") else "ui"
        try:
            return apply_approval_mode(mode, source)
        except AgyStepGateError as exc:
            # The flip to balanced was refused because an agy child could still
            # write; the message says why and what to do (Turkish, user-facing).
            raise HTTPException(status_code=409, detail={
                "code": exc.code, "message": str(exc), **exc.params})

    @router.get("/mcp-pending")
    async def mcp_pending_list(x_session_token: str = Header(alias="X-Session-Token", default="")):
        """Frontend'in açık onay isteklerini SSE yerine polling ile alması için."""
        _check_token(x_session_token)
        _sweep_mcp_gates()
        # A sub-agent's card stays its own chat's; the tag lets the parent show it.
        pending = {gid: {**entry, **_cards.agent_tag(entry.get("conversation_id"))}
                   if isinstance(entry, dict) else entry
                   for gid, entry in _mcp_pending.items()}
        pending.update(_cards.list_desktop_helper_gates())
        return {"pending": pending}

    # ── Chat mailbox routes ──────────────────────────────────────────────────
    # The unityai server and the Claude mail server call these with the app
    # token and the chat they were spawned for; the API loop calls the same
    # functions in process (`mailbox.get_service()`).

    class _MailRefused(Exception):
        def __init__(self, status_code: int, message: str):
            super().__init__(message)
            self.status_code = status_code
            self.message = message

    def _mail_chats(conv_id: Any, user_id: int) -> List[dict]:
        from agentic.approval_policy import conversation_turn_in_flight
        chats = db.list_mail_chats(user_id)
        return [{**c, "busy": conversation_turn_in_flight(c["id"])}
                for c in (chats if isinstance(chats, list) else []) if c.get("id") != conv_id]

    def _mail_send(from_conv: Any, to_conv: Any, body: Any, token: str) -> dict:
        """Validate and record one note. No await inside: the checks and the
        insert see one state of the event loop."""
        if type(from_conv) is not int or from_conv <= 0:
            raise _MailRefused(400, "Gönderen sohbet belirtilmedi.")
        if type(to_conv) is not int or to_conv <= 0:
            raise _MailRefused(400, "Hedef sohbet numarası geçersiz.")
        if not isinstance(body, str) or not body.strip():
            raise _MailRefused(400, "Not boş olamaz.")
        body = body.strip()
        if len(body) > mailbox.MAX_BODY_CHARS:
            raise _MailRefused(400, f"Not en fazla {mailbox.MAX_BODY_CHARS} karakter olabilir.")
        if _side_chat_claim_refusal(from_conv) is not None:
            raise _MailRefused(403, "Yan sohbet not gönderemez.")
        owner, why = _verified_mcp_owner(from_conv, token, allow_unprompted=False)
        if owner is _UNKNOWN_OWNER:
            logger.warning("[mailbox] send refused: %s", why)
            raise _MailRefused(403, "Not yalnız şu an çalışan bir sohbetten gönderilebilir.")
        if to_conv == from_conv:
            raise _MailRefused(400, "Bir sohbet kendine not gönderemez.")
        user_id, _ = get_current_user(db, token)
        return _record_mail(from_conv, to_conv, body, mailbox.turn_depth(from_conv) + 1, user_id)

    def _record_mail(from_conv: int, to_conv: int, body: str, depth: int, user_id: Any,
                     auto_forwarded: bool = False) -> dict:
        """The recipient, depth and pair checks and the write, shared by a
        tool's send and the automatic reply forward (which has no running
        turn to prove its sender, but is held to the same limits)."""
        if db.get_conversation_owner(to_conv) != user_id:
            raise _MailRefused(404, f"#{to_conv} numaralı sohbet bulunamadı.")
        try:
            to_is_side = _side_main_of(to_conv) is not None
        except Exception:
            to_is_side = True
        if to_is_side:
            raise _MailRefused(403, "Yan sohbete not gönderilemez.")
        if depth > mailbox.MAX_DEPTH:
            raise _MailRefused(409, "Bu tur zaten başka bir sohbetin notuna verilen cevabın "
                                    "cevabı; zincir burada durur. Kullanıcıya bırak.")
        since = (datetime.now() - timedelta(seconds=mailbox.PAIR_WINDOW_S)).strftime("%Y-%m-%d %H:%M:%S")
        if db.count_mail_since(from_conv, to_conv, since) >= mailbox.PAIR_LIMIT:
            raise _MailRefused(429, f"Bu sohbete son {mailbox.PAIR_WINDOW_S // 60} dakikada "
                                    f"{mailbox.PAIR_LIMIT} not gönderildi; biraz bekle.")
        # A note from a turn the user started always expects a reply; replies
        # never do (Burak, 27 Sep 2026).
        expects_reply = depth == 1 and not auto_forwarded
        # A note between chats is routine in every mode (Burak, 27 Sep 2026;
        # the mode that carded it was removed in 4.0.3), so it is queued at once.
        mail_id = db.add_mail(from_conv, to_conv, body, mailbox.STATUS_QUEUED, None, depth,
                              expects_reply=expects_reply, auto_forwarded=auto_forwarded)
        if mail_id is None:
            raise _MailRefused(404, f"#{to_conv} numaralı sohbet bulunamadı.")
        from agentic import wake_queue
        wake_queue.enqueue(to_conv, mailbox.notice(from_conv))
        return {"status": mailbox.STATUS_QUEUED, "mail_id": mail_id, "to": to_conv}

    def _require_mail_chat(token: str, conv_id: Any) -> int:
        """The caller's user id if `conv_id` is one of their chats; 404 otherwise.

        404 for a foreign chat as well as a missing one: a mail route must not
        tell a caller whether another user's chat exists.
        """
        user_id, _ = get_current_user(db, token)
        try:
            owner = db.get_conversation_owner(conv_id) if type(conv_id) is int else None
        except Exception:
            owner = None
        if type(owner) is not int or owner != user_id:
            raise HTTPException(status_code=404, detail="Sohbet bulunamadı.")
        return user_id

    def _local_token() -> str:
        return os.environ.get("LOCAL_APP_TOKEN", "")

    def _service_list_chats(conv_id: Any) -> List[dict]:
        user_id, _ = get_current_user(db, _local_token())
        return _mail_chats(conv_id, user_id)

    async def _service_send_and_wait(from_conv: Any, to_conv: Any, body: Any) -> dict:
        """In-process twin of the MCP tool. A note is queued at once (no card
        since 4.0.3), so there is nothing to wait for."""
        try:
            return _mail_send(from_conv, to_conv, body, _local_token())
        except _MailRefused as exc:
            return {"status": "refused", "error": exc.message}

    @router.get("/mailbox/chats")
    async def mailbox_chats(conversation_id: Optional[int] = None,
                            x_session_token: str = Header(alias="X-Session-Token", default="")):
        if conversation_id is None:
            user_id, _ = get_current_user(db, x_session_token)
        else:
            user_id = _require_mail_chat(x_session_token, conversation_id)
        chats = _mail_chats(conversation_id, user_id)
        # `text` is what the MCP tool hands the model; worded here once.
        return {"chats": chats, "text": mailbox.format_chat_list(chats)}

    def _worded(result: dict) -> dict:
        return {**result, "message": mailbox.describe_send_result(result)}

    @router.post("/mailbox/send")
    async def mailbox_send(body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        # The sender must be one of the caller's chats (404 otherwise), before
        # any other check can say something about it; `_mail_send` then holds
        # the recipient to the same user.
        _require_mail_chat(x_session_token, body.get("conversation_id"))
        try:
            return _worded(_mail_send(body.get("conversation_id"), body.get("to"),
                                      body.get("body"), x_session_token))
        except _MailRefused as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message)

    # Once per process per DB: on a router rebuild the pending rows are this
    # process's live cards, not the previous run's. The flag is set only after
    # the rejection succeeds - a failed first call used to mark it done anyway,
    # so a transient write error left a stale card `pending_approval` for the
    # rest of the process's life with no later construction ever retrying it
    # (Codex verify round, 28 Sep 2026). Bounded by the same startup cutoff the
    # undelivered sweep uses, so a retry only reaches rows that existed before
    # this process started and never rejects a card this process itself raised
    # meanwhile.
    #
    # That bound only means what it says when it was read at the very first
    # construction. A cutoff obtained later is not a startup cutoff - by then
    # this same process may already have opened cards of its own, and a fresh
    # `max_mail_id()` could equal exactly one of them - so a failed first read
    # is never retried here. Same call `_held_mail_cutoff` already makes for
    # the undelivered sweep: an unknown cutoff means nothing is touched, not a
    # guess. The cards stay `pending_approval` for the rest of this process's
    # life; only the log line below records that they were left alone
    # (Codex verify2, 28 Sep 2026).
    with _MAIL_SWEEPS_LOCK:
        _clear_cards = not _sweep["cards_cleared"]
    if _clear_cards:
        if _sweep["cutoff"] is None:
            logger.warning("[mailbox] startup note id unknown; pending cards from a "
                            "previous run are left untouched for this process")
            with _MAIL_SWEEPS_LOCK:
                _sweep["cards_cleared"] = True
        else:
            try:
                rejected = db.reject_pending_mail(up_to_id=_sweep["cutoff"])
                if type(rejected) is int and rejected:
                    logger.info("[mailbox] %d note(s) left waiting on a card were refused at startup",
                                rejected)
                with _MAIL_SWEEPS_LOCK:
                    _sweep["cards_cleared"] = True
            except Exception:
                logger.exception("[mailbox] stale note cards not cleared")
    # Owner decision, 28 Sep 2026: a note still `queued` from the previous run
    # must not self-deliver (see mailbox.STATUS_UNDELIVERED). Runs here, before
    # any wake stream can connect; if it fails, `_held_mail_cutoff` keeps those
    # rows out of `_requeue_queued_mail` and `_claim_mail` and retries it.
    _startup_sweep_done()
    mailbox.set_service(types.SimpleNamespace(
        list_chats=_service_list_chats, send_and_wait=_service_send_and_wait))

    def _computer_agent(conversation_id: Any) -> Optional[dict]:
        """Who is at the computer, for the plate on the screen: a helper by its name, else the chat's own agent."""
        if type(conversation_id) is not int:
            return None
        try:
            helper = db.get_subagent_by_child(conversation_id)
            if isinstance(helper, dict):
                who = (helper.get("provider_type"), helper.get("model_name"), helper.get("name"))
            else:
                who = (*(db.get_conversation_model(conversation_id) or (None, None)), None)
        except Exception:
            logger.exception("[computer-use] agent of the live run not read")
            return None
        return dict(zip(("provider", "model", "helper"), (v if isinstance(v, str) and v else None for v in who)))

    @router.get("/computer-use/activity")
    async def get_computer_use_activity(
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        _check_token(x_session_token)
        live = computer_activity.snapshot()
        return {**live, "who": _computer_agent(live["conversation_id"])}

    return router
