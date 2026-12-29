"""
Codex'i KALICI INTERAKTIF session olarak süren köprü (codex app-server, JSON-RPC).

Headless `codex exec` (tek atımlık) yerine `codex app-server`'ı tek uzun-yaşayan
süreç olarak sürer — Claude'daki ClaudeSDKClient'ın muadili:
- Sohbet başına tek canlı app-server süreci → bağlam turlar arası korunur (thread).
- NATIVE onay: server `item/commandExecution/requestApproval` /
  `item/fileChange/requestApproval` gönderir → biz command_gates üzerinden onay
  kartına çevirip {"decision":"accept"|"decline"} döneriz (can_use_tool eşdeğeri).
- MCP izin onayı: `item/permissions/requestApproval` ayrı cevap şeması kullanır;
  kabulde istenen izin profili `permissions` alanıyla geri verilir.
- Abonelik (ChatGPT) auth: API key gerekmez — codex kendi login'ini kullanır.

Protokol (codex-cli 0.145.0, ampirik doğrulandı):
- Framing: NDJSON (her mesaj tek satır UTF-8 JSON + '\n'). Content-Length ve
  wire üzerinde `jsonrpc` alanı YOK.
- Akış: initialize → initialized(notif) → thread/start → turn/start → (stream) →
  turn/completed. Onaylar Server→Client request (id + method) olarak gelir.
- decision enum: accept | acceptForSession | decline | cancel.

Yield edilen event'ler AgentEvent.data şekline uyar (claude_sdk_session ile aynı):
text / thinking / tool_call / tool_result / command_approval_needed / response / done / error.
"""
import asyncio
import collections
import json
import logging
import ntpath
import os
import posixpath
import re
import sys
import time
import uuid
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Optional, Sequence, Set

import managed_node
import process_tree
import unity_file_guard
from computer_use import registration
from browser_use import registration as browser_registration
from connectors import registration as connectors_registration
from game_pictures import captures_in_text, is_play_tool
from providers.text_blocks import block_break
from agentic import turn_input
from secret_redaction import redact_secrets
from agentic.command_gates import APPROVAL_GATES, APPROVAL_RESULTS, APPROVAL_TIMEOUT_S
from agentic.command_gates import cancel_gate, mark_timed_out, register_gate, release_gate

logger = logging.getLogger(__name__)

# UnityMCP'nin 40+ araçlık şema/status mesajı tek NDJSON satırında asyncio'nun
# varsayılan 64 KiB StreamReader limitini aşabiliyor. Makul bir üst sınır koy;
# sınırsız buffer kullanma.
_APP_SERVER_STREAM_LIMIT = 8 * 1024 * 1024

# Upper bound for one in-place thread/compact/start (lock wait, then the compacted notification).
_COMPACT_TIMEOUT_S = 120.0

# conversation_id → CodexSession (canlı, isteklerin ötesinde yaşar)
_SESSIONS: Dict[int, "CodexSession"] = {}
_RESUME_IDS: Dict[int, tuple[str, Optional[str]]] = {}
_CLOSING: Dict[int, asyncio.Task] = {}

# Server→Client onay/etkileşim request method'ları (id + method ile gelir → cevaplanmalı)
_APPROVAL_METHODS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
    "item/permissions/requestApproval",
    # v1 legacy
    "applyPatchApproval",
    "execCommandApproval",
}


def _resolve_managed_codex_cmd() -> List[str] | None:
    prefix = managed_node.cli_prefix()
    node = managed_node.node_executable(sys.platform)
    if prefix is None or node is None or not node.is_file():
        return None
    modules = prefix if sys.platform == "win32" else prefix / "lib"
    entry = modules / "node_modules/@openai/codex/bin/codex.js"
    return [str(node), str(entry)] if entry.is_file() else None


def resolve_codex_cmd() -> List[str] | None:
    """Resolve a Codex executable and any launcher arguments.

    Tercih: `node <codex.js> app-server` — kalıcı stdio JSON-RPC için cmd.exe
    sarmalayıcısından daha güvenilir VE doğrudan öldürülebilir (cmd /c, node alt
    sürecini öksüz bırakıyor). codex.js, `codex` shim'inin yanındaki
    node_modules/@openai/codex/bin/codex.js'ten türetilir. Bulunamazsa cmd shim'e düşülür.
    """
    import shutil

    managed = _resolve_managed_codex_cmd()
    if managed:
        return managed

    from providers.oneshot_cli import resolve_posix_cli

    codex_bin = resolve_posix_cli("codex", skip_managed=True)
    if not codex_bin:
        return None
    node = shutil.which("node")
    if node:
        base = os.path.dirname(codex_bin)  # ...\npm  (codex.cmd burada)
        candidates = [
            os.path.join(base, "node_modules", "@openai", "codex", "bin", "codex.js"),
            os.path.join(base, "node_modules", "@openai", "codex", "dist", "codex.js"),
        ]
        for js in candidates:
            if os.path.isfile(js):
                return [node, js]
    # Fallback: .cmd shim'i cmd.exe ile sar (Windows WinError 2 fix)
    from providers.cli_base import BaseCLIProvider
    return BaseCLIProvider._resolve_exec([codex_bin])


def _resolve_codex_appserver_cmd() -> List[str]:
    return [*(resolve_codex_cmd() or ["codex"]), "app-server"]


# ── Codex skill kataloğu (Skills galerisi için) ──────────────────────────────
# codex app-server `skills/list` metodundan dolar (initialize + initialized yeter,
# thread/turn YOK → sıfır inference). Claude'un _COMMANDS_META muadili.
_CODEX_SKILLS_CACHE: List[Dict] = []
_CODEX_WARMUP_LOCK = asyncio.Lock()


def get_codex_skills_meta() -> List[Dict]:
    return list(_CODEX_SKILLS_CACHE)


def _parse_codex_skills(result: Optional[dict]) -> List[Dict]:
    """skills/list result'ını [{name, description, displayName, insert}] yapar.
    insert: galeride tıklanınca girdiye yazılacak metin (Codex skill'leri
    defaultPrompt ile çağrılır; yoksa `$<isim>`)."""
    out: List[Dict] = []
    seen = set()
    if not isinstance(result, dict):
        return out
    try:
        for group in (result.get("data") or []):
            for sk in (group.get("skills") or []):
                if not isinstance(sk, dict) or sk.get("enabled") is False:
                    continue
                name = sk.get("name")
                if not name or name in seen:
                    continue
                seen.add(name)
                iface = sk.get("interface") or {}
                desc = (iface.get("shortDescription") or sk.get("description") or "").strip()
                insert = (iface.get("defaultPrompt") or f"${name} ").strip()
                out.append({
                    "name": name,
                    "description": desc,
                    "displayName": (iface.get("displayName") or "").strip(),
                    "insert": insert,
                })
    except Exception as e:
        logger.warning(f"[_parse_codex_skills] parse hatası: {e}")
    return out


async def fetch_codex_skills(cwd: Optional[str] = None, force: bool = False) -> List[Dict]:
    """Throwaway codex app-server açıp skills/list ile skill kataloğunu çeker.
    initialize + initialized yeter (thread/turn YOK → sıfır token). Sonuç cache'lenir."""
    global _CODEX_SKILLS_CACHE
    async with _CODEX_WARMUP_LOCK:
        if _CODEX_SKILLS_CACHE and not force:
            return list(_CODEX_SKILLS_CACHE)

        spawn = _resolve_codex_appserver_cmd()
        # İZİN LİSTESİ (bkz. cli_base.build_spawn_env). Bu spawn noktası sohbetten
        # bağımsız çalıştığı için gözden kaçmaya en açık olanı; ölçümde o da
        # altı canary'nin altısını birden çocuğa geçiriyordu.
        from providers.cli_base import build_spawn_env
        env = build_spawn_env(family="codex", overrides={"NO_COLOR": "1"})
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *spawn,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                cwd=(cwd if (cwd and os.path.isdir(cwd)) else None),
                limit=_APP_SERVER_STREAM_LIMIT,
            )

            req_id = 0

            async def send(method, params=None, notify=False):
                nonlocal req_id
                obj: Dict[str, Any] = {"method": method}
                rid = None
                if not notify:
                    req_id += 1
                    rid = req_id
                    obj["id"] = rid
                if params is not None:
                    obj["params"] = params
                proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                return rid

            await send("initialize", {"clientInfo": {"name": "gamachine", "version": "0.1.0"}})
            await send("initialized", notify=True)
            skills_id = await send("skills/list", {})

            result = None

            async def read_until():
                nonlocal result
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        return
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        continue
                    if msg.get("id") == skills_id and ("result" in msg or "error" in msg):
                        result = msg.get("result")
                        return

            try:
                await asyncio.wait_for(read_until(), timeout=20)
            except asyncio.TimeoutError:
                logger.warning("[fetch_codex_skills] skills/list zaman aşımı")

            meta = _parse_codex_skills(result)
            if meta:
                _CODEX_SKILLS_CACHE = meta
            logger.info(f"[fetch_codex_skills] {len(meta)} Codex skill yakalandı")
            return list(_CODEX_SKILLS_CACHE)
        except Exception as e:
            logger.warning(f"[fetch_codex_skills] hata: {e}")
            return list(_CODEX_SKILLS_CACHE)
        finally:
            if proc is not None:
                try:
                    if proc.stdin and not proc.stdin.is_closing():
                        proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    # transport'ları düzgün kapat → "I/O operation on closed pipe" gürültüsü olmasın
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except Exception:
                    pass


# How many finished turn ids to remember. Staleness here is measured in the
# milliseconds between one turn ending and the next starting, not in turns,
# so a handful covers every reachable ordering; the bound exists so a long
# session cannot grow the set without limit.
_RETIRED_TURN_IDS_MAX = 8
# fileChange items whose paths wait for their approval request. Codex asks for
# approval of one patch at a time, so a handful covers it.
_FILE_CHANGES_MAX = 64
# Thread item types that are work which can keep running: a shell command
# (carries processId) or a Codex subagent (ItemStartedNotification schema, 0.164).
_RUNNING_WORK_TYPES = ("commandExecution", "collabAgentToolCall")
# Codex starts its MCP servers after thread/start replies; if no Unity server reports
# "starting" within this window it is not starting them (measured: events arrive with the reply).
MCP_STARTING_GRACE_S = 1.0
# unityMCP was ready 4.27 s after thread/start (unityai 1.57 s) on Codex 0.159.3, 14 Oct 2026;
# a broken server failed at 7.78 s, so 20 s bounds the wait with wide margin.
MCP_READY_TIMEOUT_S = 20.0
# The two Unity servers whose tools the first turn needs (names from _configured_codex_mcp_names).
_UNITY_MCP_NAMES = ("unityMCP", "unityai")


def _change_refusal(path, kind, move_path, base: str):
    if kind == "delete":
        return unity_file_guard.check_delete(path, base)
    if move_path:
        return unity_file_guard.check_move(path, move_path, base)
    return unity_file_guard.check_write(path, base)


def _file_change_refusal(changes, base: str):
    """The Unity file rule over a v2 fileChange item's `changes`
    ([{path, kind: {type, move_path}, diff}], codex-cli 0.157.0 schema)."""
    for change in changes or ():
        if not isinstance(change, dict):
            continue
        kind = change.get("kind") if isinstance(change.get("kind"), dict) else {}
        refusal = _change_refusal(change.get("path"), kind.get("type"),
                                  kind.get("move_path"), base)
        if refusal is not None:
            return refusal
    return None


def _change_actions(path, kind, move_path, workspace: str) -> list:
    if kind == "delete":
        return [{"kind": "file_delete", "paths": [path]}]
    if move_path:
        return [{"kind": "file_move", "paths": [path, move_path]}]
    return [{"kind": "file_write", "paths": [path], "workspace": workspace}]


def _risk_actions(method: str, params: dict, file_changes, workspace: str) -> list:
    """The action_risk view of a Codex approval request (balanced mode).

    An empty list means nothing could be read, which action_risk.classify_many
    answers as critical.
    """
    if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
        cwd = params.get("cwd") if isinstance(params.get("cwd"), str) else ""
        raw = _command_text(params.get("command"))
        script, powershell = _shell_script(raw)
        actions = [{"kind": "shell",
                    "command": raw if powershell else _classified_command(raw, params.get("cwd"), workspace),
                    "cwd": cwd or workspace, "workspace": workspace}]
        if script == raw:
            first_word = raw.split(maxsplit=1)[0] if raw.strip() else ""
            if (any(char in first_word for char in "\"'`\\") or first_word in {"&", "."}
                    or _CLASSIFY_RAW.search(raw) or _UNSAFE_INNER.search(raw) or _tree_writes(raw)
                    or (_first_verb(raw) in _READ_VERBS
                        and not _is_read_only_command(raw, params.get("cwd"), workspace))):
                # Bare commands have no wrapper to force critical (measured, 1 Oct 2026).
                actions.append({"kind": "permission", "tool": "codex_bare_command"})
        return actions
    if method == "item/fileChange/requestApproval":
        actions = []
        for change in file_changes or ():
            if not isinstance(change, dict):
                return []
            kind = change.get("kind") if isinstance(change.get("kind"), dict) else {}
            actions += _change_actions(change.get("path"), kind.get("type"),
                                       kind.get("move_path"), workspace)
        return actions
    if method == "applyPatchApproval":
        changes = params.get("fileChanges")
        if not isinstance(changes, dict):
            return []
        actions = []
        for path, change in changes.items():
            change = change if isinstance(change, dict) else {}
            actions += _change_actions(path, change.get("type"), change.get("move_path"), workspace)
        return actions
    # item/permissions/requestApproval asks for a wider sandbox profile.
    return [{"kind": "permission", "tool": method}]


def _command_text(command) -> str:
    # v1 execCommandApproval sends argv; v2 sends one string.
    if isinstance(command, list):
        return " ".join(f'"{a}"' if isinstance(a, str) and " " in a and '"' not in a else str(a)
                        for a in command)
    return command if isinstance(command, str) else ""


# The wire shape of a Codex command on Windows (codex-cli 0.157.0, probe log
# 1 Oct 2026): `"C:\...\powershell.exe" -Command 'Get-ChildItem -File -Name'`,
# double-quoted when the script holds single quotes. POSIX: `bash -lc '...'`.
_SHELL_WRAPPER = re.compile(
    r"""^\s*(?:"(?P<qexe>[^"]+)"|(?P<exe>[^\s"']+))\s+"""
    r"""(?P<flags>(?:-(?:NoProfile|NoLogo|NonInteractive)\s+)*)"""
    r"""(?P<flag>-Command|-lc|-c)\s+(?P<q>['"])(?P<inner>.*)(?P=q)\s*$""",
    re.IGNORECASE | re.DOTALL,
)
_POWERSHELLS = frozenset({"powershell", "pwsh"})
_POSIX_SHELLS = frozenset({"bash", "zsh", "sh"})
# Quotes PowerShell would strip before resolving a path (`'..\x'` is `..\x`),
# brace expansion (`{..,x}/f`), splatting, and a glob that can match `..`.
_UNSAFE_INNER = re.compile(r"""['{}@]|(?:^|[\s/\\])\.[*?\[]""")
# The read shortcut has no card behind it, so it takes only text command_safety
# reads the way the shell does: a comma is a PowerShell array, curly quotes
# are quotes to PowerShell, and a glob can reach through a workspace link.
_PLAIN_SCRIPT = re.compile(r'[A-Za-z0-9 _./\\:="-]*')
# action_risk reads `cat a,..\x` and `cat` with curly-quoted `..\x` as one
# in-workspace name (measured: routine), while PowerShell reads an array and
# strips the curly quotes. Printable ASCII without a comma.
_CLASSIFIABLE_SCRIPT = re.compile(r"[\x20-\x2b\x2d-\x7e]*")

# Claude's gate lets Read/Glob/Grep/LS through without a card; these are
# the shell forms of the same reads. git/echo/diff are left out: they are
# not reads of that kind (git diff/show can run a repo's diff drivers).
_READ_VERBS = {
    "get-childitem": "ls", "gci": "ls", "dir": "ls", "ls": "ls",
    "ll": "ls", "la": "ls",
    "get-content": "cat", "gc": "cat", "type": "cat", "cat": "cat",
    "get-location": "pwd", "gl": "pwd", "pwd": "pwd",
    "select-string": "cat", "sls": "cat",
    "head": "head", "tail": "tail", "wc": "wc", "tree": "tree",
    "grep": "grep", "find": "find", "rg": "grep",
}
# tree writes its listing to a file with -o, and -R reruns itself with
# `-o 00Tree.html` in every directory.
_TREE_WRITE_FLAG = re.compile(r"^(?:--o|-[A-Za-z]*[oR])")


# The read shortcut is an allowlist grammar: `<verb> <tokens...>` where every
# `-` token is one of the verb's flags below and every other token is a plain
# in-workspace name. A blocklist missed `-Path..\x`: command_safety reads it as
# one flag, PowerShell binds `..\x` to -Path (measured, finding #1).
# Grammar keys: flags (no value), values (flag -> "int" | "arg" | literal
# set, value in the next token), short (chars a POSIX short group may hold),
# fold (PowerShell parameter names are case-insensitive), max_args.
def _grammar(flags=(), values=None, short="", fold=False, max_args=None) -> dict:
    return {"flags": frozenset(flags), "values": values or {}, "short": short,
            "fold": fold, "max_args": max_args}


_ENCODINGS = frozenset({"utf8", "unicode", "ascii", "default", "oem", "utf32",
                        "bigendianunicode"})
# No -Recurse/-Depth: Windows PowerShell 5.1 follows a workspace junction
# while recursing and lists the files behind it (measured, 1 Oct 2026).
# POSIX ls -R, grep -r and rg without -L did not follow it.
_GCI = _grammar(("-name", "-file", "-directory", "-force"),
                {"-path": "arg", "-literalpath": "arg"}, fold=True)
_GC = _grammar(("-raw",), {"-path": "arg", "-literalpath": "arg", "-totalcount": "int",
                           "-head": "int", "-tail": "int", "-encoding": _ENCODINGS}, fold=True)
_SLS = _grammar(("-simplematch", "-casesensitive", "-list"),
                {"-pattern": "arg", "-path": "arg", "-literalpath": "arg"}, fold=True)
_NO_ARGS = _grammar(max_args=0)
# No -z/--pre/--search-zip: they start another program.
_RG = _grammar(("--files",), {"-e": "arg"}, short="nilcwF")
_PS_READS = {
    "get-childitem": _GCI, "gci": _GCI, "dir": _GCI, "ls": _GCI,
    "get-content": _GC, "gc": _GC, "type": _GC, "cat": _GC,
    "select-string": _SLS, "sls": _SLS,
    "get-location": _NO_ARGS, "gl": _NO_ARGS, "pwd": _NO_ARGS,
    "rg": _RG,
}
_POSIX_READS = {
    "ls": _grammar(short="laAR1h"),
    "cat": _grammar(short="n"),
    "pwd": _NO_ARGS,
    "head": _grammar(values={"-n": "int"}),
    "tail": _grammar(values={"-n": "int"}),
    "wc": _grammar(short="lwc"),
    # No -o/-R (_TREE_WRITE_FLAG).
    "tree": _grammar(values={"-L": "int"}, short="ad"),
    # No -R: it follows links out of the workspace.
    "grep": _grammar(values={"-e": "arg"}, short="nilcwFr"),
    "rg": _RG,
    "find": _grammar(values={"-name": "arg", "-type": frozenset({"f", "d"}),
                             "-maxdepth": "int"}),
}
# No quote, glob, colon, drive or leading separator. Bash reads `\.` as `.`,
# so a POSIX name has no backslash (`x/\.\./y` is `x/../y`).
_PS_ARG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*")
_POSIX_ARG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
_INT_ARG = re.compile(r"[0-9]+")
# Windows opens the device for these names in any folder and with any
# extension (`Assets\nul.txt`), not a workspace file.
_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{p}{n}" for p in ("com", "lpt") for n in range(1, 10)})


def _is_device_name(tok: str) -> bool:
    return re.split(r"[\\/]", tok)[-1].split(".")[0].lower() in _DEVICE_NAMES


def _read_args_ok(tokens: "list[str]", grammar: dict, powershell: bool) -> bool:
    arg_re = _PS_ARG if powershell else _POSIX_ARG

    def arg_ok(tok: str) -> bool:
        return bool(arg_re.fullmatch(tok)) and ".." not in tok and not _is_device_name(tok)

    def value_ok(kind, tok: str) -> bool:
        if kind == "int":
            return bool(_INT_ARG.fullmatch(tok))
        if kind == "arg":
            return arg_ok(tok)
        return (tok.lower() if grammar["fold"] else tok) in kind

    args, i = 0, 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("-"):
            key = tok.lower() if grammar["fold"] else tok
            if key in grammar["values"]:
                if i + 1 >= len(tokens) or not value_ok(grammar["values"][key], tokens[i + 1]):
                    return False
                i += 2
                continue
            short = grammar["short"]
            if not (key in grammar["flags"]
                    or (short and len(tok) > 1 and all(c in short for c in tok[1:]))):
                return False
        elif arg_ok(tok):
            args += 1
        else:
            return False
        i += 1
    return grammar["max_args"] is None or args <= grammar["max_args"]


_POSIX_SHELL_DIRS = frozenset({"/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"})


def _windows_shell_dirs() -> "dict[str, set[str]]":
    # Exact directories, not all of %SystemRoot%: users can write to some
    # folders under it (Windows\Temp, System32\spool\drivers\color).
    root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or "C:\\Windows"
    powershell = {ntpath.join(root, sub, "WindowsPowerShell", "v1.0")
                  for sub in ("System32", "SysWOW64", "Sysnative")}
    pwsh = {ntpath.join(os.environ.get(key) or "C:\\Program Files", "PowerShell")
            for key in ("ProgramFiles", "ProgramW6432")}
    return {name: {ntpath.normcase(ntpath.normpath(d)) for d in dirs}
            for name, dirs in (("powershell", powershell), ("pwsh", pwsh))}


def _system_shell(exe: str) -> Optional[str]:
    """The shell's name when `exe` is the system copy of it, else None.

    A shell named by a bare name (found through cwd or PATH), a relative path
    or any other directory may be a project binary, and then the script is
    not what runs. Codex names it by absolute path (measured on codex-cli
    0.157.0 and 0.159.3).
    """
    if exe.startswith("/"):
        path = posixpath.normpath(exe)
        name = posixpath.basename(path)
        if posixpath.dirname(path) not in _POSIX_SHELL_DIRS:
            return None
        return name if name in _POWERSHELLS | _POSIX_SHELLS else None
    if not re.match(r"[A-Za-z]:[\\/]", exe):
        return None
    path = ntpath.normcase(ntpath.normpath(exe))
    name = ntpath.basename(path).removesuffix(".exe")
    # pwsh lives one version folder down: Program Files\PowerShell\7\pwsh.exe.
    parent = ntpath.dirname(path)
    if name == "pwsh":
        parent = ntpath.dirname(parent)
    if name not in _POWERSHELLS or parent not in _windows_shell_dirs()[name]:
        return None
    return name


def _shell_script(command: str) -> "tuple[Optional[str], bool]":
    """(script the shell runs, is PowerShell). A wrapper whose script cannot
    be read safely gives (None, False); a bare command is its own script."""
    m = _SHELL_WRAPPER.match(command)
    if not m:
        return command, False
    exe = _system_shell(m.group("qexe") or m.group("exe"))
    if exe is None:
        return None, False
    flag = m.group("flag").lower()
    inner = m.group("inner")
    if exe in _POWERSHELLS and flag == "-command":
        powershell = True
    elif exe in _POSIX_SHELLS and flag in ("-lc", "-c") and not m.group("flags"):
        powershell = False
    else:
        return None, False
    if m.group("q") in inner:
        return None, False
    return inner, powershell


def _classified_command(command, cwd, workspace: str) -> str:
    """Legacy unwrapping for the POSIX and bare command guards.

    The balanced path passes PowerShell wrappers straight to action_risk so
    the same reader handles both the wrapper and the script.

    The `_UNSAFE_INNER` forms stay wrapped: action_risk resolves
    `cat '..\\x'` and `cat {..,x}/f` inside the workspace (measured: routine),
    while PowerShell strips the quotes and bash expands the braces.
    A read verb is unwrapped only when the step read grammar accepts it:
    action_risk called `gci -Recurse` (follows a junction out) and
    `cat -Path.\\link\\x` (one flag token to it) routine (round 3).
    """
    raw = _command_text(command)
    script, powershell = _shell_script(raw)
    if (not script or not _CLASSIFIABLE_SCRIPT.fullmatch(script) or _UNSAFE_INNER.search(script)
            or _CLASSIFY_RAW.search(script) or _tree_writes(script)):
        return raw
    # Quoted/escaped verbs and call operators bypassed the read check (1 Oct 2026).
    first_word = script.split(maxsplit=1)[0] if script.strip() else ""
    if any(char in first_word for char in "\"'`\\") or first_word in {"&", "."}:
        return raw
    # Bash reads `.\.` as `..`; action_risk reads the backslash literally.
    if not powershell and "\\" in script:
        return raw
    if _first_verb(script) in _READ_VERBS and not _is_read_only_command(raw, cwd, workspace):
        return raw
    return script


def _first_verb(script: str) -> str:
    words = script.split()
    word = re.sub(r"""["'`]""", "", words[0]) if words else ""
    name = re.split(r"[\\/]", word)[-1].lower()
    return name.removesuffix(".exe")


# action_risk called `cat lin*\x` routine (the literal pattern stays in the
# workspace, the glob can match a junction out of it) and has no tree -o/-R
# check (measured, 1 Oct 2026). These and any `..` keep the wrapper, as does
# a PowerShell parameter with an attached value (`-Path.\link\x`): PowerShell
# binds the path, action_risk reads one flag token.
_CLASSIFY_RAW = re.compile(r"\.\.|[*?\[\]]|(?:^|\s)-[A-Za-z]+[.\\/:~]")


def _tree_writes(script: str) -> bool:
    tokens = re.split(r"[\s;|&()]+", script.replace('"', ""))
    names = {re.split(r"[\\/]", t)[-1].lower() for t in tokens}
    return (bool(names & {"tree", "tree.exe", "tree.com"})
            and any(_TREE_WRITE_FLAG.match(t) for t in tokens))


def _is_read_only_command(command, cwd, workspace: str) -> bool:
    """True when a Codex command only lists, reads or searches inside the
    workspace, so the gate treats it like Claude's Read/Glob/Grep/LS.

    Anything unsure is False and goes to the mode as before. The script must
    parse under the read grammar (`_PS_READS` / `_POSIX_READS`); command_safety
    then still checks it: no chaining, redirection, pipes, variables or
    command substitution, and every path stays in the workspace.
    """
    try:
        return _read_only_verdict(command, cwd, workspace)
    except (OSError, ValueError):
        # Path resolution can raise on odd names (WinError 267 on `..\x/....`).
        return False


def _read_only_verdict(command, cwd, workspace: str) -> bool:
    from action_risk import _confinement_root
    from agentic import command_safety

    command = _command_text(command)
    if not command.strip():
        return False
    root, cwd_ok = _confinement_root(cwd if isinstance(cwd, str) else "", workspace)
    if not cwd_ok or not root:
        return False
    script, powershell = _shell_script(command)
    if not script or not _PLAIN_SCRIPT.fullmatch(script) or _UNSAFE_INNER.search(script):
        return False
    tokens = script.split()
    verb = tokens[0].lower() if tokens else ""
    grammar = (_PS_READS if powershell else _POSIX_READS).get(verb)
    if grammar is None or not _read_args_ok(tokens[1:], grammar, powershell):
        return False
    return command_safety.is_auto_safe(" ".join([_READ_VERBS[verb], *tokens[1:]]), root)


def _format_codex_error(error: dict, fallback: Optional[str] = None) -> str:
    # Redacted before any cut: half a secret no longer matches its pattern.
    message = redact_secrets(str(error.get("message") or fallback or ""))
    if not message:
        message = redact_secrets(json.dumps(error, ensure_ascii=False))[:300]
    info = error.get("codexErrorInfo")
    legacy_details = info.get("additionalDetails") if isinstance(info, dict) else None
    details = redact_secrets(str(legacy_details or error.get("additionalDetails") or ""))
    if details and details not in message:
        message = f"{message} — {details}"[:400]
    if (info == "serverOverloaded"
            or (isinstance(info, dict) and "serverOverloaded" in info)
            or "at capacity" in message.lower()):
        return (
            "Seçilen Codex modeli şu an yoğun (OpenAI tarafında kapasite dolu). "
            "Biraz sonra tekrar dene ya da başka bir modele geç (örneğin GPT-6 Sol)."
        )
    return message


def _notification_turn_id(params: dict) -> Optional[str]:
    """Turn id an app-server notification declares, or ``None`` when it declares none.

    Two shapes are on the wire: nested ``params.turn.id`` (``turn/completed``)
    and a flat ``params.turnId`` (item notifications). The flat one is matched by
    NORMALIZED KEY NAME, not by exact spelling — this file already paid for the
    other approach in `bul_onay_hakemi`: a fixed spelling list grows one edge per
    casing (``turnId`` / ``turn_id`` / ``TurnID``) and every miss fails silently,
    while "keep letters and digits, lowercase" is a finite rule that also covers
    spellings nobody has seen yet.

    Deliberately shallow: only the notification envelope is inspected. A turn id
    found deep inside an item payload would describe the item, not the message's
    own turn, and treating it as the message's turn would reject live events.
    """
    if not isinstance(params, dict):
        return None
    for key, value in params.items():
        if isinstance(key, str) and "".join(c for c in key if c.isalnum()).lower() == "turnid":
            if isinstance(value, str) and value:
                return value
    turn = params.get("turn")
    if isinstance(turn, dict):
        tid = turn.get("id")
        if isinstance(tid, str) and tid:
            return tid
    return None


def _describe_approval(method: str, params: dict) -> str:
    """Onay kartında gösterilecek kısa açıklama."""
    cmd = params.get("command")
    if cmd:
        return cmd if isinstance(cmd, str) else json.dumps(cmd, ensure_ascii=False)[:200]
    reason = params.get("reason")
    if reason:
        return str(reason)[:200]
    return method


# Hakem alanı VAR ama değeri okunamadı — "yok" ile karıştırılmaması gereken
# üçüncü durum. Köşeli parantezler bilerek: Codex'in hiçbir meşru hakem değeri
# bu biçimde olamaz, dolayısıyla gerçek bir değerle çakışamıyor.
HAKEM_BELIRSIZ = "<belirsiz>"


def bul_onay_hakemi(govde) -> "str | None":
    """`thread/start` yanıtında AKTİF onay hakemini arar; bulamazsa ``None``.

    ⚠️ Neden derin ve biçimden bağımsız arama (dış denetim bulgusu,
    ``fail-open-validation``): ilk sürüm yalnız ``result.approvalsReviewer`` ve
    ``result.thread.approvalsReviewer`` adreslerine bakıyordu. Probe ile
    üretildi: değer ``approvals_reviewer`` (snake_case) ya da bir düzey daha
    derinde geldiğinde arama BOŞ dönüyordu, ``None`` dalı da bilerek geçirgen
    olduğu için oturum **sessizce başlıyordu** — yani gerçekte ``auto_review``
    koşarken ürün hiçbir şey fark etmiyordu. "Bulamadım" ile "yok" aynı sonuca
    çıkıyordu ve bu, muhafızı olmadığı hâle döndürüyordu.

    Ölçüt ADRES değil ANAHTAR ADI: ``approvals_reviewer`` / ``approvalsReviewer``
    hangi derinlikte olursa olsun yakalanıyor. Bu deponun kayıtlı dersi — bir
    muhafız her turda yeni bir kenar veriyorsa eşiği daraltma, ölçütü değiştir.

    İlk bulunan değer dönüyor: aynı yanıtta iki farklı hakem taşınması
    beklenmiyor, ve taşınsaydı ikisinden biri zaten ``user`` olmayacağı için
    çağıran fail-closed dalına düşerdi.

    ⚠️ ÜÇÜNCÜ bir durum var (doğrulama turu bulgusu
    ``deep-reviewer-search-still-fail-open-on-non-string-values``): ölçüt
    "adres" yerine "anahtar adı" olunca bile arama iki yerde sessizce ``None``
    dönüyordu — anahtar bulunup DEĞERİ dizge olmadığında (ör.
    ``{"approvalsReviewer": {"name": "auto_review"}}``) ve arama derinlik
    sınırında kesildiğinde. ``None`` dalı bilerek geçirgen olduğu için ikisi de
    "yok" sayılıyor ve oturum başlıyordu; yani kapatıldığı söylenen fail-open
    sınıfı iki kenardan hâlâ açıktı.

    Artık üç durum ayrı: **değer** (doğrula), ``None`` (alan gerçekten yok →
    uyar ve geç), ``HAKEM_BELIRSIZ`` (alan var ama okunamadı, ya da arama
    eksik kaldı → fail-closed). "Bulamadım" ile "yok" bir daha aynı şey değil.
    """
    # ⚠️ ÖLÇÜT ÜÇÜNCÜ KEZ DEĞİŞTİ (dış denetim, DeepSeek, 2 Ağu 2026 —
    # `onay-hakemi-key-vocabulary`). Sıra şuydu: iki SABİT ADRES → anahtar ADI
    # (`-` → `_` normalizasyonuyla) → ve orada da kaçış vardı, çünkü
    # normalizasyon AYIRICILARI SAYIYORDU. `approvals reviewer`,
    # `approvals__reviewer`, `approvals.reviewer` ve `Approvals Reviewer`
    # yazımlarının dördü de sessizce `None`'a düşüyor, `None` dalı bilerek
    # geçirgen olduğu için muhafız hiç konuşmadan açılıyordu (canlı ölçüldü).
    #
    # ⭐ Bu deponun kayıtlı dersi burada üçüncü kez ödendi: bir muhafız her
    # turda yeni bir kenar veriyorsa eşiği/listeyi genişletme, ÖLÇÜTÜ değiştir.
    # Ayırıcı saymak bitmeyen bir liste; "harf ve rakam DIŞINDAKİ her şeyi at"
    # sonlu bir kural. Yeni bir ayırıcı icat edilse de bu kural onu kapsıyor.
    def _sadelestir(ad: str) -> str:
        return "".join(ch for ch in ad if ch.isalnum()).lower()

    hedef = {"approvalsreviewer"}
    # Arama eksik kaldıysa YOKLUK iddia edilemez; bunu çağırana taşımak için.
    kesildi = False

    def gez(dugum, derinlik: int = 0):
        nonlocal kesildi
        # Derinlik sınırı: kötü biçimli ya da döngüsel bir yanıt bu aramayı
        # sonsuza sürüklememeli. Sınır cömert tutuldu (ölçülen yanıtlar 3-4
        # seviye) çünkü buraya çarpmak artık turu KESİYOR — dar bir sınır,
        # meşru bir yanıtta ürünü durdururdu.
        if derinlik > 12:
            kesildi = True
            return None
        if isinstance(dugum, dict):
            for k, v in dugum.items():
                if isinstance(k, str) and _sadelestir(k) in hedef:
                    if isinstance(v, str):
                        return v
                    # Anahtar VAR ama değeri okunamıyor: bu "yok" değil,
                    # "doğrulanamadı". Geçirgen dala düşmesi tam olarak
                    # kapatmaya çalıştığımız açıktı.
                    return HAKEM_BELIRSIZ
                bulunan = gez(v, derinlik + 1)
                if bulunan is not None:
                    return bulunan
        elif isinstance(dugum, (list, tuple)):
            for v in dugum:
                bulunan = gez(v, derinlik + 1)
                if bulunan is not None:
                    return bulunan
        return None

    bulunan = gez(govde)
    if bulunan is None and kesildi:
        # Aramayı tamamlayamadık; "yok" demek burada bir iddia olurdu.
        return HAKEM_BELIRSIZ
    return bulunan


def dogrula_onay_hakemi(sonuc, conversation_id="?") -> "str | None":
    """`thread/start` sonucundaki hakem `user` değilse FIRLATIR.

    ⚠️ Bu gövde `start()`'ın içinde satır içiydi ve tam olarak bu yüzden
    testlerden kaçmıştı (dış denetim bulgusu `test-double-divergence`): testler
    yerel bir KOPYAYI çağırıyordu, dolayısıyla bu blok silinse ya da koşulu
    tersine dönse hiçbir test kırılmıyordu. Ayrı bir gövde olması, testin
    ürünün kendisini çalıştırabilmesi için — kopyalanabilir bir mantık er ya da
    geç kopyasından ayrışıyor.

    Dönüş, bulunan hakem (ya da bulunamadıysa ``None``) — çağıranın loglaması
    için değil, testin ölçebilmesi için.
    """
    hakem = bul_onay_hakemi(sonuc)
    if hakem == HAKEM_BELIRSIZ:
        # Alan VAR ama okunamadı (dizge olmayan değer, ya da arama derinlik
        # sınırında kesildi). Sabitlemenin tuttuğunu söyleyemiyoruz, dolayısıyla
        # tur başlamıyor — "doğrulayamadım" burada "sorun yok" demek değil.
        raise RuntimeError(
            "Codex onay hakemi alanı okunamadı: yanıt beklenmedik bir biçimde "
            "geldi, onayı kimin vereceği DOĞRULANAMADI; tur başlatılmadı."
        )
    if hakem is not None and hakem != "user":
        # Fail-closed: onayı kimin verdiğini bilmiyorsak tur başlamamalı.
        # `auto_review` ve eski `guardian_subagent`'ın İKİSİ de reddediliyor —
        # ikisi de kararı kullanıcıdan alıp bir modele veriyor.
        raise RuntimeError(
            "Codex onay hakemi 'user' değil: "
            f"{hakem!r}. Onay isteği kullanıcıya değil bir modele "
            "gidecekti; tur başlatılmadı. `~/.codex/config.toml` içindeki "
            "`approvals_reviewer` ayarını kontrol edin."
        )
    if hakem is None:
        # Alanı HİÇBİR YERDE bulamadık. Turu kırmıyoruz (alanı döndürmeyen bir
        # Codex sürümü olabilir ve orada açığın var olduğu ölçülmedi), ama
        # sessiz de kalmıyoruz: sabitlemenin doğrulanamadığı tek durum bu.
        logger.warning(
            f"[CodexSession:{conversation_id}] thread/start yanıtında onay "
            "hakemi alanı YOK — sabitlendiği DOĞRULANAMADI."
        )
    return hakem


def _trusted_mcp_config(forward_env: Sequence[str] = (), read_only: bool = False) -> dict:
    """IDE'nin kendi MCP'leri için Codex-katmanı onay politikasını üret.

    unityai içindeki kalıcı dosya/terminal mutasyonları kendi ``approval_bridge``
    kapısından geçer. unityMCP sahne işlemleri de tasarım gereği doğrudan çalışır.
    Bu nedenle Codex'in ikinci bir MCP onayı istemesi hem gereksizdir hem de
    app-server istemcisinde çift-onay üretir.

    ``forward_env``: names Codex should hand to our stdio servers. Codex gives a
    stdio MCP child only its default set + ``env`` + ``env_vars`` (measured,
    0.157.0: GAMACHINE_CONVERSATION_ID in the app-server's env did not reach the
    child; ``env_vars`` in this thread config did, the same override as ``-c``
    on the app-server argv did not).
    """
    configured = _configured_codex_mcp_names()
    servers = {}
    if "unityai" in configured:
        servers["unityai"] = {"default_tools_approval_mode": "approve"}
    try:
        from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
        if unity_mcp_manager.is_running() and "unityMCP" in configured:
            servers["unityMCP"] = {"default_tools_approval_mode": "approve"}
    except Exception as exc:
        # Unity yöneticisi henüz yüklenmemişse unityai yine kullanılabilir.
        logger.debug("[CodexSession] unityMCP onay politikası belirlenemedi: %s", exc)
    if forward_env:
        # Registered names only: an entry without a transport makes Codex
        # reject the whole thread/start.
        for name in ("unityai", "unityMCP"):
            if name in configured:
                servers.setdefault(name, {})["env_vars"] = list(forward_env)
    if not read_only:
        entry = registration.codex_thread_entry(forward_env)
        if entry is not None:
            servers[registration.SERVER_NAME] = entry
        browser_entry = browser_registration.codex_thread_entry(forward_env)
        if browser_entry is not None:
            servers[browser_registration.SERVER_NAME] = browser_entry
        from unity_ai_mcp.chat_tools import pack_desktop
        pack_desktop(servers)
        connectors_entry = connectors_registration.codex_thread_entry(forward_env)
        if connectors_entry is not None:
            servers[connectors_registration.SERVER_NAME] = connectors_entry
    return {"mcp_servers": servers}


def unityai_timeout_override() -> List[str]:
    """`-c` for the app-server: Codex's 60 s default per MCP call would cut run_script (up to 600 s).

    Only for a registered unityai entry: a table with no transport fails Codex's config load.
    """
    import script_tool
    if "unityai" not in _configured_codex_mcp_names():
        return []
    return ["-c", f"mcp_servers.unityai.tool_timeout_sec={script_tool.CODEX_UNITYAI_TOOL_TIMEOUT_S}"]


def _configured_codex_mcp_names() -> Set[str]:
    """Read enabled MCP server names from the user's Codex config.

    Thread config'inde mevcut olmayan bir MCP için yalnız
    ``default_tools_approval_mode`` vermek, transport alanı bulunmadığından
    Codex'in tüm ``thread/start`` isteğini reddetmesine yol açar.
    """
    try:
        import tomllib

        codex_home = os.environ.get("CODEX_HOME")
        if not codex_home:
            codex_home = os.path.join(os.path.expanduser("~"), ".codex")
        with open(os.path.join(codex_home, "config.toml"), "rb") as fh:
            config = tomllib.load(fh)
        servers = config.get("mcp_servers", {})
        if not isinstance(servers, dict):
            return set()
        return {name for name, entry in servers.items()
                if isinstance(entry, dict) and entry.get("enabled") is not False}
    except Exception as exc:
        logger.debug("[CodexSession] Codex MCP config adları okunamadı: %s", exc)
        return set()


def _thread_policy(read_only: bool) -> Dict[str, str]:
    """approvalPolicy + sandbox for a new thread.

    "on-request" leaves asking to the model: a write just fails in the sandbox
    and reaches `_resolve_approval` only if the model retries with escalation,
    so a gated mode showed no card (owner test). Measured 1 Oct 2026, codex-cli
    0.157.0, every request accepted: on-request+read-only wrote only after a
    model-chosen retry (A); untrusted+read-only asked, still ran sandboxed,
    failed and asked again, two cards per write (B); untrusted+workspace-write
    asked exactly once before running and wrote (E). So under E every command
    Codex does not itself trust asks before it runs, and the approval mode,
    read live in `_resolve_approval`, decides card or accept in every mode.

    The side chat keeps the old pair: it declines every request anyway, and
    under "untrusted" its plain reads would be asked for and declined too.
    """
    if read_only:
        return {"approvalPolicy": "on-request", "sandbox": "read-only"}
    return {"approvalPolicy": "untrusted", "sandbox": "workspace-write"}


class CodexSession:
    """Tek bir sohbete ait kalıcı codex app-server süreç sarmalayıcısı."""

    def __init__(
        self,
        conversation_id: int,
        *,
        model: Optional[str] = None,
        cwd: Optional[str] = None,
        approval_timeout: float = APPROVAL_TIMEOUT_S,
        auto_approve: bool = False,
        effort: Optional[str] = None,
        read_only: bool = False,
        unity_mcp: bool = False,
        computer_use: bool = False,
        browser_use: bool = False,
        connectors: tuple = ((), ""),
    ):
        self.conversation_id = conversation_id
        # Side chat session: every approval request is declined, in every mode.
        self.read_only = bool(read_only)
        self.unity_mcp = unity_mcp
        self.computer_use = computer_use
        self.browser_use = browser_use
        # registration.served() at thread start: (ids, install root) of the connectors server, or ((), "").
        self.connectors = connectors
        self.model = model
        self.cwd = cwd
        # Reasoning effort (minimal..xhigh; max yalnız gpt-5.6). Launch-time config'tir
        # (`-c model_reasoning_effort=`) — oturum ortasında değişemez; değişince
        # agent_runner session'ı yeniden kurar (Claude'daki desenin aynısı).
        self.effort = effort
        self.approval_timeout = approval_timeout
        # Oto mod: True ise onay kartı GÖSTERİLMEZ, gelen onay isteklerine otomatik "accept".
        self.auto_approve = auto_approve

        self._proc: Optional[asyncio.subprocess.Process] = None
        self._job = None
        self._read_task: Optional[asyncio.Task] = None
        self._started = False
        # MCP server name -> last startup status seen ("starting" / "ready" / "failed").
        self._mcp_status: Dict[str, str] = {}
        self._mcp_status_changed = asyncio.Event()
        self._turn_lock = asyncio.Lock()
        self._req_id = 0
        self._pending: Dict[int, asyncio.Future] = {}   # bizim istek id → Future
        self._out_q: Optional[asyncio.Queue] = None      # aktif tur event kuyruğu
        self._final_text = ""
        self._blocked_hook_reason: Optional[str] = None
        self._text_item_id = None  # agentMessage item the streamed text belongs to
        self.thread_id: Optional[str] = None
        self.context_reading: Optional[dict] = None
        self._current_turn_id: Optional[str] = None
        self._cancel_event: Optional[asyncio.Event] = None
        # Aktif turun sonlanma olayı gitti mi — bkz. `_emit_terminal`.
        self._terminal_sent = False
        # Sonlanmış turların kimlikleri. Biten bir tur SONSUZA DEK bayattır;
        # `_handle_notification` bunu, canlı turun kimliği henüz bilinmezken
        # bile reddedebilmek için kullanıyor (bkz. oradaki gerekçe).
        self._retired_turn_ids: "collections.deque[str]" = collections.deque(
            maxlen=_RETIRED_TURN_IDS_MAX)
        self._active_gate_ids: Set[str] = set()
        # itemId -> changes of fileChange items (see `_remember_file_change`).
        self._file_changes: "collections.OrderedDict[str, list]" = collections.OrderedDict()
        # İlk turda DB bağlam özeti enjekte edildi mi (sonraki turlarda thread hatırlıyor)
        self._ctx_injected = False
        # Per-turn overrides sent with turn/start (model/effort need no rebuild); None = not sent.
        self._turn_model: Optional[str] = None
        self._turn_effort: Optional[str] = None
        # cwd the thread was started with; a different self.cwd is sent per turn.
        self._thread_cwd: Optional[str] = None
        # A steer acknowledgement can precede the corresponding user item.
        self._steer_pending: Dict[str, dict] = {}
        self._boundary_tasks = set()
        self._autonomous = False
        self._steer_unavailable = False
        # Set by thread/compacted (or a contextCompaction item) while compact() waits.
        self._compacted_event = asyncio.Event()
        # Ids of started, not yet completed commandExecution / collabAgentToolCall
        # items (see `_track_running_work`). The protocol has no background-task
        # list, so this is the only "work still running" signal.
        self._running_work: Set[str] = set()
        self._open_tools: Dict[str, Optional[str]] = {}
        self._open_turns: Set[str] = set()
        self._server_requests: Set[asyncio.Task] = set()
        self._last_cli_msg_at = time.time()
        # collabAgentToolCall item id -> turn id it started in (None = unknown);
        # such an item ends with its turn even when no item/completed arrives.
        self._collab_turns: Dict[str, Optional[str]] = {}

    # ── Süreç yaşam döngüsü ──────────────────────────────────────────────
    @property
    def is_live(self) -> bool:
        """app-server süreci ŞU AN ayakta mı — bkz. `ClaudeSDKSession.is_live`.

        Claude'daki `_broken` bayrağının burada karşılığı yok çünkü gerek yok:
        okuma döngüsü süreç öldüğünde `_started`ı zaten False'a çekiyor, yani
        tek bayrak hem "hiç başlamadı" hem "öldü" durumunu taşıyor.
        """
        return self._started

    async def start(self):
        if self._started:
            return
        closing = _CLOSING.get(self.conversation_id)
        if closing is not None:
            await asyncio.shield(closing)
        # A restart after the process died must not reuse the old process's "ready".
        self._mcp_status.clear()
        spawn = _resolve_codex_appserver_cmd()
        spawn = spawn + unityai_timeout_override()
        if self.effort:
            # Global -c override subcommand'dan sonra da geçerli (codex exec ile aynı desen)
            spawn = spawn + ["-c", f"model_reasoning_effort={self.effort}"]
        # Abonelik auth: API key env'lerini ENJEKTE ETME (codex kendi login'ini kullanır).
        # İZİN LİSTESİ: kullanıcının ortamında zaten duran OPENAI_* geçer (env ile
        # giriş yapan kurulumlar kırılmasın), ama Anthropic/Gemini anahtarları ve
        # backend sırları geçmez — ölçüm ve gerekçe cli_base.build_spawn_env'de.
        from providers.cli_base import build_spawn_env, cli_job
        from spawn_env import conversation_env
        from agentic import subagents
        owner_env = conversation_env(self.conversation_id)
        lane = subagents.editorless_workspace(self.conversation_id)
        if lane and not self.read_only:
            owner_env["GAMACHINE_COMPILE_LANE"] = lane
        # Codex hands its stdio servers only the names we list. Without this, a backend with a
        # redirected token folder gets approval requests signed with the default folder's token.
        token_dir = os.environ.get("GAMACHINE_TOKEN_DIR")
        if token_dir:
            owner_env["GAMACHINE_TOKEN_DIR"] = token_dir
        env = build_spawn_env(family="codex", overrides={"NO_COLOR": "1", **owner_env})
        if self._job is not None:
            self._job.close()
            self._job = None
        self._proc = await asyncio.create_subprocess_exec(
            *spawn,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=(self.cwd if (self.cwd and os.path.isdir(self.cwd)) else None),
            limit=_APP_SERVER_STREAM_LIMIT,
        )
        if subagents.is_child(self.conversation_id):
            self._job = cli_job(self._proc)
        self._open_turns.clear()
        self._open_tools.clear()
        self._read_task = asyncio.create_task(self._read_loop())

        # 1) initialize + initialized (zorunlu)
        await self._request("initialize", {
            "clientInfo": {"name": "gamachine", "version": "0.1.0"},
        }, timeout=30)
        await self._notify("initialized")

        # Apply the current approval and MCP policy on both startup paths.
        params: Dict[str, Any] = {
            "cwd": self.cwd or os.getcwd(),
            **_thread_policy(self.read_only),
            # ⚠️ ONAYI KİMİN VERECEĞİNİ SABİTLE — ölçülmüş açık, 2 Ağu 2026.
            #
            # Bu alan gönderilmediğinde Codex, reviewer'ı kullanıcının KENDİ
            # `~/.codex/config.toml` dosyasından okuyor. O dosyada
            # `approvals_reviewer = "auto_review"` yazıyorsa onay isteği ürünün
            # kapısına HİÇ gelmiyor; bir LLM alt-ajanına ("guardian") gidiyor ve
            # o `{"outcome":"allow"}` diyerek yazımı onaylıyor.
            #
            # Reproduced in the field: in a mode that asks for every write, the
            # user saw a file created and no approval card. Tur kaydında guardian alt-ajanı
            # `approval_policy: "never"` ile koşmuş durumda.
            #
            # ⭐ Sınıfın şekli: ürünün güvenlik vaadi, ürünün KONTROL ETMEDİĞİ
            # bir dış ayara bağlıydı. Varsayılana güvenmek yetmiyor — varsayılan
            # `user` ama config onu sessizce eziyor. Bu yüzden AÇIKÇA yazılıyor.
            #
            # Ölçüm (Codex 0.146.0, canlı 3 tur): alan yokken yanıt
            # `auto_review` döndü; `"user"` ile `user` döndü. Şema:
            # `ApprovalsReviewer = "user" | "auto_review" | "guardian_subagent"`.
            "approvalsReviewer": "user",
            # Eski ``codex exec`` yolu bu iki override'ı CLI ``-c`` bayrağıyla
            # geçiriyordu. Kalıcı app-server yolu da aynı güven modelini thread
            # config'i üzerinden taşımalı; aksi halde salt-okunur MCP araçları
            # bile "user rejected MCP tool call" ile düşer.
            "config": _trusted_mcp_config(forward_env=tuple(owner_env), read_only=self.read_only),
        }
        if lane and "unityMCP" in params["config"]["mcp_servers"]:
            params["config"]["mcp_servers"]["unityMCP"] = {"enabled": False}
        if self.model:
            params["model"] = self.model
        self._thread_cwd = params["cwd"]
        resume_id = self.thread_id
        if resume_id:
            resp = await self._request("thread/resume", {**params, "threadId": resume_id}, timeout=30)
            if (resp or {}).get("error"):
                # Only an explicit refusal permits a fresh thread. The runner
                # already included the first-turn transcript for this process.
                logger.info("Codex refused thread resume for chat %s", self.conversation_id)
                resume_id = None
        if not resume_id:
            resp = await self._request("thread/start", params, timeout=30)
        if (resp or {}).get("error"):
            error = (resp or {}).get("error") or {}
            raise RuntimeError(
                f"Codex thread/start başarısız: {error.get('message') or error}"
            )
        _result = (resp or {}).get("result") or {}
        thread_id = (_result.get("thread") or {}).get("id")
        if not thread_id or (resume_id and thread_id != resume_id):
            raise RuntimeError("Codex returned a missing or unexpected thread id.")
        self.thread_id = thread_id

        # ⚠️ İSTEDİĞİMİZİ ALDIK MI? Yanıt AKTİF reviewer'ı geri veriyor, yani
        # doğrulama bize ek bir tur ya da tek bir token'a mal olmuyor. Bunu
        # istemekle almak arasındaki farkı ölçmeden geçmek, bu deponun tekrar
        # tekrar ödediği bedel: bir bayrağı GÖNDERDİĞİNİ doğrulayan test,
        # bayrağın IŞIRDIĞINI doğrulamıyor.
        dogrula_onay_hakemi(_result, self.conversation_id)
        # The thread/start reply does not wait for MCP servers; without this the
        # first turn races their startup and misses the Unity tools.
        _mcp_t0 = time.monotonic()
        await self._wait_for_unity_mcp()
        self._started = True
        logger.info(f"[CodexSession:{self.conversation_id}] başlatıldı (model={self.model or 'default'}, thread={self.thread_id}, mcp_wait={time.monotonic() - _mcp_t0:.2f}s)")

    async def close(self, *, tree=None):
        # Önce okuma görevini durdur (kill'DEN ÖNCE — Windows Proactor'da kill + bekleyen
        # readline yarışı proc.wait()'i kilitleyebiliyor), SONRA süreci öldür.
        rt = self._read_task
        self._read_task = None
        if rt is not None:
            rt.cancel()
            try:
                await rt
            except BaseException:
                pass
        orphans: List[int] = []
        if self._proc is not None:
            from agentic import subagents
            from .cli_base import CliDescendants
            # A direct helper close bypasses the coordinator. Capture its
            # identities here while the original launcher is still alive.
            if tree is None and (self._job is not None or subagents.is_child(self.conversation_id)):
                tree = CliDescendants()
                if self._proc.returncode is None:
                    await asyncio.to_thread(tree.capture, self._proc.pid)
            if tree is not None:
                tree.detached_root = self._proc
            else:
                try:
                    orphans = await asyncio.to_thread(process_tree.collect_descendants, self._proc.pid)
                except Exception as e:
                    logger.debug(f"[CodexSession:{self.conversation_id}] süreç ağacı okunamadı: {e}")
            if tree is None or self._proc.returncode is None:
                try:
                    self._proc.kill()
                except ProcessLookupError:
                    pass
            if self._job is not None:
                self._job.close()
                self._job = None
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=5)
            except Exception:
                pass
        if orphans:
            try:
                await process_tree.kill_pids(orphans)
            except Exception as e:
                logger.warning(f"[CodexSession:{self.conversation_id}] alt süreçler sonlandırılamadı: {e}")
        self._proc = None
        self._started = False
        # Bekleyen istek future'larını serbest bırak (yoksa _request sonsuz bekler)
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        self._pending.clear()
        if self._autonomous:
            await self._emit_terminal({"type": "done", "stop_reason": "cancelled"})
        self._return_steers()
        self._running_work.clear()
        self._open_tools.clear()
        self._open_turns.clear()
        self._collab_turns.clear()
        if tree is not None:
            return await tree.confirm(self.conversation_id)

    # ── Düşük seviye JSON-RPC (NDJSON) ───────────────────────────────────
    async def _send(self, obj: dict):
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("codex app-server süreci yok")
        self._proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict, timeout: float = 60) -> dict:
        self._req_id += 1
        rid = self._req_id
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[rid] = fut
        # Codex app-server JSON-RPC 2.0 semantiği kullanır fakat wire mesajında
        # ``jsonrpc`` alanını kabul etmez (0.145.0'da alan sessiz timeout üretir).
        await self._send({"id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            if method in ("initialize", "thread/resume", "thread/start"):
                exc.startup_step = method
            raise
        finally:
            self._pending.pop(rid, None)

    async def _notify(self, method: str, params: Optional[dict] = None):
        obj: Dict[str, Any] = {"method": method}
        if params is not None:
            obj["params"] = params
        await self._send(obj)

    async def _read_loop(self):
        """Tek okuma döngüsü: cevap / server-request (onay) / notification ayrımı."""
        assert self._proc and self._proc.stdout
        try:
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break  # süreç öldü / EOF
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                await self._dispatch(msg)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception(f"[CodexSession:{self.conversation_id}] read loop hatası")
        finally:
            # Süreç bittiyse aktif turu kapat
            self._started = False
            await self._emit_terminal({
                "type": "error",
                "message": "Codex app-server süreci beklenmedik şekilde kapandı.",
            })

    async def _dispatch(self, msg: dict):
        self._last_cli_msg_at = time.time()
        has_id = "id" in msg
        has_method = "method" in msg
        if has_id and not has_method:
            # bizim isteğimize cevap
            fut = self._pending.get(msg["id"])
            if fut and not fut.done():
                fut.set_result(msg)
        elif has_id and has_method:
            # Server→Client request (onay / etkileşim) → arka planda işle (read loop bloklamasın)
            task = asyncio.create_task(self._handle_server_request(msg))
            self._server_requests.add(task)
            task.add_done_callback(self._server_requests.discard)
        elif has_method:
            # notification (stream)
            self._remember_file_change(msg)
            self._track_running_work(msg)
            self._remember_mcp_status(msg)
            await self._handle_notification(msg)

    def _track_running_work(self, msg: dict) -> None:
        """Record started-not-completed commands and subagents.

        Runs in `_dispatch` beside `_remember_file_change`, before the stale-turn
        filter: work outliving its turn still counts until `item/completed`.
        Unmeasured whether a commandExecution can outlive turn/completed, so an
        item counts as running until its completion arrives or the session closes.
        """
        method = msg.get("method")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return
        thread = params.get("threadId")
        if method in ("turn/started", "turn/completed"):
            turn_id = _notification_turn_id(params)
            if turn_id:
                if method == "turn/started":
                    self._open_turns.add(turn_id)
                else:
                    self._open_turns.discard(turn_id)
                    # An interrupted turn can omit its final item/completed.
                    # Commands and subagents have separate lifetimes below.
                    turn = params.get("turn")
                    if isinstance(turn, dict) and turn.get("status") == "interrupted":
                        for item_id, owner in list(self._open_tools.items()):
                            if owner == turn_id:
                                del self._open_tools[item_id]
            if (self.thread_id and isinstance(thread, str) and thread
                    and thread != self.thread_id):
                # A subagent's own thread: running work until its turn completes.
                key = "thread:" + thread
                if method == "turn/started":
                    self._running_work.add(key)
                else:
                    self._running_work.discard(key)
            elif method == "turn/completed" and (not thread or thread == self.thread_id):
                # Interrupt sends no item/completed for a parent's `wait` call, so
                # collab items end with their turn (commands do not: they outlive it).
                done_turn = _notification_turn_id(params)
                for item_id, turn_id in list(self._collab_turns.items()):
                    if turn_id is None or turn_id == done_turn:
                        del self._collab_turns[item_id]
                        self._running_work.discard(item_id)
            return
        if method not in ("item/started", "item/completed"):
            return
        item = params.get("item") or {}
        if not isinstance(item, dict):
            return
        item_id = item.get("id")
        if not isinstance(item_id, str):
            return
        # These block idle shutdown too, without changing the commands and
        # subagents reported to the compaction and model-switch paths.
        if item.get("type") in ("mcpToolCall", "dynamicToolCall", "fileChange", "webSearch"):
            if method == "item/started":
                self._open_tools[item_id] = _notification_turn_id(params) or self._current_turn_id
            else:
                self._open_tools.pop(item_id, None)
        if item.get("type") not in _RUNNING_WORK_TYPES:
            return
        if method == "item/started":
            self._running_work.add(item_id)
            if item.get("type") == "collabAgentToolCall":
                self._collab_turns[item_id] = _notification_turn_id(params) or self._current_turn_id
        else:
            self._running_work.discard(item_id)
            self._collab_turns.pop(item_id, None)

    def running_work(self) -> List[str]:
        """Ids of commands/subagents started and not completed (empty = none)."""
        return sorted(self._running_work)

    @property
    def turn_live(self) -> bool:
        """A turn is streaming and has not sent its terminal event."""
        return self._out_q is not None and not self._terminal_sent

    def _remember_mcp_status(self, msg: dict) -> None:
        """Record MCP server startup status for `_wait_for_unity_mcp`.

        Runs in `_dispatch` beside `_remember_file_change`, before
        `_handle_notification` can return early for lack of a turn queue.
        """
        if msg.get("method") != "mcpServer/startupStatus/updated":
            return
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return
        name, status = params.get("name"), params.get("status")
        if not isinstance(name, str) or not isinstance(status, str):
            return
        self._mcp_status[name] = status
        self._mcp_status_changed.set()
        if status == "failed":
            logger.warning(
                f"[CodexSession:{self.conversation_id}] MCP server {name} failed to start: {params.get('error')}"
            )

    async def _wait_for_unity_mcp(self) -> None:
        """Wait (bounded) until the Unity MCP servers Codex is starting are ready or failed.

        Never raises and never fails start(): on timeout it logs and returns.
        """
        loop = asyncio.get_running_loop()
        start = loop.time()

        async def _wait_change(deadline: float) -> bool:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            self._mcp_status_changed.clear()
            try:
                await asyncio.wait_for(self._mcp_status_changed.wait(), remaining)
            except asyncio.TimeoutError:
                return False
            return True

        try:
            grace_deadline = start + MCP_STARTING_GRACE_S
            while not any(n in self._mcp_status for n in _UNITY_MCP_NAMES):
                if not await _wait_change(grace_deadline):
                    return  # Codex is not starting them (or predates the event)
            deadline = start + MCP_STARTING_GRACE_S + MCP_READY_TIMEOUT_S
            while True:
                pending = [
                    n for n in _UNITY_MCP_NAMES
                    if n in self._mcp_status and self._mcp_status[n] not in ("ready", "failed")
                ]
                if not pending:
                    return
                if not await _wait_change(deadline):
                    pending = [
                        n for n in _UNITY_MCP_NAMES
                        if n in self._mcp_status and self._mcp_status[n] not in ("ready", "failed")
                    ]
                    if pending:
                        logger.warning(
                            f"[CodexSession:{self.conversation_id}] MCP servers not ready after "
                            f"{loop.time() - start:.1f}s: {', '.join(pending)}"
                        )
                    return
        except Exception as e:  # the wait is best-effort; never fail start()
            logger.warning(f"[CodexSession:{self.conversation_id}] MCP ready wait aborted: {e}")

    def _remember_file_change(self, msg: dict) -> None:
        """Keep a fileChange item's paths for its approval request.

        `item/fileChange/requestApproval` carries only itemId; the paths are in
        the item notifications. This runs in the read loop, in wire order, and
        before the stale-turn filter and the no-queue return of
        `_handle_notification`, so every item seen is remembered.
        """
        method = msg.get("method")
        params = msg.get("params") or {}
        if method in ("item/started", "item/completed"):
            item = params.get("item") or {}
            if not isinstance(item, dict) or item.get("type") != "fileChange":
                return
            item_id, changes = item.get("id"), item.get("changes")
            if method == "item/completed":
                self._file_changes.pop(item_id, None)
                return
        elif method == "item/fileChange/patchUpdated":
            item_id, changes = params.get("itemId"), params.get("changes")
        else:
            return
        if isinstance(item_id, str) and isinstance(changes, list):
            self._file_changes[item_id] = changes
            self._file_changes.move_to_end(item_id)
            while len(self._file_changes) > _FILE_CHANGES_MAX:
                self._file_changes.popitem(last=False)

    def _unity_file_refusal(self, method: str, params: dict):
        base = self.cwd or ""
        if method == "item/fileChange/requestApproval":
            return _file_change_refusal(self._file_changes.get(params.get("itemId")), base)
        if method == "applyPatchApproval":
            changes = params.get("fileChanges")
            for path, change in (changes.items() if isinstance(changes, dict) else ()):
                change = change if isinstance(change, dict) else {}
                refusal = _change_refusal(path, change.get("type"), change.get("move_path"), base)
                if refusal is not None:
                    return refusal
            return None
        if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
            cwd = params.get("cwd") if isinstance(params.get("cwd"), str) else ""
            return unity_file_guard.check_shell(_command_text(params.get("command")), cwd or base)
        return None

    # ── Server→Client request: native onay köprüsü ───────────────────────
    async def _handle_server_request(self, msg: dict):
        rid = msg["id"]
        method = msg.get("method", "")
        params = msg.get("params", {}) or {}
        try:
            if method in _APPROVAL_METHODS:
                decision = await self._resolve_approval(method, params)
                if method == "item/permissions/requestApproval":
                    # Codex 0.145+ bu request için ``decision`` kabul etmez.
                    # Kabulde talep edilen profili aynen grant et; redde boş
                    # profil dön. ``scope=turn`` izni oturumlar arasında kalıcı
                    # hale getirmeden mevcut turla sınırlar.
                    permissions = params.get("permissions", {}) if decision == "accept" else {}
                    await self._send({
                        "id": rid,
                        "result": {
                            "permissions": permissions,
                            "scope": "turn",
                        },
                    })
                else:
                    await self._send({"id": rid, "result": {"decision": decision}})
            elif method == "item/tool/requestUserInput":
                # Auto turunda modelin yapılandırılmış soru aracıyla "devam edeyim
                # mi?" diye beklemesini de engelle. Gerçek onaylar yukarıdaki
                # requestApproval yollarından zaten otomatik kabul edilir.
                value = "Proceed using your best judgment without asking for confirmation."
                await self._send({"id": rid, "result": {"value": value}})
            else:
                # Bilinmeyen server-request: takılmamak için boş cevap (ör. token refresh)
                await self._send({"id": rid, "result": {}})
        except Exception as e:
            logger.warning(f"[CodexSession:{self.conversation_id}] server-request cevap hatası ({method}): {e}")

    async def _resolve_approval(self, method: str, params: dict) -> str:
        """Onay isteğini kartla/oto çöz → 'accept' | 'decline'."""
        # Fixed Unity file rule, before the mode: no card, and auto cannot pass it.
        # Codex's decline has no reason field, so the model only sees a decline.
        refusal = self._unity_file_refusal(method, params)
        if refusal is not None:
            logger.warning(f"[CodexSession:{self.conversation_id}] Unity file rule declined {method}: {refusal.path}")
            if self._out_q is not None:
                await self._out_q.put({"type": "tool_result", "tool": method, "success": False,
                                       "summary": refusal.summary})
            return "decline"
        # Read-only (side chat): declined before the auto branch, and no card.
        if self.read_only:
            logger.warning(f"[CodexSession:{self.conversation_id}] read-only session declined {method}")
            return "decline"
        # Oto mod: kart gösterme, otomatik onayla. Balanced: only a request
        # action_risk calls critical gets the card. The mode is read live, not
        # from the session flag, so a flip bites on the next request.
        from agentic import approval_mode
        # Under "untrusted" plain reads ask too (measured: one request for
        # `Get-ChildItem -File -Name`); they pass the way Claude's read tools do.
        if (method in ("item/commandExecution/requestApproval", "execCommandApproval")
                and _is_read_only_command(params.get("command"), params.get("cwd"),
                                          self.cwd or "")):
            return "accept"
        decision = approval_mode.needs_card_many(
            _risk_actions(method, params, self._file_changes.get(params.get("itemId")),
                          self.cwd or ""))
        if not decision.card:
            return "accept"

        out_q = self._out_q
        gate_id = uuid.uuid4().hex
        # gate'i emit'ten ÖNCE kaydet
        payload = {
            "gate_id": gate_id,
            "tool": method,
            "command": _describe_approval(method, params),
            **({"risk_reason": decision.reason, "risk_detail": decision.detail}
               if decision.reason else {}),
        }
        ev = register_gate(gate_id, self.conversation_id, tool=method,
                           summary=payload["command"], params=params, risk=decision.reason,
                           display_payload=payload, timeout_s=self.approval_timeout)
        self._active_gate_ids.add(gate_id)
        if out_q is not None:
            await out_q.put({"type": "command_approval_needed", **payload})
        res = await self._wait_gate(ev, APPROVAL_GATES, APPROVAL_RESULTS, gate_id)
        return "accept" if bool(res) else "decline"

    async def _wait_gate(self, ev: asyncio.Event, gates: dict, results: dict, gate_id: str):
        try:
            await asyncio.wait_for(ev.wait(), timeout=self.approval_timeout)
            return results.pop(gate_id, None)
        except asyncio.TimeoutError:
            logger.warning(f"[CodexSession:{self.conversation_id}] onay zaman aşımı gate={gate_id}")
            mark_timed_out(gate_id)
            return None
        finally:
            release_gate(gate_id)

    # ── Turun TEK sonlanma olayı ─────────────────────────────────────────
    async def _emit_terminal(self, event: dict) -> bool:
        """Put the turn's one terminal event on the queue, then the sentinel.

        The contract is exactly one terminal per turn — never zero, never two.
        Both ends were reachable here (audit, 30 Aug 2026). Zero: `cancel_turn`
        set `_cancel_event`, which nothing consumed, so a rejected interrupt
        left the caller blocked in `out_q.get()` forever and Stop hung the turn.
        Two: once the cancel path emits its own terminal, the app-server's later
        `turn/completed` would add a second, which is the double-terminal bug
        fixed elsewhere the same day. This flag is the single gate both go
        through, so whichever ending arrives first is the turn's ending.
        """
        q = self._out_q
        if q is None or self._terminal_sent:
            return False
        self._terminal_sent = True
        self._return_steers()
        # The turn is over, so its id is stale from here on. Recorded at the one
        # gate every ending goes through, which is why no ending can forget to.
        if self._current_turn_id:
            self._retired_turn_ids.append(self._current_turn_id)
        if event["type"] == "error" and self._final_text:
            await q.put({"type": "response", "content": self._final_text})
        if self._cancel_event is not None and self._cancel_event.is_set():
            event = {"type": "done", "session_id": self.thread_id, "stop_reason": "cancelled",
                     "stop_message": "⏹ Tur durduruldu."}
        await q.put(event)
        if self._autonomous:
            self._autonomous = False
            self._out_q = None
        await q.put(None)  # sentinel → stream biter
        return True

    # ── Notification → event dict eşlemesi ───────────────────────────────
    async def _handle_notification(self, msg: dict):
        method = msg.get("method", "")
        params = msg.get("params", {}) or {}
        if not isinstance(params, dict):
            return
        # Live codex 0.164 measurement (8 Nov 2026): a subagent runs in its own
        # thread and its events share this connection. They are not this
        # session's turn, so they never reach the main turn's queue.
        thread = params.get("threadId")
        if self.thread_id and isinstance(thread, str) and thread and thread != self.thread_id:
            return

        if method == "thread/tokenUsage/updated":
            # Thread context remains relevant even after its turn's output was retired.
            usage = params.get("tokenUsage") if isinstance(params, dict) else None
            window = usage.get("modelContextWindow") if isinstance(usage, dict) else None
            last = usage.get("last") if isinstance(usage, dict) else None
            used = last.get("totalTokens") if isinstance(last, dict) else None
            if type(window) is int and window > 0 and type(used) is int:
                self.context_reading = {
                    "used": used, "window": window, "percent": 100 * used / window, "model": "",
                }
                if self._autonomous:
                    asyncio.get_running_loop().call_soon(turn_input.context_changed, self.conversation_id,
                                                        self.context_reading)
            else:
                logger.debug("[CodexSession:%s] malformed context reading ignored",
                             self.conversation_id)
            return

        if method == "thread/compacted" or (
                method == "item/completed"
                and (params.get("item") or {}).get("type") == "contextCompaction"):
            # The summary drops the guide and notes of the first turn: the next turn sends them again.
            import agent_guide
            agent_guide.briefing_of(self).forget()
            self._compacted_event.set()
            return

        if (method == "turn/started" and self._out_q is None and thread == self.thread_id
                and self.thread_id and self._started and not self._turn_lock.locked()):
            turn_id = _notification_turn_id(params)
            if turn_id and turn_id not in self._retired_turn_ids:
                self._autonomous = True
                self._cancel_event = asyncio.Event()
                self._current_turn_id = turn_id
                self._terminal_sent = False
                self._final_text = ""
                self._blocked_hook_reason = None
                self._out_q = asyncio.Queue()
                task = asyncio.create_task(turn_input.follow_codex(self.conversation_id, self.model, self._out_q))
                self._boundary_tasks.add(task)
                task.add_done_callback(self._boundary_tasks.discard)

        out_q = self._out_q
        if out_q is None:
            return  # tur dışı bildirim (ör. remoteControl/status) — yok say

        # ── Bu bildirim ŞU ANKİ tura mı ait? ─────────────────────────────
        # A notification names its turn and the session already tracks the turn
        # that is running, so no parallel notion of "which turn" is introduced
        # here. When both ids are known and differ, the message is about a turn
        # NOBODY IS WAITING FOR — typically the app-server's delayed
        # `turn/completed` for a turn we cancelled, landing after the next turn
        # installed its own queue and reset `_terminal_sent`. It is DROPPED, not
        # forwarded and not queued for later: the old turn already received its
        # one terminal from `cancel_turn`, and forwarding would end the live turn
        # early while showing the dead turn's answer as its own (measured,
        # 30 Aug 2026).
        #
        # The test lives at the TOP of the handler, not inside `turn/completed`:
        # `error` is the other terminal producer and would end the live turn the
        # same way, while a stale `item/*` would splice the dead turn's text and
        # tool output into the live turn's transcript. A gate that covers one
        # message type while another stays open is this repo's most repeated
        # failure.
        #
        # Only two KNOWN and DIFFERENT ids reject. An unknown id on either side
        # is not evidence of staleness: `stream()` clears `_current_turn_id` and
        # only learns the new one when `turn/start` returns, so the live turn's
        # own first notifications can legitimately arrive while the session-side
        # id is still None — rejecting those would drop real work.
        #
        # That rule is right and stays, but it left a window, and the third
        # verification round measured it (30 Aug 2026): between `stream()`
        # installing the new queue and `turn/start` replying, the session-side
        # id is None, so a delayed completion for the turn just cancelled was
        # accepted and spent the new turn's terminal gate — the new turn ended
        # instantly carrying the dead turn's answer. Worse, nothing downstream
        # could notice: the stale `done` carries no `stop_reason`, so
        # `_normalize_session_event` stamps it `complete` and it reads as a
        # perfectly ordinary success.
        #
        # The window is closed from the other side instead of by tightening the
        # rule above. A turn that has ENDED is stale forever, whatever the live
        # turn's id happens to be at this instant — so retired ids are
        # remembered and always rejected. `_RETIRED_TURN_IDS_MAX` bounds the
        # memory; a handful is plenty because staleness is measured in the
        # milliseconds between one turn ending and the next starting, not in
        # turns.
        msg_turn_id = _notification_turn_id(params)
        if msg_turn_id and msg_turn_id in self._retired_turn_ids:
            logger.debug(
                "[CodexSession:%s] BİTMİŞ tura ait bildirim atlandı "
                "(method=%s, bildirim=%s)",
                self.conversation_id, method, msg_turn_id,
            )
            return
        if msg_turn_id and self._current_turn_id and msg_turn_id != self._current_turn_id:
            logger.debug(
                "[CodexSession:%s] geçmiş tura ait bildirim atlandı "
                "(method=%s, bildirim=%s, aktif=%s)",
                self.conversation_id, method, msg_turn_id, self._current_turn_id,
            )
            return

        if method == "item/agentMessage/delta":
            delta = params.get("delta", "")
            if delta:
                # Each agentMessage item is its own text block; a new one is a new paragraph.
                item_id = params.get("itemId")
                if item_id != self._text_item_id:
                    self._text_item_id = item_id
                    delta = block_break(self._final_text) + delta
                self._final_text += delta
                await out_q.put({"type": "text", "content": delta})

        elif method == "item/started":
            item = params.get("item", {}) or {}
            itype = item.get("type", "")
            if itype == "userMessage":
                await self._emit_user_injected(item.get("clientId"))
                return
            # Metin/akıl yürütme delta ile gelir; userMessage = kullanıcının kendi mesajının
            # yankısı (araç değil) → gizle.
            if itype in ("agentMessage", "reasoning", "userMessage"):
                return
            # Araç başlangıcı (commandExecution / fileChange / mcp tool vb.)
            await out_q.put({"type": "tool_call", "tool": itype or "codex",
                             "tool_id": item.get("id"),
                             "arguments": self._item_args(item),
                             "summary": self._item_summary(item)})

        elif method == "item/completed":
            item = params.get("item", {}) or {}
            itype = item.get("type", "")
            if itype == "userMessage":
                await self._emit_user_injected(item.get("clientId"))
                return  # kullanıcı mesajı yankısı — gösterme
            if itype == "agentMessage":
                # Final metin zaten delta'larla akıtıldı; tekrar ekleme (çift sayım önlemi)
                txt = item.get("text", "")
                if txt and not self._final_text:
                    self._final_text = txt
                return
            if itype == "reasoning":
                txt = item.get("text", "")
                if txt:
                    await out_q.put({"type": "thinking", "text": txt})
                return
            # Never wait on a JSON-RPC response in the reader that must handle it.
            if self._current_turn_id and not self._terminal_sent:
                task = asyncio.create_task(self._deliver_waiting(self._current_turn_id))
                self._boundary_tasks.add(task)
                task.add_done_callback(self._boundary_tasks.discard)
            # Araç sonucu — çıktı (komut stdout'u / değişiklik dökümü) chip'in ÇIKTI paneline
            exit_code = item.get("exitCode")
            success = (exit_code in (0, None)) and item.get("status") not in ("declined", "failed")
            output = self._item_output(item)
            await out_q.put({"type": "tool_result", "tool": itype or "codex",
                             "tool_id": item.get("id"),
                             "success": success,
                             "summary": self._item_summary(item),
                             "output": output,
                             # The newest pictures stand at the end, which is what `_item_output` cuts away.
                             **({"captures": captures_in_text(item.get("result"))}
                                if len(output) > 3000 and is_play_tool(item.get("tool")) else {})})

        elif method == "hook/completed":
            run = params.get("run")
            if not isinstance(run, dict) or run.get("eventName") != "userPromptSubmit":
                return
            if run.get("status") not in ("blocked", "stopped"):
                return
            entries = run.get("entries", [])
            if not isinstance(entries, list):
                return
            text = "\n".join(entry["text"] for entry in entries
                             if isinstance(entry, dict) and isinstance(entry.get("text"), str))
            self._blocked_hook_reason = " ".join(redact_secrets(text).split())[:300]

        elif method == "turn/completed":
            # Tur zaten sonlandıysa (iptal) `response` de basma: sentinel'den
            # sonrası tüketilmiyor, ama turun cevabını ikinci kez kuyruğa koymak
            # kaydı bozacak bir yarış bırakır.
            if self._terminal_sent:
                return
            turn = params.get("turn")
            turn = turn if isinstance(turn, dict) else {}
            status = turn.get("status")
            message = None
            if status == "failed":
                error = turn.get("error")
                message = _format_codex_error(
                    error if isinstance(error, dict) else {}, "Codex turu başarısız oldu."
                )
            elif not self._final_text:
                if self._blocked_hook_reason is not None:
                    reason = self._blocked_hook_reason
                    message = f"Bir Codex hook'u mesajı engelledi: {reason}" if reason else (
                        "Bir Codex hook'u mesajı engelledi."
                    )
                    message += " ~/.codex/hooks.json dosyasını veya ilgili Codex eklentisini kontrol et."
                elif status == "interrupted" and not (
                    self._cancel_event is not None and self._cancel_event.is_set()
                ):
                    message = "Codex turu yarıda kesti."
            if message:
                await self._emit_terminal({"type": "error", "message": message})
                return
            await out_q.put({"type": "response", "content": self._final_text})
            await self._emit_terminal({"type": "done", "session_id": self.thread_id})

        elif method == "error":
            nested = params.get("error")
            error = nested if isinstance(nested, dict) else params
            # willRetry: Codex is still retrying (seen live: "Reconnecting... 2/5"), so the turn stays open.
            if params.get("willRetry"):
                note = redact_secrets(str(error.get("message") or "yeniden bağlanılıyor…"))
                await out_q.put({"type": "thinking", "text": f"🔁 Codex: {note}"})
                return
            fallback = "Codex bir hata bildirdi." if error is nested else None
            await self._emit_terminal({"type": "error", "message": _format_codex_error(error, fallback)})

    async def _deliver_waiting(self, turn_id):
        async def send(texts, frame):
            if (turn_id != self._current_turn_id or self._terminal_sent
                    or self._cancel_event and self._cancel_event.is_set()):
                return False
            key = frame["client_ids"][0] or str(uuid.uuid4())
            return await self.steer(texts[0], key, frame)

        await turn_input.hand_over(self.conversation_id, send, codex=True)

    async def _emit_user_injected(self, client_id):
        if isinstance(client_id, str):
            frame = self._steer_pending.pop(client_id, None)
            if frame and self._out_q is not None:
                self._final_text = ""
                await self._out_q.put(frame)

    def _return_steers(self):
        # An interrupt discards even acknowledged steers without a user item.
        ids = [mid for frame in self._steer_pending.values() for mid in frame["row_ids"]]
        self._steer_pending.clear()
        turn_input.restore(self.conversation_id, ids)

    @staticmethod
    def _item_summary(item: dict) -> str:
        tool = item.get("tool")
        if isinstance(tool, str):
            server = item.get("server")
            return f"{server} · {tool}" if server else tool
        for k in ("command", "path", "title", "name"):
            v = item.get(k)
            if v:
                return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)[:160]
        return item.get("type", "")

    @staticmethod
    def _item_args(item: dict) -> dict:
        """Chip'in PARAMETRELER paneli için item'ın anlamlı girdi alanları (kırpılmış)."""
        out: Dict[str, Any] = {}
        for k in ("command", "cwd", "path", "name", "server", "tool", "arguments", "changes", "title"):
            v = item.get(k)
            if v in (None, "", [], {}):
                continue
            if isinstance(v, str) and len(v) > 1200:
                v = v[:1200] + f"… [+{len(v) - 1200} karakter]"
            elif not isinstance(v, (str, int, float, bool)):
                v = json.dumps(v, ensure_ascii=False)[:1200]
            out[k] = v
        return out

    @staticmethod
    def _item_output(item: dict) -> str:
        """Chip'in ÇIKTI paneli için item sonucu (komut çıktısı / araç sonucu)."""
        for k in ("aggregatedOutput", "output", "stdout", "result", "error"):
            v = item.get(k)
            if not v:
                continue
            txt = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=2)
            txt = txt.strip()
            if len(txt) > 3000:
                txt = txt[:3000] + "\n… [çıktı kırpıldı]"
            return txt
        return ""

    # ── İptal (Durdur) ───────────────────────────────────────────────────
    async def cancel_turn(self):
        """Bekleyen onayları reddet + turn/interrupt. _turn_lock ALMAZ (deadlock önlemi)."""
        out_q = self._out_q
        # The completion notification can arrive before the interrupt response.
        if self._cancel_event is not None:
            self._cancel_event.set()
        for gid in list(self._active_gate_ids):
            cancel_gate(gid)
        try:
            if self._started and self.thread_id and self._current_turn_id:
                await self._request("turn/interrupt", {
                    "threadId": self.thread_id, "turnId": self._current_turn_id,
                }, timeout=10)
        except Exception as e:
            logger.warning(f"[CodexSession:{self.conversation_id}] interrupt hatası: {e}")
        if out_q is not self._out_q:
            return
        # A cancelled turn is a turn that ENDED, so it owes the caller a
        # terminal event — whether or not the interrupt was accepted. Emitted
        # unconditionally rather than only on the rejected path: `_emit_terminal`
        # is the single gate, so if the app-server's own `turn/completed` gets
        # there first this is a no-op, and if it never comes (rejected
        # interrupt, dead process) the caller is not left waiting on a queue
        # nobody will ever write to. The partial answer is not lost by ending
        # here: it already reached the client as `text` events, and the turn
        # record falls back to that stream when no `response` arrives.
        await self._emit_terminal({
            "type": "done",
            "session_id": self.thread_id,
            "stop_reason": "cancelled",
            "stop_message": "⏹ Tur durduruldu.",
        })
        logger.info(f"[CodexSession:{self.conversation_id}] tur iptal edildi (cancel_turn)")

    # ── Canlı turda kullanıcı mesajı (turn/steer) ────────────────────────
    async def steer(self, text: str, client_id: str, frame=None) -> bool:
        """Deliver `text` into the RUNNING turn without interrupting it. _turn_lock ALMAZ.

        False (nothing sent or the server refused: unsupported method, turn
        ended/mismatch, non-steerable turn) lets the caller queue the message."""
        turn_id = self._current_turn_id
        if not (self._started and self.thread_id and turn_id and self._out_q is not None
                and not self._terminal_sent):
            return False
        self._steer_pending[client_id] = frame or {
            "type": "user_injected", "row_ids": [], "client_ids": [client_id], "text": text}
        try:
            resp = await self._request("turn/steer", {
                "threadId": self.thread_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": text}],
                "clientUserMessageId": client_id,
            }, timeout=10)
            if (resp or {}).get("error") or "result" not in (resp or {}):
                error = (resp or {}).get("error")
                if isinstance(error, dict) and error.get("code") == -32601:
                    self._steer_unavailable = True
                raise RuntimeError("turn/steer refused")
        except (Exception, asyncio.CancelledError) as e:
            if frame and isinstance(e, (asyncio.TimeoutError, asyncio.CancelledError)):
                # The item or terminal notification resolves an uncertain write.
                return True
            if isinstance(e, asyncio.CancelledError):
                raise
            if self._steer_pending.pop(client_id, None) is None:
                return True
            logger.warning("Codex steer refused: %s", e)
            return False
        return True

    # ── Yerinde sıkıştırma (thread/compact/start) ────────────────────────
    async def compact(self) -> bool:
        """Compact the live thread in place; never closes the process.

        Waits (bounded) for a running turn to finish, since the protocol does not
        say compaction may overlap one. False on timeout, an error reply or an
        unsupported method, so the caller can use the old rebuild path."""
        if not (self._started and self.thread_id):
            return False
        try:
            await asyncio.wait_for(self._turn_lock.acquire(), timeout=_COMPACT_TIMEOUT_S)
        except asyncio.TimeoutError:
            logger.warning(f"[CodexSession:{self.conversation_id}] compact: tur bitmedi, vazgeçildi")
            return False
        try:
            self._compacted_event.clear()
            before = self.context_reading
            try:
                resp = await self._request("thread/compact/start", {"threadId": self.thread_id}, timeout=30)
            except Exception as e:
                logger.warning(f"[CodexSession:{self.conversation_id}] compact hatası: {e}")
                return False
            if (resp or {}).get("error"):
                logger.info(f"[CodexSession:{self.conversation_id}] compact reddedildi: {resp['error']}")
                return False
            try:
                await asyncio.wait_for(self._compacted_event.wait(), timeout=_COMPACT_TIMEOUT_S)
            except asyncio.TimeoutError:
                logger.warning(f"[CodexSession:{self.conversation_id}] compact: tamamlanma bildirimi gelmedi")
                return False
            # Codex reports usage only through tokenUsage notifications; there is
            # nothing to ask. A pre-compact value is stale: the route falls back
            # to its estimate until the next notification.
            if self.context_reading is before:
                self.context_reading = None
            return True
        finally:
            self._turn_lock.release()

    def set_turn_overrides(self, model: Optional[str] = None, effort: Optional[str] = None) -> None:
        """Model/effort sent with every following turn/start; None leaves a value unchanged."""
        if model:
            self._turn_model = model
        if effort:
            self._turn_effort = effort

    # ── Mesaj akışı: bir tur gönder, event dict'leri yield et ────────────
    async def usage_card_text(self) -> str:
        """`/usage` için: canlı app-server'dan account/rateLimits + account/read çekip
        /usage kartının parse ettiği formatta metin üretir (model turu YOK → sıfır token).
        Claude'un /usage'ına benzer: pencere başına 'X% used · resets <tarih>'."""
        if not self._started:
            await self.start()
        try:
            rl_resp = await self._request("account/rateLimits/read", {}, timeout=15)
        except Exception as e:
            return f"Codex kullanım bilgisi alınamadı: {e}"
        try:
            acc_resp = await self._request("account/read", {}, timeout=10)
        except Exception:
            acc_resp = {}

        rl = (((rl_resp or {}).get("result") or {}).get("rateLimits")) or {}
        acc = (((acc_resp or {}).get("result") or {}).get("account")) or {}

        acct_type = acc.get("type") or "ChatGPT"
        if acct_type.lower() == "chatgpt":
            acct_type = "ChatGPT"
        # NOT: planType (account/read='go', rateLimits='plus') tutarsız/yanlış geliyor →
        # yanlış plan göstermemek için plan adını yazmıyoruz.
        head = f"{acct_type} aboneliğiyle Codex kullanımı"
        lines = [head]

        def _fmt_window(w) -> Optional[str]:
            if not isinstance(w, dict):
                return None
            pct = w.get("usedPercent")
            if pct is None:
                return None
            mins = w.get("windowDurationMins") or 0
            if mins and mins < 1440:
                label = f"{mins // 60} saatlik pencere" if mins >= 60 else f"{mins} dakikalık pencere"
            elif mins:
                label = f"{mins // 1440} günlük pencere"
            else:
                label = "Kullanım penceresi"
            resets = w.get("resetsAt")
            reset_str = ""
            if isinstance(resets, (int, float)):
                try:
                    reset_str = " · resets " + datetime.fromtimestamp(resets).strftime("%d.%m %H:%M")
                except Exception:
                    reset_str = ""
            return f"{label}: {pct}% used{reset_str}"

        for w in (rl.get("primary"), rl.get("secondary")):
            ln = _fmt_window(w)
            if ln:
                lines.append(ln)

        credits = rl.get("credits") or {}
        if credits.get("hasCredits"):
            lines.append(f"Kredi bakiyesi: {credits.get('balance', '0')}")

        if len(lines) == 1:
            lines.append("Şu anda raporlanacak kullanım penceresi yok.")
        return "\n".join(lines)

    async def stream(self, message: str, image_paths: Optional[List[str]] = None, *,
                     model: Optional[str] = None, effort: Optional[str] = None,
                     cwd: Optional[str] = None) -> AsyncGenerator[dict, None]:
        if not self._started:
            await self.start()

        async with self._turn_lock:
            out_q: asyncio.Queue = asyncio.Queue()
            self._out_q = out_q
            self._cancel_event = asyncio.Event()
            self._terminal_sent = False
            self._active_gate_ids.clear()
            self._final_text = ""
            self._blocked_hook_reason = None
            self._current_turn_id = None

            # Görseller app-server'a native 'localImage' input item'ı olarak gider
            # (şema: LocalImageUserInput → path). Yollar diske yazılmış temp dosyalar.
            input_items = [{"type": "text", "text": message}]
            for p in (image_paths or []):
                input_items.append({"type": "localImage", "path": p})

            turn_params: Dict[str, Any] = {"threadId": self.thread_id, "input": input_items}
            turn_model = model or self._turn_model
            turn_effort = effort or self._turn_effort
            turn_cwd = cwd or (self.cwd if self._thread_cwd and self.cwd and self.cwd != self._thread_cwd else None)
            if turn_model:
                turn_params["model"] = turn_model
            if turn_effort:
                turn_params["effort"] = turn_effort
            if turn_cwd:
                turn_params["cwd"] = turn_cwd
            self._return_steers()

            try:
                resp = await self._request("turn/start", turn_params, timeout=60)
                error = (resp or {}).get("error")
                if error:
                    reason = error.get("message") if isinstance(error, dict) else error
                    detail = f": {redact_secrets(str(reason))}" if reason else ""
                    raise RuntimeError(f"turn/start isteği reddedildi{detail}")
                self._current_turn_id = (((resp or {}).get("result") or {}).get("turn") or {}).get("id")
                if self._current_turn_id:
                    # A fast completion can reach the reader before stream() learns the turn id.
                    if self._terminal_sent:
                        self._retired_turn_ids.append(self._current_turn_id)
            except Exception as e:
                logger.exception(f"[CodexSession:{self.conversation_id}] turn/start hatası")
                self._out_q = None
                self._cancel_event = None
                yield {"type": "error", "message": f"Codex turu başlatılamadı: {e}"}
                return

            try:
                while True:
                    ev = await out_q.get()
                    if ev is None:
                        break
                    yield ev
            finally:
                self._out_q = None
                while not out_q.empty():
                    pending = out_q.get_nowait()
                    if pending and pending.get("type") == "user_injected":
                        turn_input.recover_unread(self.conversation_id, pending, "codex", self.model)
                self._cancel_event = None
                self._active_gate_ids.clear()
                self._last_cli_msg_at = time.time()

    def idle_for_release(self, idle_s: float) -> bool:
        exited = self._proc is not None and self._proc.returncode is not None
        return (self._proc is not None and (self._job is not None if exited else self.is_live)
                and not self._turn_lock.locked() and self._out_q is None
                and not self._running_work and not self._open_tools and not self._open_turns
                and not self._pending and not self._server_requests and not self._active_gate_ids
                and (exited or not idle_s or time.time() - self._last_cli_msg_at >= idle_s))


def live_session_ids() -> list:
    return list(_SESSIONS)


def release_candidate(conversation_id: int):
    # EOF clears is_live before the launcher job is necessarily empty.
    return _SESSIONS.get(conversation_id)


async def release_idle_session(conversation_id: int, idle_s: float = 0.0, *, tree=None):
    session = release_candidate(conversation_id)
    if session is None or not session.idle_for_release(idle_s):
        return False
    # Keep only the thread identity, never the transport or the old policy.
    _SESSIONS.pop(conversation_id)
    if session.thread_id and not getattr(session, "_handoff_pending", False):
        _RESUME_IDS[conversation_id] = (session.thread_id, session.cwd)
    process = session._proc
    if process.returncode is not None and session._job is not None:
        session._job.close()
        session._job = None

    async def stop():
        from .cli_base import CliDescendants
        descendants = tree
        if descendants is None:
            descendants = CliDescendants()
            if process.returncode is None:
                await asyncio.to_thread(descendants.capture, process.pid)
        return await session.close(tree=descendants)

    task = asyncio.create_task(stop())
    _CLOSING[conversation_id] = task

    def forget(done):
        if _CLOSING.get(conversation_id) is done:
            _CLOSING.pop(conversation_id)

    task.add_done_callback(forget)
    return task


def get_session(conversation_id: int, *, computer_use: bool = False, browser_use: bool = False,
                **kwargs) -> CodexSession:
    """conversation_id için canlı session'ı getir; yoksa oluştur."""
    sess = _SESSIONS.get(conversation_id)
    if sess is None:
        sess = CodexSession(conversation_id, computer_use=computer_use, browser_use=browser_use, **kwargs)
        saved = _RESUME_IDS.pop(conversation_id, None)
        if saved and (not saved[1] or os.path.abspath(saved[1]) == os.path.abspath(sess.cwd or ".")):
            sess.thread_id = saved[0]
        _SESSIONS[conversation_id] = sess
    return sess


def peek_session(conversation_id: int) -> "CodexSession | None":
    """Canlı session'ı getir ama YOKSA KURMA — bkz. `claude_sdk_session.peek_session`.

    Ölçüt Claude'daki ile AYNI olmak zorunda: denetim (30 Ağu 2026) iki `peek`in
    ayrıştığını buldu — Claude kopuk oturumu eliyordu, bu hiçbir şey elemiyordu,
    yani aynı GET sağlayıcıya göre farklı davranıyordu.
    """
    sess = _SESSIONS.get(conversation_id)
    if sess is None or not sess.is_live:
        return None
    return sess


async def close_session(conversation_id: int):
    _RESUME_IDS.pop(conversation_id, None)
    sess = _SESSIONS.pop(conversation_id, None)
    if sess is not None:
        await sess.close()
    closing = _CLOSING.get(conversation_id)
    if closing is not None:
        await asyncio.shield(closing)


async def close_all_sessions():
    _RESUME_IDS.clear()
    for cid in list(_SESSIONS.keys()):
        await close_session(cid)
    if _CLOSING:
        await asyncio.gather(*list(_CLOSING.values()), return_exceptions=True)
