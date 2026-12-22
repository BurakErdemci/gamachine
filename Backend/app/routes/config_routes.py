import asyncio
import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from fastapi import APIRouter, Body, Header, HTTPException, Query
from typing import Literal

from agent_guide import (ADDENDUM_MAX_CHARS, ADDENDUM_SETTING_KEY, bind_settings_store, sections,
                         script_tool_enabled, set_script_tool_enabled)

import managed_node
from agentic import chat_model
from auth_utils import _check_token, get_current_user, require_conversation_owner, require_user
from cli_path import refresh_path_from_registry
from providers import model_catalog
from providers.agy_model_ids import api_model_replacement
from providers.families import subscription_family
from providers.cli_auth import cli_auth_status, kill_cli_probe_tree
from providers.oneshot_cli import installed_clis, resolve_general_cli as _resolve_general_cli
from schemas import AIConfigRequest, APIKeySaveRequest
from error_i18n import translate_detail


logger = logging.getLogger(__name__)


# One forced `/available-models?refresh=true` costs 11 outbound calls (Ollama,
# the anonymous OpenRouter catalogue, and one per keyed provider), and nothing
# stopped it from being repeated back to back.
#
# 8 s: a person clicking "refresh" cannot have new information within 8 s of the
# previous refresh, and 8 s is shorter than the serial round trip of the eleven
# lookups themselves, so an honest single click is never throttled. What it
# costs: a second deliberate click inside 8 s is served from cache instead of
# re-fetching, and the user must wait out the remainder to force a real refresh.
_FORCED_REFRESH_MIN_INTERVAL_SECONDS = 8.0
# 0.0 = never refreshed. `time.monotonic()` is always > 0, so the first forced
# refresh of the process is always allowed.
_last_forced_refresh = 0.0


def _forced_refresh_allowed() -> bool:
    """Rate gate for the caller-controlled `refresh` flag.

    Single-user desktop app, so one process-wide timestamp is the whole state:
    there is no second user whose refresh this could starve.
    """
    global _last_forced_refresh
    now = time.monotonic()
    if now - _last_forced_refresh < _FORCED_REFRESH_MIN_INTERVAL_SECONDS:
        return False
    _last_forced_refresh = now
    return True


def _require_ollama_port() -> None:
    """Raise OSError soon when nothing listens on Ollama's port.

    Windows retries a refused loopback connection for 2 s, so without Ollama every
    model list came 2 s late. A listening port accepts at once, however busy Ollama is.
    """
    socket.create_connection(("127.0.0.1", 11434), timeout=0.3).close()


_WINDOWS_INSTALL_CMDS = {
    "cursor":   ("irm 'https://cursor.com/install?win32=true' | iex", False),
    "copilot":  ("npm install -g @github/copilot", True),
    "opencode": ("npm install -g opencode-ai", True),
    "claude":   ("irm https://claude.ai/install.ps1 | iex", False),
    "codex":    ("npm install -g @openai/codex", True),
    # npm'deki 'agy'/'antigravity-cli' paketleri Google'ın değil (squatter).
    "agy":      ("irm 'https://antigravity.google/cli/install.ps1' | iex", False),
    # Kimi Code's official Windows installer (code.kimi.com); it puts kimi.exe in
    # ~/.kimi-code/bin. The old `pip install kimi-cli` installs the legacy CLI.
    "kimi":     ("irm https://code.kimi.com/kimi-code/install.ps1 | iex", False),
}

# Use official native installers where available so Finder's limited PATH or
# the installed Node/npm version does not block installation.
_MAC_INSTALL_CMDS = {
    "cursor":   ("curl https://cursor.com/install -fsS | bash", False),
    "copilot":  ("curl -fsSL https://gh.io/copilot-install | bash", False),
    "opencode": ("curl -fsSL https://opencode.ai/install | bash", False),
    "claude":   ("curl -fsSL https://claude.ai/install.sh | bash", False),
    "codex":    ("npm install -g @openai/codex", True),
    "agy":      ("curl -fsSL https://antigravity.google/cli/install.sh | bash", False),
}

_WINDOWS_LOGIN_CMDS = {
    "cursor":   "agent login",
    "copilot":  "copilot login",
    "codex":    "codex login",
    "opencode": "opencode auth login",
    "claude":   "claude auth login",
    "agy":      "agy login",
    "kimi":     "kimi login",
}

_MAC_LOGIN_CMDS = {
    "cursor":   "cursor-agent login",
    "copilot":  "copilot login",
    "codex":    "codex login",
    "opencode": "opencode auth login",
    "claude":   "claude auth login",
    "agy":      "agy login",
    "kimi":     "kimi login",
}

# Native installer'ların yaygın hedefleri. Script login aşamasına geçtiğinde
# yeni shell açmaya gerek kalmadan kurulan binary bulunabilsin.
_MAC_CLI_PATH = 'export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$HOME/.claude/bin:$HOME/.volta/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"'


def _mac_cli_path() -> str:
    # Terminal.app is launched via LaunchServices and may already be running.
    # Embed the managed paths in the command so it can find Node and its CLIs.
    prefix, runtime = managed_node.path_dirs("darwin")
    if not prefix and not runtime:
        return _MAC_CLI_PATH
    return (
        f'{_MAC_CLI_PATH}; managed_cli={shlex.quote(prefix)}; managed_node={shlex.quote(runtime)}; '
        'remaining="$PATH:"; PATH="$managed_cli"; '
        'while [ -n "$remaining" ]; do '
        'entry=${remaining%%:*}; remaining=${remaining#*:}; '
        'if [ -n "$entry" ] && [ "$entry" != "$managed_cli" ] && [ "$entry" != "$managed_node" ] '
        '&& [ ! "$entry" -ef "$managed_cli" ] && [ ! "$entry" -ef "$managed_node" ]; then '
        'PATH="${PATH:+$PATH:}$entry"; fi; done; '
        'if [ -n "$managed_node" ] && [ "$managed_node" != "$managed_cli" ]; then '
        'PATH="${PATH:+$PATH:}$managed_node"; fi; export PATH'
    )


async def _run_cli_capture(cmd: list, family: str | None, timeout: float = 20.0) -> str:
    """CLI komutunu çalıştırıp stdout'u döner (Windows'ta pencere açmadan).

    `family` ZORUNLU ve varsayılansız: bu fonksiyon üçüncü taraf CLI ikilileri
    çalıştırıyor (`cursor models`, `opencode models`, `cursor status`) ve
    2026-07-29'da canlı ölçüldü — `env=` verilmediği için çocuk süreç altı
    canary'nin ALTISINI da görüyordu (LOCAL_APP_TOKEN, API_KEY_ENCRYPTION_KEY,
    ve dört vendor anahtarı). Varsayılan bir aile koymak, yeni bir çağrı yerinin
    yanlış aileye sessizce düşmesi demek olurdu; burada sessiz yanlış aile
    "OpenCode'a Anthropic anahtarını vermek" anlamına geliyor.

    Modül düzeyinde duruyor (eskiden `create_config_router` içinde bir
    closure'dı) çünkü closure'ı test edebilmenin tek yolu HTTP ucundan geçmekti.
    """
    from providers.cli_base import build_spawn_env, cli_job
    from usage_limits import _CREATIONFLAGS, _NEW_SESSION

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=_CREATIONFLAGS,
        start_new_session=_NEW_SESSION,
        env=build_spawn_env(family),
    )
    job = cli_job(proc)
    finished = False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        finished = True
        return out.decode("utf-8", errors="ignore")
    except TimeoutError:
        return ""
    finally:
        try:
            if not finished:
                await kill_cli_probe_tree(proc)
        finally:
            if job is not None:
                job.close()


def _parse_opencode_models(raw: str) -> list:
    """OpenCode'un kendi ücretsiz ve Go abonelik modellerini UI modeline çevir."""
    models = []
    for line in raw.splitlines():
        line = line.strip()
        if "/" not in line or " " in line:
            continue
        if not line.startswith(("opencode/", "opencode-go/")):
            continue
        provider, short = line.split("/", 1)
        pretty = short.replace("-", " ").title()
        if short.endswith("-free"):
            pretty = pretty[:-5].strip()
        # Provider decides the label, not the "-free" suffix: opencode-go also
        # lists "-free" ids (space-bunny-free, longcat-2.5-preview-free) and they
        # still answer 403 "Go subscription is required" (measured 26 Sep 2026).
        if provider == "opencode-go":
            pretty += " (Go)"
        models.append({"id": f"opencode:{line}", "name": pretty, "provider": "subscription"})
        if provider != "opencode-go" and short.endswith("-free"):
            # The badge is data; the frontend words it in the UI language.
            models[-1]["tag"] = "free"
    return models


def _open_visible_terminal(shell_command: str, platform: str | None = None) -> None:
    """Komutu kullanıcının görebileceği, interaktif bir sistem terminalinde aç."""
    platform = platform or sys.platform
    if platform == "win32":
        CREATE_NEW_CONSOLE = 0x00000010
        subprocess.Popen(
            ["powershell", "-NoExit", "-ExecutionPolicy", "Bypass", "-Command", shell_command],
            creationflags=CREATE_NEW_CONSOLE,
        )
        return

    if platform == "darwin":
        # AppleScript ile Terminal'i kontrol etmek paketlenmiş uygulamada ek
        # Automation izni ister. Geçici .command dosyasını LaunchServices ile
        # açmak aynı görünür terminali izin diyaloğu olmadan ve argüman kaçış
        # problemi yaratmadan sağlar.
        fd, script_path = tempfile.mkstemp(prefix="unityai-cli-", suffix=".command")
        try:
            script = (
                "#!/bin/zsh\n"
                "trap 'rm -f -- \"$0\"' EXIT\n"
                "[ -f \"$HOME/.zprofile\" ] && source \"$HOME/.zprofile\"\n"
                "[ -f \"$HOME/.zshrc\" ] && source \"$HOME/.zshrc\"\n"
                f"{_MAC_CLI_PATH}\n"
                f"{shell_command}\n"
                "echo\n"
                "echo 'Bu pencereyi kapatabilirsiniz.'\n"
                "/bin/zsh -il\n"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(script)
            os.chmod(script_path, 0o700)
            completed = subprocess.run(
                ["/usr/bin/open", "-a", "Terminal", script_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "Terminal.app açılamadı.").strip()
                raise HTTPException(500, detail)
        except Exception:
            try:
                os.unlink(script_path)
            except OSError:
                pass
            raise
        return

    raise HTTPException(501, "Otomatik kurulum şu anda Windows ve macOS'ta destekleniyor.")


def _ps_literal(value: str) -> str:
    escaped = re.sub("['\u2018\u2019\u201a\u201b]", lambda match: match[0] * 2, value)
    return f"'{escaped}'"


def _install_terminal_command(cli: str, install_cmd: str, needs_npm: bool, platform: str) -> str:
    """Platform kabuğuna uygun kurulum + başarılıysa giriş komutunu üret."""
    # npm entries are fixed "npm install -g <package>" commands in both tables.
    managed_cmd = managed_node.managed_npm_install_cmd(install_cmd.rsplit(" ", 1)[-1], platform) if needs_npm else None
    if platform == "win32":
        if managed_cmd:
            install_cmd = "& " + " ".join(map(_ps_literal, managed_cmd))
        if not needs_npm:
            # An installer can call exit itself. Keep the visible terminal alive
            # so it can report that exit code, including download errors.
            finish = "if ($? -and ($LASTEXITCODE -eq 0)) { exit 0 }; exit 1"
            script = f"$LASTEXITCODE = 0; {install_cmd}; {finish}"
            if install_cmd.endswith(" | iex"):
                # Check the fetch separately: Invoke-Expression with no pipeline
                # input can succeed. Read $? inside the downloaded script's scope.
                script = (
                    f"$pipeline = {_ps_literal(install_cmd)}; "
                    "try { $source = Invoke-Expression ($pipeline -replace ' \\| iex$', '') } "
                    "catch { Write-Error $_; exit 1 }; "
                    "if ([string]::IsNullOrWhiteSpace($source)) { exit 1 }; "
                    "$LASTEXITCODE = 0; "
                    f"Invoke-Expression ($source + [Environment]::NewLine + {_ps_literal(finish)}); {finish}"
                )
            install_cmd = (
                f"$script = {_ps_literal(script)}; "
                "$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script)); "
                "& (Get-Process -Id $PID).Path -NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded"
            )
        install_step = f"$LASTEXITCODE = 0; {install_cmd}; $installOk = $? -and ($LASTEXITCODE -eq 0)"
        if needs_npm and not managed_cmd:
            prefix, runtime = managed_node.path_dirs(platform)
            restore_managed_path = ""
            if prefix or runtime:
                restore_managed_path = (
                    f"$managedCli = {_ps_literal(prefix)}; $managedNode = {_ps_literal(runtime)}; "
                    "$separators = [char[]]'\\/'; "
                    "$cliKey = $managedCli.TrimEnd($separators); $nodeKey = $managedNode.TrimEnd($separators); "
                    "$paths = $env:Path -split ';' | Where-Object { "
                    "$key = $_.Trim().Trim([char]34).Replace('/', '\\').TrimEnd($separators); "
                    "$key -and $key -ne $cliKey -and $key -ne $nodeKey }; "
                    "$env:Path = (@($managedCli) + @($paths) + @($managedNode) | Where-Object { $_ }) -join ';'; "
                )
            install_step = (
                "if ((-not (Get-Command npm -ErrorAction SilentlyContinue)) -and "
                "(Get-Command winget -ErrorAction SilentlyContinue)) { "
                "winget install -e --id OpenJS.NodeJS.LTS --accept-source-agreements --accept-package-agreements; "
                "$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + "
                "[Environment]::GetEnvironmentVariable('Path', 'User'); "
                f"{restore_managed_path}}}; "
                f"if (Get-Command npm -ErrorAction SilentlyContinue) {{ {install_step} }} "
                "else { Write-Host 'Node.js/npm bulunamadi. https://nodejs.org adresinden Node.js kurun.' "
                "-ForegroundColor Yellow; $installOk = $false }"
            )
        return (
            f"Write-Host '=== {cli} kurulumu basliyor ===' -ForegroundColor Cyan; "
            "$installOk = $false; "
            f"try {{ {install_step} }} catch {{ Write-Host $_ -ForegroundColor Red }}; "
            "Write-Host ''; if ($installOk) { "
            "Write-Host '=== Bitti. Bu pencereyi kapatip uygulamada Yenile''ye basabilirsiniz. ===' "
            "-ForegroundColor Green } else { "
            "Write-Host '=== Kurulum basarisiz. Yukaridaki hatayi kontrol edin. ===' -ForegroundColor Red }"
        )

    npm_guard = ""
    cli_path = _mac_cli_path()
    if managed_cmd:
        install_cmd = shlex.join(managed_cmd)
    elif not needs_npm:
        install_cmd = f"(set -o pipefail; {install_cmd})"
    if needs_npm and not managed_cmd:
        npm_guard = (
            "if ! command -v npm >/dev/null 2>&1; then "
            "echo 'Node.js/npm bulunamadi. Once https://nodejs.org adresinden Node.js kurun.'; "
            "install_status=127; else "
        )
        install_tail = "; install_status=$?; fi"
    else:
        install_tail = "; install_status=$?"

    login_cmd = _MAC_LOGIN_CMDS.get(cli, "")
    login_step = (
        f"echo; echo '=== Kurulum tamamlandi. Simdi hesap girisi aciliyor. ==='; "
        f"{login_cmd}; "
        if login_cmd else ""
    )
    return (
        f"echo '=== {cli} kurulumu basliyor ==='; "
        f"{cli_path}; {npm_guard}{install_cmd}{install_tail}; "
        "if [ \"$install_status\" -eq 0 ]; then "
        f"{login_step}"
        "echo; echo '=== Kurulum tamamlandi. Uygulamada Yenile butonuna basin. ==='; "
        "else echo; echo '=== Kurulum basarisiz. Yukaridaki hatayi kontrol edin. ==='; fi"
    )


def create_config_router(db):
    router = APIRouter()
    bind_settings_store(db)

    @router.get("/agent-guide")
    async def get_agent_guide(lang: Literal["tr", "en"] = Query(default="tr"),
                              x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        return {"language": lang, "sections": sections(lang),
                "addendum": db.get_setting(ADDENDUM_SETTING_KEY) or ""}

    @router.put("/agent-guide/addendum")
    async def put_agent_guide_addendum(body: object = Body(...),
                                      x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            raise HTTPException(400, "text must be a string")
        text = body["text"].strip()
        if len(text) > ADDENDUM_MAX_CHARS:
            raise HTTPException(400, "text exceeds the agent guide addendum limit")
        db.set_setting(ADDENDUM_SETTING_KEY, text)
        return {"addendum": text}

    # Settings > Agent > Script tool (app_settings `script_tool_enabled`, on when
    # unset). A session reads it when it starts: a running one keeps its tools.
    @router.get("/agent-settings/script-tool")
    async def get_script_tool_setting(x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        return {"enabled": script_tool_enabled()}

    @router.put("/agent-settings/script-tool")
    async def put_script_tool_setting(body: object = Body(...),
                                      x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            raise HTTPException(400, "enabled must be true or false")
        set_script_tool_enabled(body["enabled"])
        return {"enabled": script_tool_enabled()}

    @router.post("/save-ai-config")
    async def save_config(req: AIConfigRequest, x_session_token: str = Header(alias="X-Session-Token")):
        user_id, _ = require_user(db, x_session_token, req.user_id)
        # 'CLI_SESSION' abonelik modunun placeholder'ıdır, GERÇEK key değildir.
        # Frontend state'inde bayat kalıp bulut modele geçişte buraya sızıyor ve
        # kullanıcının gerçek API key'inin ÜZERİNE yazıyordu (nvidia 401 bug'ı,
        # 2026-07-13 canlı yakalandı) → asla key olarak kaydetme.
        try:
            chat_model.check_model_choice(req.provider_type, req.model_name)
        except chat_model.ChatModelError as exc:
            raise HTTPException(400, exc.code)
        if req.conversation_id is not None:
            require_conversation_owner(db, x_session_token, req.conversation_id)
            try:
                chat_model.check_chat(db, user_id, req.conversation_id)
            except chat_model.ChatModelError as exc:
                raise HTTPException(404, exc.code)
        # The key goes first: a failing write must leave the pick untouched,
        # and a refused pick (checked above) must leave the key untouched.
        if req.api_key and req.api_key != "CLI_SESSION" and req.provider_type not in ("ollama", "subscription"):
            db.save_api_key(user_id, req.provider_type, req.api_key)
        try:
            if req.conversation_id is not None:
                # A pick on the desktop is optimistic (a keyless cloud model is
                # taken, then Settings asks for the key), so readiness is not a
                # refusal here; the chat shows "provider not ready" instead.
                chat_model.pick_chat_model(db, user_id, req.conversation_id, req.provider_type,
                                           req.model_name, require_ready=False)
            else:
                # No chat on screen: only the default for new chats changes.
                chat_model.pick_default_model(db, user_id, req.provider_type, req.model_name)
        except chat_model.ChatModelError as exc:
            raise HTTPException(404 if exc.code == "unknown_chat" else 400, exc.code)
        return {"status": "success"}

    @router.get("/get-ai-config/{user_id}")
    async def get_config(user_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        require_user(db, x_session_token, user_id)
        provider_type, model_name, _, _ = db.get_ai_config(user_id)
        has_key = provider_type != "ollama" and bool(db.get_api_key(user_id, provider_type))
        return {
            "provider_type": provider_type,
            "model_name": model_name,
            "has_key": has_key,
        }

    @router.get("/provider-ready/{user_id}")
    async def provider_ready(user_id: int, refresh: bool = False,
                             provider_type: str | None = None, model_name: str | None = None,
                             x_session_token: str = Header(alias="X-Session-Token")):
        """Seçili sağlayıcı GERÇEKTEN kullanılabilir mi? Sohbet kapısının tek kaynağı.

        Model seçilmiş olması yetmiyor: arkasındaki şeyin var olması gerekiyor
        (bulut → API anahtarı, CLI → kurulu, Ollama → servis ayakta). Sebep bir
        ürün kararı: kullanıcıya hiçbir şeyi habersiz kurmuyoruz, dolayısıyla
        sağlayıcısı olmayan kullanıcı bozuk bir sohbete DÜŞMEMELİ — ilk mesajında
        ham bir istisna görmek yerine ne yapması gerektiğini görüyor.

        ⚠️ Bu uç METİN DÖNDÜRMÜYOR, KOD döndürüyor (`needs`). Sebebi ölçülmüş bir
        borç: backend'de kullanıcıya görünen ~300 sabit Türkçe metin var ve
        çeviri mekanizması YOK. Buraya cümle koymak o borcu büyütürdü; metni
        frontend kendi sözlüğünden kuruyor.

        `needs` = None | "apikey" | "install" | "login" | "service"
        `kind`  = "api" | "cli" | "local"

        With `provider_type` + `model_name` it answers for that pair (the
        chat on screen, whose model is per chat); otherwise for the global
        default. The decision itself is `chat_model.provider_readiness`.
        """
        require_user(db, x_session_token, user_id)
        if provider_type is not None and model_name is not None:
            try:
                provider_type, model_name = chat_model.check_model_choice(provider_type, model_name)
            except chat_model.ChatModelError as exc:
                raise HTTPException(400, exc.code)
        else:
            provider_type, model_name, _, _ = db.get_ai_config(user_id)

        if provider_type == "ollama":
            # The local service has to be UP, not just installed.
            import httpx  # only this branch uses it
            ayakta = False
            try:
                async with httpx.AsyncClient(timeout=2.0) as c:
                    ayakta = (await c.get("http://localhost:11434/api/tags")).status_code == 200
            except Exception:
                ayakta = False
            return chat_model.provider_readiness(db, user_id, provider_type, model_name,
                                                 ollama_up=lambda: ayakta)

        if provider_type == "subscription":
            doctor = await cli_doctor(refresh=refresh, x_session_token=x_session_token)
            return chat_model.provider_readiness(db, user_id, provider_type, model_name,
                                                 cli_state=lambda aile: doctor.get(aile) or {})
        return chat_model.provider_readiness(db, user_id, provider_type, model_name)

    @router.get("/api-keys/{user_id}")
    async def get_api_keys(user_id: int, x_session_token: str = Header(alias="X-Session-Token")):
        require_user(db, x_session_token, user_id)
        keys = db.get_all_api_keys(user_id)
        masked = {}
        for provider, key in keys.items():
            if len(key) > 8:
                masked[provider] = f"{'•' * (len(key) - 4)}{key[-4:]}"
            else:
                masked[provider] = "••••••••"
        return {"keys": masked, "providers_with_keys": list(keys.keys())}

    @router.post("/api-keys/save")
    async def save_api_key(req: APIKeySaveRequest, x_session_token: str = Header(alias="X-Session-Token"),
                           x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        user_id, _ = get_current_user(db, x_session_token)
        if not req.provider_type:
            raise HTTPException(400, "provider_type gerekli.")
        if not req.api_key:
            raise HTTPException(400, "API key boş olamaz.")
        db.save_api_key(user_id, req.provider_type, req.api_key)
        return {"status": "success", "message": translate_detail(f"{req.provider_type} API key kaydedildi.", x_ui_lang)}

    @router.delete("/api-keys/{user_id}/{provider_type}")
    async def delete_api_key(user_id: int, provider_type: str, x_session_token: str = Header(alias="X-Session-Token")):
        require_user(db, x_session_token, user_id)
        db.delete_api_key(user_id, provider_type)
        return {"status": "success"}

    def _merge_live_cloud(cloud: list, user_id: int, force: bool) -> dict:
        """Bulut model listesini CANLI kur; elle yazılı katalog yok.

        Her kaynak TEK bir soruyu cevaplıyor ve rolleri karışmıyor:

          * sağlayıcının kendi `/v1/models`i (kullanıcının anahtarıyla)
            -> "bu hesap neyi çağırabiliyor" — listenin kaynağı budur.
          * OpenRouter'in ACIK katalogu (anahtar gerekmiyor, olculdu 30 Agu
            2026: HTTP 200, 396 model) -> "bu modelin duzgun adi, baglam
            penceresi, fiyati ve OpenRouter karsiligi ne" — yalniz kunye.

        Anahtar yoksa ya da canli liste alinamazsa sağlayıcı GORUNMEZ OLMUYOR:
        OpenRouter katalogundaki o ad alaninin modelleri yedek liste olarak
        gosteriliyor, `verified: False` ile. Bos bir grup, "bu saglayici yok"
        diye okunurdu; oysa dogru cumle "hesabinda dogrulanmadi".

        Uc hal ayri kaliyor: `available: True` · `available: False` ·
        alan HIC yok (bilinmiyor).
        """
        durum: dict[str, str] = {}
        or_katalog = model_catalog.openrouter_catalog(force=force) or {}

        def _kunye(saglayici: str, mid: str) -> dict:
            or_id = model_catalog.openrouter_id_for(saglayici, mid)
            kayit = or_katalog.get(or_id or "")
            alanlar: dict = {}
            if or_id and saglayici != "openrouter":
                alanlar["openrouter_id"] = or_id
            if kayit:
                alanlar["name"] = kayit["name"]
                if kayit.get("context_length"):
                    alanlar["context_length"] = kayit["context_length"]
                fiyat = (kayit.get("pricing") or {}).get("prompt")
                try:
                    if fiyat is not None and float(fiyat) > 0:
                        alanlar["paid"] = True
                except (TypeError, ValueError):
                    pass
            return alanlar

        for saglayici in model_catalog.supported_providers():
            anahtar = db.get_api_key(user_id, saglayici) or ""
            canli = model_catalog.list_models(saglayici, anahtar, force=force)
            if canli:
                durum[saglayici] = "live"
                for mid in sorted(canli):
                    if not model_catalog.is_chat_model(mid):
                        continue
                    if api_model_replacement(saglayici, mid) != mid:
                        continue
                    model = {"id": mid, "name": canli[mid], "provider": saglayici,
                             "available": True, "verified": True, "source": "live"}
                    model.update(_kunye(saglayici, mid))
                    cloud.append(model)
                continue

            durum[saglayici] = "no_key" if not (isinstance(anahtar, str) and anahtar) else "unknown"
            ns = model_catalog.openrouter_id_for(saglayici, "x")
            onek = ns.rsplit("/", 1)[0] + "/" if ns and "/" in ns else None
            if not onek:
                continue
            for or_id, kayit in sorted(or_katalog.items()):
                if not or_id.startswith(onek) or not model_catalog.is_chat_model(or_id):
                    continue
                yerel = model_catalog.native_id_from_openrouter(
                    saglayici, or_id.split("/", 1)[1])
                if not yerel:
                    continue
                if api_model_replacement(saglayici, yerel) != yerel:
                    continue
                model = {"id": yerel, "name": kayit["name"], "provider": saglayici,
                         "verified": False, "source": "openrouter",
                         "openrouter_id": or_id}
                if kayit.get("context_length"):
                    model["context_length"] = kayit["context_length"]
                cloud.append(model)
        return durum

    # Copilot'un programatik model listeleme komutu yok → statik liste (dinamik
    # endpoint'ten servis edilir ki plan-caps disabled bayrakları eklenebilsin).
    # Also feeds /available-models: the same ids used to be typed out in both
    # endpoints, and two hand-kept copies drift (hygiene audit, 5 Sep 2026).
    _COPILOT_MODELS = [
        {"id": "copilot-auto",              "name": "Copilot Auto",      "provider": "subscription", "tag": "recommended"},
        {"id": "copilot-claude-sonnet-5.5", "name": "Claude Sonnet 5.5", "provider": "subscription"},
        {"id": "copilot-claude-sonnet-5",   "name": "Claude Sonnet 5",   "provider": "subscription"},
        {"id": "copilot-gpt-6.3-astra",     "name": "GPT-6.3 Astra",     "provider": "subscription"},
        {"id": "copilot-gpt-5.6-sol",       "name": "GPT-5.6 Sol",       "provider": "subscription"},
        {"id": "copilot-gpt-5.6-luna",      "name": "GPT-5.6 Luna",      "provider": "subscription"},
        {"id": "copilot-gemini-4-hydrogen", "name": "Gemini 4 Hydrogen", "provider": "subscription"},
    ]

    # Codex modelleri: statik liste. Hesap/plan cevabı tutarsız olabildiği için
    # bunlara kalıcı UI kilidi uygulanmaz; kullanıcı modeli her zaman deneyebilir.
    _CODEX_MODELS = [
        # Ids as listed by Codex's own model catalog (~/.codex/models_cache.json,
        # fetched 24 Sep 2026 by codex-cli 0.156.1: gpt-6-astra/sol/luna visible;
        # ids as listed by codex-cli 0.159.3 on 1 Oct 2026, gpt-6.1-sol added;
        # gpt-6.1-terra seen in `codex debug models` on 27 Oct 2026;
        # gpt-6.2-astra/sol listed by codex-cli 0.171.0 on 21 Nov 2026;
        # gpt-6.3-astra in the catalog fetched by codex-cli 0.178.0 on 16 Dec 2026).
        {"id": "gpt-6.3-astra", "name": "GPT-6.3 Astra",  "provider": "subscription"},
        {"id": "gpt-6.2-astra", "name": "GPT-6.2 Astra",  "provider": "subscription"},
        {"id": "gpt-6.2-sol",   "name": "GPT-6.2 Sol",    "provider": "subscription"},
        {"id": "gpt-6-astra",   "name": "GPT-6 Astra",    "provider": "subscription"},
        {"id": "gpt-6.1-sol",   "name": "GPT-6.1 Sol",    "provider": "subscription"},
        {"id": "gpt-6.1-terra", "name": "GPT-6.1 Terra",  "provider": "subscription"},
        {"id": "gpt-6-sol",     "name": "GPT-6 Sol",      "provider": "subscription"},
        {"id": "gpt-6-luna",    "name": "GPT-6 Luna",     "provider": "subscription"},
        {"id": "gpt-5.6-luna",  "name": "GPT-5.6 Luna",   "provider": "subscription"},
    ]

    async def build_available_models(user_id: int | None, refresh: bool = False) -> dict:
        """The model picker's catalog: `GET /available-models` and the phone's
        `list_models` both end here, so the phone sees what the desktop sees,
        with the same caching and timeouts. `user_id` None = no cloud merge
        (the caller could not be identified)."""
        models = {
            "local": [],
            # Bulut listesi artık ELLE YAZILMIYOR (Karar: Burak, 30 Ağu 2026).
            # Boş kuruluyor; `_merge_live_cloud` sağlayıcıların kendi
            # `/v1/models` cevabından dolduruyor, künyeyi de OpenRouter'ın
            # açık kataloğundan alıyor. Silinen 40 satırlık sözlük, listelediği
            # şeyden ayrışıyordu: Groq modeli 16 Ağu'da kapanmıştı ve katalog
            # hâlâ onu tek seçenek olarak sunuyordu.
            "cloud": [],
            "subscription": [
                {"id": "claude-sonnet-5-6",    "name": "Claude Sonnet 5.6 (CLI)",       "provider": "subscription"},
                {"id": "claude-sonnet-5-5",    "name": "Claude Sonnet 5.5 (CLI)",       "provider": "subscription"},
                {"id": "claude-sonnet-5",      "name": "Claude Sonnet 5 (CLI)",         "provider": "subscription"},
                {"id": "claude-fable-5-2",     "name": "Claude Fable 5.2 (CLI)",        "provider": "subscription"},
                {"id": "claude-fable-5-1",     "name": "Claude Fable 5.1 (CLI)",        "provider": "subscription"},
                {"id": "claude-fable-5",       "name": "Claude Fable 5 (CLI)",          "provider": "subscription"},
                {"id": "claude-opus-5-6",      "name": "Claude Opus 5.6 (CLI)",         "provider": "subscription"},
                {"id": "claude-opus-5-5",      "name": "Claude Opus 5.5 (CLI)",         "provider": "subscription"},
                {"id": "claude-opus-5",        "name": "Claude Opus 5 (CLI)",           "provider": "subscription"},
                {"id": "claude-haiku-5-5",     "name": "Claude Haiku 5.5 (CLI)",        "provider": "subscription"},
                {"id": "claude-opus-4-8",      "name": "Claude 4.8 Opus (CLI)",         "provider": "subscription"},
                {"id": "claude-sonnet-4-6",    "name": "Claude 4.6 Sonnet (CLI)",       "provider": "subscription"},
                {"id": "claude-haiku-4-5",     "name": "Claude 4.5 Haiku (CLI)",        "provider": "subscription"},
                *[{**model, "name": f"Codex ({model['name']})"} for model in _CODEX_MODELS],
                # Kimi Code CLI aliases (`-m` takes them as is). kimi-code/k3,
                # kimi-for-coding and kimi-for-coding-highspeed are in the doc's
                # config.toml example; k3.1-pro is in the CLI's own "Kimi For
                # Coding" catalog (kimi.exe 2.5.3). Login provisions the aliases
                # an account has; a missing one gets kimi_model_unavailable.
                # Ids saved as kimi-k3 / kimi-k2.7-code map in families.kimi_cli_model.
                {"id": "kimi-code/k3",                        "name": "Kimi K3 (CLI)",                   "provider": "subscription"},
                {"id": "kimi-code/k3.1-pro",                  "name": "Kimi K3.1 Pro (CLI)",             "provider": "subscription"},
                {"id": "kimi-code/kimi-for-coding",           "name": "Kimi For Coding (CLI)",           "provider": "subscription"},
                {"id": "kimi-code/kimi-for-coding-highspeed", "name": "Kimi For Coding HighSpeed (CLI)", "provider": "subscription"},
                {"id": "gemini-4-neon",                "name": "Gemini 4 Neon",               "provider": "subscription"},
                {"id": "gemini-4-orchestrator-neon",   "name": "Orchestrator (Neon)",         "provider": "subscription"},
                {"id": "gemini-4-carbon",              "name": "Gemini 4 Carbon",             "provider": "subscription"},
                {"id": "gemini-4-hydrogen",            "name": "Gemini 4 Hydrogen",           "provider": "subscription"},
                {"id": "gemini-helium",                "name": "Gemini Helium",               "provider": "subscription", "tag": "recommended"},
                {"id": "gemini-4-orchestrator-carbon", "name": "Orchestrator (Carbon)",       "provider": "subscription"},
                # Gemini and Claude effort is picked in the effort selector, not here.
                {"id": "agy-claude-opus-5-5",          "name": "Claude Opus 5.5",            "provider": "subscription"},
                {"id": "agy-claude-sonnet-5-5",        "name": "Claude Sonnet 5.5",          "provider": "subscription"},
                {"id": "agy-gpt-oss-120b",             "name": "GPT-OSS 120B (Medium)",       "provider": "subscription"},
                # GitHub Copilot CLI (statik — copilot'un programatik model listesi yok;
                # ID'ler CLI'ın kendi model seçicisinden alındı, 2026-07-13)
                # The desktop's plan lock (`disabled`), as /cli-models/copilot marks it.
                *_apply_plan_caps("copilot", [dict(m) for m in _COPILOT_MODELS]),
                # Cursor ve OpenCode modelleri DİNAMİK: /cli-models/{cli} endpoint'i
                # kullanıcının hesabına/kurulumuna göre canlı liste döner.
            ]
        }

        try:
            def fetch_ollama():
                _require_ollama_port()
                req = urllib.request.Request("http://127.0.0.1:11434/api/tags")
                with urllib.request.urlopen(req, timeout=3) as response:
                    return json.loads(response.read())

            ollama_data = await asyncio.to_thread(fetch_ollama)
            for model in ollama_data.get("models", []):
                model_name = model.get("name", "")
                if model_name:
                    models["local"].append(
                        {
                            "id": model_name,
                            "name": model_name.split(":")[0].title() + " (Local)",
                            "provider": "ollama",
                        }
                    )
        except Exception as exc:
            logger.warning(f"Ollama list fetch failed: {exc}")

        # Canlı bulut listesi: ağ çağrısı yapıyor, o yüzden hem önbellekli hem
        # de asla yükseltmiyor. Burada patlamak, elle yazılı katalogla gayet iyi
        # çalışan model seçicisini komple çökertirdi.
        try:
            if user_id is None:
                raise ValueError("caller not identified")
            models["cloud_sources"] = await asyncio.to_thread(
                _merge_live_cloud, models["cloud"], user_id, refresh
            )
        except Exception as exc:
            logger.warning(f"Canlı bulut model listesi birleştirilemedi: {exc}")
            models["cloud_sources"] = {}

        return models

    router.list_models = build_available_models

    @router.get("/available-models")
    async def get_available_models(
        refresh: bool = False,
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        # Kimliksizken de iş yapıyordu: yanıt üretmek için Ollama'yı
        # (127.0.0.1:11434) yokluyor, yani makinede hangi yerel modellerin
        # kurulu olduğunu doğrulanmamış bir çağırana söylüyordu. Küçük ama
        # keşif adımı; kapı işten ÖNCE.
        _check_token(x_session_token)
        # A forced refresh that arrives too soon after the previous one is
        # downgraded to a cached read; the endpoint still answers, just without
        # eleven fresh outbound calls.
        if refresh and not _forced_refresh_allowed():
            logger.info("Yenile isteği kısıldı; önbellekten yanıtlanıyor")
            refresh = False
        try:
            user_id, _ = get_current_user(db, x_session_token)
        except Exception as exc:
            logger.warning(f"Canlı bulut model listesi birleştirilemedi: {exc}")
            user_id = None
        return await build_available_models(user_id, refresh)

    @router.get("/effort-capabilities")
    async def effort_capabilities(
        provider: str = "",
        model: str = "",
        x_session_token: str = Header(alias="X-Session-Token", default=""),
    ):
        """Aktif provider+model'in GERÇEKTEN desteklediği effort seviyeleri.
        Frontend seçici bunu gösterir — desteklenmeyen seviye hiç listelenmez."""
        # Bu uç yan etkili/bilgi sızdırıcı: token SORULUYOR ama 2026-07-27
        # denetimine kadar HİÇ doğrulanmıyordu (imzada vardı, gövdede yoktu).
        _check_token(x_session_token)
        from providers.effort_caps import get_effort_caps
        return get_effort_caps(provider, model)

    @router.get("/cli-availability")
    async def cli_availability(x_session_token: str = Header(alias="X-Session-Token", default="")):
        """CLI sağlayıcılarının kullanıcı PC'sinde kurulu olup olmadığını döner.
        Bunlar gömülü DEĞİL — kullanıcının kurmuş olması gerekir.
        Frontend, kurulu olmayan bir CLI modeli seçilince uyarı gösterir."""
        _check_token(x_session_token)
        return installed_clis(_resolve_general_cli)

    # ── Dinamik CLI model listeleri (cursor: hesaba göre; opencode: kuruluma göre) ──
    _cli_models_cache: dict = {}   # cli → (timestamp, models)
    _CLI_MODELS_TTL = 300          # 5 dk — CLI listeleri nadiren değişir

    def _parse_cursor_models(raw: str) -> list:
        """`agent models` çıktısı: 'id - Display Name' satırları.
        '-fast' hız varyantları listeyi 2x şişiriyor → elenir (id'yi bilen
        kullanıcı yine seçebilir; UI listesi derli toplu kalsın)."""
        models = []
        for line in raw.splitlines():
            line = line.strip()
            if " - " not in line or line.lower().startswith("available"):
                continue
            mid, _, name = line.partition(" - ")
            mid = mid.strip()
            name = name.strip()
            if not mid or mid.endswith("-fast"):
                continue
            # "Auto (current, default)" → "Auto"
            name = name.split(" (current")[0].split(" (default")[0].strip()
            models.append({"id": f"cursor-{mid}", "name": name, "provider": "subscription"})
        return models

    def _apply_plan_caps(cli: str, models: list) -> list:
        """Yalnız Cursor/Copilot'un doğrulanmış ``Auto-only`` planını işaretle.

        Codex account/plan sinyali model erişimiyle tutarlı olmadığı için Codex
        modelleri hiçbir koşulda burada kilitlenmez.
        """
        if cli not in ("cursor", "copilot"):
            return models
        from providers.oneshot_cli import get_named_models_cap
        if get_named_models_cap(cli) is False:
            for m in models:
                if m["id"].lower() != f"{cli}-auto":
                    m["disabled"] = True
                    m["disabled_reason"] = "plan"
        return models

    def plan_locked(provider_type: object, model_name: object) -> bool:
        """Would /cli-models mark this pick `disabled`? The phone's `set_model`
        asks, so it cannot pick what the desktop's picker refuses. Reads only
        the plan-caps file, no CLI or network."""
        if provider_type != "subscription" or not isinstance(model_name, str):
            return False
        # The CLI the runner would start, so a differently cased id is locked too.
        cli = subscription_family(model_name)
        return cli in ("cursor", "copilot") and bool(_apply_plan_caps(cli, [{"id": model_name}])[0].get("disabled"))

    router.plan_locked = plan_locked

    @router.get("/cli-models/{cli}")
    async def cli_models(cli: str, x_session_token: str = Header(alias="X-Session-Token", default="")):
        """Cursor/OpenCode: canlı model listesi; Copilot/Codex: statik liste.
        Yalnız Cursor/Copilot Auto-only planı disabled bayrağı üretir. 5 dk cache."""
        _check_token(x_session_token)
        import time
        from providers.oneshot_cli import resolve_cli_cmd, get_named_models_cap, probe_named_models

        if cli not in ("cursor", "opencode", "copilot", "codex"):
            raise HTTPException(404, "Desteklenen: cursor, opencode, copilot, codex")

        import copy as _copy
        cached = _cli_models_cache.get(cli)
        if cached and time.time() - cached[0] < _CLI_MODELS_TTL:
            # Bayraklar cache'e YAZILMAZ — plan bilgisi turda değişebilir (canlı
            # öğrenme) → her istekte taze uygulanır.
            return {"models": _apply_plan_caps(cli, _copy.deepcopy(cached[1])), "installed": True}

        codex_binary = _resolve_general_cli("codex") if cli == "codex" else None
        base = resolve_cli_cmd(cli) if cli != "codex" else ([codex_binary] if codex_binary else None)
        if not base:
            return {"models": [], "installed": False}

        if cli == "copilot":
            import copy
            models = copy.deepcopy(_COPILOT_MODELS)
        elif cli == "codex":
            import copy
            models = copy.deepcopy(_CODEX_MODELS)
        else:
            try:
                # Aile ÇIPLAK CLI adından çözülüyor ("cursor" / "opencode").
                # env_family artık çıplak adı da tanıyor; tanımasaydı OpenCode
                # "claude" ailesine düşer ve vendor anahtarlarını görürdü.
                from providers.cli_base import env_family
                raw = await _run_cli_capture([*base, "models"], env_family(cli))
                models = _parse_cursor_models(raw) if cli == "cursor" else _parse_opencode_models(raw)
            except Exception as exc:
                logger.warning(f"cli-models({cli}) alınamadı: {exc}")
                models = []

        # Plan yeteneği bilinmiyorsa TEK SEFERLİK ucuz probe (sonuç haftalık cache'li
        # dosyada). İlk açılışta grup birkaç sn "yükleniyor" gösterir, sonrası anlık.
        if cli in ("cursor", "copilot") and get_named_models_cap(cli) is None:
            await probe_named_models(cli)

        if models:
            _cli_models_cache[cli] = (time.time(), _copy.deepcopy(models))
        return {"models": _apply_plan_caps(cli, models), "installed": True}

    # ── CLI doktoru: kurulu mu + giriş yapılmış mı ──────────────────
    _doctor_cache: dict = {}
    _doctor_generation = 0
    _doctor_measurement: asyncio.Task | None = None

    def invalidate_doctor():
        nonlocal _doctor_generation, _doctor_measurement
        _doctor_generation += 1
        _doctor_measurement = None
        _doctor_cache.clear()
        _doctor_cache["generation"] = _doctor_generation

    async def measure_doctor(generation: int):
        from providers.oneshot_cli import resolve_cli_cmd

        async def cursor_login() -> bool | None:
            base = resolve_cli_cmd("cursor")
            if not base:
                return None
            from providers.cli_base import env_family
            out = await _run_cli_capture([*base, "status"], env_family("cursor"), timeout=10)
            low = out.lower()
            # DİKKAT: "not logged in" metni "logged in" alt-dizesini içerir →
            # negatifi ÖNCE kontrol et, yoksa çıkış yapmış kullanıcı "giriş yapmış" görünür.
            if "not logged in" in low or "not authenticated" in low or "please log in" in low:
                return False
            if "logged in" in low:
                return True
            return None

        def copilot_other_auth() -> bool:
            # Copilot CLI also authenticates with a token env var or a gh login and then
            # may write a config without lastLoggedInUser; only existence is checked.
            if any(os.environ.get(k) for k in ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN")):
                return True
            if os.environ.get("GH_CONFIG_DIR"):
                gh_dir = os.environ["GH_CONFIG_DIR"]
            elif os.name == "nt":
                gh_dir = os.path.join(os.environ.get("APPDATA") or "", "GitHub CLI")
            else:
                gh_dir = os.path.join(os.environ.get("XDG_CONFIG_HOME")
                                      or os.path.expanduser(os.path.join("~", ".config")), "gh")
            return os.path.isfile(os.path.join(gh_dir, "hosts.yml"))

        def copilot_login() -> bool | None:
            # Login durumu config dosyasında — spawn'sız, anlık.
            import json as _json
            try:
                p = os.path.expanduser(os.path.join("~", ".copilot", "config.json"))
                with open(p, "r", encoding="utf-8") as f:
                    txt = "\n".join(l for l in f.read().splitlines() if not l.strip().startswith("//"))
                if (_json.loads(txt) or {}).get("lastLoggedInUser"):
                    return True
            except FileNotFoundError:
                pass
            except Exception:
                return None
            # No recorded login: signed out only when no other sign-in route exists.
            return None if copilot_other_auth() else False

        data = {cli: {"installed": installed, "loggedIn": None}
                for cli, installed in installed_clis(_resolve_general_cli).items()}
        # OpenCode's auth is optional (free models).
        data["opencode"]["loggedIn"] = True
        checks = {
            family: cli_auth_status(family)
            for family in ("claude", "codex", "agy")
            if data.get(family, {}).get("installed")
        }
        if data["cursor"]["installed"]:
            checks["cursor"] = cursor_login()
        results = await asyncio.gather(*checks.values(), return_exceptions=True)
        for family, status in zip(checks, results):
            if isinstance(status, bool):
                data[family]["loggedIn"] = status
        if data["copilot"]["installed"]:
            data["copilot"]["loggedIn"] = copilot_login()
        if not data["opencode"]["installed"]:
            data["opencode"]["loggedIn"] = None

        if generation > _doctor_cache.get("generation", 0):
            _doctor_cache.update(t=time.time(), data=data, generation=generation)
            if data.get("agy", {}).get("loggedIn") is True:
                from agentic.chat_titles import clear_agy_signed_out_cache

                clear_agy_signed_out_cache()
        return data

    @router.get("/cli-doctor")
    async def cli_doctor(refresh: bool = False, x_session_token: str = Header(alias="X-Session-Token", default="")):
        nonlocal _doctor_generation, _doctor_measurement
        _check_token(x_session_token)
        if not refresh:
            if _doctor_measurement is not None and not _doctor_measurement.done():
                return await asyncio.shield(_doctor_measurement)
            if _doctor_cache.get("t", 0) > time.time() - 60:
                return _doctor_cache["data"]
        else:
            refresh_path_from_registry()
            from providers.oneshot_cli import clear_plan_caps
            clear_plan_caps()
            _cli_models_cache.clear()

        _doctor_generation += 1
        _doctor_measurement = asyncio.create_task(measure_doctor(_doctor_generation))
        return await asyncio.shield(_doctor_measurement)

    # ── Tek tık kurulum / giriş: kullanıcının GÖREBİLECEĞİ bir terminal
    #    penceresi açar (kurulum çıktısı + tarayıcı login akışı orada yaşar). ──
    @router.post("/cli-install/{cli}")
    async def cli_install(cli: str, x_session_token: str = Header(alias="X-Session-Token", default=""),
                          x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        _check_token(x_session_token)
        install_map = _MAC_INSTALL_CMDS if sys.platform == "darwin" else _WINDOWS_INSTALL_CMDS
        entry = install_map.get(cli)
        if not entry:
            raise HTTPException(404, f"'{cli}' için otomatik kurulum desteklenmiyor.")
        cmd, needs_npm = entry
        # Without a managed runtime, check for npm inside the user's terminal.
        _open_visible_terminal(_install_terminal_command(cli, cmd, needs_npm, sys.platform))
        refresh_path_from_registry()
        invalidate_doctor()
        return {"status": "started", "message": translate_detail("Kurulum penceresi açıldı.", x_ui_lang)}

    @router.post("/cli-login/{cli}")
    async def cli_login(cli: str, x_session_token: str = Header(alias="X-Session-Token", default=""),
                        x_ui_lang: str | None = Header(default=None, alias="X-UI-Lang")):
        _check_token(x_session_token)
        login_map = _MAC_LOGIN_CMDS if sys.platform == "darwin" else _WINDOWS_LOGIN_CMDS
        cmd = login_map.get(cli)
        if not cmd:
            raise HTTPException(404, f"'{cli}' için giriş akışı desteklenmiyor.")
        if sys.platform == "darwin":
            visible_cmd = (
                f"echo '=== {cli} girisi: acilan tarayicida hesabinizla giris yapin ==='; "
                f"{_mac_cli_path()}; {cmd}"
            )
        else:
            visible_cmd = (
                f"Write-Host '=== {cli} girisi: acilan tarayicida hesabinizla giris yapin ===' "
                f"-ForegroundColor Cyan; {cmd}"
            )
        _open_visible_terminal(visible_cmd)
        invalidate_doctor()
        return {"status": "started", "message": translate_detail("Giriş penceresi açıldı.", x_ui_lang)}

    return router
