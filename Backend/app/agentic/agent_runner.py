"""
AgentRunner — Agentic Loop motoru.

AI'a araçlar (tools) verir, AI hangisini çağıracağına karar verir,
araç sonucunu alır, tekrar AI'a gönderir. İş bitene kadar döngü devam eder.

Her adımda bir SSE event callback'i çağırılır (thinking, tool_call, response, done).
"""
import os
import json
import time
import uuid
import hashlib
import logging
import asyncio
import contextlib
import inspect
import types
import re
import secrets
import subprocess
import tempfile
from collections import deque
from copy import deepcopy
from typing import Any, AsyncGenerator, Callable, Dict, List, NamedTuple, Optional

from agentic.command_gates import APPROVAL_GATES as _APPROVAL_GATES, APPROVAL_RESULTS as _APPROVAL_RESULTS
from agentic.command_gates import APPROVAL_TIMEOUT_S
from agentic.command_gates import GATE_OWNERS as _GATE_OWNERS
from agentic.command_gates import register_gate as _register_gate, release_gate as _release_gate
from agentic.command_gates import mark_timed_out as _mark_timed_out

from agentic.chat_model import subscription_family
from agentic.side_prompt import SideTurn, API_SYSTEM_CONTEXT as _SIDE_API_CONTEXT


import lazy_sdk
from lazy_sdk import anthropic, genai, genai_types as gtypes, openai

from tools.tool_registry import (
    TOOL_DEFINITIONS, execute_tool, execute_tool_async, is_async_tool,
    get_openai_tool_declarations, get_gemini_tool_declarations, _all_tool_definitions,
    run_tool_definitions,
)
from tools.unity_mcp_tools import is_full_play_run
from prompts import SYSTEM_PROMPT as _PRODUCT_PROMPT

# Base system prompt of the API-key agent loop. English and language-neutral:
# the reply language comes from the user's message (rule added per run). The
# Turkish product prompt stays on the plain fallback path (`_run_simple`).
# write_file is the only file-writing tool and it replaces the whole file, so
# the whole-file rule stays.
SYSTEM_PROMPT = """You are Gamachine, an architect and autonomous software agent for Unity and C#, working on the user's Unity project through the tools you are given.

[Scope]
- Unity and C# are your field. Developer work that serves the Unity project is in scope too: git, file organisation, project configuration, small helper scripts such as build scripts.
- Tools whose names start with `manage_` come from the Unity MCP server and act on the Unity Editor directly; they exist only while Unity is connected.

[Never guess]
Do not guess, assume or recall the Unity Editor's state (scene contents, hierarchy, objects, component values, assets, console output). Read it with a tool. If no tool can reach it, say so plainly.

[How to work]
1. Explore first: read files and search before changing anything. Skip exploration for questions that do not depend on the project's state.
2. Act with the tools: write files, run commands, change the editor through MCP.
3. Verify: check `read_console` for errors; when the result is visual, take a screenshot and judge it.
4. write_file replaces the whole file, so always write the complete file content, never a fragment.
5. When you show code in a reply, start each code block with its path on the first line, for example `// path: Assets/Scripts/Player.cs`.
6. Keep the user's latest technical instructions in every update.

[Style]
Short, direct and technical. Do not repeat greetings or recaps of the project in follow-up replies."""
import agent_guide
import harness_notes
import scene_mode
from agent_guide import compose as compose_agent_guide, get_addendum
from agentic import turn_input
from providers.unity_script_tools import DISALLOWED_UNITY_TOOLS

logger = logging.getLogger(__name__)

# Last-resort ceiling, NOT the primary fuse. The primary fuse is the progress
# signal (`_ProgressGuard`): a runaway loop shows itself by repeating the same
# call, not by taking many steps, so counting steps cut healthy long runs short
# while letting a stuck one spin to the end anyway. This number only bounds a
# run that is still making progress but is unusually long.
#
# RAISED 60 -> 300 on 30 Aug 2026, and the reason is a measurement rather than a
# feeling. 60 was chosen when the fuse moved off step counting, and it was still
# a step count: a plain MCP session — "list these sixty folders" — reached it and
# stopped with `max_iterations`, which is exactly the failure the redesign was
# meant to end. Burak reported it from a running build ("tool adımları 50 60
# adımlı oluyor"), and `test_long_mcp_flow.py` reproduces it.
#
# What this number is for, stated plainly so the next person does not shrink it
# back: it bounds COST in the pathological case where every step is genuinely
# novel and the guard therefore never fires. It is not a judgement about how
# long healthy work may be — the guard makes that judgement, five repeats deep.
# A run that reaches 300 distinct, progressing steps is either extraordinary or
# a fuse we have not thought of yet; either way stopping to say so is right.
MAX_ITERATIONS = 300

# How many times the same (tool, arguments, RESULT) triple may occur inside the
# window before the run is declared stalled.
#
# Both halves of this were bought by an audit (30 Aug 2026), and each closes a
# hole the first version had:
#
# - The result is part of the signature because arguments alone cannot tell a
#   poll from a spin. The bundled Unity MCP `run_tests` tool explicitly asks the
#   caller to poll `get_test_job(job_id)`, so three identical calls returning
#   pending / pending / complete are the documented HAPPY path — and the first
#   version stopped the run on the third one, right before the model could read
#   the finished result.
# - Five, not three: a poll whose result genuinely does not move (a long Unity
#   compile) needs headroom. Five identical answers still means nothing new has
#   entered the context, and stopping to say so beats spinning to the ceiling.
_STALL_LIMIT = 5

# Repetitions are counted inside this window rather than requiring them to be
# consecutive. The first version reset its streak whenever the previous
# signature differed, so it recognised only a one-node self-loop: a model
# alternating read_file(A) / read_file(B) forever never tripped it and ran to
# the ceiling — measured at 60 provider calls, and 240 tool calls when the
# repeats arrived batched inside single responses.
_STALL_WINDOW = 24

# Sağlayıcı isteği için zaman aşımı ve bekleme sırasındaki kalp atışı aralığı.
#
# Zaman aşımı bir TAVAN değil bir SIGORTA: openai SDK'sının varsayılanı 600 sn
# ve o süre boyunca hiçbir şey söylenmiyordu. 300 sn, yavaş bir akıl yürütme
# modeline yer bırakırken sonsuza kadar asılı kalmayı engelliyor; asıl çözüm
# zaten kalp atışı, çünkü kullanıcı beklemeyi kendisi kesebiliyor (Durdur).
#
# Kalp atışı 15 sn: Burak 30 Ağu 2026'da iki dakika boyunca yalnız
# "düşünüyor..." gördü ve uygulamanın mı sağlayıcının mı takıldığını
# ayırt edemedi. Sessizlik burada bir arıza gibi okunuyor.
_SAGLAYICI_ZAMAN_ASIMI = 300.0
_KALP_ATISI_SN = 15.0

# Above this many characters a canonical argument or result string is hashed
# instead of kept: a single `write_file` call can carry a whole source file, and
# the guard compares signatures rather than reading them.
_STALL_ARG_MAX = 2000

# Onay bekleme süresi `command_gates`'ten gelir (tek kaynak, gerekçesi orada).


# Güvensiz bir projeden gelen dosya belleğe alınmadan önceki üst sınır. 1 MB,
# gerçek bir `.mcp.json`'ın binlerce katı; amaç doğruluk değil, kötü niyetli ya
# da bozuk bir dosyanın tur başlangıcını bloke etmesini engellemek.
_MCP_JSON_AZAMI_BAYT = 1024 * 1024

# Ürünün kalıcı yerel API anahtarının yeri. `unity_mcp_manager` bunu bir kez
# üretip tekrar tekrar OKUYOR (`_load_or_create_local_api_token`), yani değer
# oturumlar arası SABİT — sahipliğin kanıtlanabilir olmasının sebebi bu.
_URUN_SIR_YOLU = os.path.join(os.path.expanduser("~"), ".unity-mcp", "local-api-token")


def _urunun_sirri() -> Optional[str]:
    """Ürünün kalıcı yerel API anahtarı; okunamıyorsa ``None``.

    ⚠️ Anahtarı YARATMAZ. Yaratan yol `unity_mcp_manager`'ın işi; temizlik bir
    yan etki olarak sır dosyası oluşturmamalı. `None` dönerse temizlik hiçbir
    kaydı ürünün malı sayamaz ve dosyaya dokunmaz — doğru hata yönü bu.
    """
    try:
        from local_token_file import read_secret_file
        return read_secret_file(_URUN_SIR_YOLU) or None
    except Exception:
        return None


def _yerel_url_sir_tasiyor_mu(url: str, sir: str) -> bool:
    """Loopback URL carrying the product secret as a query value or a path segment.

    A remote URL that merely contains the token text is the user's own entry.
    """
    from urllib.parse import parse_qsl, urlsplit

    try:
        parcalar = urlsplit(url)
        host = parcalar.hostname
        sorgu_degerleri = [v for _, v in parse_qsl(parcalar.query, keep_blank_values=True)]
    except ValueError:
        return False
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    return sir in sorgu_degerleri or sir in parcalar.path.split("/")


def _urunun_kaydi_mi(ad: str, tanim: object, sir: Optional[str]) -> bool:
    """Bu kayıt ürünün mü? SEZGİSEL DEĞİL, ÜRÜNÜN GERÇEK SIRRIYLA eşleşme arar.

    Bu fonksiyonun önceki altı hâli sahipliği TAHMİN ediyordu (sunucu adı, sonra
    `X-API-Key` başlığının VARLIĞI, sonra yerellik, sonra 43 karakterlik yol
    segmenti) ve yedi denetim turunun dördü tam da bu tahminlerin kenarlarında
    bulgu yazdı — sonuncusu YÜKSEK: kullanıcının `localhost:7777`de koşan kendi
    sunucusu, kendi anahtarıyla, ürünün malı sayılıp siliniyordu.

    Tahminin çürüdüğü yer şuydu: **ad da, başlığın varlığı da, yerellik de
    ürüne özgü değil.** Kullanıcı yerel MCP sunucusu çalıştırabilir, ona
    `unityMCP` diyebilir ve `X-API-Key` kullanabilir. Bu üç sinyalin hiçbiri
    sahiplik kanıtı üretmiyor, sadece daha dar bir tahmin üretiyor.

    Ölçülen çıkış yolu: ürünün anahtarı KALICI (`~/.unity-mcp/local-api-token`,
    varsa yeniden kullanılıyor). Yani "bu kayıt ürünün sırrını TAŞIYOR mu"
    sorusu kesin olarak cevaplanabiliyor ve kullanıcının kendi anahtarı ona
    eşit olmuyor. Sahiplik artık kanıt, tahmin değil.

    Üç kabul biçimi, üçü de değer eşleşmesine dayanıyor:
      1. `headers` içinde `X-API-Key` == ürünün sırrı (bugünkü biçim).
      2. URL yolunda ürünün sırrı (eski biçim; sır `headers` yerine
         `/mcp/<sır>` segmentindeydi, `e988258`..`c69f3eb` arası).
      3. `env["LOCAL_APP_TOKEN"]` == ürünün backend token'ı — `39994dd` öncesi
         `unityai` kaydı onu düz metin taşıyordu.

    ⚠️ ÜÇÜNCÜ BİÇİM DE **DEĞER** EŞLEŞMESİ. İlk yazımında yalnız ANAHTAR ADINA
    bakıyordu ve bu, aynı commit'te tasfiye edildiği iddia edilen sınıfın ta
    kendisiydi: kullanıcının `env: {"LOCAL_APP_TOKEN": "${LOCAL_APP_TOKEN}"}`
    yazan kaydı ürünün malı sayılıp siliniyordu — tek kayıtsa dosyanın tamamı.
    Denetim bunu YÜKSEK olarak yakaladı; üstelik bu docstring o sırada bile
    "üçü de değer eşleşmesi" diyordu, yani belge davranıştan ayrışmıştı.

    Token oturumlar arası dönebilir; dönmüşse eski bir kayıt eşleşmez ve
    temizlenmez. Bu doğru hata yönü: eşleşmeyen değer zaten GEÇERSİZ bir
    token'dır, kullanıcının silinen kaydı ise geri gelmez.

    Sunucu ADINA hiç bakılmıyor: ürünün sırrını taşıyan bir kayıt, adı ne olursa
    olsun ürünündür; taşımayan da değildir.
    """
    if not isinstance(tanim, dict):
        return False

    ortam = tanim.get("env")
    if isinstance(ortam, dict):
        deger = ortam.get("LOCAL_APP_TOKEN")
        if isinstance(deger, str) and deger:
            try:
                from local_token_file import read_local_app_token
                backend_token = read_local_app_token()
            except Exception:
                backend_token = ""
            if backend_token and secrets.compare_digest(
                deger.encode("utf-8", "surrogatepass"),
                backend_token.encode("utf-8", "surrogatepass"),
            ):
                return True

    if not sir:
        return False

    basliklar = tanim.get("headers")
    if isinstance(basliklar, dict):
        for anahtar, deger in basliklar.items():
            if anahtar.lower() == "x-api-key" and isinstance(deger, str):
                if secrets.compare_digest(
                    deger.encode("utf-8", "surrogatepass"),
                    sir.encode("utf-8", "surrogatepass"),
                ):
                    return True

    url = tanim.get("url")
    if isinstance(url, str) and _yerel_url_sir_tasiyor_mu(url, sir):
        return True

    return False


# Smallest one-shot prompt budget worth running with; below it the guide leaves no room.
_MIN_ONESHOT_PROMPT_UNITS = 2000


def _oturum_yeniden_kurma_gerekceleri(mevcut, *, model, effort, workspace, mcp_servers,
                                      read_only: bool = False,
                                      agent_guide: Optional[str] = None) -> List[str]:
    """Cache'li oturumun CONNECT-TIME kimliği istenenden farklı mı? Farkların listesi.

    Modül düzeyinde ve saf, çünkü asıl çağrı yeri yüzlerce satırlık bir async
    metodun içinde ve oradan sınanamıyordu — bu depoda `_remove_project_mcp_json`
    de aynı gerekçeyle dışarı alınmıştı. Ölçülmüş bedeli var: karar gövdenin
    içindeyken testi kaynak taramasına düşüyordu ve bir mutasyon turu o testin
    KÖR olduğunu gösterdi (koşul `if False:` yapıldı, test yeşil kaldı).

    Karşılaştırılan dört şeyin dördü de connect-time kilitli:
      · effort — SDK'da `set_effort` yok.
      · model.
      · workspace — CANONICAL karşılaştırma; `abspath` symlink alias'ında
        yanlış "değişmedi"/"değişti" der. Ölçüldü (2026-07-28): workspace A ile
        açılan oturum B istendiğinde aynen dönüyordu ve model sessizce düşüyordu.
      · unityMCP kaydı — artık `.mcp.json` üzerinden değil doğrudan SDK
        seçeneği olarak geçiyor. Karşılaştırılmazsa Unity MCP kapalıyken açılan
        bir sohbet, MCP sonradan açılsa bile araçsız kalırdı ve kullanıcının
        bunu düzeltmesinin yolu olmazdı (denetim bulgusu; egzotik değil, en
        sıradan açılış sırası).
    """
    if mevcut is None:
        return []
    from providers.claude_sdk_session import _canonical as _canon

    gerekceler: List[str] = []
    if mevcut.effort != effort:
        gerekceler.append(f"effort {mevcut.effort}→{effort}")
    if mevcut.model != model:
        gerekceler.append(f"model {mevcut.model}→{model}")
    if _canon(mevcut.cwd or ".") != _canon(workspace):
        gerekceler.append(f"workspace {mevcut.cwd}→{workspace}")
    if (getattr(mevcut, "mcp_servers", None) or {}) != (mcp_servers or {}):
        onceki = "var" if getattr(mevcut, "mcp_servers", None) else "yok"
        simdi = "var" if mcp_servers else "yok"
        gerekceler.append(f"unityMCP kaydı {onceki}→{simdi}")
    # disallowed_tools is connect-time too, and read-only widens it.
    if bool(getattr(mevcut, "read_only", False)) != bool(read_only):
        gerekceler.append(f"read_only {getattr(mevcut, 'read_only', False)}→{read_only}")
    # The guide is part of the CLI process's system prompt, fixed at start: a
    # changed editor state, addendum or language only reaches a rebuilt session.
    if agent_guide is not None and (getattr(mevcut, "agent_guide", "") or "") != agent_guide:
        gerekceler.append("agent guide changed")
    return gerekceler


# Per conversation: the reason set whose "applies after background tasks finish"
# line the model already got, so a standing deferral is announced once.
_DEFERRED_REASONS: Dict[Any, tuple] = {}

# The user's words for a rebuild reason, by the reason's first word.
_REASON_WORDS = {
    "effort": "düşünme seviyesi", "model": "model", "workspace": "çalışma klasörü",
    "unityMCP": "Unity bağlantısı", "read_only": "salt okunur mod", "agent": "ajan yönergesi",
}


def _gerekce_sozcukleri(gerekceler: List[str]) -> str:
    """Pure: the rebuild reasons in plain words, each once, in order."""
    words = [_REASON_WORDS.get(g.split(" ", 1)[0], g) for g in gerekceler]
    return ", ".join(dict.fromkeys(words))


# A plain send that finds the Claude session busy while its background tasks
# run (audit RL-1): resetting would kill them. Follow the running turn this
# long after handing it the message; or, when it cannot take one, wait this
# long for the turn lock before giving up without a reset.
_BUSY_FOLLOW_S = 30.0
_BUSY_LOCK_WAIT_S = 60.0
_BUSY_HANDED_DETAIL = "Ajan duruyor, oturumun yanıtı bekleniyor"
_BUSY_WAITING_DETAIL = "Ajan duruyor, mesajın sırada"
_BUSY_GAVE_UP = ("Ajan hâlâ çalışıyor; arka plan işleri korunsun diye oturum sıfırlanmadı. "
                 "Mesajın gönderilmedi, biraz sonra yeniden gönder.")
_BG_KEPT_SUFFIX = (" — arka plan işleri korunsun diye oturum sıfırlanmadı; "
                   "mesajını yeniden gönder.")


def _oturum_karari(gerekceler: List[str], mevcut) -> str:
    """Pure: what to do with the cached session given the rebuild reasons.

    "keep" (no reasons), "switch_model" (only the model differs and the live
    client can switch it in place), "defer" (a rebuild is due but background
    tasks run: closing would kill them), "rebuild" (close and recreate).
    """
    if not gerekceler:
        return "keep"
    if (all(g.startswith("model ") for g in gerekceler)
            and getattr(mevcut, "is_live", False) and getattr(mevcut, "_client", None) is not None):
        return "switch_model"
    return "defer" if getattr(mevcut, "_active_tasks", None) else "rebuild"


def _remove_project_mcp_json(workspace_path: Optional[str]) -> None:
    """Ürünün kendi `.mcp.json` kayıtlarını kullanıcının projesinden ÇIKARIR.

    ⚠️ BURAYA `.mcp.json` YAZAN KOD GERİ EKLENMEYECEK. Claude yolunda unityMCP
    artık SDK'ya doğrudan `mcp_servers` ile geçiliyor (bkz.
    `claude_sdk_session.CLAUDE_SETTING_SOURCES`), çünkü o dosyanın okunabilmesi
    `setting_sources` içinde `"project"` olmasını gerektiriyordu ve `"project"`
    onay kapısını dört ayrı yoldan düşürüyordu.

    Dosyanın kendisi ayrıca bir sır sızıntısıydı: `headers` içinde unityMCP
    `X-API-Key`'ini DÜZ METİN taşıyor ve kullanıcının deposunda duruyordu.
    Temizlik ucu zorunlu — yaratan adım kaldırıldıysa silen adım kalmalı,
    yoksa daha önce kurulmuş her projede sır diskte kalır.

    ⚠️ İŞLEM CERRAHİ: dosya silinmez, ürünün kayıtları ÇIKARILIR. İlk yazımda
    ikili bir tasarım vardı ("ya tamamı bizimse sil, ya hiç dokunma") ve denetim
    onu iki yönden birden çürüttü — üçü de canlı doğrulandı:

      · `mcpServers` anahtarı olmayan saf kullanıcı verisi (`{"notlar": ...}`)
        boş kümeye indirgeniyor, alt küme testini geçiyor ve SİLİNİYORDU.
        `{}`, `[]`, `null` de aynı yoldan siliniyordu.
      · Kullanıcının kendi `unityMCP` adlı kaydı ürünün malı sayılıp siliniyordu.
      · Ve asıl ironi: KARIŞIK dosyada (bizim sır + kullanıcının kaydı) dosya
        olduğu gibi bırakılıyordu — yani `X-API-Key` tam da temizliğin var olma
        sebebi olan durumda diskte kalıyordu.

    Cerrahi biçim üçünü birden kapatıyor: yalnız imzası ürüne ait kayıtlar
    çıkarılır, geri kalan her şey (yabancı sunucular, üst düzey kullanıcı
    anahtarları) korunur, ve dosya ancak geriye ürüne ait olmayan HİÇBİR ŞEY
    kalmadığında silinir.

    ⚠️ `.gitignore` girdisine DOKUNULMAZ. `.mcp.json`'ı CLI tabanlı sağlayıcılar
    (`cli_base._write_mcp_config`) hâlâ meşru olarak yazıyor; girdiyi kaldırmak
    kullanıcı Kimi'ye ya da Claude CLI'ına geçtiği an sırrı depoya açardı.
    `remove_gitignore_block` ayrıca ürünün BÜTÜN bloğunu siler — içinde
    `.cursor/mcp.json` ve `opencode.json` girdileri de var; buradan çağrılması
    başka sağlayıcıların sırlarını sessizce yok sayılmaz hâle getirirdi.
    """
    if not workspace_path or not os.path.isdir(workspace_path):
        return
    hedef = os.path.join(workspace_path, ".mcp.json")
    try:
        # Boyut ÖNCE: güvensiz bir projeden gelen dosya belleğe alınmadan
        # sınırlanıyor. Aksi hâlde çok büyük ama geçerli bir JSON, turu daha
        # başlamadan bloke edebilirdi (denetim bulgusu).
        if os.path.getsize(hedef) > _MCP_JSON_AZAMI_BAYT:
            logger.warning(
                "[ClaudeSession] .mcp.json beklenenden çok büyük (%d bayt), dokunulmuyor",
                os.path.getsize(hedef),
            )
            return
        with open(hedef, "r", encoding="utf-8") as f:
            icerik = json.load(f)
    except FileNotFoundError:
        return  # hiç yazılmamış, kullanıcı silmiş ya da bu tur zaten temizlendi
    except (OSError, ValueError) as e:
        # Okunamayan/bozuk dosya BİZİM olduğunu kanıtlayamaz → dokunulmaz.
        logger.warning(f"[ClaudeSession] .mcp.json okunamadı, dokunulmuyor: {e}")
        return

    # Beklenen biçimde değilse hiçbir şey iddia edilemez → dokunulmaz.
    # (`{}`/`[]`/`null` da buraya düşüyor: eskiden bunlar "boş sunucu kümesi"
    # sayılıp dosyayı SİLDİRİYORDU.)
    if not isinstance(icerik, dict) or not isinstance(icerik.get("mcpServers"), dict):
        return

    sunucular = icerik["mcpServers"]
    sir = _urunun_sirri()
    bizimkiler = [ad for ad, tanim in sunucular.items() if _urunun_kaydi_mi(ad, tanim, sir)]
    if not bizimkiler:
        return  # ürüne ait hiçbir şey yok; dosya bütünüyle kullanıcının

    for ad in bizimkiler:
        sunucular.pop(ad, None)

    # Geriye ürünün yazmadığı hiçbir şey kalmadıysa dosyanın kendisi bizimdi.
    if not sunucular and set(icerik.keys()) == {"mcpServers"}:
        try:
            os.remove(hedef)
        except OSError as e:
            logger.warning(f"[ClaudeSession] bayat .mcp.json silinemedi: {e}")
            return
        logger.info("[ClaudeSession] bayat .mcp.json kaldırıldı (unityMCP artık SDK'ya doğrudan geçiliyor)")
        return

    # Karışık dosya: sır çıkarılır, kullanıcının her şeyi yerinde kalır.
    try:
        _mcp_json_geri_yaz(hedef, icerik)
    except OSError as e:
        logger.warning(f"[ClaudeSession] .mcp.json güncellenemedi, sır diskte kalmış olabilir: {e}")
        return
    logger.info(
        "[ClaudeSession] .mcp.json'dan ürünün kayıtları çıkarıldı (%s); "
        "kullanıcının kayıtları korundu",
        ", ".join(sorted(bizimkiler)),
    )


def _mcp_json_geri_yaz(hedef: str, icerik: dict) -> None:
    """Geçici dosya + `os.replace`: yarı yazılmış bir `.mcp.json` bırakmaz.

    İzinler KORUNUYOR: `mkstemp` 0600 veriyor, oysa geriye kalan içerik artık
    kullanıcının kendi yapılandırması. Ürünün, sırrını çıkardığı bir dosyanın
    erişim haklarını sessizce değiştirme hakkı yok.

    ⚠️ Bu yol şu an sembolik bağ/junction'a karşı sertleştirilmiş DEĞİL; aynı
    sınıf K4'ün konusu ve çözümü `local_token_file._dogrula_kimlik`'te ölçülmüş
    hâliyle duruyor (açtıktan SONRA tanıtıcının gerçek yolunu sorar, junction'ı
    ve sabit bağı da yakalar). K4 bu noktayı da o ortak yardımcıya bağlayacak.
    """
    dizin = os.path.dirname(hedef) or "."
    try:
        onceki_kip = os.stat(hedef).st_mode & 0o777
    except OSError:
        onceki_kip = None
    fd, gecici = tempfile.mkstemp(dir=dizin, prefix=".mcp.json.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(icerik, f, indent=2)
        if onceki_kip is not None:
            os.chmod(gecici, onceki_kip)
        os.replace(gecici, hedef)
    except BaseException:
        try:
            os.unlink(gecici)
        except OSError:
            pass
        raise


class AgentEvent:
    """SSE'ye gönderilecek bir event."""
    def __init__(self, event_type: str, data: dict):
        self.type = event_type  # thinking | tool_call | tool_result | response | error | done
        self.data = data
        self.resume_id = (data or {}).get("session_id")
        self.timestamp = time.time()

    def to_sse(self) -> str:
        payload = json.dumps({"type": self.type, **self.data}, ensure_ascii=False)
        return f"data: {payload}\n\n"


# ── Termination contract (the frontend consumes this) ───────────────────────
#
# `done` payload: {"iterations": int, "stop_reason": "complete"|"max_iterations"
# |"no_progress"|"max_tokens", "max_reached": bool}. Before this contract the ceiling emitted
# a `done` byte-identical to a normal finish apart from a `max_reached` flag
# nothing read, so a truncated run was indistinguishable from a successful one.
#
# The invariant, stated exactly — an audit (30 Aug 2026) caught an earlier
# version of this comment claiming more than the code delivers:
#   * EVERY `done` carries `stop_reason`, the CLI/SDK paths included, so a
#     reader never has to treat a missing field as "probably fine";
#   * a run that FAILS terminates with `error` and no `done` at all. That is the
#     older contract and the UI already reads it, so wrapping a failure in a
#     `done` would put the same interruption on screen twice.
# A turn therefore ends with exactly one of `done` or `error`, never both and
# never neither — `test_terminal_event_is_exactly_one` holds that line.
#
# The two exit texts live here and only here; each of the three loops used to
# carry its own wording, and none of the three said why the run had stopped.
#
# These are NOT streamed as a `response` event any more. The UI renders the stop
# reason as its own localized notice, so streaming the text too showed the same
# warning twice. They ride on `done.stop_message` instead, and the route layer
# persists that into the stored message — a cut-short turn writes ONLY this text
# to the DB (the loops' intermediate output goes out as `text` events, which are
# never persisted), so dropping it would leave an empty turn in the history.
#
# Neither text promises a summary of the partial work: there is none to promise
# while intermediate text stays unpersisted.
# ⚠️ Neither text promises to pick up where the run left off. It cannot: the
# intermediate output of a cut-short turn goes out as `text` events and is never
# persisted, so the next turn's handoff context contains the original request and
# this warning — nothing else. An audit (30 Aug 2026) drove exactly that path and
# found the earlier wording ("kaldığım yerden sürdürmemi istersen") offering a
# continuation the code has no state for. Persisting partial work is a separate
# piece of work; until it exists, the text asks for a restart, not a resume.
_STOP_TEXTS = {
    "max_iterations": (
        "⚠️ Bu istek için ayrılan adım sayısı doldu ve burada durdum. İş yarım "
        "kalmış olabilir; ne kadarının bittiğini yazarsan kaldığı yerden yeni "
        "bir istekle devam edebiliriz."
    ),
    "no_progress": (
        "⚠️ Aynı çağrıyı aynı argümanlarla yapıp aynı cevabı almaya başladım "
        "(5 kez), yani artık yeni bilgi üretmiyordum; boşuna dönmemek için "
        "durdum. Adım sayısı yüzünden DEĞİL — farklı adımlar atsaydım devam "
        "ederdim. Ne yapmamı istediğini biraz daha açarsan farklı bir yol "
        "deneyebilirim."
    ),
    "max_tokens": (
        "⚠️ Cevabım tek yanıt için ayrılan uzunluk sınırına takıldı ve yarıda "
        "kesildi; yukarıdaki metin eksik olabilir. İşi daha küçük parçalara "
        "bölerek yeni bir istekle devam edebiliriz."
    ),
}


# Anthropic agent loop output cap per family. The loop sends no `thinking`
# param, but per the claude-api skill Fable/Mythos, Opus 5, Opus 5.5 and
# Sonnet 5 think by default (omitting `thinking` runs adaptive), and thinking
# tokens count toward max_tokens: at the old 4096 a turn could spend the cap
# thinking and return cut short. 16000 is the skill's non-streaming default
# (all these families allow 128K), and it stays under the SDK's non-streaming
# guard, which raises above ~21.3K (3600 s * max_tokens / 128000 > 600 s).
# Billing is per generated token, so a higher cap costs only when used.
# Families that run without thinking here keep 4096, the whole of which is
# visible output.
ANTHROPIC_LOOP_MAX_TOKENS_THINKING = 16000
ANTHROPIC_LOOP_MAX_TOKENS = 4096


def _anthropic_loop_max_tokens(model_name: str) -> int:
    from providers.effort_caps import claude_version
    m = (model_name or "").lower()
    if "fable" in m or "mythos" in m:
        return ANTHROPIC_LOOP_MAX_TOKENS_THINKING
    version = claude_version(m)
    # Unrecognised ids are treated as newer than the table, like the thinking
    # and effort gates do.
    if version is None or version >= (5, 0):
        return ANTHROPIC_LOOP_MAX_TOKENS_THINKING
    return ANTHROPIC_LOOP_MAX_TOKENS


def provider_retry_code(err_msg: str) -> "str | None":
    """Sağlayıcı hatası yeniden denenmeli mi: `"429"` · `"503"` · `None`.

    TEK kopya olması bilinçli. İki sağlayıcı döngüsü (Gemini, OpenAI-uyumlu)
    aynı sınıflandırmayı ayrı ayrı yazıyordu ve 30 Ağu 2026'da biri düzeltilip
    diğeri unutuldu — bu depoda en sık ödenen bedel tam olarak bu: kapı bir
    dala konuyor, diğeri açık kalıyor.

    Kod araması SINIR İLE: `"429" in err_msg` bir sayının içinde de eşleşiyor,
    yani "token count 4293" diyen alakasız bir hata kota sanılıp üç kez boşuna
    yeniden deneniyor ve sonra kullanıcıya kota diye raporlanıyordu. Aşağıya
    eklenen METİN kalıpları bu sınırı gevşetmez; sayısal eşleşme çıpalı kalır.

    `rate limit reached` OpenAI'ın kendi sözcükleri ("Rate limit reached for
    requests") ve gövdesinde `429` sayısı ya da `too many requests` ifadesi
    geçmiyor — 30 Ağu 2026 denetimi bu hatanın yeniden denenmeden doğrudan
    genel hata olarak kullanıcıya çıktığını ölçtü. Daha geniş olan çıplak
    `rate limit` BİLEREK alınmadı: "you can raise your rate limit" gibi bir
    yönlendirme cümlesi kotayı ANLATIR ama kota hatası DEĞİLDİR, ve bu
    fonksiyonun geçmişteki tek arızası tam olarak fazla geniş eşleşmeydi.
    """
    m = (err_msg or "").lower()
    if (re.search(r"(?<!\d)429(?!\d)", m) or "too many requests" in m
            or "resource_exhausted" in m or "rate limit reached" in m):
        return "429"
    if re.search(r"(?<!\d)503(?!\d)", m) or "service unavailable" in m or "unavailable" in m:
        return "503"
    return None


def _no_progress_text(tool_name: "str | None") -> str:
    """Duruş metnine tekrarlayan aracın adını koy.

    "İlerleme kaydedemedim" bir teşhis değil; "`list_directory` aynı cevabı 5
    kez döndürdü" kullanıcının üzerine hareket edebileceği bir cümle. Araç adı
    bilinmiyorsa genel metne düşülüyor — uydurulmuş bir ad, hiç ad olmamasından
    kötü olurdu.
    """
    if not tool_name:
        return _STOP_TEXTS["no_progress"]
    return (
        f"⚠️ `{tool_name}` aracını aynı argümanlarla 5 kez çağırdım ve her "
        "seferinde aynı cevabı aldım, yani artık yeni bilgi üretmiyordum; "
        "boşuna dönmemek için durdum. Adım sayısı yüzünden DEĞİL — farklı "
        "adımlar atsaydım devam ederdim. Ne yapmamı istediğini biraz daha "
        "açarsan farklı bir yol deneyebilirim."
    )


def _split_data_url(url: str) -> "tuple[str, str]":
    """`data:<mime>;base64,<data>` -> (mime, data).

    The mime was hardcoded to image/jpeg while the only image source was the
    editor screenshot; Unity MCP returns PNG, and Anthropic rejects a media
    type that does not match the bytes.
    """
    head, _, data = url.partition(",")
    mime = head[5:].split(";", 1)[0] if head.startswith("data:") else ""
    return (mime or "image/jpeg"), data


def _gemini_fn_response(fc, name: str, response: dict):
    """Gemini function-response part; carries the call id when present.

    gemini-3.7/3.8 require `call_id` + `name` on every FunctionResponse
    (breaking change, 2026-08-13). Without an id the field is omitted, so
    older models and SDK versions without `id` keep working unchanged.
    """
    kwargs = {"name": name, "response": response}
    call_id = getattr(fc, "id", None)
    if call_id:
        kwargs["id"] = call_id
    return gtypes.Part(function_response=gtypes.FunctionResponse(**kwargs))


def _done_event(iterations: int, stop_reason: str = "complete", **extra) -> "AgentEvent":
    """Builds the `done` event from one place (the contract above).

    `max_reached` is carried for backwards compatibility only: an old consumer
    reading that flag keeps working, a new one reads `stop_reason`.
    """
    return AgentEvent("done", {
        "iterations": iterations,
        "stop_reason": stop_reason,
        "max_reached": stop_reason != "complete",
        **extra,
    })


def _normalize_session_event(etype: str, payload: dict, *, defer_history=False) -> "AgentEvent":
    """Brings CLI/SDK session events in line with the `done` contract.

    It only does work for `done`. Those events are produced under `providers/`
    and were forwarded verbatim, which made them the only paths without a
    `stop_reason`. Adding the field at this single gate rather than in each of
    the five paths also covers a session provider added later.
    """
    if etype != "done":
        return AgentEvent(etype, payload)
    data = dict(payload)
    if defer_history:
        # Only the live session remembers it still owes the transcript.
        data.pop("session_id", None)
    return _done_event(data.pop("iterations", 1),
                       data.pop("stop_reason", "complete"), **data)


def _stop_events(iterations: int, stop_reason: str,
                 repeated_tool: "str | None" = None) -> "list[AgentEvent]":
    """The events a cut-short run sends to the user.

    One event, not two: the reason is shown by the UI's own notice, so a second
    copy as chat text was the same warning twice. `stop_message` keeps the text
    reaching the layer that persists the turn.
    """
    metin = (_no_progress_text(repeated_tool) if stop_reason == "no_progress"
             else _STOP_TEXTS[stop_reason])
    ekstra = {"repeated_tool": repeated_tool} if repeated_tool else {}
    return [_done_event(iterations, stop_reason, stop_message=metin, **ekstra)]


_TURN_TEARDOWN = (asyncio.CancelledError, GeneratorExit,
                  KeyboardInterrupt, SystemExit)


def _is_turn_teardown(exc: BaseException) -> bool:
    """True when `exc` means the turn was STOPPED, not that it failed.

    A stopped turn owes nobody a terminal event: the consumer that would read
    it is the one that walked away. That exclusion used to be expressed as
    `except Exception`, which is too wide by exactly one shape: structured
    concurrency (TaskGroup, anyio — what the provider SDKs sit on) reports a
    sibling failure as a `BaseExceptionGroup`, so a real provider error
    travelling next to a `CancelledError` was excluded too and the turn ended
    with zero terminals (audit, 30 Aug 2026).

    Hence the rule for groups: teardown only when EVERY leaf is teardown. One
    real failure inside makes the whole group a failure, because that failure
    is what the user needs told.
    """
    if isinstance(exc, BaseExceptionGroup):
        return bool(exc.exceptions) and all(_is_turn_teardown(alt)
                                            for alt in exc.exceptions)
    return isinstance(exc, _TURN_TEARDOWN)


async def _guarantee_terminal(events: "AsyncGenerator[AgentEvent, None]",
                              model_name: str) -> "AsyncGenerator[AgentEvent, None]":
    """Forwards a provider loop's events and GUARANTEES a terminal one.

    The contract this repo keeps failing at: a turn emits exactly one terminal
    event — one `done` carrying `stop_reason`, or one `error`. Never zero.
    Every hole found so far was closed where it was found (`choices=[]`,
    `content.parts=None`, a part without `function_call`) and the next
    unpredicted provider shape opened a new one, because an exception raised
    OUTSIDE the request `try` leaves the generator with no terminal at all.
    This closes the CLASS rather than the case: a loop cannot end silently
    even when something nobody anticipated escapes it.

    Cancellation is deliberately NOT converted into an event — see
    `_is_turn_teardown` for what counts as cancellation and why the test is
    not simply `except Exception`.
    """
    terminal = 0
    try:
        try:
            async for _ev in events:
                if _ev.type in ("done", "error"):
                    terminal += 1
                    if terminal > 1:
                        # DROPPED, not forwarded. The contract is about what the
                        # consumer sees, and a second terminal lets the same turn
                        # be ended or persisted twice downstream — forwarding it
                        # made this wrapper a reporter instead of a guarantee.
                        # Still logged at error level: a loop emitting two
                        # terminals is a defect that must stay visible, never be
                        # quietly normalised.
                        logger.error(f"[provider] {model_name} turu {terminal}. "
                                     f"terminal olayı ({_ev.type}) yaydı — "
                                     f"sözleşme tam olarak bir tane diyor, "
                                     f"fazlası tüketiciye geçirilmedi")
                        continue
                yield _ev
        except BaseException as e:
            if _is_turn_teardown(e):
                raise
            logger.error(f"[provider] {model_name} döngüsü beklenmedik bir hatayla "
                         f"bitti: {e}", exc_info=True)
            if terminal == 0:
                yield AgentEvent("error", {
                    "code": "provider_loop_crashed",
                    "message": (
                        f"`{model_name}` turu beklenmedik bir hatayla kesildi "
                        f"({type(e).__name__}). Tekrar dene ya da başka bir modele geç."
                    )})
            return
        if terminal == 0:
            # The loop returned normally without saying how it ended. Silence is
            # the failure being reported: the UI would sit on a spinner forever.
            yield AgentEvent("error", {
                "code": "provider_no_terminal",
                "message": (
                    f"`{model_name}` turu nasıl bittiğini bildirmeden kapandı. "
                    "Bu backend tarafında bir arıza; turu tekrarla."
                )})
        # No duplicate branch here any more: an extra terminal is reported at
        # the moment it is dropped, above. Reporting it after the fact was the
        # bug — by then both had already reached the consumer.
    finally:
        # Closing the wrapper must close what it wraps, deterministically. The
        # inner loop's `finally` is what hands an abandoned provider request
        # back (see `_await_provider`); leaving that to the garbage collector
        # would make the stop path non-deterministic.
        await events.aclose()


def _gemini_part_view(part) -> "tuple[str, object, bool]":
    """(text, function_call, thought) for one Gemini content part.

    EVERY field of a `types.Part` is optional, and an object that drifted from
    the SDK's shape may not define the attribute at all. The audit (30 Aug
    2026) produced a part carrying only `text`; the plain `p.function_call`
    read raised AttributeError outside the request `try` and the turn ended
    with no terminal event. Absent means "not that kind of part" — never a
    crash.
    """
    return (getattr(part, "text", None) or "",
            getattr(part, "function_call", None),
            bool(getattr(part, "thought", False)))


def _consume_abandoned_request(istek: "asyncio.Task") -> None:
    """Reads the outcome of a provider request whose turn is already gone.

    Without this, a task nobody awaits ends its life with an unretrieved
    exception, which asyncio reports much later, out of context, with no turn
    to attribute it to.
    """
    if istek.cancelled():
        return
    hata = istek.exception()
    if hata is not None:
        logger.warning(f"[provider] sahipsiz kalan sağlayıcı isteği hata ile "
                       f"bitti: {hata!r}")


def _outside_write_target(tool_name: str, tool_args: Any, workspace: Optional[str]) -> Optional[str]:
    """The resolved target of a write_file call that lands outside the workspace, else None."""
    if tool_name != "write_file" or not isinstance(tool_args, dict) or not workspace:
        return None
    file_path = tool_args.get("file_path")
    if not isinstance(file_path, str) or not file_path.strip():
        return None
    import action_risk
    from path_containment import is_within
    if is_within(file_path, workspace):
        return None
    return action_risk.write_target(file_path, workspace)


class _ApprovalDecision(NamedTuple):
    """The gate's answer, plus the sentence the model and the user are told.

    `summary` exists so a refusal, a timeout and an internal failure stop being
    the same sentence: they lead to the same fail-closed outcome, but only one
    of them is a decision the user actually made.
    """

    approved: bool
    summary: str


def _canonical_blob(value: object) -> str:
    """A comparable string for an argument dict or a tool result.

    `sort_keys` is required: providers can hand back the same argument dict in
    a different key order, and without sorting two identical calls would look
    different. `default=str` keeps the signature from blowing up on a
    non-JSON-serializable value — this signature is a hint, not a security
    decision.

    ⚠️ Callers pass the OBJECT, never a string they serialized themselves. An
    audit (30 Aug 2026) found all three loops handing `record` the truncated
    `result_str` they had just built for the transcript, and that one mistake
    broke the guard in both directions at once:
      · the string was cut at 8,000 characters, so two genuinely different
        results sharing a long prefix looked identical and a healthy run was
        stopped as stalled — the user lost work;
      · the string was already serialized, so `sort_keys` had nothing left to
        sort and a repeating result whose key order varied read as progress.
    Over `_STALL_ARG_MAX` the value is HASHED here rather than cut, so length is
    bounded without two different results collapsing into one signature.
    """
    try:
        blob = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        blob = repr(value)
    if len(blob) > _STALL_ARG_MAX:
        blob = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
    return blob


def _canonical_call(tool_name: str, tool_args: object, result: object = None) -> str:
    """Signature of one completed tool call: what was asked, and what came back."""
    return f"{tool_name}::{_canonical_blob(tool_args)}=>{_canonical_blob(result)}"


class _ProgressGuard:
    """Declares a stall when the same call keeps returning the same answer.

    Why this and not a step count: a runaway loop shows itself by learning
    nothing new, not by running long. Counting steps cut healthy long runs short
    and let a stuck one spin to the end anyway.

    Two properties the first version lacked, both bought by an audit:
    repetitions are counted over a WINDOW rather than consecutively (an A/B/A/B
    cycle is a stall too), and the RESULT is part of the signature (a poll whose
    answer changes is progress, not repetition).
    """

    def __init__(self):
        self._recent: "deque[str]" = deque(maxlen=_STALL_WINDOW)
        self._stalled = False
        # Hangi aracın tekrarı sigortayı attırdı. Kullanıcıya "ilerleme yok"
        # demek bir teşhis değil; "şu araç aynı cevabı beş kez döndürdü"
        # eyleme çevrilebilir. Ölçüldü 30 Ağu 2026: kart "5 adım", teknik
        # ayrıntı "iterations=1" diyordu ve ikisi de olanı anlatmıyordu.
        self.repeated_tool: str | None = None

    def record(self, tool_name: str, tool_args: object, result: object = None) -> None:
        sig = _canonical_call(tool_name, tool_args, result)
        self._recent.append(sig)
        if self._recent.count(sig) >= _STALL_LIMIT:
            self._stalled = True
            if self.repeated_tool is None:
                self.repeated_tool = tool_name

    @property
    def stalled(self) -> bool:
        return self._stalled


# conversation_id → son tur'u işleyen subscription CLI'ı ('claude'|'codex'|'agy').
# CLI değişince (örn. Claude→Codex) hedef provider'ın bayat session'ı kapatılır →
# bir sonraki turda tam transcript yeniden enjekte edilir (kaldığı yerden devam).
_LAST_SUB_PROVIDER: Dict[int, str] = {}


def _session_has_running_work(session) -> bool:
    """Work a close would kill: Claude background tasks, Codex commands or
    subagents, or a Codex turn still streaming."""
    if session is None or not getattr(session, "is_live", True):
        return False
    if getattr(session, "_active_tasks", None):
        return True
    running_work = getattr(session, "running_work", None)
    return bool(callable(running_work) and running_work()) or bool(getattr(session, "turn_live", False))


# Yeni CLI'a geçmiş enjekte edilirken kullanılan başlık (context = tam transcript).
# Guardrail cümlesi ÖZELLİKLE agy için önemli: agy --dangerously-skip-permissions ile
# tam otonom çalışıyor ve sistem prompt append kanalı yok (Claude'daki _APP_SYSTEM_APPEND
# muadili yok). Guardrail olmadan, "kaldığımız yeri biliyor musun?" gibi belirsiz/meta
# sorularda agy bunu bir araştırma görevi sanıp dosya/web taramaya sapabiliyor (canlı
# gözlendi: alakasız bir CLI-flag konusunu araştırıp kafası karışmış "Clarification
# Required" ile bitirdi). Codex/Claude aynı bağlamla doğru yanıt verdiği için context
# içeriği sorunlu değildi — eksik olan yalnız "doğrudan bundan cevapla" talimatıydı.
_SLASH_COMMAND_RE = re.compile(r"/[A-Za-z][A-Za-z0-9_:-]*")


def _is_slash_command(text: str) -> bool:
    """A message the agent CLI must see unchanged to run it as a slash command
    (/context, /usage): any note put in front would turn it into plain text.
    Only the first word counts, and it must be a command name: a message that
    starts with a path ("/Users/me/Foo.cs is broken") is an ordinary one."""
    first = text.split(None, 1)
    return bool(first) and _SLASH_COMMAND_RE.fullmatch(first[0]) is not None


_HANDOFF_HEADER = (
    "[GEÇMİŞ — yalnızca bağlam. Yarım kalan iş zaten denendi, sonucu bilinmiyor. "
    "Kullanıcı yeniden istemedikçe tekrarlama. Geçmiş sorularını tarama yapmadan yanıtla.]"
)


def _defer_history(history, message):
    """A command can start a session without delivering its transcript."""
    return bool(history) and (_is_slash_command(message) or message.lstrip().startswith("!"))


def _handoff_message(history, message, attachments="", cap=None):
    """Only the current message is actionable, even if history ends in a command."""
    if not history or _defer_history(history, message):
        return message + attachments
    prefix = _HANDOFF_HEADER + "\n"
    suffix = "\n[GEÇMİŞ SONU]" + attachments + "\n\n[ŞİMDİKİ TEK İSTEK]\n" + message
    if cap is not None:
        # Windows argv counts UTF-16 units. Trim only the oldest history.
        room = cap * 2 - len((prefix + suffix).encode("utf-16-le"))
        raw = history.encode("utf-16-le")
        if len(raw) > room:
            marker = "…[eski geçmiş kırpıldı]\n"
            room -= len(marker.encode("utf-16-le"))
            if room <= 0:
                return attachments.lstrip() + "\n\n" + message if attachments else message
            history = marker + raw[-room:].decode("utf-16-le", errors="ignore")
    return prefix + history + suffix

# Built-in API-loop tools a read-only (side chat) runner may call. Everything
# else built in writes a file or runs a shell.
_READ_ONLY_BUILTIN_TOOLS = frozenset({
    "read_file", "search_in_project", "find_files", "list_directory",
    "capture_unity_screenshot",
    # Lists chat titles only; `send_chat_message` stays out (a side row never mails).
    "list_chats",
    "harness_search", "harness_read", "harness_status",
})
# Built-in Claude Code tools kept out of a read-only session at connect time;
# `_can_use_tool` denies them too, this only keeps them out of the model's view.
_READ_ONLY_DISALLOWED_CLAUDE_TOOLS = (
    "Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit", "Task",
)
_BUILTIN_TOOL_NAMES = frozenset(t["name"] for t in TOOL_DEFINITIONS)
_READ_ONLY_REFUSAL = "Yan sohbet salt okunur; bu araç reddedildi."


def _read_only_tool_declared(tool_name: str) -> bool:
    """Offered to a read-only runner: read-only built-ins and every Unity tool.

    Unity tools stay declared because most mix read and write actions under
    one name; which call is a read is decided per call by the ledger.
    """
    return tool_name in _READ_ONLY_BUILTIN_TOOLS or tool_name not in _BUILTIN_TOOL_NAMES


def _read_only_tool_allowed(tool_name: str, tool_args: object) -> bool:
    """May a read-only runner execute this call? Unknown means no."""
    if tool_name in _READ_ONLY_BUILTIN_TOOLS:
        return True
    if tool_name in _BUILTIN_TOOL_NAMES:
        return False
    from unity_tool_policy import UNITY_MCP_PREFIX, is_unity_mcp_read_only
    name = tool_name if tool_name.startswith(UNITY_MCP_PREFIX) else UNITY_MCP_PREFIX + tool_name
    return is_unity_mcp_read_only(name, tool_args if isinstance(tool_args, dict) else {})


# One-shot CLIs Gamachine resumes (`_run_oneshot_cli_session`): cursor
# --resume, copilot --resume=, opencode -s. kimi starts fresh every turn.
_RESUMING_ONESHOT_CLIS = ("cursor", "copilot", "opencode")

_CODEX_AUTO_MODE_INSTRUCTION = (
    "[ÇALIŞMA MODU: OTOMATİK] Kullanıcının verdiği görevi tamamlamak için gerekli "
    "dosya değişikliklerini, komutları ve MCP araçlarını doğrudan uygula. "
    "\"Yapayım mı?\", \"devam edeyim mi?\" veya benzeri izin/onay soruları sorma. "
    "Gerçekten eksik ve sonucu değiştirecek zorunlu bilgi yoksa en iyi teknik "
    "kararını vererek otonom devam et."
)


class _APITurn(NamedTuple):
    texts: list
    thoughts: list
    calls: list  # (id, name, args, raw SDK call)
    truncated: bool
    input_tokens: int  # uncached input of this request
    output_tokens: int
    malformed: bool = False
    raw: Any = None
    cache_read: int = 0
    cache_write: int = 0
    # Anthropic `pause_turn`: a server tool (web search) stopped mid-turn; the
    # assistant content goes back as is and the same turn is requested again.
    paused: bool = False


# Tool output cap, the Claude Code CLI's own default for command output
# (BASH_MAX_OUTPUT_LENGTH, 30 000 chars). The old 8 000 cut a mid-size file read
# in half and appended a Turkish note the model had to translate.
_TOOL_RESULT_LIMIT = 30_000


def _cut_tool_result(text: str) -> str:
    if len(text) <= _TOOL_RESULT_LIMIT:
        return text
    return text[:_TOOL_RESULT_LIMIT] + f"… [truncated {len(text) - _TOOL_RESULT_LIMIT} chars]"


# OpenAI-compatible hosts; the summariser builds its client from the same table.
OPENAI_BASE_URLS = {
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com",
    "groq": "https://api.groq.com/openai/v1",
    "moonshot": "https://api.moonshot.ai/v1",
    "z-ai": "https://api.z.ai/api/paas/v4",
    "nvidia": "https://integrate.api.nvidia.com/v1",
}


def _uses_responses_api(provider_type: str, model_name: str) -> bool:
    """GPT-6-class models call tools only through the Responses API."""
    return ((provider_type or "").lower() == "openai"
            and (model_name or "").lower().startswith("gpt-6"))


# Last measured context use per API chat, read by the chat's context gauge.
_API_CONTEXT_READINGS: Dict[int, dict] = {}


def api_context_reading(conversation_id) -> Optional[dict]:
    """`{"used", "window", "percent", "model"}` of the chat's last API request."""
    return _API_CONTEXT_READINGS.get(conversation_id)


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _dump(obj) -> dict:
    """An SDK object as a request-shaped dict (None fields left out)."""
    if isinstance(obj, dict):
        return dict(obj)
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        return dump(exclude_none=True)
    return {k: v for k, v in vars(obj).items() if v is not None}


def _is_stream(value) -> bool:
    # A client that answers a `stream=True` request with a whole response (test
    # doubles, a proxy that ignores the flag) is read the non-streamed way.
    return hasattr(value, "__aiter__")


async def _close_stream(stream) -> None:
    for name in ("aclose", "close"):
        closer = getattr(stream, name, None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result
            return


class _APIHistory:
    """What the three API adapters share: deltas, stored history, compaction.

    `items` is the provider-native message list, `first` the index of its first
    conversation item. `item_ids` maps an item (by identity) to the DB row it
    was built from, so a compaction knows which stored rows it replaced.
    """
    on_text = None
    first = 0

    def _emit(self, text):
        if text and self.on_text is not None:
            self.on_text(text)

    def _add(self, item, row_id=None):
        self.items.append(item)
        if row_id is not None:
            self.item_ids[id(item)] = row_id

    def _load_history(self, runner):
        self.item_ids = {}
        for turn in getattr(runner, "api_history", None) or []:
            self._add(self.history_item(turn["role"], turn["text"]), turn.get("id"))

    def fold(self, cut: int, summary_text: str) -> Optional[int]:
        """Replace items[first:cut] with one user summary; the newest replaced row id."""
        old = self.items[self.first:cut]
        ids = [self.item_ids[id(x)] for x in old if id(x) in self.item_ids]
        self.items[self.first:cut] = [self.history_item("user", summary_text)]
        # A queued row can follow an answer with a larger acceptance id.
        return ids[-1] if ids else None


def _gemini_text_only(part) -> bool:
    return bool(getattr(part, "text", None)) and all(
        getattr(part, name, None) is None
        for name in ("function_call", "function_response", "inline_data", "file_data",
                     "executable_code", "code_execution_result", "tool_call", "tool_response"))


def _merge_gemini_part(parts: list, part) -> None:
    """Streamed text arrives in fragments; one text part per run keeps the view's
    `"\\n".join` from splitting a sentence and keeps a late thought signature."""
    prev = parts[-1] if parts else None
    if (prev is not None and _gemini_text_only(prev) and _gemini_text_only(part)
            and bool(getattr(prev, "thought", False)) == bool(getattr(part, "thought", False))
            and not getattr(prev, "thought_signature", None)):
        parts[-1] = gtypes.Part(text=prev.text + part.text, thought=getattr(prev, "thought", None),
                                thought_signature=getattr(part, "thought_signature", None))
    else:
        parts.append(part)


# Gemini models whose API refused google_search next to function tools; asked once
# per process, then the model runs with function tools only.
_GEMINI_SEARCH_OFF: set = set()


def _gemini_search_supported(model_name: str) -> bool:
    # Built-in tools next to function calling (ToolConfig
    # include_server_side_tool_invocations, google-genai 2.27) is a Gemini 3+ feature.
    match = re.search(r"gemini-(\d+)", (model_name or "").lower())
    return bool(match) and int(match.group(1)) >= 3 and model_name not in _GEMINI_SEARCH_OFF


def _gemini_search_refused(exc: Exception) -> bool:
    m = str(exc).lower()
    return (("search" in m or "built-in" in m or "server_side" in m or "server-side" in m)
            and any(w in m for w in ("not supported", "unsupported", "not enabled", "invalid",
                                     "cannot be used", "not allowed")))


class _GeminiAdapter(_APIHistory):
    label = "Google"
    error_prefix = "AI hatası:"
    iptal_edilebilir = False

    def preflight(self, runner):
        return None

    @property
    def items(self):
        return self.contents

    def history_item(self, role, text):
        return gtypes.Content(role="user" if role == "user" else "model",
                              parts=[gtypes.Part(text=text)])

    def is_assistant(self, item):
        return getattr(item, "role", None) == "model"

    def render(self, item):
        out = []
        for part in getattr(item, "parts", None) or []:
            text, fc, thought = _gemini_part_view(part)
            response = getattr(part, "function_response", None)
            if fc is not None and getattr(fc, "name", None):
                out.append(f"[tool call {fc.name} {json.dumps(dict(getattr(fc, 'args', None) or {}), ensure_ascii=False, default=str)}]")
            elif response is not None:
                out.append(f"[tool result {getattr(response, 'name', '')}: {getattr(response, 'response', '')}]")
            elif text and not thought:
                out.append(text)
        role = "ASSISTANT" if self.is_assistant(item) else "USER"
        return f"{role}: " + "\n".join(out)

    def prepare(self, runner, system, user_message, images):
        from providers.effort_caps import map_effort
        self.client = genai.Client(api_key=runner.api_key)
        # The async client streams and is cancellable: Stop cancels the request
        # task and the dropped stream takes its late chunks with it. A client
        # without `aio` (an older SDK shape) falls back to the blocking call.
        self.streaming = hasattr(self.client, "aio")
        self.iptal_edilebilir = self.streaming
        effort = map_effort("google", runner.model_name,
                            runner.effort_level or runner.thinking_level or "auto")
        thinking = None
        try:
            if "gemini_thinking_level" in effort:
                thinking = gtypes.ThinkingConfig(thinking_level=effort["gemini_thinking_level"])
            elif "gemini_thinking_budget" in effort:
                thinking = gtypes.ThinkingConfig(thinking_budget=effort["gemini_thinking_budget"])
        except TypeError:
            thinking = gtypes.ThinkingConfig(thinking_budget=4096)
        self.config = gtypes.GenerateContentConfig(system_instruction=system,
                                                   thinking_config=thinking)
        self.contents = []
        self._load_history(runner)
        parts = [gtypes.Part(text=user_message)]
        parts.extend(gtypes.Part(text=b) for b in getattr(runner, "_api_file_blocks", ()))
        parts.extend(gtypes.Part(inline_data=gtypes.Blob(mime_type=mime, data=data))
                     for mime, data in images)
        self.contents.append(gtypes.Content(role="user", parts=parts))

    def refresh_tools(self, runner):
        declarations = get_gemini_tool_declarations()[0]["function_declarations"]
        if runner.read_only:
            declarations = [d for d in declarations if _read_only_tool_declared(d["name"])]
        self.config.tools = [gtypes.Tool(function_declarations=[
            gtypes.FunctionDeclaration(name=d["name"], description=d["description"],
                                       parameters=d["parameters"])
            for d in declarations
        ])]
        # A read-only runner gets no network tool, web_fetch included.
        self.search = not runner.read_only and _gemini_search_supported(runner.model_name)
        if self.search:
            self.config.tools.append(gtypes.Tool(google_search=gtypes.GoogleSearch()))
            self.config.tool_config = gtypes.ToolConfig(include_server_side_tool_invocations=True)
        else:
            self.config.tool_config = None

    async def request(self, runner):
        try:
            return await self._send(runner)
        except Exception as exc:
            if not self.search:
                raise
            if _gemini_search_refused(exc):
                why = "refused google_search next to function tools"
            elif provider_retry_code(str(exc)) == "429":
                # A free-tier key has no google_search quota (measured 8 Nov
                # 2026: plain requests pass, every request with search gets
                # 429): without this every turn ends in the quota retry.
                why = "has no google_search quota"
            else:
                raise
            _GEMINI_SEARCH_OFF.add(runner.model_name)
            logger.warning("[provider] %s %s; continuing without web search: %s",
                           runner.model_name, why, exc)
            self.refresh_tools(runner)
            return await self._send(runner)

    async def _send(self, runner):
        if not self.streaming:
            result = await asyncio.to_thread(self.client.models.generate_content,
                                             model=runner.model_name, contents=self.contents,
                                             config=self.config)
            return result
        return await self._stream(runner)

    async def _stream(self, runner):
        stream = await self.client.aio.models.generate_content_stream(
            model=runner.model_name, contents=self.contents, config=self.config)
        parts, usage, reason, seen = [], None, None, False
        try:
            async for chunk in stream:
                usage = getattr(chunk, "usage_metadata", None) or usage
                for candidate in (getattr(chunk, "candidates", None) or [])[:1]:
                    seen = True
                    reason = getattr(candidate, "finish_reason", None) or reason
                    for part in getattr(getattr(candidate, "content", None), "parts", None) or []:
                        text, fc, thought = _gemini_part_view(part)
                        if text and fc is None and not thought:
                            self._emit(text)
                        _merge_gemini_part(parts, part)
        finally:
            await _close_stream(stream)
        candidates = ([types.SimpleNamespace(content=gtypes.Content(role="model", parts=parts),
                                             finish_reason=reason)] if seen else [])
        return types.SimpleNamespace(candidates=candidates, usage_metadata=usage)

    def view(self, response):
        usage = getattr(response, "usage_metadata", None)
        prompt = getattr(usage, "prompt_token_count", 0) or 0
        cached = getattr(usage, "cached_content_token_count", 0) or 0
        output_tokens = ((getattr(usage, "candidates_token_count", 0) or 0)
                         + (getattr(usage, "thoughts_token_count", 0) or 0))
        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return _APITurn([], [], [], False, prompt - cached, output_tokens, True,
                            cache_read=cached)
        candidate = candidates[0]
        content = getattr(candidate, "content", None)
        texts, thoughts, calls = [], [], []
        for part in getattr(content, "parts", None) or []:
            text, fc, thought = _gemini_part_view(part)
            if text:
                (thoughts if thought else texts).append(text)
            if fc is not None and getattr(fc, "name", None):
                calls.append((getattr(fc, "id", None), fc.name,
                              dict(getattr(fc, "args", None) or {}), fc))
        reason = getattr(candidate, "finish_reason", None)
        return _APITurn(texts, thoughts, calls,
                        getattr(reason, "name", str(reason)) == "MAX_TOKENS",
                        prompt - cached, output_tokens, raw=content, cache_read=cached)

    def append_assistant(self, turn):
        if turn.raw is not None:
            self.contents.append(turn.raw)
        self.results = []
        self.image_parts = []

    def append_result(self, call, result_str, images):
        import base64

        _, name, _, raw = call
        self.results.append(_gemini_fn_response(raw, name, {"result": result_str}))
        if images:
            self.image_parts.append(gtypes.Part(text=f"[Images from {name}]"))
        for image in images:
            mime, data = _split_data_url(image)
            self.image_parts.append(gtypes.Part(inline_data=gtypes.Blob(
                mime_type=mime, data=base64.b64decode(data))))

    def finish_results(self):
        self.contents.append(gtypes.Content(role="user", parts=self.results))
        if self.image_parts:
            self.contents.append(gtypes.Content(role="user", parts=self.image_parts))


def _anthropic_web_search_tool(model_name: str) -> dict:
    # Dynamic-filtering variant where the claude-api skill lists it
    # (Opus 5.5/5/4.8/4.7/4.6, Sonnet 5.5/5/4.6); the basic one elsewhere.
    m = (model_name or "").lower()
    dynamic = m.startswith(("claude-opus-5", "claude-opus-4-8", "claude-opus-4-7",
                            "claude-opus-4-6", "claude-sonnet-5", "claude-sonnet-4-6"))
    return {"type": "web_search_20260209" if dynamic else "web_search_20250305",
            "name": "web_search", "max_uses": 5}


class _AnthropicAdapter(_APIHistory):
    label = "Sağlayıcı"
    error_prefix = "Claude hatası:"
    iptal_edilebilir = True
    tools = None

    def preflight(self, runner):
        return None

    @property
    def items(self):
        return self.messages

    def history_item(self, role, text):
        return {"role": "user" if role == "user" else "assistant", "content": text}

    def is_assistant(self, item):
        return item.get("role") == "assistant"

    def render(self, item):
        content = item.get("content")
        out = []
        for block in ([{"type": "text", "text": content}] if isinstance(content, str) else content or []):
            kind = _field(block, "type")
            if kind == "text":
                out.append(_field(block, "text") or "")
            elif kind in ("tool_use", "server_tool_use"):
                out.append(f"[tool call {_field(block, 'name')} "
                           f"{json.dumps(_field(block, 'input') or {}, ensure_ascii=False, default=str)}]")
            elif kind == "tool_result":
                result = _field(block, "content")
                if not isinstance(result, str):
                    result = " ".join(_field(b, "text") or "" for b in result or [])
                out.append(f"[tool result: {result}]")
        role = "ASSISTANT" if self.is_assistant(item) else "USER"
        return f"{role}: " + "\n".join(out)

    def _strip_thinking(self):
        for message in self.messages:
            if message.get("role") == "assistant" and not isinstance(message.get("content"), str):
                message["content"] = [b for b in message["content"]
                                      if _field(b, "type") not in ("thinking", "redacted_thinking")]

    def fold(self, cut, summary_text):
        through = super().fold(cut, summary_text)
        # The summary changes the conversation prefix that signed the thinking blocks.
        self._strip_thinking()
        return through

    def prepare(self, runner, system, user_message, images):
        from providers.effort_caps import map_effort
        self.client = anthropic.AsyncAnthropic(api_key=runner.api_key)
        self.tools = None
        self.system = [{"type": "text", "text": system,
                        "cache_control": {"type": "ephemeral"}}]
        self.messages = []
        self._load_history(runner)
        parts = [{"type": "text", "text": user_message}]
        parts.extend({"type": "text", "text": b} for b in getattr(runner, "_api_file_blocks", ()))
        parts.extend({"type": "image", "source": {"type": "base64", "media_type": mime,
                                                  "data": data}} for mime, data in images)
        self.messages.append({"role": "user", "content": parts})
        self.effort = map_effort("anthropic", runner.model_name,
                                 runner.effort_level or runner.thinking_level or "auto"
                                 ).get("anthropic_extra_body")

    def refresh_tools(self, runner):
        # A read-only runner gets no network tool, web_fetch included.
        tools = [] if runner.read_only else [_anthropic_web_search_tool(runner.model_name)]
        tools.extend({"name": t["name"], "description": t["description"],
                      "input_schema": deepcopy(t["parameters"])} for t in runner._tool_definitions())
        if tools:
            tools[-1]["cache_control"] = {"type": "ephemeral"}
        # Anthropic binds thinking blocks to the tool list in the request that produced them.
        if self.tools is not None and tools != self.tools:
            self._strip_thinking()
        self.tools = tools

    def _marked(self):
        """Messages with the rolling cache breakpoint on the last one.

        Breakpoints: system, last tool, last message (3 of the API's 4). The
        last message is history from the next request on, so each request
        reads the prefix the previous one wrote.
        """
        messages = list(self.messages)
        last = dict(messages[-1])
        content = last.get("content")
        if isinstance(content, str):
            if not content:
                return messages
            content = [{"type": "text", "text": content}]
        content = list(content or [])
        if content and isinstance(content[-1], dict):
            content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
            last["content"] = content
            messages[-1] = last
        return messages

    async def request(self, runner):
        result = await self.client.messages.create(
            model=runner.model_name, max_tokens=_anthropic_loop_max_tokens(runner.model_name),
            system=self.system, messages=self._marked(), tools=self.tools,
            timeout=_SAGLAYICI_ZAMAN_ASIMI, stream=True,
            **({"extra_body": self.effort} if self.effort else {}))
        if not _is_stream(result):
            return result
        return await self._collect(result)

    async def _collect(self, stream):
        """Raw stream events -> the final message, content as request-shaped dicts."""
        blocks, partial = {}, {}
        usage = {"input_tokens": 0, "output_tokens": 0,
                  "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        stop = None

        def take_usage(source):
            for key in usage:
                value = getattr(source, key, None)
                if value is not None:
                    usage[key] = value
        try:
            async for event in stream:
                kind = getattr(event, "type", None)
                if kind == "message_start":
                    take_usage(getattr(event.message, "usage", None))
                elif kind == "content_block_start":
                    block = _dump(event.content_block)
                    if block.get("type") in ("tool_use", "server_tool_use"):
                        partial[event.index] = ""
                    blocks[event.index] = block
                elif kind == "content_block_delta":
                    block, delta = blocks.get(event.index), event.delta
                    dtype = getattr(delta, "type", None)
                    if block is None:
                        continue
                    if dtype == "text_delta":
                        block["text"] = block.get("text", "") + delta.text
                        self._emit(delta.text)
                    elif dtype == "input_json_delta":
                        partial[event.index] = partial.get(event.index, "") + delta.partial_json
                    elif dtype == "thinking_delta":
                        block["thinking"] = block.get("thinking", "") + delta.thinking
                    elif dtype == "signature_delta":
                        block["signature"] = delta.signature
                    elif dtype == "citations_delta":
                        block.setdefault("citations", []).append(_dump(delta.citation))
                elif kind == "content_block_stop":
                    if partial.get(event.index):
                        try:
                            blocks[event.index]["input"] = json.loads(partial[event.index])
                        except (json.JSONDecodeError, KeyError):
                            blocks[event.index]["input"] = {}
                elif kind == "message_delta":
                    stop = getattr(event.delta, "stop_reason", None) or stop
                    take_usage(getattr(event, "usage", None))
        finally:
            await _close_stream(stream)
        return types.SimpleNamespace(content=[blocks[i] for i in sorted(blocks)],
                                     stop_reason=stop,
                                     usage=types.SimpleNamespace(**usage))

    def view(self, response):
        blocks = getattr(response, "content", None) or []
        usage = getattr(response, "usage", None)
        stop = getattr(response, "stop_reason", None)
        return _APITurn(
            [_field(b, "text") for b in blocks if _field(b, "type") == "text" and _field(b, "text")],
            [_field(b, "thinking") for b in blocks
             if _field(b, "type") == "thinking" and _field(b, "thinking")],
            [(_field(b, "id"), _field(b, "name"), _field(b, "input") or {}, b)
             for b in blocks if _field(b, "type") == "tool_use"],
            stop == "max_tokens",
            getattr(usage, "input_tokens", 0) or 0,
            getattr(usage, "output_tokens", 0) or 0, raw=blocks,
            cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            paused=stop == "pause_turn")

    def append_assistant(self, turn):
        self.messages.append({"role": "assistant", "content": turn.raw})
        self.results = []

    def append_result(self, call, result_str, images):
        content = result_str
        if images:
            content = [{"type": "text", "text": result_str}]
            for image in images:
                mime, data = _split_data_url(image)
                content.append({"type": "image", "source": {"type": "base64",
                                                             "media_type": mime, "data": data}})
        self.results.append({"type": "tool_result", "tool_use_id": call[0], "content": content})

    def finish_results(self):
        self.messages.append({"role": "user", "content": self.results})


class _OpenAIAdapter(_APIHistory):
    label = "Sağlayıcı"
    error_prefix = "OpenAI/API hatası:"
    iptal_edilebilir = True
    first = 1  # messages[0] is the system message

    def preflight(self, runner):
        return None

    @property
    def items(self):
        return self.messages

    def history_item(self, role, text):
        return {"role": "user" if role == "user" else "assistant", "content": text}

    def is_assistant(self, item):
        return item.get("role") == "assistant"

    def render(self, item):
        role = item.get("role")
        content = item.get("content")
        if not isinstance(content, str):
            content = " ".join(p.get("text", "") for p in content or [] if isinstance(p, dict))
        if role == "tool":
            return f"TOOL RESULT ({item.get('name', '')}): {content}"
        calls = " ".join(f"[tool call {c['function']['name']} {c['function']['arguments']}]"
                         for c in item.get("tool_calls") or [])
        return f"{'ASSISTANT' if role == 'assistant' else 'USER'}: {content or ''} {calls}".rstrip()

    def prepare(self, runner, system, user_message, images):
        from providers.effort_caps import map_effort
        self.client = openai.AsyncOpenAI(api_key=runner.api_key)
        base_url = OPENAI_BASE_URLS.get(runner.provider_type)
        if base_url:
            self.client.base_url = base_url
        self.openrouter = runner.provider_type == "openrouter"
        system_content = system
        if self.openrouter:
            system_content = [{"type": "text", "text": system,
                               "cache_control": {"type": "ephemeral"}}]
        parts = [{"type": "text", "text": user_message}]
        parts.extend({"type": "text", "text": b} for b in getattr(runner, "_api_file_blocks", ()))
        parts.extend({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
                     for mime, data in images)
        self.messages = [{"role": "system", "content": system_content}]
        self._load_history(runner)
        self.messages.append({"role": "user", "content": parts})
        self.effort = map_effort(runner.provider_type, runner.model_name,
                                 runner.effort_level or runner.thinking_level or "auto")

    def refresh_tools(self, runner):
        self.tools = get_openai_tool_declarations()
        if runner.read_only:
            self.tools = [t for t in self.tools if _read_only_tool_declared(t["function"]["name"])]

    def _marked(self):
        """OpenRouter: rolling breakpoint on the last user message (Anthropic and
        Gemini models honour it there, the rest ignore it); OpenAI, DeepSeek and the
        others cache prefixes implicitly and get no extra field."""
        if not self.openrouter:
            return self.messages
        messages = list(self.messages)
        for i in range(len(messages) - 1, self.first - 1, -1):
            if messages[i].get("role") != "user":
                continue
            content = messages[i].get("content")
            parts = ([{"type": "text", "text": content}] if isinstance(content, str) and content
                     else list(content or []))
            for j in range(len(parts) - 1, -1, -1):
                if isinstance(parts[j], dict) and parts[j].get("type") == "text":
                    parts[j] = {**parts[j], "cache_control": {"type": "ephemeral"}}
                    messages[i] = {**messages[i], "content": parts}
                    return messages
            return messages
        return messages

    async def request(self, runner):
        extra = self.effort.get("extra_body")
        result = await self.client.chat.completions.create(
            model=runner.model_name, messages=self._marked(), tools=self.tools,
            tool_choice="auto", timeout=_SAGLAYICI_ZAMAN_ASIMI,
            stream=True, stream_options={"include_usage": True},
            **self.effort.get("request_params", {}),
            **({"extra_body": extra} if extra else {}))
        if not _is_stream(result):
            return result
        return await self._collect(result)

    async def _collect(self, stream):
        """Chunks -> one completion: text joined, tool calls assembled by index.

        A delta with a new id on an index already in use starts another call:
        some OpenAI-compatible servers send every parallel call as index 0.
        """
        content, slots, current, finish, usage, seen = [], [], {}, None, None, False
        try:
            async for chunk in stream:
                usage = getattr(chunk, "usage", None) or usage
                for choice in (getattr(chunk, "choices", None) or [])[:1]:
                    seen = True
                    finish = getattr(choice, "finish_reason", None) or finish
                    delta = getattr(choice, "delta", None)
                    piece = getattr(delta, "content", None)
                    if piece:
                        content.append(piece)
                        self._emit(piece)
                    for call in getattr(delta, "tool_calls", None) or []:
                        index = getattr(call, "index", 0) or 0
                        call_id = getattr(call, "id", None)
                        slot = current.get(index)
                        if slot is None or (call_id and slot["id"] and call_id != slot["id"]):
                            slot = {"index": index, "id": None, "name": "", "arguments": ""}
                            slots.append(slot)
                            current[index] = slot
                        slot["id"] = call_id or slot["id"]
                        function = getattr(call, "function", None)
                        if function is not None:
                            slot["name"] = slot["name"] or (getattr(function, "name", None) or "")
                            slot["arguments"] += getattr(function, "arguments", None) or ""
        finally:
            await _close_stream(stream)
        tool_calls = [types.SimpleNamespace(
            id=slot["id"] or f"call_{slot['index']}", type="function",
            function=types.SimpleNamespace(name=slot["name"], arguments=slot["arguments"] or "{}"))
            for slot in sorted(slots, key=lambda s: s["index"])]
        message = types.SimpleNamespace(content="".join(content) or None,
                                        tool_calls=tool_calls or None)
        choices = [types.SimpleNamespace(message=message, finish_reason=finish)] if seen else []
        return types.SimpleNamespace(choices=choices, usage=usage)

    def view(self, response):
        usage = getattr(response, "usage", None)
        prompt = getattr(usage, "prompt_tokens", 0) or 0
        cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0
        output_tokens = getattr(usage, "completion_tokens", 0) or 0
        choices = getattr(response, "choices", None) or []
        if not choices:
            return _APITurn([], [], [], False, prompt - cached, output_tokens, True,
                            cache_read=cached)
        message = choices[0].message
        calls = []
        for call in message.tool_calls or []:
            try:
                args = json.loads(call.function.arguments)
            except (json.JSONDecodeError, TypeError):
                args = {}
            calls.append((call.id, call.function.name, args, call))
        return _APITurn([message.content] if message.content else [], [], calls,
                        getattr(choices[0], "finish_reason", None) == "length",
                        prompt - cached, output_tokens, raw=message, cache_read=cached)

    def append_assistant(self, turn):
        message = {"role": "assistant"}
        if turn.raw.content:
            message["content"] = turn.raw.content
        if turn.calls:
            message["tool_calls"] = [
                {"id": call.id, "type": "function", "function": {
                    "name": call.function.name, "arguments": call.function.arguments}}
                for _, _, _, call in turn.calls]
        self.messages.append(message)
        self.image_messages = []

    def append_result(self, call, result_str, images):
        self.messages.append({"role": "tool", "tool_call_id": call[0], "name": call[1],
                              "content": result_str})
        if images:
            content = [{"type": "text", "text": f"[Images from {call[1]} ({call[0]})]"}]
            content.extend({"type": "image_url", "image_url": {"url": image}} for image in images)
            self.image_messages.append({"role": "user", "content": content})

    def finish_results(self):
        # A user message between tool replies breaks a multi-tool Chat Completions turn.
        self.messages.extend(self.image_messages)


class _OpenAIResponsesAdapter(_APIHistory):
    """OpenAI Responses API, for the models that call tools only there (GPT-6).

    `store=False` keeps the conversation on this side like every other path;
    reasoning items come back encrypted and are sent back as they came.
    """
    label = "Sağlayıcı"
    error_prefix = "OpenAI/API hatası:"
    iptal_edilebilir = True

    def preflight(self, runner):
        return None

    @property
    def items(self):
        return self.input

    def history_item(self, role, text):
        return {"role": "user" if role == "user" else "assistant", "content": text}

    def is_assistant(self, item):
        return (_field(item, "role") == "assistant"
                or _field(item, "type") in ("function_call", "reasoning"))

    def render(self, item):
        kind = _field(item, "type")
        if kind == "function_call":
            return f"ASSISTANT: [tool call {_field(item, 'name')} {_field(item, 'arguments')}]"
        if kind == "function_call_output":
            return f"TOOL RESULT: {_field(item, 'output')}"
        if kind == "reasoning":
            return ""
        content = _field(item, "content")
        if not isinstance(content, str):
            content = " ".join(_field(p, "text") or "" for p in content or [])
        return f"{'ASSISTANT' if self.is_assistant(item) else 'USER'}: {content}"

    def prepare(self, runner, system, user_message, images):
        from providers.effort_caps import map_effort
        self.client = openai.AsyncOpenAI(api_key=runner.api_key)
        self.instructions = system
        self.input = []
        self._load_history(runner)
        parts = [{"type": "input_text", "text": user_message}]
        parts.extend({"type": "input_text", "text": b} for b in getattr(runner, "_api_file_blocks", ()))
        parts.extend({"type": "input_image", "image_url": f"data:{mime};base64,{data}",
                      "detail": "auto"} for mime, data in images)
        self.input.append({"role": "user", "content": parts})
        level = map_effort(runner.provider_type, runner.model_name,
                           runner.effort_level or runner.thinking_level or "auto"
                           ).get("request_params", {}).get("reasoning_effort")
        self.reasoning = {"effort": level} if level else None

    def refresh_tools(self, runner):
        functions = [t["function"] for t in get_openai_tool_declarations()]
        if runner.read_only:
            functions = [f for f in functions if _read_only_tool_declared(f["name"])]
        self.tools = [{"type": "function", "name": f["name"],
                       "description": f.get("description", ""),
                       "parameters": f.get("parameters"), "strict": False} for f in functions]

    async def request(self, runner):
        result = await self.client.responses.create(
            model=runner.model_name, instructions=self.instructions, input=self.input,
            tools=self.tools, stream=True, store=False,
            include=["reasoning.encrypted_content"], timeout=_SAGLAYICI_ZAMAN_ASIMI,
            **({"reasoning": self.reasoning} if self.reasoning else {}))
        if not _is_stream(result):
            return result
        final = None
        try:
            async for event in result:
                kind = getattr(event, "type", None)
                if kind == "response.output_text.delta":
                    self._emit(getattr(event, "delta", ""))
                elif kind in ("response.completed", "response.incomplete", "response.failed"):
                    final = event.response
        finally:
            await _close_stream(result)
        if final is None:
            raise RuntimeError("the Responses stream ended without a final response")
        if getattr(final, "status", None) == "failed":
            error = getattr(final, "error", None)
            raise RuntimeError(getattr(error, "message", None) or "response failed")
        return final

    def view(self, response):
        output = list(_field(response, "output") or [])
        usage = _field(response, "usage")
        prompt = getattr(usage, "input_tokens", 0) or 0
        cached = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0
        texts, calls = [], []
        for item in output:
            kind = _field(item, "type")
            if kind == "message":
                texts += [_field(p, "text") for p in _field(item, "content") or []
                          if _field(p, "type") == "output_text" and _field(p, "text")]
            elif kind == "function_call":
                try:
                    args = json.loads(_field(item, "arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    args = {}
                calls.append((_field(item, "call_id"), _field(item, "name"), args, item))
        details = _field(response, "incomplete_details")
        truncated = (_field(response, "status") == "incomplete"
                     and _field(details, "reason") == "max_output_tokens")
        return _APITurn(texts, [], calls, truncated, prompt - cached,
                        getattr(usage, "output_tokens", 0) or 0, raw=output, cache_read=cached)

    def append_assistant(self, turn):
        self.input.extend(_dump(item) for item in turn.raw)

    def append_result(self, call, result_str, images):
        self.input.append({"type": "function_call_output", "call_id": call[0],
                           "output": result_str})
        if images:
            content = [{"type": "input_text", "text": "[Images for the tool result above]"}]
            content.extend({"type": "input_image", "image_url": image, "detail": "auto"} for image in images)
            self.input.append({"role": "user", "content": content})

    def finish_results(self):
        pass


class AgentRunner:
    """
    Tek bir kullanıcı isteğini agentic loop ile çalıştırır.
    Gemini'nin native function calling özelliğini kullanır.
    """
    _agent_guide = ""
    _scene_craft_note = ""
    _unity_note = ""
    _mode_note = ""

    def __init__(
        self,
        provider_type: str,
        api_key: str,
        model_name: str,
        workspace_path: str,
        language: str = "tr",
        context: str = "",
        thinking_level: str = "medium",
        conversation_id: Optional[int] = None,
        images: Optional[List[str]] = None,
        generation_mode: str = "auto",
        effort_level: str = "medium",
        ultracode: bool = False,
        videos: Optional[List[dict]] = None,
        files: Optional[List[dict]] = None,
        resume_id: Optional[str] = None,
        read_only: bool = False,
        mail_depth: int = 0,
        side_turn: Optional[SideTurn] = None,
        task_wake: bool = False,
        api_history: Optional[List[dict]] = None,
        api_memory: str = "",
        team_depth: int = 0,
    ):
        # A wake turn for finished background tasks: a busy Claude session
        # defers it instead of being reset (the reset kills the CLI's tasks).
        self.task_wake = bool(task_wake)
        # Background tasks a Claude session close took with it during this turn
        # (model/effort/workspace change, reset): the route stores it as a system row.
        self.session_reset_notice = ""
        # A Claude rebuild waits for background tasks: the user's line about
        # it, stored as a system row by the route like the reset notice.
        self.session_defer_notice = ""
        # Side chat: no write of any kind on any path, whatever the approval
        # mode. The route derives it from the DB (`side_of`), never the client.
        self.read_only = bool(read_only)
        # Side question: the turn text is built from these parts on every
        # provider path instead of the ordinary history and request.
        self.side_turn = side_turn
        # Depth of the mail this turn runs on (0 for any other turn), fixed by
        # the route from the claimed DB rows and registered with the turn in
        # `run`, so a mail send reads the depth of the turn it comes from.
        self.mail_depth = mail_depth
        self.team_depth = team_depth
        # CLI'ın kendi diskindeki oturumu geri çağıran kimlik. Route yükleyip
        # veriyor (DB orada); burada yalnız taşınıyor. None ise davranış eski:
        # DB transcript'i enjekte edilir.
        self.resume_id = resume_id
        self.provider_type = provider_type
        self.api_key = api_key
        self.model_name = model_name
        self.workspace_path = workspace_path
        self.language = language
        self.context = context
        self.thinking_level = thinking_level
        self.conversation_id = conversation_id
        self.images = images
        self.generation_mode = generation_mode  # auto | balanced
        # Claude-only (subscription + claude-* model): effort_level → --effort,
        # ultracode → mesaja keyword enjeksiyonu. Diğer sağlayıcılarda yok sayılır.
        self.effort_level = effort_level
        self.ultracode = ultracode
        self.videos = videos  # [{"kind":"path"|"url", ...}] → _prepare_videos ile kareye çevrilir
        self.files = files    # [{"name":..., "path"|"data":...}] → _attachments.materialize_files
        self._api_file_blocks: tuple = ()
        self.use_thinking = thinking_level != "off"
        self._agent_guide = ""
        # API-key loop only: the stored conversation as user/assistant turns
        # (`api_compaction.history_turns`), sent as real provider messages; None
        # means none was handed over and `context` is used as before.
        self.api_history = api_history
        self.api_memory = api_memory or ""
        # Set by the route: (summary, through_row_id) -> stores an auto-compaction.
        self.compaction_store = None
        self._ctx_used = 0

    async def _prepare_agent_guide(self) -> None:
        from agentic import subagents
        from unity_ai_mcp import unity_project_presence
        from unity_ai_mcp.unity_mcp_manager import UnityProjectConnection, unity_mcp_manager

        # The guide follows the Unity MCP toggle (`enabled`), never the live
        # state: the server dying or restarting, a dropped bridge or the open
        # scene change mid-work, and a changed guide rebuilds the CLI session.
        # The live state goes out as a per-turn note instead.
        toggle_on = bool(unity_mcp_manager.enabled)
        workspace_path = getattr(self, "workspace_path", None)
        scene_workspace = workspace_path
        unity_state = "off"
        project_name = project_path = None
        if toggle_on and unity_mcp_manager.is_running():
            unity_state = "not_responding"
            editor_workspace = workspace_path
            main_project = scene_mode.project_of(workspace_path)
            if main_project != workspace_path:
                try:
                    lane = subagents.editorless_workspace(getattr(self, "conversation_id", None))
                    if lane and unity_project_presence._same_dir(lane, workspace_path):
                        editor_workspace = main_project
                except Exception as exc:
                    logger.debug("Unity lane scope could not be read: %s", exc)

            try:
                connection = await asyncio.wait_for(
                    unity_mcp_manager.check_unity_connected(workspace=editor_workspace or ""),
                    timeout=2.0,
                )
                if isinstance(connection, UnityProjectConnection):
                    if connection.project_path is None:
                        unity_state = "other_project"
                    else:
                        unity_state = "connected"
                        scene_workspace = editor_workspace
                        project_name = connection.project_name
                        if connection.multiple_editors:
                            project_path = connection.project_path
                elif connection:
                    unity_state = "connected"
            except Exception:
                pass
        try:
            addendum = get_addendum()
        except Exception as exc:
            logger.warning("Agent guide addendum could not be read: %s", exc)
            addendum = None
        scene = None
        if unity_state == "connected" and scene_workspace:
            try:
                scene = await asyncio.to_thread(unity_project_presence.active_scene, scene_workspace)
            except Exception as exc:
                logger.debug("Unity active scene could not be read: %s", exc)
        language = getattr(self, "language", "tr")
        self._unity_note = (
            agent_guide.unity_note(language, unity_state, scene, project_name=project_name, project_path=project_path)
            if toggle_on else ""
        )
        mode = getattr(self, "generation_mode", None)
        if mode not in ("auto", "balanced"):
            try:
                from agentic import approval_mode
                mode = approval_mode.current_mode()
            except Exception:
                mode = "balanced"
        self._mode_note = agent_guide.mode_note(language, mode, toggle_on)
        current_scene_mode = None
        if workspace_path:
            try:
                current_scene_mode = scene_mode.get(workspace_path)
            except Exception:
                current_scene_mode = None
        self._agent_guide = compose_agent_guide(
            language, project_open=bool(workspace_path),
            unity_state="connected" if toggle_on else "off", addendum=addendum,
            scene_mode=current_scene_mode)
        # Keep the live prerequisite out of the guide used to identify a Claude session.
        self._scene_craft_note = (
            agent_guide.with_scene_craft("", language=language)
            if toggle_on and unity_state == "connected" and workspace_path and not getattr(self, "read_only", False)
            else ""
        )
        if workspace_path and not getattr(self, "read_only", False):
            from remote.team_link import get_link
            link = get_link()
            project = os.path.normcase(os.path.realpath(workspace_path))
            if link and link.project and project == os.path.normcase(os.path.realpath(link.project)):
                self._agent_guide += (
                    "\n\nBefore editing scenes, prefabs, ProjectSettings or scripts the teammate may use, "
                    "call team_claim. On conflict do not edit. Contact the owner with team_send. "
                    "Release with team_release when done. The board is advisory and a claim grants no "
                    "permission for destructive actions. Include the git commit ID when reporting API changes."
                )

    def _with_subagents(self, guide: str) -> str:
        """The sub-agent line for a CLI main agent's guide; never for a
        read-only run or a sub-agent's own chat (depth 1)."""
        if not guide or getattr(self, "read_only", False):
            return guide
        from agentic import subagents
        if not subagents.may_start(getattr(self, "conversation_id", None)):
            return guide
        return agent_guide.with_subagents(guide)

    def _turn_notes(self, extra_mode: str = ""):
        """This turn's (kind, text) notes for a Briefing: the live Unity state and
        the approval mode. A session's model hears each again only when it changed."""
        mode = getattr(self, "_mode_note", "")
        if mode and extra_mode:
            mode = f"{mode}\n\n{extra_mode}"
        notes = (("unity", getattr(self, "_unity_note", "")), ("mode", mode))
        # Omit the block while disconnected. The briefing keeps it if already sent.
        if self._scene_craft_note:
            return (*notes, ("scene_craft", self._scene_craft_note))
        return notes

    def _get_architect_wisdom(self) -> str:
        """
        Proje kök dizininde ARCHITECT.md veya .claude.md varsa okur.
        Bu dosya proje kurallarını (naming convention, patterns vb.) içerir.
        """
        if not self.workspace_path:
            return ""
        wisdom_paths = ["ARCHITECT.md", ".claude.md", "CLAUDE.md"]
        for p in wisdom_paths:
            full_path = os.path.join(self.workspace_path, p)
            if os.path.exists(full_path):
                try:
                    with open(full_path, "r", encoding="utf-8") as f:
                        content = f.read()
                        return f"\n\n[Project rules ({p})]\n{content}\n"
                except Exception as e:
                    logger.warning(f"Wisdom dosyası okunamadı ({p}): {e}")
        return ""

    async def _reset_session_for(self, provider: str) -> None:
        """CLI değişiminde hedef provider'ın bu sohbete ait canlı session'ını kapatır.
        Böylece bir sonraki tur 'ilk tur' sayılır ve tam transcript (self.context)
        yeniden enjekte edilir → yeni CLI aradaki turları da görüp kaldığı yerden devam eder."""
        if self.conversation_id is None:
            return
        try:
            if provider in ("cursor", "copilot", "opencode", "kimi"):
                from providers.oneshot_cli import close_session as _close_oneshot
                await _close_oneshot(provider, self.conversation_id)
                logger.info(f"[handoff] {provider} session resetlendi (CLI değişimi)")
                return
            live = None
            if provider == "codex":
                from providers.codex_session import close_session, _SESSIONS
                live = _SESSIONS.get(self.conversation_id)
            elif provider == "agy":
                from providers.agy_session import close_session
            else:
                from providers.claude_sdk_session import close_session, _SESSIONS
                live = _SESSIONS.get(self.conversation_id)
            if _session_has_running_work(live):
                # Closing would kill the background work (owner red line): keep
                # the session and hand it the transcript on its next message.
                live._handoff_pending = True
                name = "Codex" if provider == "codex" else "Claude"
                self.session_defer_notice = "\n".join(filter(None, (
                    self.session_defer_notice,
                    f"Arka plan işleri sürdüğü için önceki {name} oturumu kapatılmadı; "
                    f"aradaki konuşma ona bu mesajla iletildi.")))
                logger.info(f"[handoff] {provider} session korunuyor (arka plan işi sürüyor) "
                            f"→ tam transcript bir sonraki mesajla verilecek")
                return
            await close_session(self.conversation_id)
            logger.info(f"[handoff] {provider} session resetlendi (CLI değişimi) → tam transcript yeniden enjekte edilecek")
        except Exception as e:
            logger.warning(f"[handoff] {provider} session reset hatası: {e}")

    def _approval_prompt(self, tool_name: str, tool_args: dict) -> str | None:
        """Onay kartı gerekiyorsa kartta gösterilecek metni, gerekmiyorsa None döner.

        2026-07-27 denetiminde ölçülen asimetri: `rm dosya` onay kartı çıkarıyor
        ama aynı dosyayı silen `delete_file` çıkarmıyordu — model, kapıyı geçmek
        yerine kapısı olmayan aracı seçebiliyordu. İki araç aynı geri alınamaz
        etkiyi üretiyorsa aynı kapıdan geçmeliler.

        `write_file` BİLEREK kapsam dışı: kod yazmak ürünün asıl işi ve her
        yazımda onay istemek kullanıcıyı refleks-onaya alıştırır — bu kapıyı
        güçlendirmez, tamamen değersizleştirir. Silme ise seyrek ve geri alınamaz.
        A write OUTSIDE the workspace is the exception (owner decision, 4 Nov
        2026): it gets the card, and file_tools.write_file runs it only for the
        one path this decision let through.

        Global auto mode shows no card on any path (owner decision, 25 Sep 2026).
        Balanced mode (Burak, 27 Sep 2026), and any mode this code does not
        know, asks action_risk: a critical command, any delete, and a write
        outside the workspace or to a protected path (.git, ProjectSettings,
        Packages/manifest.json, agent config ...) get a card.
        Read live rather than from `self.generation_mode` so a flip bites on
        the very next call of a running turn.
        """
        from agentic import approval_mode
        self._approval_risk = None
        # Handed to `_approval_gate` the way `_approval_risk` is, for the card list.
        self._approval_subject = (tool_name, tool_args)
        # Read-only: no card, `_execute_tool_with_approval` refuses the write.
        if getattr(self, "read_only", False):
            return None
        if tool_name == "write_file":
            import action_risk
            # Gamachine's own key/token files: file_tools refuses them in every
            # mode, so a card would only ask for something that cannot happen.
            if action_risk.gamachine_secret_target(tool_args.get("file_path"), self.workspace_path or ""):
                return None
        mode = approval_mode.current_mode()
        if mode == "auto":
            return None
        return self._balanced_approval_prompt(tool_name, tool_args, mode)

    def _balanced_approval_prompt(self, tool_name: str, tool_args: dict, mode: str) -> str | None:
        from agentic import approval_mode
        workspace = self.workspace_path or ""
        if tool_name == "run_command":
            command = tool_args.get("command", "")
            action = {"kind": "shell", "command": command, "cwd": workspace, "workspace": workspace}
            text = command
        elif tool_name == "delete_file":
            action = {"kind": "file_delete", "paths": [tool_args.get("file_path")]}
            text = f"delete_file {tool_args.get('file_path', '?')}"
        elif tool_name == "write_file":
            action = {"kind": "file_write", "paths": [tool_args.get("file_path")],
                      "workspace": workspace}
            text = f"write_file {tool_args.get('file_path', '?')}"
        else:
            # Reads, screenshot and mail never ask.
            return None
        decision = approval_mode.needs_card(action, mode=mode)
        if not decision.card:
            return None
        self._approval_risk = (decision.reason, decision.detail)
        return text

    @contextlib.contextmanager
    def _approval_gate(self, command_text: str):
        """Owns one approval gate for as long as the caller is inside the block.

        Why a context manager rather than the open/await pair this replaced:
        cleanup used to live in `_await_approval`'s `finally`, and the caller
        has to YIELD the approval event before waiting — the answer arrives over
        a separate HTTP route and cannot come before the client has seen the
        card. A client that closed the stream while the generator was suspended
        on that yield therefore never reached the wait, and both registry
        entries stayed behind; a late answer could then flip an abandoned gate to
        approved with nobody left to consume it. Wrapping the yield makes the
        generator's own unwind run the cleanup.

        The id is drawn until it is unused: the previous 10-hex-character id was
        written into both registries without checking, so two concurrent turns
        that drew the same value shared one slot and one turn could be resumed
        by the other's answer.

        `_APPROVAL_RESULTS` is seeded False; of the three copies this replaced
        only the Gemini one did that, the other two relied on a missing key.
        """
        # Bounded on purpose: a `while taken: redraw` loop never ends if the id
        # source keeps returning the same value, which is exactly what a test
        # that pins `uuid4` does — a guard against collisions must not become a
        # hang of its own.
        gate_id = uuid.uuid4().hex
        if gate_id in _APPROVAL_GATES:
            for _suffix in range(1, 1000):
                _candidate = f"{gate_id}-{_suffix}"
                if _candidate not in _APPROVAL_GATES:
                    gate_id = _candidate
                    break
        risk = getattr(self, "_approval_risk", None)
        self._approval_risk = None
        subject_tool, subject_args = getattr(self, "_approval_subject", None) or (None, None)
        self._approval_subject = None
        payload = {"command": command_text, "gate_id": gate_id}
        if risk:
            payload["risk_reason"], payload["risk_detail"] = risk
        _register_gate(gate_id, self.conversation_id, tool=subject_tool, summary=command_text,
                       params=subject_args, risk=risk[0] if risk else None,
                       display_payload=payload, timeout_s=APPROVAL_TIMEOUT_S)
        try:
            yield (AgentEvent("command_approval_needed", payload), gate_id)
        finally:
            # RESULTS'ı da düşür: yazan taraf conversation_routes, temizleyen
            # yoktu → gate_id başına kalıcı girdi birikiyordu.
            _release_gate(gate_id)

    async def _await_approval(self, gate_id: str) -> "_ApprovalDecision":
        """Waits for the user's answer. Anything other than an explicit yes is a no.

        Fail-closed, but it does not invent a decision the user never made: a
        timeout and an internal failure each carry their own summary. The three
        copies this replaced all told the model "user rejected" whatever
        happened, so a waiter that crashed looked exactly like a refusal — and
        the model then reasoned on a rejection that never occurred.

        `except Exception` is deliberately narrow: two of the copies used a bare
        `except:`, which also swallowed the CancelledError raised when the user
        presses Stop and let the run continue.
        """
        event = _APPROVAL_GATES.get(gate_id)
        if event is None:
            logger.warning("Onay kapısı kaydı bulunamadı: %s", gate_id)
            return _ApprovalDecision(False, "❌ Onay kaydı bulunamadı, araç çalıştırılmadı.")
        try:
            await asyncio.wait_for(event.wait(), timeout=APPROVAL_TIMEOUT_S)
        except asyncio.TimeoutError:
            _mark_timed_out(gate_id)
            return _ApprovalDecision(False, "❌ Onay süresi doldu, araç çalıştırılmadı.")
        except Exception:
            logger.exception("Onay beklenirken hata")
            return _ApprovalDecision(False, "❌ Onay alınamadı (iç hata), araç çalıştırılmadı.")
        if bool(_APPROVAL_RESULTS.get(gate_id, False)):
            return _ApprovalDecision(True, "")
        return _ApprovalDecision(False, "❌ Kullanıcı tarafından reddedildi.")

    async def _execute_tool_with_approval(
        self, tool_name: str, tool_args: dict
    ) -> tuple[dict, list]:
        """
        Tool'u çalıştırır ve (result_dict, extra_events) döndürür.

        The shared _api_loop handles dangerous-command approval before calling
        this method; denied calls never reach it. Asking here again would cause
        duplicate prompts. The (result, extra_events) signature is preserved for
        existing callers.
        """
        if getattr(self, "read_only", False) and not _read_only_tool_allowed(tool_name, tool_args):
            logger.warning("[read-only] conv=%s refused %s", self.conversation_id, tool_name)
            return {"success": False, "error": _READ_ONLY_REFUSAL}, []
        if is_async_tool(tool_name):
            return await execute_tool_async(
                tool_name, tool_args, self.workspace_path, self.conversation_id), []
        outside = _outside_write_target(tool_name, tool_args, self.workspace_path)
        if outside:
            # The approval decision above let this one path through (card or
            # auto mode). Called directly, not through execute_tool: that one
            # glues every path not starting with "/" onto the workspace, which
            # turns a Windows "C:\..." target into a name inside it.
            from tools import file_tools
            token = file_tools.OUTSIDE_WRITE_ALLOWED.set(outside)
            try:
                return await asyncio.to_thread(
                    file_tools.write_file, tool_args.get("file_path"),
                    tool_args.get("content", ""), self.workspace_path), []
            finally:
                file_tools.OUTSIDE_WRITE_ALLOWED.reset(token)
        result = await asyncio.to_thread(
            execute_tool, tool_name, tool_args, self.workspace_path, self.conversation_id
        )
        return result, []

    def _identity_note(self) -> str:
        """Modelin kendini DOĞRU tanıması için system prompt'a eklenir. LLM'ler hangi model
        olduklarını güvenilir bilmez (ör. GLM 'ben Claude'um' diyebilir). Sadece API
        sağlayıcılarında; CLI/abonelik ve ollama'da kimlik zaten net."""
        if self.provider_type in ("subscription", "ollama"):
            return ""
        return (f"\n\n[Your identity] You are the model '{self.model_name}', running through "
                f"the '{self.provider_type}' provider. If asked who you are or which model you "
                f"are, say exactly this; do not claim to be a different model.")

    def _tool_definitions(self) -> list:
        """Every tool definition this runner offers the model."""
        defs = _all_tool_definitions()
        if getattr(self, "read_only", False):
            defs = [t for t in defs if _read_only_tool_declared(t["name"])]
        return defs

    async def _await_provider(
        self, istek: "asyncio.Task", *, iptal_edilebilir: bool = True,
        deltas: "asyncio.Queue | None" = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Sağlayıcı isteği beklenirken kalp atışı yayar; tur ölürse isteği iptal eder.

        ÜÇ döngünün de buradan geçmesi kasıtlı. Kalp atışı ilk yazımında yalnız
        OpenAI-uyumlu isteğin etrafına konmuştu; Gemini bloklayan SDK çağrısını
        `asyncio.to_thread` ile, Anthropic `messages.create`'i doğrudan bekliyor
        ve ikisi de sessiz kalıyordu (denetim, 30 Ağu 2026). Bu deponun adı
        konmuş yinelenen arızası tam olarak bu: kapı bir dala konuyor, diğerleri
        açık kalıyor — o yüzden bekleme mantığı üç yerde değil, burada.

        `finally` iptali ikinci bir bulgunun cevabı: tüketici generator'ı
        kapattığında (kullanıcı "Durdur"a bastığında oluyor) isteği kimse
        iptal etmiyordu ve sağlayıcı çağrısı sahipsiz olarak 300 sn'lik zaman
        aşımına kadar koşmaya devam ediyordu. Art arda durdurulan turlar bu
        istekleri biriktiriyordu.

        `iptal_edilebilir=False` Gemini için: iş `asyncio.to_thread` ile havuz
        thread'inde ve `Task.cancel()` o thread'e ULAŞMIYOR — iptal etmek
        bloklayan çağrıyı durdurmaz, yalnız sonucunu hiç kimsenin okumadığı bir
        `CancelledError`'a çevirir. İptal etmiyoruz ki thread'in istisnası
        sessizce yutulmuş olmasın; beklemenin sesli olması yine de kazanılıyor.
        Bunun bedeli o dalda ayrıca ödeniyor: iptal edilemeyen istek sahipsiz
        kalmasın diye sonucunu okuyan bir done-callback bağlanıyor (aşağıya bak).
        """
        gecen = 0.0
        # `deltas`: text fragments a streaming request pushes while it runs; each
        # batch becomes a `text` event as it arrives (the renderer appends them,
        # the final `response` replaces the whole). A delta resets the silence count.
        getter = None
        try:
            while True:
                if deltas is not None and getter is None:
                    getter = asyncio.ensure_future(deltas.get())
                biten, _ = await asyncio.wait({istek, *([getter] if getter else [])},
                                              timeout=_KALP_ATISI_SN,
                                              return_when=asyncio.FIRST_COMPLETED)
                if getter is not None and getter in biten:
                    parca = [getter.result()]
                    getter = None
                    while not deltas.empty():
                        parca.append(deltas.get_nowait())
                    gecen = 0.0
                    yield AgentEvent("text", {"content": "".join(parca)})
                if istek in biten:
                    if deltas is not None and not deltas.empty():
                        parca = []
                        while not deltas.empty():
                            parca.append(deltas.get_nowait())
                        yield AgentEvent("text", {"content": "".join(parca)})
                    return
                if biten:
                    continue
                gecen += _KALP_ATISI_SN
                yield AgentEvent("status", {"detail": (
                    f"⏳ {self.model_name} {gecen:g} sn'dir yanıt vermedi — sağlayıcı "
                    f"hâlâ işliyor (Durdur ile iptal edebilirsin)"
                )})
        finally:
            if getter is not None and not getter.done():
                getter.cancel()
            # `done()` ise DOKUNULMAZ: biten bir isteğin sonucunu (ya da
            # istisnasını) çağıran `result()` ile okuyor, burada beklemek onu
            # yutardı. Yalnız gerçekten askıda kalmış bir istek iptal edilir.
            if not istek.done():
                if iptal_edilebilir:
                    istek.cancel()
                    try:
                        await istek
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        # Tur artık yok; bu istisnayı anlatacak bir kullanıcı da yok.
                        # Yine de kayda geçiyor — sessizce yutulan hata bu depoda
                        # ayrı bir bulgu sınıfı.
                        logger.debug("[provider] iptal edilen istek hata ile bitti",
                                     exc_info=True)
                else:
                    # Gemini: the blocking SDK call sits in a pool thread and
                    # NOTHING here can stop it — `Task.cancel()` does not reach
                    # a thread, and `to_thread` has no interruption point. That
                    # stays impossible, so the task legitimately outlives the
                    # turn; what is fixable is OWNERSHIP. Without this callback
                    # the abandoned task's outcome is never retrieved, so a
                    # provider failure after a stopped turn is either lost or
                    # resurfaces later as an unattributable asyncio warning.
                    # The callback fires whenever the thread finishes, costs
                    # nothing while it runs, and keeps a reference to the task
                    # alive so the loop cannot drop it half-finished.
                    istek.add_done_callback(_consume_abandoned_request)

    async def _prepare_videos(self, user_message: str) -> "tuple[str, list[dict]]":
        """Videoları (yerel dosya + mesaja YAPIŞTIRILAN URL) kare data-URI'leri + transkripte
        çevirip mevcut görsel hattına enjekte eder. Kareler self.images'a katılır (sağlayıcı
        yolları DEĞİŞMEZ), transkript+bağlam bloğu user_message'ın başına eklenir. URL'ler
        ayrı UI'dan değil doğrudan mesaj metninden otomatik yakalanır.

        Returns (message, warnings). Failure is still SOFT — a video error must
        not kill the chat — but no longer SILENT: the second item is a list of
        dicts to be emitted as `warning` events. Before this, every exception
        collapsed into one text string and NO event reached the user, so a
        missing program and a dead link looked identical on screen.
        """
        from providers import video_extract
        videos = list(self.videos or [])
        for _u in video_extract.detect_video_urls(user_message):
            videos.append({"kind": "url", "url": _u})
        if not videos:
            return user_message, []
        blocks, all_uris, warnings = [], [], []
        for src in videos:
            # One stop switch per video. `asyncio.to_thread` hands the work to a
            # pool thread, and cancelling the AWAIT does not reach that thread:
            # the audit (30 Aug 2026) measured a stopped chat leaving yt-dlp
            # downloading and its temp directory live until the 600-second
            # subprocess timeout, so repeated cancelled turns kept consuming
            # executor threads, bandwidth and workspace disk.
            cancel = video_extract.ExtractionCancel()
            try:
                res = await asyncio.to_thread(
                    video_extract.extract, src, self.workspace_path,
                    f"vid_conv{self.conversation_id}", cancel, language=self.language)
                all_uris.extend(res.frame_data_uris)
                blocks.append(video_extract.build_video_block(res.meta, res.transcript))
            except asyncio.CancelledError:
                # Kills the live ffmpeg/yt-dlp child and drops the per-video temp
                # directory BEFORE the cancellation continues upward — leaving an
                # orphaned subprocess behind would only move the leak. Cancelling
                # the turn is not a video failure, so no warning is emitted.
                cancel.cancel()
                raise
            # The raw detail stays in the log on both branches. What leaves the
            # backend — to the renderer, to the stored history, and into the
            # model's own prompt — is the stage and the error kind: a subprocess
            # failure's text is its whole argv, carrying the home directory, the
            # workspace path and the URL with its query string.
            except video_extract.VideoPipelineError as e:
                logger.warning(f"[video] aşama={e.stage} kod={e.code}: {e.detail}")
                warnings.append({"code": e.code, "message": e.message,
                                 "detail": e.client_detail})
                blocks.append(f"\n\n[VİDEO] Bir video işlenemedi ({e.message}). Metinle devam et.\n")
            except Exception as e:
                # An unclassified error must be visible too, otherwise the silence
                # comes back through exactly the hole we just closed.
                logger.warning(f"[video] sınıflandırılmamış çıkarım hatası: {e}", exc_info=True)
                _msg = video_extract.pick_text(
                    self.language,
                    "Video işlenemedi; video atlandı, sohbet metinle sürüyor.",
                    "The video could not be processed; the video was skipped and the chat "
                    "continues with text.")
                warnings.append({
                    "code": "video_extract_failed",
                    "message": _msg,
                    "detail": f"aşama: bilinmiyor · {type(e).__name__}",
                })
                blocks.append(f"\n\n[VİDEO] Bir video işlenemedi ({_msg}). Metinle devam et.\n")
        if all_uris:
            self.images = (self.images or []) + all_uris
        message = ("".join(blocks) + "\n" + user_message) if blocks else user_message
        return message, warnings

    @contextlib.contextmanager
    def _staged_cli_files(self, tag: str, *, codex=False):
        from providers._attachments import cleanup_dir, materialize_files, materialize_images, prepare_cli_attachments

        image_paths, active_dir = materialize_images(self.images, self.workspace_path, tag)
        try:
            entries, active_dir, errors = materialize_files(
                self.files, self.workspace_path, tag, turn_dir=active_dir,
                language=getattr(self, "language", "tr"),
            )
            warnings = [
                AgentEvent("warning", {
                    "code": err["code"],
                    "message": err["message"],
                    "detail": err["name"],
                })
                for err in errors
            ]
            suffix = prepare_cli_attachments(active_dir, image_paths, entries, codex=codex)
            if errors:
                refused_lines = "\n".join(
                    f"[DOSYA EKLENEMEDİ: {err['name']} — {err['message']}]"
                    for err in errors
                )
                suffix = f"{suffix}\n\n{refused_lines}" if suffix else f"\n\n{refused_lines}"
            yield image_paths, entries, suffix, warnings, errors
        finally:
            cleanup_dir(active_dir)

    @contextlib.contextmanager
    def _staged_api_files(self, tag: str):
        from providers._attachments import build_api_file_blocks, cleanup_dir, materialize_files

        entries, active_dir, errors = materialize_files(
            self.files, self.workspace_path, tag,
            language=getattr(self, "language", "tr"),
        )
        try:
            blocks = build_api_file_blocks(entries)
            warnings = [
                AgentEvent("warning", {
                    "code": err["code"],
                    "message": err["message"],
                    "detail": err["name"],
                })
                for err in errors
            ]
            if errors:
                blocks.extend(
                    f"[DOSYA EKLENEMEDİ: {err['name']} — {err['message']}]"
                    for err in errors
                )
            yield entries, blocks, warnings, errors
        finally:
            cleanup_dir(active_dir)

    async def run(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        """Turun MODUNU kaydeder, sonra asıl döngüyü çalıştırır.

        Neden ince bir sarmalayıcı: unityMCP onay kapısı (K1) ayrı bir süreçte
        ve tur anahtarını taşıyamıyor, dolayısıyla "şu an Auto turu koşuyor mu"
        sorusuna backend'in cevap verebilmesi gerekiyor. Kayıt tek bir yerde
        duruyor çünkü sağlayıcı başına kaydetmek (bugün yalnız OpenCode'da
        olduğu gibi) diğer sekiz yolu sessizce dışarıda bırakırdı.

        `with` bilerek: `run` bir async generator ve tüketici onu erken
        kapatabiliyor (kullanıcı "Durdur"a bastığında oluyor). `try/finally`
        yerine bağlam yöneticisi, istisna ve generator kapanışının ikisinde de
        sayacı düşürüyor — açık kalan bir sayaç, tur bittikten sonra da
        oto-onay veren bir pencere demekti.
        """
        from agentic.approval_policy import ambient_turn
        from agentic.team_inbox import team_turn
        conversation_id = getattr(self, "conversation_id", None)
        with (
            team_turn(conversation_id, getattr(self, "team_depth", 0)),
            ambient_turn(self.workspace_path or ".", getattr(self, "generation_mode", "auto"),
                         conversation_id, getattr(self, "mail_depth", 0)),
        ):
            await self._prepare_agent_guide()
            _harness_token = harness_notes.set_run_context(
                provider_type=self.provider_type, model_name=self.model_name,
                language=getattr(self, "language", "tr"), read_only=bool(getattr(self, "read_only", False)))
            try:
                async with contextlib.aclosing(self._run_inner(user_message)) as events:
                    async for event in events:
                        yield event
            finally:
                harness_notes.reset_run_context(_harness_token)

    async def _run_inner(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        """
        Agentic loop'u çalıştırır. Her adımda AgentEvent yield eder.
        """
        if getattr(self, "read_only", False):
            # Video extraction downloads and writes frames under the workspace.
            _video_warnings = []
        else:
            user_message, _video_warnings = await self._prepare_videos(user_message)
        # Video warnings are emitted BEFORE the provider branch: `_prepare_videos`
        # runs for every provider, so emitting here closes all nine paths at once —
        # putting it inside the branches would again close only one.
        for _w in _video_warnings:
            yield AgentEvent("warning", _w)
        _side = getattr(self, "side_turn", None)
        if _side is not None and self.provider_type != "subscription":
            # API loops keep no session: every side turn carries all its parts.
            user_message = _side.text(full=True)
            self.context = _SIDE_API_CONTEXT
        if self.provider_type != "subscription":
            await lazy_sdk.load_for(self.provider_type)
        if self.provider_type == "google":
            stream = self._run_gemini(user_message)
        elif self.provider_type == "anthropic":
            stream = self._run_anthropic(user_message)
        elif self.provider_type in ("openai", "openrouter", "deepseek", "groq", "moonshot", "z-ai", "nvidia"):
            stream = self._run_openai(user_message)
        elif self.provider_type == "subscription":
            # claude-* → kalıcı interaktif SDK session (native onay + AskUserQuestion + skill/slash).
            # codex (gpt-*) → kalıcı app-server session (native onay). agy → disk-resume CLI.
            # cursor/copilot/opencode → one-shot + resmi resume; Kimi → transcript'li one-shot.
            _cur = subscription_family(self.model_name)

            # CLI'lar arası "kaldığı yerden devam": provider değiştiyse hedef CLI'ın
            # (varsa) bayat session'ını kapat → ilk-tur enjeksiyonu tetiklenir, tam
            # transcript (self.context) yeniden verilir → aradaki turları da görür.
            if self.conversation_id is not None:
                _prev = _LAST_SUB_PROVIDER.get(self.conversation_id)
                if _prev and _prev != _cur:
                    await self._reset_session_for(_cur)
                _LAST_SUB_PROVIDER[self.conversation_id] = _cur

            if _cur == "codex":
                stream = self._run_codex_session(user_message)
            elif _cur == "agy":
                stream = self._run_agy_session(user_message)
            elif _cur in ("cursor", "copilot", "opencode", "kimi"):
                stream = self._run_oneshot_cli_session(user_message, _cur)
            else:
                stream = self._run_claude_session(user_message)
        else:
            # Diğer provider'lar için basit fallback (function calling yok)
            stream = self._run_simple(user_message)
        async with contextlib.aclosing(stream) as events:
            async for event in events:
                yield event

    # ═══════════════════════════════════════════════
    # GEMINI AGENTIC LOOP (Native Function Calling)
    # ═══════════════════════════════════════════════
    async def _run_gemini(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        events = _guarantee_terminal(self._gemini_loop(user_message), self.model_name)
        try:
            async for _ev in events:
                yield _ev
        finally:
            # Closing this wrapper early must reach _api_loop now, so its MCP
            # server processes stop before the caller moves on.
            await events.aclose()

    def _api_system_instruction(self, toolset=None):
        fallback = "Turkish" if self.language == "tr" else "English"
        parts = [SYSTEM_PROMPT,
                 "[Language]\nReply in the language of the user's latest message; when it "
                 f"cannot be told, reply in {fallback}."]
        if getattr(self, "api_history", None) is None:
            # No stored history handed over (side questions, direct callers): the
            # context text is all this run has.
            if self.context:
                parts.append(f"[Context]\n{self.context}")
        elif getattr(self, "api_memory", ""):
            parts.append(f"[Earlier conversation summary]\n{self.api_memory}")
        system = "\n\n".join(parts)
        guide = toolset.with_guide(self._agent_guide) if toolset is not None else self._agent_guide
        # Rebuilt per request and never stored in history: the current notes every time.
        note = "\n\n".join(text for _, text in self._turn_notes() if text)
        return (system + "\n\n" + guide + (f"\n\n{note}" if note else "")
                + self._get_architect_wisdom() + self._identity_note())

    async def _api_loop(self, adapter, user_message):
        # Read-only runs get no computer/browser tools at all.
        toolset = None
        if not getattr(self, "read_only", False):
            from agentic.stdio_toolset import StdioToolset
            toolset = StdioToolset(self.conversation_id)
        try:
            async with contextlib.aclosing(self._api_turns(adapter, user_message, toolset)) as turns:
                async for event in turns:
                    yield event
        finally:
            if toolset is not None:
                await toolset.aclose()

    def _record_context(self, used: int, window: int) -> None:
        self._ctx_used = used
        if self.conversation_id is not None and window > 0:
            _API_CONTEXT_READINGS[self.conversation_id] = {
                "used": used, "window": window, "percent": 100.0 * used / window,
                "model": self.model_name, "provider": self.provider_type}

    async def _before_request(self, adapter, iteration: int, window: int):
        """Per-iteration hook, run before every provider request of the API loop.

        Today it compacts the conversation once the last request used
        `AUTO_COMPACT_SHARE` of the window; later work (mid-turn messages, job
        wakes) hooks in here too.
        """
        from agentic import api_compaction
        if getattr(adapter, "items", None) is None or window <= 0:
            return
        if self._ctx_used < api_compaction.AUTO_COMPACT_SHARE * window:
            return
        cut = api_compaction.plan_cut(adapter.items, adapter.is_assistant, adapter.first)
        if cut is None:
            logger.warning("API loop %s: context at %s/%s tokens but nothing old enough to "
                           "compact", self.model_name, self._ctx_used, window)
            return
        yield AgentEvent("status", {"detail": "🗜️ Bağlam dolmak üzere — eski turlar özetleniyor"})
        rendered = [adapter.render(item) for item in adapter.items[adapter.first:cut]]
        # The stored summary is not among the items (it rides in the system
        # instruction) and the new one replaces it: carry it, as /compact does.
        prompt = api_compaction.summary_prompt(rendered, prior=getattr(self, "api_memory", ""),
                                               budget_chars=int(window * 2))
        try:
            summary = await api_compaction.summarize(self.provider_type, self.api_key,
                                                     self.model_name, prompt)
        except Exception as exc:
            from secret_redaction import redact_secrets
            logger.warning("API loop compaction failed: %s", redact_secrets(str(exc)))
            summary = ""
        if not summary:
            yield AgentEvent("warning", {"message": (
                "Bağlam özetlenemedi; tur özetsiz sürüyor ve bağlam sınırına takılabilir.")})
            self._ctx_used = 0
            return
        through = adapter.fold(cut, api_compaction.summary_message(summary))
        store = getattr(self, "compaction_store", None)
        if store is not None:
            try:
                await asyncio.to_thread(store, summary, through)
            except Exception:
                logger.exception("API loop compaction summary not stored")
        self._ctx_used = sum(len(adapter.render(item)) for item in adapter.items) // 4
        yield AgentEvent("status", {"detail": "🗜️ Eski turlar özetlendi, devam ediliyor"})

    async def _api_turns(self, adapter, user_message, toolset):
        preflight = adapter.preflight(self)
        if preflight is not None:
            yield preflight
            return
        with self._staged_api_files(f"api_conv{self.conversation_id}") as staged:
            file_entries, file_blocks, file_warnings, file_errors = staged
            for warning in file_warnings:
                yield warning
            if file_errors and not file_entries and not user_message.strip() and not (self.images or []):
                yield AgentEvent("error", {
                    "code": "user_file_refused",
                    "message": "; ".join(e["message"] for e in file_errors),
                })
                return
            self._api_file_blocks = tuple(file_blocks)
            try:
                async with contextlib.aclosing(self._api_turns_inner(adapter, user_message, toolset)) as turns:
                    async for event in turns:
                        yield event
            finally:
                self._api_file_blocks = ()

    def _lane_compile_server(self):
        from agentic import subagents

        lane = subagents.editorless_workspace(self.conversation_id)
        if lane is None or getattr(self, "read_only", False):
            return None
        from mcp.server.mcpserver import MCPServer
        from unity_ai_mcp.tools.compile_check_tools import register_compile_check_tools

        server = MCPServer(name="lane-compile")
        register_compile_check_tools(server, lambda: lane)
        return server

    async def _api_turns_inner(self, adapter, user_message, toolset):
        from secret_redaction import redact_secrets
        from providers import model_catalog

        compile_server = self._lane_compile_server()
        compile_defs = {}
        if compile_server is not None:
            compile_defs = {tool.name: {
                "name": tool.name, "description": tool.description,
                "parameters": tool.input_schema,
            } for tool in await compile_server.list_tools()}

        images = []
        for image in self.images or []:
            try:
                mime, data = _split_data_url(image)
                if (not image.startswith(f"data:{mime};") or ";base64," not in image
                        or not data):
                    raise ValueError("Expected a base64 data URL")
                images.append((mime, data))
            except (AttributeError, TypeError, ValueError):
                logger.warning("Skipping invalid initial image data URL")
        if toolset is not None:
            await toolset.sync()
        system = self._api_system_instruction(toolset)
        adapter.prepare(self, system, user_message, images)
        window = model_catalog.context_window(self.provider_type, self.model_name)
        # Until the first usage arrives, a chars/4 estimate of what is about to
        # be sent: a long stored history is compacted before the first request.
        self._ctx_used = 0
        if getattr(adapter, "items", None) is not None:
            self._ctx_used = (len(system) + sum(len(adapter.render(i)) for i in adapter.items)) // 4
        turn_t0 = time.time()
        totals = {"input": 0, "output": 0, "read": 0, "write": 0}
        cost = 0.0
        _progress = _ProgressGuard()
        for iteration in range(MAX_ITERATIONS):
            logger.info("API loop %s iteration %s", self.provider_type, iteration + 1)
            async for event in self._before_request(adapter, iteration, window):
                yield event
            if toolset is not None:
                # A switch flipped since the last request takes effect on this one.
                await toolset.sync()
            definitions = toolset.definitions() if toolset is not None else []
            with run_tool_definitions([*definitions, *compile_defs.values()]):
                adapter.refresh_tools(self)
            response = None
            last_error = ""
            streamed = False
            for retry in range(3):
                deltas = asyncio.Queue()
                adapter.on_text = deltas.put_nowait
                try:
                    request = asyncio.create_task(adapter.request(self))
                    async with contextlib.aclosing(self._await_provider(
                            request, iptal_edilebilir=adapter.iptal_edilebilir,
                            deltas=deltas)) as waiting:
                        async for event in waiting:
                            streamed = streamed or event.type == "text"
                            yield event
                    response = request.result()
                    break
                except Exception as e:
                    raw_error = str(e).lower()
                    error = redact_secrets(str(e))
                    # Text already on screen would be repeated by a retry.
                    code = None if streamed else provider_retry_code(raw_error)
                    no_tools = "function calling is not enabled" in raw_error
                    logger.error("Provider %s failed: %s", self.provider_type, error,
                                 exc_info=not code or no_tools)
                    if no_tools:
                        yield AgentEvent("error", {
                            "code": "model_no_tools", "model": self.model_name,
                            "message": (
                                f"`{self.model_name}` modeli araç çağırmayı desteklemiyor, "
                                "bu yüzden Unity/dosya araçlarını kullanamıyor. Araç gerektiren "
                                "işler için araç çağırabilen bir model seç."
                            )})
                        return
                    if not code:
                        yield AgentEvent("error", {"message": f"{adapter.error_prefix} {error}"})
                        return
                    last_error = code
                    wait_time = (retry + 1) * 10
                    yield AgentEvent("status", {"detail": (
                        f"🚦 {adapter.label} {code} döndü "
                        f"({'kota/hız sınırı' if code == '429' else 'servis meşgul'}) — "
                        f"{wait_time} sn bekleniyor, deneme {retry + 1}/3"
                    )})
                    await asyncio.sleep(wait_time)

            if response is None:
                if adapter.label == "Google":
                    explanation = {
                        "429": "Google kota/hız sınırı nedeniyle üç denemede de isteği reddetti. "
                               "Bir süre bekleyip tekrar dene ya da başka bir modele geç.",
                        "503": "Google servisi üç denemede de meşgul döndü (503). Bu geçici; "
                               "birazdan tekrar dene.",
                    }.get(last_error, "Sağlayıcıya üç denemede de ulaşılamadı.")
                else:
                    explanation = {
                        "429": "Sağlayıcı kota/hız sınırı nedeniyle üç denemede de isteği reddetti. "
                               "Bir süre bekleyip tekrar dene ya da başka bir modele geç.",
                        "503": "Sağlayıcı üç denemede de meşgul döndü (503). Bu geçici; "
                               "birazdan tekrar dene.",
                    }.get(last_error, "Sağlayıcıya üç denemede de ulaşılamadı.")
                yield AgentEvent("error", {
                    "code": {"429": "provider_quota", "503": "provider_unavailable"}.get(
                        last_error, "provider_unreachable"),
                    "message": explanation,
                })
                return

            turn = adapter.view(response)
            totals["input"] += turn.input_tokens
            totals["output"] += turn.output_tokens
            totals["read"] += turn.cache_read
            totals["write"] += turn.cache_write
            # From model_catalog's price table; None (unknown) poisons the sum.
            request_cost = model_catalog.turn_cost_usd(
                self.provider_type, self.model_name, turn.input_tokens, turn.output_tokens,
                turn.cache_read, turn.cache_write)
            cost = None if cost is None or request_cost is None else cost + request_cost
            used = turn.input_tokens + turn.cache_read + turn.cache_write + turn.output_tokens
            if used:
                self._record_context(used, window)
            if turn.malformed:
                yield AgentEvent("error", {
                    "code": "provider_malformed_response",
                    "message": (
                        f"`{self.model_name}` boş bir yanıt döndürdü (hiç seçenek yok). "
                        "Bu sağlayıcı tarafında bir arıza; tekrar dene ya da başka bir "
                        "modele geç."
                    )})
                return
            for thought in turn.thoughts:
                yield AgentEvent("thinking", {"text": thought})
            text = "\n".join(t for t in turn.texts if t)
            if turn.paused and not turn.calls and not turn.truncated:
                # A server tool paused the turn: its content goes back and the
                # same turn continues on the next request.
                adapter.append_assistant(turn)
                if text and not streamed:
                    yield AgentEvent("text", {"content": text})
                continue
            if turn.truncated or not turn.calls:
                yield AgentEvent("turn_usage", {
                    # Same shape as the Claude CLI path: input counts cached input too.
                    "input_tokens": totals["input"] + totals["read"] + totals["write"],
                    "output_tokens": totals["output"],
                    "cache_read_input_tokens": totals["read"],
                    "cache_creation_input_tokens": totals["write"],
                    "cost_usd": cost if cost is None else round(cost, 6),
                    "duration_ms": int((time.time() - turn_t0) * 1000),
                })
                if text or not turn.truncated:
                    if text and not turn.truncated and not streamed:
                        yield AgentEvent("text", {"content": text})
                    yield AgentEvent("response", {"content": text})
                if turn.truncated:
                    for event in _stop_events(iteration + 1, "max_tokens"):
                        yield event
                else:
                    yield _done_event(iteration + 1)
                return

            adapter.append_assistant(turn)
            if text and not streamed:
                yield AgentEvent("text", {"content": text})
            for call in turn.calls:
                _, name, args, _ = call
                yield AgentEvent("tool_call", {
                    "tool": name, "arguments": args, "iteration": iteration + 1,
                })
                decision = None
                approval_text = self._approval_prompt(name, args)
                if approval_text:
                    with self._approval_gate(approval_text) as (gate_event, gate_id):
                        yield gate_event
                        decision = await self._await_approval(gate_id)
                denied = decision is not None and not decision.approved
                images = []
                if denied:
                    result = {"success": False, "summary": decision.summary}
                    summary = decision.summary
                else:
                    if name in compile_defs:
                        from mcp.server.mcpserver.exceptions import ToolError
                        from tools.unity_mcp_tools import _result_to_dict

                        try:
                            result = _result_to_dict(await compile_server.call_tool(name, args))
                        except ToolError as exc:
                            result = {"success": False, "error": str(exc)}
                    elif toolset is not None and toolset.owns(name):
                        result = await toolset.call(name, args)
                    else:
                        result, _ = await self._execute_tool_with_approval(name, args)
                    image = result.pop("image_base64", None)
                    if image:
                        images.append(image)
                    images.extend(result.pop("additional_images_base64", []))
                    summary = self._summarize_result(name, result)
                result_str = json.dumps(result, ensure_ascii=False)
                if not denied and not is_full_play_run(name, args):
                    result_str = _cut_tool_result(result_str)
                yield AgentEvent("tool_result", {
                    "tool": name, "success": result.get("success", False), "summary": summary,
                })
                adapter.append_result(call, result_str, images)
                _progress.record(name, args, result)
                if _progress.stalled:
                    break
            adapter.finish_results()
            if _progress.stalled:
                for event in _stop_events(iteration + 1, "no_progress", _progress.repeated_tool):
                    yield event
                return
        for event in _stop_events(MAX_ITERATIONS, "max_iterations"):
            yield event


    def _gemini_loop(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        return self._api_loop(_GeminiAdapter(), user_message)

    # ═══════════════════════════════════════════════
    # ANTHROPIC AGENTIC LOOP (Claude 3.5 Sonnet vb.)
    # ═══════════════════════════════════════════════
    async def _run_anthropic(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        events = _guarantee_terminal(self._anthropic_loop(user_message), self.model_name)
        try:
            async for _ev in events:
                yield _ev
        finally:
            # Closing this wrapper early must reach _api_loop now, so its MCP
            # server processes stop before the caller moves on.
            await events.aclose()

    def _anthropic_loop(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        return self._api_loop(_AnthropicAdapter(), user_message)

    # ═══════════════════════════════════════════════
    # OPENAI AGENTIC LOOP (OpenAI, DeepSeek, vb.)
    # ═══════════════════════════════════════════════
    async def _run_openai(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        events = _guarantee_terminal(self._openai_loop(user_message), self.model_name)
        try:
            async for _ev in events:
                yield _ev
        finally:
            # Closing this wrapper early must reach _api_loop now, so its MCP
            # server processes stop before the caller moves on.
            await events.aclose()

    def _openai_loop(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        adapter = (_OpenAIResponsesAdapter() if _uses_responses_api(self.provider_type, self.model_name)
                   else _OpenAIAdapter())
        return self._api_loop(adapter, user_message)

    # ═══════════════════════════════════════════════
    # BASIT FALLBACK (Function calling olmayan provider'lar)
    # ═══════════════════════════════════════════════
    async def _run_simple(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        """Function calling desteklemeyen provider'lar için basit akış."""
        from ai_providers import AIProviderManager

        with self._staged_api_files(f"simple_conv{self.conversation_id}") as staged:
            file_entries, file_blocks, file_warnings, file_errors = staged
            for w in file_warnings:
                yield w
            if file_errors and not file_entries and not user_message.strip() and not (self.images or []):
                yield AgentEvent("error", {
                    "code": "user_file_refused",
                    "message": "; ".join(e["message"] for e in file_errors),
                })
                return

            yield AgentEvent("thinking", {"text": "Direkt yanıt hazırlıyorum..."})

            try:
                logger.info(f"[AgentRunner] Starting simple run for provider: {self.provider_type}")
                provider = AIProviderManager.get_provider({
                    "provider_type": self.provider_type,
                    "api_key": self.api_key,
                    "model_name": self.model_name,
                })
                provider._agent_guide = self._agent_guide
                provider._language = getattr(self, "language", "tr")

                if file_blocks:
                    joined = "\n\n".join(file_blocks)
                    user_message = f"{user_message}\n\n{joined}" if user_message else joined
                _notes = [text for _, text in self._turn_notes() if text]
                if _notes and not _is_slash_command(user_message):
                    user_message = "\n\n".join(_notes + [user_message])
                prompt = f"{_PRODUCT_PROMPT}\n\n[BAĞLAM]\n{self.context}\n\n[KULLANICI]\n{user_message}"

                if self.provider_type == "subscription":
                    # Pass the mode to subscription agents. Fail closed: every
                    # mode but auto (balanced, and any unknown value) is
                    # interactive.
                    interactive = (getattr(self, 'generation_mode', 'balanced') != 'auto')
                    full_text = ""
                    async for event in provider.analyze_code_with_thinking(prompt, thinking_level=self.thinking_level, cwd=self.workspace_path, interactive=interactive):
                        if event["type"] == "tool_call":
                            yield AgentEvent("tool_call", {"tool": event["tool"], "summary": event["summary"]})
                        elif event["type"] == "thinking":
                            yield AgentEvent("thinking", {"text": event["text"]})
                        elif event["type"] == "error":
                            yield AgentEvent("error", {"message": event["content"]})
                        elif event["type"] == "final":
                            full_text = event["text"]

                    yield AgentEvent("response", {"content": full_text})
                else:
                    if self.thinking_level != "off" and hasattr(provider, "analyze_code_with_thinking"):
                        logger.info(f"[AgentRunner] Requesting thinking response (Level: {self.thinking_level}) at {self.workspace_path}")
                        text, thinking, duration = await asyncio.to_thread(
                            provider.analyze_code_with_thinking, prompt, thinking_level=self.thinking_level, cwd=self.workspace_path
                        )
                        if thinking:
                            yield AgentEvent("thinking", {"text": thinking, "duration_ms": duration})
                    else:
                        logger.info(f"[AgentRunner] Requesting standard analysis from {self.provider_type} at {self.workspace_path}")
                        text = await asyncio.to_thread(provider.analyze_code, prompt, thinking_level=self.thinking_level, cwd=self.workspace_path)

                    logger.info(f"[AgentRunner] Response received ({len(text) if text else 0} chars).")
                    yield AgentEvent("response", {"content": text})

                yield _done_event(1)

            except Exception as e:
                logger.error(f"[AgentRunner] Error in simple run: {str(e)}", exc_info=True)
                yield AgentEvent("error", {"message": str(e)})

    # ═══════════════════════════════════════════════
    # AGY KALICI SESSION (disk-resume + conversation-db okuma)
    # ═══════════════════════════════════════════════
    async def _run_agy_session(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        """Send one stdin turn to the conversation's persistent agy process."""
        from providers.agy_session import get_session
        from secret_redaction import redact_secrets

        session = get_session(
            self.conversation_id, resume_id=self.resume_id,
            cwd=self.workspace_path or ".",
        )
        side_turn = getattr(self, "side_turn", None)
        if side_turn is None:
            session.auto_approve = (self.generation_mode == "auto")
        with self._staged_cli_files(f"agy_conv{self.conversation_id}") as staged:
            image_paths, file_entries, _file_suffix, _file_warnings, _file_errors = staged
            for _w in _file_warnings:
                yield _w
            if _file_errors and not file_entries and not user_message.strip() and not image_paths:
                yield AgentEvent("error", {
                    "code": "user_file_refused",
                    "message": "; ".join(e["message"] for e in _file_errors),
                })
                return
            message = user_message
            resumed_message = None
            if side_turn is not None:
                # A side question runs in the side chat's own agy session (keyed
                # by the side id), never the main chat's, whose agy history it
                # would enter (Burak, 27 Sep 2026). A resumed side conversation
                # already holds the history and the earlier side Q/A.
                message = side_turn.text(full=True)
                resumed_message = side_turn.text(full=False)
            elif self.context:
                resumed_message = user_message
            attachments = ""
            if image_paths:
                attachments = "\n\nAttached images; open these files to inspect them:\n"
                attachments += "\n".join(f"- {path}" for path in image_paths)
            attachments += _file_suffix
            if side_turn is None:
                message = _handoff_message(self.context, user_message, attachments)
            else:
                message += attachments
            if resumed_message is not None:
                resumed_message += attachments
            # The agy session sends the guide and the notes its process lacks.
            session.turn_notes = () if _is_slash_command(user_message) else self._turn_notes()
            turn_complete = False
            session.agent_guide = turn_input.mcp_guide(
                self.conversation_id, session, self._with_subagents(self._agent_guide))
            try:
                async with contextlib.aclosing(session.stream(
                    message, model=self.model_name, cwd=self.workspace_path or ".",
                    side=side_turn is not None, language=self.language,
                    thinking_level=self.effort_level or self.thinking_level or "auto",
                    resumed_message=resumed_message,
                    defer_history=side_turn is None and _defer_history(self.context, user_message),
                )) as events:
                    async for event in events:
                        payload = dict(event)
                        event_type = payload.pop("type", "text")
                        if event_type == "error":
                            detail = (payload.get("message") or payload.get("content")
                                      or payload.get("text") or "agy session failed without details.")
                            payload["message"] = redact_secrets(str(detail))
                        turn_complete = event_type == "done"
                        normalized = _normalize_session_event(event_type, payload)
                        if turn_complete and normalized.resume_id:
                            normalized.resume_id = session.resume_token(normalized.resume_id)
                        yield normalized
                        if event_type == "error":
                            return
            except (asyncio.CancelledError, GeneratorExit):
                if not turn_complete:
                    await session.close()
                raise
            except Exception as exc:
                payload = {"message": f"agy session failed: {redact_secrets(str(exc))}"}
                if getattr(exc, "code", None):
                    # A coded error (AgyStepGateError) lets the UI use its own language.
                    payload.update(exc.params, code=exc.code)
                yield AgentEvent("error", payload)

    # ═══════════════════════════════════════════════
    # CURSOR / COPILOT / OPENCODE / KIMI — one-shot CLI
    # ═══════════════════════════════════════════════
    async def _run_oneshot_cli_session(self, user_message: str, cli_key: str) -> AsyncGenerator[AgentEvent, None]:
        """Cursor/Copilot/OpenCode/Kimi'yi tur bazlı (ephemeral subprocess) sürer.

        Bağlam, CLI'ların RESMİ resume mekanizmasıyla korunur (agy'nin aksine
        ilk üçünde resmi ve çalışır — 2026-07-13 canlı doğrulandı):
          cursor  → --resume <chatId>   (chatId ilk turun event'lerinden yakalanır)
          copilot → --session-id=<bizim uuid> (tur 1) / --resume=<uuid> (sonrası)
          opencode→ -s <sessionID>      (sessionID her event'te gelir)
          kimi    → doğrulanmış resume yok; her tur kırpılmış transcript
        İlk turda (resume anahtarı yokken) tam transcript enjekte edilir;
        sonraki turlarda CLI kendi hafızasından devam eder.
        """
        import re as _re
        from ai_providers import AIProviderManager
        from providers.oneshot_cli import get_session

        def _make_provider(model_name: str):
            p = AIProviderManager.get_provider({
                "provider_type": self.provider_type,
                "model_name": model_name,
                "api_key": getattr(self, "api_key", ""),
            })
            # Every process this provider spawns works for this chat only
            # (cli_base turns it into GAMACHINE_CONVERSATION_ID, if valid).
            p._conversation_id = self.conversation_id
            p._read_only = _read_only
            p._agent_guide = _cli_guide
            p._guide_known = _guide_known
            p._language = getattr(self, "language", "tr")
            p.language = getattr(self, "language", "tr")
            return p

        # Windows command-line limit (32,767 UTF-16 units) minus room for the
        # mcp hint; a side turn is fitted and refused in those units (fits/text).
        # The guide travels in the same argv, so its UTF-16 length comes off the cap.
        _read_only = bool(getattr(self, "read_only", False))
        _guide_known = False
        _cli_guide = self._agent_guide
        if _cli_guide and not _read_only:
            from computer_use import registration as _computer_reg
            from browser_use import registration as _browser_reg
            from connectors import registration as _connectors_reg
            if _computer_reg.stdio_entry() is not None:
                _cli_guide = agent_guide.with_computer_use(_cli_guide)
            if _browser_reg.stdio_entry() is not None:
                _cli_guide = agent_guide.with_browser_use(_cli_guide)
            if _connectors_reg.stdio_entry() is not None:
                _cli_guide = agent_guide.with_connectors(_cli_guide)
            # Cursor, Copilot, OpenCode and Kimi mount the unityai server, which serves run_script
            # unless Settings > Agent > Script tool is off (spawn_env.SCRIPT_TOOL_ENV).
            if agent_guide.script_tool_enabled():
                _cli_guide = agent_guide.with_script_tool(_cli_guide)
            _cli_guide = self._with_subagents(_cli_guide)
        sess = get_session(cli_key, self.conversation_id)
        _cli_guide = turn_input.mcp_guide(self.conversation_id, sess, _cli_guide)
        _note_text = "\n\n".join(text for _, text in self._turn_notes())
        _guide_units = len(((_cli_guide or "") + _note_text).encode("utf-16-le")) // 2
        _prompt_cap = 24000 - _guide_units
        if _prompt_cap < _MIN_ONESHOT_PROMPT_UNITS or (
                getattr(self, "side_turn", None) is not None and not self.side_turn.fits(_prompt_cap)):
            from agentic.side_prompt import side_too_long_message
            yield AgentEvent("error", {"message": side_too_long_message()})
            return

        provider = _make_provider(self.model_name)

        sess.auto_approve = (getattr(self, "generation_mode", "auto") == "auto")
        provider.resume_session_id = sess.session_id
        # Only a resumed CLI conversation holds what earlier turns told it; every
        # other turn (kimi, a first or reset turn) gets the guide and all notes.
        _briefing = agent_guide.briefing_of(sess)
        if not (cli_key in _RESUMING_ONESHOT_CLIS and provider.resume_session_id):
            _briefing.forget()
        _send_guide, _notes = _briefing.turn(
            _cli_guide, () if _is_slash_command(user_message) else self._turn_notes())
        _guide_known = bool(_cli_guide) and not _send_guide
        provider._guide_known = _guide_known
        if cli_key == "copilot" and not sess.session_id:
            # Copilot'ta session UUID'ini BİZ üretiriz (--session-id) → yakalama derdi yok.
            import uuid as _uuid
            provider.fresh_session_id = str(_uuid.uuid4())
            sess.session_id = provider.fresh_session_id

        # Plan kısıtı tespiti: Cursor/Copilot free planlarda adlı modeller kapalı.
        # Hata mesajı bu kalıba uyarsa turu 'auto' modeliyle OTOMATİK tekrarlarız
        # ve öğrenilen kısıt cli_plan_caps.json'a yazılır (model seçici soluklaştırır).
        from providers.oneshot_cli import PLAN_ERROR_RE as _PLAN_ERR, set_named_models_cap
        _current_model = (self.model_name or "").lower()
        _can_fallback = (
            cli_key in ("cursor", "copilot")
            and _current_model not in (f"{cli_key}-auto",)
        )

        # İlk turda transcript enjeksiyonu (sonraki turlarda CLI resume hatırlar).
        enriched_prompt = user_message
        history = None
        # Kimi CLI'nın doğrulanmış resume mekanizması yok; her turda kırpılmış
        # transcript verilir. Diğer one-shot CLI'lar resmi session resume kullanır.
        if getattr(self, "side_turn", None) is not None:
            # Same injection rule; a resumed side session only gets the parts
            # that change per turn. The cap covers the whole message.
            enriched_prompt = self.side_turn.text(
                full=(cli_key == "kimi" or not sess.ctx_injected), context_cap=_prompt_cap)
        elif self.context and (cli_key == "kimi" or not sess.ctx_injected):
            history = self.context
        _ctx_before = sess.ctx_injected
        sess.ctx_injected = cli_key != "kimi" and not _defer_history(history, enriched_prompt)

        # Görseller: dosyaya yaz + yolu prompt'a enjekte (CLI read aracıyla açar).
        with self._staged_cli_files(f"{cli_key}_conv{self.conversation_id}") as staged:
            _img_paths, _file_entries, _file_suffix, _file_warnings, _file_errors = staged
            for _w in _file_warnings:
                yield _w
            if _file_errors and not _file_entries and not user_message.strip() and not _img_paths:
                yield AgentEvent("error", {
                    "code": "user_file_refused",
                    "message": "; ".join(e["message"] for e in _file_errors),
                })
                return
            attachments = ""
            if _img_paths:
                _lines = "\n".join(f"- {p}" for p in _img_paths)
                attachments += ("\n\n[EKLİ GÖRSELLER] Kullanıcı bu turda görsel ekledi. "
                                    "İncelemen için (read aracıyla aç):\n" + _lines)
            enriched_prompt = _handoff_message(history, enriched_prompt, attachments + _file_suffix, _prompt_cap)

            if _notes:
                enriched_prompt = "\n\n".join(_notes + [enriched_prompt])

            # Effort seviyesi provider'a attr olarak geçer (agy _resume_uuid deseni):
            # copilot _build_cmd --effort'a, opencode _register_mcp opencode.json'a çevirir.
            provider._effort_level = self.effort_level or self.thinking_level or "auto"

            final_text = ""
            got_error = False
            reset_session = False
            _turn_ok = False
            _cancelled = False
            try:
                for attempt in (1, 2):
                    got_error = False
                    _plan_error = False
                    sess.active_provider = provider
                    async for event in provider.analyze_code(
                        enriched_prompt,
                        thinking_level="medium" if self.use_thinking else "off",
                        cwd=self.workspace_path or ".",
                        interactive=True,
                    ):
                        etype = event.get("type")
                        _reading = getattr(provider, "context_reading", None)
                        if isinstance(_reading, dict) and _reading is not sess.context_reading:
                            sess.context_reading = _reading
                            sess.context_reading_at = time.monotonic()
                        if etype == "session_meta":
                            _sid = event.get("session_id")
                            if _sid and not sess.session_id:
                                sess.session_id = _sid
                                logger.info(f"[{cli_key}Session] conv={self.conversation_id} resume anahtarı: {_sid}")
                        elif etype == "delta":
                            yield AgentEvent("text", {"content": event.get("text", "")})
                        elif etype == "thinking":
                            yield AgentEvent("thinking", {"text": event.get("text", "")})
                        elif etype in ("tool_call", "tool_result"):
                            yield AgentEvent(etype, {key: value for key, value in event.items()
                                                     if key != "type"})
                        elif etype == "warning":
                            yield AgentEvent("warning", {k: event[k] for k in ("message", "code", "detail")
                                                         if k in event})
                        elif etype == "final":
                            final_text = event.get("text", "")
                        elif etype == "error":
                            if event.get("reason") == "user_stop":
                                sess.session_id = None
                                sess.ctx_injected = False
                                _cancelled = True
                                yield _done_event(1, "cancelled")
                                return
                            _msg = event.get("content", "")
                            if event.get("reset_session"):
                                reset_session = True
                            if attempt == 1 and _can_fallback and _PLAN_ERR.search(_msg):
                                # Plan bu modeli desteklemiyor → hatayı GÖSTERME, Auto ile tekrarla.
                                _plan_error = True
                            else:
                                got_error = True
                                from providers.oneshot_cli import (
                                    QUOTA_ERROR_RE as _QRE,
                                    UPSTREAM_ERROR_RE as _URE,
                                    opencode_access_message,
                                )
                                _access = (opencode_access_message(_msg)
                                           if cli_key == "opencode" else None)
                                if _access:
                                    _msg = _access + "\n\n" + _msg[:300]
                                elif _QRE.search(_msg):
                                    _msg = (f"⏳ {cli_key.capitalize()} kullanım hakkın dolmuş görünüyor "
                                            f"(plan kotası). Kota yenilenene kadar başka bir sağlayıcı "
                                            f"seçebilirsin (örn. NVIDIA ücretsiz havuzu veya OpenCode).\n\n"
                                            + _msg[:200])
                                elif cli_key == "opencode" and _URE.search(_msg):
                                    _msg = (
                                        "⏳ Kimi/OpenCode sağlayıcısı isteği geçici olarak "
                                        "reddetti. Bu genellikle sağlayıcı yoğunluğu veya rate "
                                        "limit nedeniyle olur; birkaç dakika sonra tekrar dene. "
                                        "Oturum bağlamı korundu.\n\n" + _msg[:200]
                                    )
                                yield AgentEvent("error", {
                                    "message": _msg,
                                    **{key: event[key] for key in ("code", "provider") if key in event},
                                })

                    if not _plan_error:
                        # Adlı model başarıyla çalıştıysa planın desteklediğini öğren
                        # (upgrade sonrası soluk modeller kendiliğinden açılır).
                        if attempt == 1 and not got_error and _can_fallback:
                            set_named_models_cap(cli_key, True)
                        break

                    # ── Auto fallback (yalnız cursor/copilot, tek sefer) ──
                    set_named_models_cap(cli_key, False)
                    logger.info(f"[{cli_key}Session] plan kısıtı → auto fallback (model={self.model_name})")
                    yield AgentEvent("thinking", {
                        "text": (f"ℹ️ Aboneliğin bu modeli desteklemiyor — **Auto** ile devam ediyorum. "
                                 f"(Kalıcı çözüm: model seçiciden {cli_key.capitalize()} Auto'yu seç.)")
                    })
                    provider = _make_provider(f"{cli_key}-auto")
                    if cli_key == "copilot":
                        # --session-id yoksa YARATIR, varsa devam eder (CLI help'inden) —
                        # ilk tur patladıysa session hiç doğmamış olabilir, --resume ölürdü.
                        provider.fresh_session_id = sess.session_id
                        provider.resume_session_id = None
                    else:
                        provider.resume_session_id = sess.session_id
                _turn_ok = not got_error
            except (asyncio.CancelledError, GeneratorExit):
                # SSE bağlantısı kesildiğinde sonraki tur yarım OpenCode/Cursor/Copilot
                # session'ını resume etmesin. Tam transcript temiz session'a verilecek.
                sess.session_id = None
                sess.ctx_injected = False
                _cancelled = True
                raise
            finally:
                if not _turn_ok:
                    _briefing.forget()
                    if not _cancelled:
                        # The history may never have reached the CLI: say it again.
                        sess.ctx_injected = _ctx_before
                if sess.active_provider is provider:
                    sess.active_provider = None

        if reset_session:
            # SIGKILL/timeout sonrası CLI'ın disk oturumu yarım kalmış olabilir.
            # Resume etme; bir sonraki tur temiz session açsın ve request route'un
            # verdiği tam sohbet transcript'ini yeniden enjekte etsin.
            sess.session_id = None
            sess.ctx_injected = False
            logger.warning(
                f"[{cli_key}Session] conv={self.conversation_id} yarım/fatal tur "
                "sonrası resume anahtarı sıfırlandı")
        elif getattr(self, "side_turn", None) is not None and not sess.session_id:
            # No resume key came back, so the next side turn opens a fresh CLI
            # session: it must carry the history again (Codex mentionaudit,
            # 27 Sep 2026).
            sess.ctx_injected = False

        if got_error:
            return

        if not final_text:
            final_text = f"⚠️ {cli_key} bu tur için bir yanıt üretmedi."
        yield AgentEvent("response", {"content": final_text})
        yield _done_event(1, session_id=sess.session_id if sess.ctx_injected else None)

    # ═══════════════════════════════════════════════
    # CLAUDE KALICI SESSION (claude-agent-sdk, native onay)
    # ═══════════════════════════════════════════════
    async def _run_claude_session(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        """
        Claude Code'u sohbet başına KALICI interaktif session olarak sürer.
        - Bağlam turlar arası korunur (DB geçmişi prompt'a basılmaz; session hatırlar).
        - Onay native: can_use_tool → command_gates → frontend onay kartı.
        - AskUserQuestion (A/B/C) → question_needed event → frontend seçim kartı.
        """
        import subprocess as _sp
        from providers.cli_base import BaseCLIProvider, build_spawn_env, env_family
        from providers.claude_sdk_session import (
            get_session, close_session, _SESSIONS, SessionBusyError, take_reset_notice,
            CLAUDE_SETTING_SOURCES as _CLAUDE_SETTING_SOURCES,
        )

        # MCP: SADECE unityMCP (Unity sahne kontrolü) session'a girsin. Eski 'unityai'
        # (mcp__unityai__bash/save_file + kendi onay köprüsü) ARTIK GİRMESİN — terminal/yazma
        # built-in Bash/Write üzerinden native can_use_tool onayına gitsin (Seçenek 1).
        #
        # Kayıt SDK'ya DOĞRUDAN geçiliyor (aşağıda `mcp_servers=`), workspace'e
        # `.mcp.json` yazılarak DEĞİL. Sebep: o dosyanın okunması `setting_sources`
        # içinde `"project"` gerektiriyordu ve `"project"` onay kapısını dört ayrı
        # yoldan düşürüyordu — gerekçe `claude_sdk_session.CLAUDE_SETTING_SOURCES`.
        #
        # try'ın DIŞINDA: aşağıdaki `_session_kwargs` bu değişkeni okuyor. İçeride
        # kalsaydı bir istisna onu tanımsız bırakır ve tur NameError ile ölürdü —
        # üstelik tam da unityMCP kurulamadığı anda.
        mcp_servers_cfg: dict = {}
        try:
            from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
            # URL'i ELLE KURMA: mcp_url() tek kaynak. Sunucu bizim değilse ya da
            # ayakta değilse None döner. Sır URL'de DEĞİL — api_headers()'tan gelir.
            unity_mcp_url = unity_mcp_manager.mcp_url()
            if unity_mcp_url:
                # "type": "http" ZORUNLU — yoksa Claude Code bunu stdio sunucu sanıp
                # 'command' arar, bulamayınca "invalid MCP server config" ile ATLAR
                # (Unity araçları manage_scene/manage_gameobject vb. görünmez).
                _unity_headers = dict(unity_mcp_manager.api_headers())
                # The session is this conversation's alone (_SESSIONS is keyed
                # by it), so the header names the chat its approval cards
                # belong to. The backend trusts it only while a turn runs.
                if type(self.conversation_id) is int and self.conversation_id > 0:
                    _unity_headers["X-Gamachine-Conversation"] = str(self.conversation_id)
                mcp_servers_cfg["unityMCP"] = {
                    "type": "http",
                    "url": unity_mcp_url,
                    "headers": _unity_headers,
                }
            # Önceki sürümlerin bu projeye yazdığı `.mcp.json` artık okunmuyor;
            # düz metin `X-API-Key` taşıdığı için diskte de bırakılmıyor.
            # A read-only (side) turn leaves this legacy cleanup to the main
            # chat's turns: it rewrites a project file and ~/.claude.json.
            if not getattr(self, "read_only", False):
                _remove_project_mcp_json(self.workspace_path)
                # Önceki sürümlerin user-scope'a yazdığı unityai kaydını temizle
                # (_resolve_exec @staticmethod — provider örneği yaratmaya gerek yok)
                # env= ZORUNLU: bu da bir üçüncü taraf CLI spawn'ı ve Claude SDK yolu
                # her turda buradan geçiyor. Verilmezse `claude` süreci
                # LOCAL_APP_TOKEN'ı ve kullanıcının export ettiği tüm vendor
                # anahtarlarını görür (aynı sınıf 2026-07-29'da canary ile ölçüldü).
                _sp.run(BaseCLIProvider._resolve_exec(["claude", "mcp", "remove", "unityai", "--scope", "user"]),
                        capture_output=True, timeout=5,
                        env=build_spawn_env(env_family("claude")))
        except Exception as e:
            logger.warning(f"[ClaudeSession] MCP temizleme/yazma hatası: {e}")
        # Chat mailbox: a separate server with the two mail tools only. A side
        # chat never mails, so its read-only session does not get it.
        from computer_use import registration
        from browser_use import registration as browser_registration
        from connectors import registration as connectors_registration
        from agentic import subagents as _subagents
        # Harness notes: the guide tells every chat to call harness_search, and
        # the three tools only read, so read-only sessions get them too.
        _harness_entry = harness_notes.claude_server_entry(self.conversation_id)
        lane = _subagents.editorless_workspace(self.conversation_id)
        if lane:
            mcp_servers_cfg.pop("unityMCP", None)
        if _harness_entry is not None:
            if not getattr(self, "read_only", False) and lane:
                _harness_entry["env"]["GAMACHINE_COMPILE_LANE"] = lane
            mcp_servers_cfg[harness_notes.CLAUDE_SERVER_NAME] = _harness_entry
        if not getattr(self, "read_only", False):
            from agentic import mailbox as _mailbox
            _mail_entry = _mailbox.claude_server_entry(self.conversation_id)
            if _mail_entry is not None:
                mcp_servers_cfg[_mailbox.CLAUDE_SERVER_NAME] = _mail_entry
            # Sub-agent tools; a sub-agent's own chat gets none (depth 1).
            _agents_entry = _subagents.claude_server_entry(self.conversation_id)
            if _agents_entry is not None:
                mcp_servers_cfg[_subagents.CLAUDE_SERVER_NAME] = _agents_entry
            _computer_entry = registration.claude_server_entry(self.conversation_id)
            if _computer_entry is not None:
                mcp_servers_cfg[registration.SERVER_NAME] = _computer_entry
            _browser_entry = browser_registration.claude_server_entry(self.conversation_id)
            if _browser_entry is not None:
                mcp_servers_cfg[browser_registration.SERVER_NAME] = _browser_entry
            _connectors_entry = connectors_registration.claude_server_entry(self.conversation_id)
            if _connectors_entry is not None:
                mcp_servers_cfg[connectors_registration.SERVER_NAME] = _connectors_entry

        _session_guide = (
            agent_guide.with_computer_use(self._agent_guide)
            if registration.SERVER_NAME in mcp_servers_cfg else self._agent_guide
        )
        if browser_registration.SERVER_NAME in mcp_servers_cfg:
            _session_guide = agent_guide.with_browser_use(_session_guide)
        if connectors_registration.SERVER_NAME in mcp_servers_cfg:
            _session_guide = agent_guide.with_connectors(_session_guide)
        if _subagents.CLAUDE_SERVER_NAME in mcp_servers_cfg:
            _session_guide = agent_guide.with_subagents(_session_guide)
        model = self.model_name if (self.model_name or "").startswith("claude-") else None

        # Effort: kayıtçıdan (effort_caps) eşlenir — "auto" veya desteklenmeyen seviye →
        # None → SDK'ya effort GEÇMEZ, model kendi varsayılanıyla çalışır (Claude'da high).
        # effort connect-time KİLİTLİ (SDK'da set_effort yok). Cache'li session'ın effort'u
        # farklıysa close+recreate gerekir: bu, o sohbetteki CANLI session'ı sıfırlar (DB
        # bağlam özeti aşağıda yeniden enjekte edilir). Böylece seçim gerçekten etki eder.
        from providers.effort_caps import map_effort as _map_effort
        _lvl = self.effort_level or self.thinking_level or "auto"
        desired_effort = _map_effort("subscription", self.model_name or "claude-",
                                     "low" if _lvl == "off" else _lvl).get("sdk_effort")
        # Cache'li session'ın CONNECT-TIME kimliği (workspace + model + effort) istenenden
        # farklıysa yeniden kurulmalı. Eskiden yalnız `effort` karşılaştırılıyordu;
        # ölçüldü (2026-07-28): workspace A ile açılan session B istendiğinde aynen
        # dönüyordu (etkin cwd = A) ve model sessizce düşüyordu. Codex yolundaki
        # desenin aynısı (`_run_codex_session`), farkı: karşılaştırma CANONICAL —
        # `abspath` symlink alias'ında yanlış "değişmedi"/"değişti" der.
        _workspace = self.workspace_path or "."
        _existing = _SESSIONS.get(self.conversation_id)
        _read_only = bool(getattr(self, "read_only", False))
        _reasons = _oturum_yeniden_kurma_gerekceleri(
            _existing, model=model, effort=desired_effort,
            workspace=_workspace, mcp_servers=mcp_servers_cfg,
            read_only=_read_only, agent_guide=_session_guide,
        )
        _decision = _oturum_karari(_reasons, _existing)
        if _decision == "switch_model":
            try:
                await _existing._client.set_model(model)
                _existing.model = model
                logger.info(f"[ClaudeSession] {', '.join(_reasons)}; model canlı oturumda değiştirildi")
                _decision = "keep"
            except Exception as e:
                logger.warning(f"[ClaudeSession] set_model başarısız ({e}); yeniden kurma yoluna düşülüyor")
                _decision = "defer" if _existing._active_tasks else "rebuild"
        _defer_note = ""
        if _decision == "defer":
            # Closing the session would kill its background tasks: keep it as is
            # (kwargs below carry its own identity so get_session does not
            # discard it either) and rebuild on the first turn with none running.
            logger.info(f"[ClaudeSession] {', '.join(_reasons)}; yeniden kurma "
                        f"{len(_existing._active_tasks)} arka plan işi bitene kadar bekliyor")
            # A slash turn neither announces nor records the reason, so the
            # next ordinary message still carries it.
            if not _is_slash_command(user_message):
                _defer_note = self._defer_rebuild_notice(_reasons)
        else:
            _DEFERRED_REASONS.pop(self.conversation_id, None)
            if _decision == "rebuild":
                logger.info(f"[ClaudeSession] {', '.join(_reasons)}; session yeniden kuruluyor "
                            f"(canlı bağlam sıfırlanır, DB özeti korunur)")
                if _existing is not None:
                    _existing.close_reason = ", ".join(_reasons)
                await close_session(self.conversation_id)

        _session_kwargs = dict(
            model=model,
            agent_guide=_session_guide,
            cwd=_workspace,
            resume_id=self.resume_id,      # None ise SDK'ya `resume` hiç verilmiyor
            permission_mode="default",
            # ⚠️ `"project"`i buraya geri EKLEME — gerekçe ve canlı ölçüm
            # `claude_sdk_session.CLAUDE_SETTING_SOURCES`'ta. Kullanıcının açtığı
            # Unity projesine konan bir `.claude/settings.json` kapıyı düşürüyordu.
            setting_sources=list(_CLAUDE_SETTING_SOURCES),
            # unityMCP artık workspace dosyası üzerinden değil buradan giriyor.
            mcp_servers=mcp_servers_cfg,
            effort=desired_effort,                 # Claude-only; None ise CLI varsayılanı
            # Old unityai tools stay off even if something loads them, and so does
            # every unityMCP tool that can write a .cs file (see unity_script_tools):
            # C# goes through the built-in Write, which passes the card and the file guard.
            # batch_execute is allowed here and gated in _can_use_tool.
            disallowed_tools=[
                *DISALLOWED_UNITY_TOOLS,
                "mcp__unityai__bash",
                "mcp__unityai__save_file",
                *(_READ_ONLY_DISALLOWED_CLAUDE_TOOLS if _read_only else ()),
            ],
            read_only=_read_only,
        )
        if _decision == "defer":
            _session_kwargs.update(
                model=_existing.model, agent_guide=_existing.agent_guide, cwd=_existing.cwd,
                mcp_servers=_existing.mcp_servers, effort=_existing.effort,
                read_only=_existing.read_only)

        # Görsel: Claude Code SDK/headless satır-içi image-block'u modele SUNMUYOR
        # (SDK ContentBlock union'ında ImageBlock yok → blok sessizce düşer). Bu yüzden
        # agy ile aynı yol: görseli temp'e yaz + mesaja yol enjekte → Claude kendi Read
        # aracıyla açar (Read görselleri görsel olarak modele sunar). Auto modda otomatik.
        with self._staged_cli_files(f"claude_conv{self.conversation_id}") as staged:
            _img_paths, _file_entries, _file_suffix, _file_warnings, _file_errors = staged
            for _w in _file_warnings:
                yield _w
            if _file_errors and not _file_entries and not user_message.strip() and not _img_paths:
                yield AgentEvent("error", {
                    "code": "user_file_refused",
                    "message": "; ".join(e["message"] for e in _file_errors),
                })
                return
            _img_suffix = ""
            if _img_paths:
                _lines = "\n".join(f"- {p}" for p in _img_paths)
                _img_suffix = ("\n\n[EKLİ GÖRSELLER] Kullanıcı bu turda görsel ekledi. "
                               "İncelemen için Read aracıyla aç:\n" + _lines)

            # Sıkışmış/kopuk session'da bir kez otomatik reset + yeniden dene: "Durdur"
            # sonrası ya da CLI çökmesi sonrası kullanıcı mesajı asla "düşünüyor"da kalmaz.
            for _attempt in (1, 2):
                session = get_session(self.conversation_id, **_session_kwargs)

                # Oto mod → onay sormadan otomatik izin; Adım/Plan modu → her işlemde onay kartı.
                # Session kalıcı olduğu için mod her turda güncellenir (kullanıcı ortada değiştirebilir).
                session.auto_approve = (self.generation_mode == "auto")

                # İlk turda proje bağlamını ekle; sonraki turlarda session zaten hatırlıyor.
                message = user_message
                # ⚠️ `resume` varken transcript AYRICA enjekte EDİLMEZ: CLI kendi tam
                # geçmişini zaten geri yüklüyor, üstüne bir de bizim özetimizi koymak
                # modele aynı konuşmayı İKİ KEZ gösterirdi (ve 20.000 karakteri boşa
                # harcardı). Kimlik yoksa eski yol aynen sürüyor.
                # A session kept over a CLI switch (`_reset_session_for`) gets the
                # transcript a fresh one would, once.
                _handoff = getattr(session, "_handoff_pending", False)
                _full = _handoff or (not session.session_id and not self.resume_id)
                if getattr(self, "side_turn", None) is not None:
                    message = self.side_turn.text(full=_full)

                # Ultracode (Claude-only): SDK'da option YOK → tek yol mesaja keyword enjeksiyonu.
                # CLI bu kelimeyi görünce çok-ajanlı ultracode akışını tetikler (belgesiz; sürüme bağlı).
                if self.ultracode:
                    message = f"{message}\n\nultracode"
                # Ekli görsel ve dosya yolları (varsa) mesaja eklenir → Claude Read ile açar.
                history = self.context if _full and getattr(self, "side_turn", None) is None else None
                deferred = _defer_history(history, message)
                session._handoff_pending = deferred
                message = _handoff_message(history, message, _img_suffix + _file_suffix)
                # The close above (or a reset) killed background tasks: the new
                # session's model hears it in this turn, never after a delay.
                # A slash command takes and carries no note: the reset notice stays
                # queued for the next ordinary message.
                if not _is_slash_command(user_message) and not user_message.lstrip().startswith("!"):
                    _reset_notice = take_reset_notice(self.conversation_id)
                    if _reset_notice:
                        self.session_reset_notice = "\n".join(filter(None, (self.session_reset_notice, _reset_notice)))
                    if self.session_reset_notice:
                        message = f"{self.session_reset_notice}\n\n{message}"
                    # The guide sits in the system prompt; the notes say what changed.
                    _, _notes = agent_guide.briefing_of(session).turn(notes=self._turn_notes())
                    if _notes:
                        message = "\n\n".join(_notes + [message])
                    if _defer_note:
                        message = f"{_defer_note}\n\n{message}"

                _yielded = 0
                try:
                    _errored = False
                    async with contextlib.aclosing(session.stream(message)) as events:
                        async for ev in events:
                            _yielded += 1
                            etype = ev.pop("type", "text")
                            _errored = _errored or etype == "error"
                            yield _normalize_session_event(etype, ev, defer_history=deferred)
                    if _errored:
                        agent_guide.briefing_of(session).forget()
                        session._handoff_pending = _handoff or deferred
                    return
                except (asyncio.CancelledError, GeneratorExit):
                    # A turn that did not end normally may not have reached the model.
                    agent_guide.briefing_of(session).forget()
                    session._handoff_pending = _handoff or deferred
                    raise
                except Exception as e:
                    # The notes may never have reached the model: say them again.
                    agent_guide.briefing_of(session).forget()
                    session._handoff_pending = _handoff or deferred
                    if (isinstance(e, SessionBusyError) and _yielded == 0
                            and getattr(self, "task_wake", False) and not session._broken):
                        # A wake never resets the session: the route queues it again.
                        logger.info(f"[ClaudeSession] wake deferred, session busy ({e})")
                        yield _done_event(0, "wake_deferred")
                        return
                    if (isinstance(e, SessionBusyError) and _attempt == 1 and _yielded == 0
                            and getattr(session, "_active_tasks", None)
                            and not getattr(session, "_broken", False)):
                        # A reset here kills the background tasks (audit RL-1):
                        # the message joins the running turn or waits for it.
                        async for ev in self._claude_busy_with_background(session, message):
                            yield ev
                        # A command joined the turn without its transcript.
                        session._handoff_pending = deferred
                        return
                    # The reset below would kill background tasks: the turn ends with
                    # the error instead and the user resends.
                    _keep_bg = _yielded == 0 and bool(getattr(session, "_active_tasks", None))
                    # Event akmadan patladıysa (busy/kopuk) güvenle resetleyip tekrar dene;
                    # akış ortasında patladıysa retry çift metin basar → direkt hata göster.
                    if _attempt == 1 and _yielded == 0 and not _keep_bg:
                        logger.warning(f"[ClaudeSession] session sıkışmış/kopuk ({e}) → reset + retry")
                        yield AgentEvent("status", {
                            "detail": "⚠️ Claude session yanıt vermedi — yeniden başlatılıyor…",
                        })
                        try:
                            await close_session(self.conversation_id)
                        except Exception:
                            logger.exception("[ClaudeSession] reset sırasında close hatası")
                        continue
                    logger.exception("[ClaudeSession] stream hatası")
                    # ⚠️ `redact_secrets` ŞART: bu metin SSE ile tarayıcıya gidiyor ve
                    # oturum yapılandırması artık unityMCP `X-API-Key`'ini taşıyor.
                    # Log tarafı global bir filtreyle korunuyor (`install_log_redaction`),
                    # ama o filtre bu olay nesnesine uğramıyor — koruma sanılan yerde
                    # yoktu (denetim bulgusu, `raw-secret-exception-to-client`).
                    from secret_redaction import redact_secrets as _redact
                    _error = f"Claude session hatası: {_redact(str(e))}"
                    if _keep_bg:
                        _error += _BG_KEPT_SUFFIX
                    yield AgentEvent("error", {"message": _error})
                    return

    async def _claude_busy_with_background(self, session, message: str) -> AsyncGenerator[AgentEvent, None]:
        """The turn lock is held and background tasks run: never reset.

        A turn still running (a Stop with a background subagent lets it end by
        itself) takes the message the way a mid-turn send goes in, and this
        request ends with that turn. Otherwise the message waits for the lock
        and runs as an ordinary turn; still busy, the user gets an error.
        """
        from providers.claude_sdk_session import SessionBusyError
        from secret_redaction import redact_secrets as _redact
        started = session._turn_started_at
        if await session.hand_to_running_turn(message):
            logger.info("[ClaudeSession] busy with background tasks; message handed to the running turn")
            yield AgentEvent("status", {"detail": _BUSY_HANDED_DETAIL})
            deadline = time.monotonic() + _BUSY_FOLLOW_S
            # The stamp check: the CLI may start its own turn right after this one.
            while (session._turn_active and session._turn_started_at == started
                   and time.monotonic() < deadline):
                await asyncio.sleep(0.25)
            yield _done_event(0)
            return
        yield AgentEvent("status", {"detail": _BUSY_WAITING_DETAIL})
        try:
            async with contextlib.aclosing(session.stream(message, lock_timeout=_BUSY_LOCK_WAIT_S)) as events:
                async for ev in events:
                    etype = ev.pop("type", "text")
                    yield _normalize_session_event(etype, ev, defer_history=getattr(session, '_handoff_pending', False))
        except SessionBusyError:
            logger.warning("[ClaudeSession] still busy with background tasks; no reset")
            yield AgentEvent("error", {"message": _BUSY_GAVE_UP})
        except Exception as e:
            logger.exception("[ClaudeSession] stream hatası")
            yield AgentEvent("error", {"message": f"Claude session hatası: {_redact(str(e))}"})

    def _defer_rebuild_notice(self, reasons: List[str]) -> str:
        """Record a rebuild deferred for background work. A reason set not yet
        announced sets the user's row and returns the model's line; else ""."""
        _key = tuple(reasons)
        if _DEFERRED_REASONS.get(self.conversation_id) == _key:
            return ""
        _DEFERRED_REASONS[self.conversation_id] = _key
        # Joined: a kept session's line from `_reset_session_for` may be there.
        self.session_defer_notice = "\n".join(filter(None, (
            self.session_defer_notice,
            f"Ayar değişikliği ({_gerekce_sozcukleri(reasons)}) arka plan işleri bitince uygulanacak.")))
        return (f"[Sistem] Ayar değişikliği ({', '.join(reasons)}) "
                f"arka plan işleri bitince uygulanacak.")

    # ═══════════════════════════════════════════════
    # CODEX KALICI SESSION (codex app-server, native onay)
    # ═══════════════════════════════════════════════
    async def _run_codex_session(self, user_message: str) -> AsyncGenerator[AgentEvent, None]:
        """
        Codex'i sohbet başına KALICI app-server session olarak sürer (claude muadili).
        - Bağlam turlar arası korunur (thread; DB geçmişi her turda prompt'a basılmaz).
        - Onay native: item/commandExecution|fileChange/requestApproval → command_gates
          → frontend onay kartı (Claude SDK yoluyla AYNI kartlar, yeni UI yok).
        - Abonelik (ChatGPT) auth — API key gerekmez.
        """
        from providers.codex_session import get_session, close_session, _SESSIONS
        from providers.effort_caps import map_effort as _map_effort
        from computer_use import settings as computer_use_settings
        from browser_use import settings as browser_use_settings

        desired_computer_use = (
            not bool(getattr(self, "read_only", False)) and computer_use_settings.enabled_now()
        )
        desired_browser_use = (
            not bool(getattr(self, "read_only", False)) and browser_use_settings.enabled_now()
        )
        from connectors import registration as connectors_registration
        desired_connectors = (
            ((), "") if bool(getattr(self, "read_only", False)) else connectors_registration.served()
        )

        desired_unity_mcp = False
        try:
            from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
            # Off the event loop: the identity probe can wait ~1 s on a foreign port owner.
            desired_unity_mcp = await asyncio.to_thread(unity_mcp_manager.is_running)
        except Exception as exc:
            logger.debug("[CodexSession] unityMCP state unavailable: %s", exc)

        # Effort kayıtçıdan (auto/desteklenmeyen → None → codex varsayılanı medium).
        # Launch-time config olduğundan effort DEĞİŞİNCE session yeniden kurulur
        # (Claude deseninin aynısı; thread bağlamı sıfırlanır, DB özeti yeniden gider).
        _lvl = self.effort_level or self.thinking_level or "auto"
        desired_effort = _map_effort("subscription", self.model_name or "gpt-",
                                     _lvl).get("cli_config", {}).get("model_reasoning_effort")
        _existing = _SESSIONS.get(self.conversation_id)
        _workspace = os.path.abspath(self.workspace_path or ".")
        desired_model = self.model_name or None
        # Model/effort go per turn (turn/start overrides): switched live, never a
        # rebuild that would kill the app-server's background commands/subagents.
        # A None value cannot be sent as an override, so it still rebuilds.
        if _existing is not None:
            _switch = {}
            if desired_model and getattr(_existing, "model", None) != desired_model:
                _switch["model"] = desired_model
            if desired_effort and getattr(_existing, "effort", None) != desired_effort:
                _switch["effort"] = desired_effort
            if _switch:
                _existing.set_turn_overrides(**_switch)
                for _attr, _value in _switch.items():
                    setattr(_existing, _attr, _value)
                logger.info("[CodexSession] %s canlı oturumda değiştirildi (tur başına)",
                            ", ".join(f"{k}={v}" for k, v in _switch.items()))
        _effort_changed = (
            _existing is not None
            and getattr(_existing, "effort", None) != desired_effort
        )
        _workspace_changed = (
            _existing is not None
            and os.path.abspath(getattr(_existing, "cwd", None) or ".") != _workspace
        )
        _ro_changed = (
            _existing is not None
            and bool(getattr(_existing, "read_only", False)) != bool(getattr(self, "read_only", False))
        )
        _unity_changed = (
            _existing is not None
            and bool(getattr(_existing, "unity_mcp", False)) != desired_unity_mcp
        )
        _computer_changed = (
            _existing is not None
            and bool(getattr(_existing, "computer_use", False)) != desired_computer_use
        )
        _browser_changed = (
            _existing is not None
            and bool(getattr(_existing, "browser_use", False)) != desired_browser_use
        )
        _connectors_changed = (
            _existing is not None
            and getattr(_existing, "connectors", ((), "")) != desired_connectors
        )
        _defer_note = ""
        if _existing is not None and (
            _effort_changed or _workspace_changed or _ro_changed or _unity_changed or _computer_changed
            or _browser_changed or _connectors_changed
        ):
            reasons = []
            if _ro_changed:
                reasons.append("read_only değişti")
            if _effort_changed:
                reasons.append(f"effort {_existing.effort}→{desired_effort}")
            if _workspace_changed:
                reasons.append("workspace değişti")
            if _unity_changed:
                reasons.append("unityMCP açıldı" if desired_unity_mcp else "unityMCP kapandı")
            if _computer_changed:
                reasons.append("bilgisayar kullanımı açıldı" if desired_computer_use else "bilgisayar kullanımı kapandı")
            if _browser_changed:
                reasons.append("tarayıcı kullanımı açıldı" if desired_browser_use else "tarayıcı kullanımı kapandı")
            if _connectors_changed:
                reasons.append("bağlayıcılar değişti")
            _running = _existing.running_work() if hasattr(_existing, "running_work") else []
            # The same predicate the CLI switch uses: a turn still streaming counts too.
            if _session_has_running_work(_existing):
                # Closing kills the app-server's whole process tree: keep the
                # session as is (get_session returns it unchanged) and rebuild
                # on the first turn start with no running work, as Claude does.
                logger.info("[CodexSession] %s; yeniden kurma %d çalışan iş bitene kadar bekliyor",
                            ", ".join(reasons), len(_running))
                if not _is_slash_command(user_message):
                    _defer_note = self._defer_rebuild_notice(reasons)
            else:
                _DEFERRED_REASONS.pop(self.conversation_id, None)
                logger.info(
                    "[CodexSession] %s; session yeniden kuruluyor",
                    ", ".join(reasons),
                )
                await close_session(self.conversation_id)
                _existing = None
        else:
            _DEFERRED_REASONS.pop(self.conversation_id, None)

        if _existing is None:
            # Kalıcı app-server yolu, BaseCLIProvider.analyze_code üzerinden
            # geçmediği için eski tek-atımlık Codex yolundaki MCP kayıt yenilemesi
            # burada açıkça yapılmalı. Aksi halde global config silinmiş/önceki
            # workspace'i göstermeye devam eder ve tool call startup'ta düşer.
            from providers.codex_provider import CodexProvider
            _codex_provider = CodexProvider(binary_name=self.model_name or "codex")
            try:
                await asyncio.to_thread(
                    _codex_provider._write_mcp_config,
                    _workspace,
                )
            except Exception as exc:
                logger.exception("[CodexSession] MCP kaydı güncellenemedi")
                yield AgentEvent("error", {
                    "message": f"Codex MCP yapılandırması güncellenemedi: {exc}",
                })
                return

        session = get_session(
            self.conversation_id,
            model=self.model_name,
            cwd=_workspace,
            effort=desired_effort,
            read_only=bool(getattr(self, "read_only", False)),
            unity_mcp=desired_unity_mcp,
            computer_use=desired_computer_use,
            browser_use=desired_browser_use,
            connectors=desired_connectors,
        )
        # Oto mod → onay otomatik accept; Adım/Plan modu → her mutasyonda onay kartı.
        session.auto_approve = (self.generation_mode == "auto")

        # /usage → canlı app-server'dan kullanım kartı metni (model turu YOK → sıfır token).
        # Ham user_message'a bakılır (bağlam wrapping'inden ÖNCE).
        if getattr(self, "side_turn", None) is None and user_message.strip().lower() == "/usage":
            try:
                text = await session.usage_card_text()
            except Exception as e:
                text = f"Codex kullanım bilgisi alınamadı: {e}"
            yield AgentEvent("text", {"content": text})
            yield AgentEvent("response", {"content": text})
            yield _done_event(1, session_id=None if getattr(session, "_handoff_pending", False) else session.thread_id)
            return

        # İlk turda proje bağlamını ekle; sonraki turlarda thread zaten hatırlıyor.
        message = user_message
        first_turn = not (session._ctx_injected and getattr(session, "is_live", True))
        # A session kept over a CLI switch (`_reset_session_for`) gets the
        # transcript a fresh one would, once; its guide is already in place.
        _handoff = getattr(session, "_handoff_pending", False)
        if getattr(self, "side_turn", None) is not None:
            # A dead or never-started app-server gets a brand-new thread on
            # this stream (start() only does thread/start), so the flag from
            # an earlier thread says nothing about it (Codex mentionaudit,
            # 27 Sep 2026).
            message = self.side_turn.text(full=first_turn or _handoff)
        include_history = (first_turn or _handoff) and getattr(self, "side_turn", None) is None
        history = self.context if include_history else None
        deferred = _defer_history(history, message)
        session._ctx_injected = not deferred
        session._handoff_pending = deferred
        _session_guide = self._agent_guide
        if _session_guide:
            if desired_computer_use:
                _session_guide = agent_guide.with_computer_use(_session_guide)
            if desired_browser_use:
                _session_guide = agent_guide.with_browser_use(_session_guide)
            if desired_connectors[0]:
                _session_guide = agent_guide.with_connectors(_session_guide)
            # Codex mounts the unityai server, which serves run_script unless the setting is off.
            if agent_guide.script_tool_enabled():
                _session_guide = agent_guide.with_script_tool(_session_guide)
            _session_guide = self._with_subagents(_session_guide)
            _session_guide = turn_input.mcp_guide(self.conversation_id, session, _session_guide, codex=True)
        # The thread holds the guide from its first turn until a compaction
        # (codex_session forgets it there) or a new thread on a dead app-server.
        _briefing = agent_guide.briefing_of(session)
        if not getattr(session, "is_live", True):
            _briefing.forget()
        # Native requestApproval zaten otomatik kabul ediliyor (balanced'da
        # rutin olanlar; kritik olan kartla sorulur). Bu kısa talimat
        # modelin ayrıca metin içinde "yapayım mı?" diye durmasını engeller.
        _auto_text = (_CODEX_AUTO_MODE_INSTRUCTION
                      if not getattr(self, "read_only", False) else "")
        _send_guide, _notes = _briefing.turn(
            _session_guide,
            () if _is_slash_command(user_message) else self._turn_notes(extra_mode=_auto_text))

        # Görseller Codex'e native 'localImage' input item'ı olarak gider → dosya yolu
        # gerekiyor. Base64'leri tura özel temp klasörüne yaz; tur sonunda temizle.
        with self._staged_cli_files(f"codex_conv{self.conversation_id}", codex=True) as staged:
            image_paths, file_entries, _file_suffix, _file_warnings, _file_errors = staged
            for _w in _file_warnings:
                yield _w
            if _file_errors and not file_entries and not user_message.strip() and not image_paths:
                yield AgentEvent("error", {
                    "code": "user_file_refused",
                    "message": "; ".join(e["message"] for e in _file_errors),
                })
                return
            message = _handoff_message(history, message, _file_suffix)
            if _notes:
                message = "\n\n".join(_notes + [message])
            if _send_guide:
                message = _session_guide + "\n\n" + message
            if _defer_note:
                message = f"{_defer_note}\n\n{message}"
            from providers.oneshot_cli import CODEX_PLAN_ERROR_RE, QUOTA_ERROR_RE
            _turn_ok = False
            _failed = False
            try:
                async with contextlib.aclosing(session.stream(message, image_paths=image_paths)) as events:
                    async for ev in events:
                        etype = ev.pop("type", "text")
                        if etype == "error":
                            _briefing.forget()
                            _failed = True
                            _msg = str(ev.get("message", ""))
                            if CODEX_PLAN_ERROR_RE.search(_msg):
                                # Codex'in account/plan sinyali tutarsız: hatayı açıkla fakat
                                # modeli kalıcı olarak kilitleme; sonraki turda yeniden denenebilir.
                                ev["message"] = (
                                    f"Codex bu turda **{self.model_name}** modelini hesabın için "
                                    f"kabul etmedi. Başka bir Codex modeli deneyebilir veya erişim "
                                    f"yenilendiğinde bu modeli tekrar seçebilirsin.\n\n{_msg[:200]}")
                            elif QUOTA_ERROR_RE.search(_msg):
                                ev["message"] = (
                                    "⏳ Codex kullanım hakkın dolmuş görünüyor (plan kotası). "
                                    "Kota yenilenene kadar başka bir sağlayıcı seçebilirsin "
                                    "(örn. NVIDIA ücretsiz havuzu veya OpenCode).\n\n" + _msg[:200])
                        if etype == "done" and ev.get("stop_reason") == "cancelled":
                            _failed = True
                        yield _normalize_session_event(etype, ev, defer_history=deferred)
                _turn_ok = not _failed
            except asyncio.TimeoutError as exc:
                step = getattr(exc, "startup_step", "initialize")
                yield AgentEvent("error", {"message": (
                    f"Codex oturumu başlatılırken ({step}) 30 saniye içinde yanıt alınamadı. "
                    "Codex girişini ve bağlantını kontrol edip tekrar dene.")})
            except Exception as e:
                logger.exception("[CodexSession] stream hatası")
                # ⚠️ `redact_secrets` ŞART — gerekçe Claude yolundaki ikiziyle (bkz.
                # `_run_claude_session` istisna dalı) birebir aynı: bu metin SSE ile
                # tarayıcıya gidiyor ve oturum yapılandırması unityMCP `X-API-Key`'ini
                # taşıyor. Claude yolu bunu yapıyordu, Codex yolu YAPMIYORDU — yani
                # sınıf kapatılmış sanılıyordu ama yalnız raporun adını verdiği yol
                # kapanmıştı. İki yolu birden koruyan test:
                # `tests/test_session_hata_redaksiyonu.py`.
                from secret_redaction import redact_secrets as _redact
                yield AgentEvent("error", {"message": f"Codex session hatası: {_redact(str(e))}"})
            finally:
                if not _turn_ok:
                    # The thread may never have taken this turn (error, cancel, close):
                    # send guide and notes again.
                    _briefing.forget()
                    # A turn that injected the transcript leaves the flag False, also on a
                    # restarted thread; a live thread keeps True.
                    session._ctx_injected = not first_turn
                    session._handoff_pending = _handoff or deferred

    def _summarize_result(self, tool_name: str, result: dict) -> str:
        """Tool sonucunu kısa özetle."""
        if not result.get("success"):
            return f"❌ {result.get('error', 'Bilinmeyen hata')}"

        if tool_name == "read_file":
            lines = result.get("total_lines", 0)
            trunc = " (kısaltıldı)" if result.get("truncated") else ""
            return f"📄 {result.get('path', '?')} — {lines} satır{trunc}"
        elif tool_name == "search_in_project":
            return f"🔍 '{result.get('query', '')}' — {result.get('total_matches', 0)} eşleşme"
        elif tool_name == "find_files":
            return f"📁 '{result.get('pattern', '')}' — {result.get('count', 0)} dosya"
        elif tool_name == "list_directory":
            return f"📂 {result.get('path', '')} — {result.get('count', 0)} öğe"
        elif tool_name == "write_file":
            return f"✏️ {result.get('path', '')} yazıldı"
        return "✅ Tamamlandı"
