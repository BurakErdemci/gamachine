import hashlib
import os
import sys
import json
import time
import shutil
import logging
from typing import Optional
from cli_path import agy_windows_bin_dirs
from .cli_base import BaseCLIProvider
from agy_step_gate import (ALL_TOOLS_MATCHER, BALANCED_MODE, CLOSED_MODE, GATED_TOOLS,
                           MAIN_HOOK_MATCHERS, NATIVE_WRITERS, PS_UTF8_PREFIX, RUN_TOOL,
                           SIDE_HOOK_MATCHERS, SIDE_MODE, STEP_GATE_HOOKS_FILE, STEP_GATE_KEY,
                           bare_word, write_state)

logger = logging.getLogger(__name__)

# The approval gate for agy's own file-writing and shell tools (the "step
# gate": the name of its hook entry and files, kept so old entries are
# replaced rather than left beside new ones).
#
# `disabledTools` no longer turns them off: agy 1.2.8 still lists and runs
# write_to_file with it set (measured 25 Sep 2026, the file was created). No
# `toolPermission` value separates them from MCP calls either: request-review
# still lets write_to_file edit the workspace and refuses MCP calls, strict
# refuses everything. A workspace PreToolUse hook does separate them (measured:
# writes denied with our reason, call_mcp_tool untouched, even under
# always-proceed). The hook shows approval cards for the native writers
# (write_file/edit_file on agy 1.5.x, write_to_file/replace_file_content on
# 1.2.x); other writes and shell commands still go through the unityai bridge,
# and a tool the gate does not know is denied in balanced.
#
# run_command is gated too: the hook (`backend agy-hook`, agy_step_gate.py)
# allows only the exact unityai bridge call shapes and denies every other
# command line. The rule and why it is strict are in agy_step_gate.py.
#
# The hook is installed in every approval mode; its state file says which one
# is on (auto allows every call, balanced lets routine calls through), so a
# flip reaches a running agy on its next tool call. See _write_step_gate.
# The 1.2.x exact names; only a side question's hooks.json still lists them.
STEP_GATE_TOOLS = GATED_TOOLS + (RUN_TOOL,)
HOOK_TIMEOUT_SECONDS = 10
# 10+150 s bridge budget plus margin; agy waited 165 s at timeout 200 in measurement.
NATIVE_WRITE_TIMEOUT_SECONDS = 180


def step_gate_matchers(mode: Optional[str] = None) -> tuple:
    """The hooks.json matchers of a child spawned in `mode`.

    Every non-side child (auto, balanced) matches every tool: a list of
    names let agy 1.5.15's write_file and edit_file write with no card
    (24 Nov 2026), and a child spawned in auto keeps its hooks after a
    flip to balanced, so auto needs the same matchers, and the secret and Unity
    file rules that hold in auto see those writes too. Cost: one hook process
    per tool call, about 0.22 s median through the .cmd shim (Windows dev
    layout, 24 Nov 2026).
    Beside ".*" stand the exact names of every known writer, run_command and
    the other known changers (MAIN_HOOK_MATCHERS, audit H1 25 Nov 2026), so
    an agy build that does not read ".*" as a regex still gates them. A call
    two entries match costs a second hook process; agy_step_gate.decide_once
    gives it the first one's decision, never a second card.
    A side question's child keeps its list (Burak, 27 Sep 2026), unchanged.
    agy reads hooks.json only at start; spawns are serialized by the spawn
    section (BaseCLIProvider._AGY_LOCK), so each child gets the file written
    just before it, and no main child starts while a side question runs
    (agy_session.stream), so concurrent main children all read these same
    matchers."""
    return STEP_GATE_TOOLS + SIDE_HOOK_MATCHERS if mode == SIDE_MODE else MAIN_HOOK_MATCHERS


def _matcher_timeout(matcher: str, mode: Optional[str]) -> int:
    """A native write waits for its card inside the hook, so a matcher that
    can match one gets the card's budget. A side child's entries keep the
    timeouts they had (its hook denies every write at once)."""
    if mode == SIDE_MODE:
        native = matcher in ("write_to_file", "replace_file_content")
    else:
        native = matcher == ALL_TOOLS_MATCHER or matcher in NATIVE_WRITERS
    return NATIVE_WRITE_TIMEOUT_SECONDS if native else HOOK_TIMEOUT_SECONDS


def _gate_entries(command: str, mode: Optional[str]) -> list:
    return [{"matcher": tool, "hooks": [{"type": "command", "command": command,
                                         "timeout": _matcher_timeout(tool, mode)}]}
            for tool in step_gate_matchers(mode)]

# An agy branch whose unityai server had not started called send_chat_message
# through call_mcp_tool on unityMCP, which raised a Unity approval card for an
# unknown tool (27 Sep 2026). Say which server holds the mail tools, and what
# to tell the user when it is missing instead of blaming a policy.
AGY_UNITYAI_MCP_HINT = (
    "- unityai: Gamachine's own MCP server. Chat mail and chat files live ONLY here:\n"
    "  list_chats, send_chat_message, show_image (show an image file inline in this\n"
    "  chat), and send_file (hand the user any other file up to 30 MB as a\n"
    "  downloadable card). Use team_chats and team_send for the linked teammate,\n"
    "  and team_board, team_claim and team_release for shared edits.\n"
    "  It also carries the file/terminal tools;\n"
    "  for those keep using the unityai CLI below). Call them with call_mcp_tool,\n"
    "  server \"unityai\" — NEVER server \"unityMCP\" (that is the Unity editor, it\n"
    "  has no mail tools). If the unityai server is not available, tell the user\n"
    "  the Gamachine tool server could not connect — never say a policy disabled it.\n"
)

# agy hands its whole environment, Gemini/Google keys included, to every stdio
# MCP server it starts (measured: the child saw both 39-character keys). An
# entry's own env wins over the inherited one (measured: set to "", the child
# saw them empty), so the entries Gamachine writes blank them; neither the
# unityai server nor the Unity MCP bridge reads them. Entries Gamachine does
# not write (meshy, playwright, added by the user or the IDE) keep the leak.
AGY_CHILD_SECRET_BLANKS = {
    "GEMINI_API_KEY": "", "GOOGLE_API_KEY": "", "GOOGLE_APPLICATION_CREDENTIALS": "",
}


def _gate_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".unity_architect_ai", "agy")


def chat_profile_home(workspace: str) -> Optional[str]:
    if os.environ.get("GAMACHINE_AGY_GLOBAL_MCP") == "1":
        return None
    key = hashlib.sha256(os.fsencode(os.path.normcase(os.path.abspath(workspace)))).hexdigest()[:20]
    return os.path.join(_gate_dir(), "profiles", key)


def link_agy_login_files(home: str, gemini_dir: str) -> None:
    """Share only the sign-in files with an isolated agy profile.

    agy tries the OS keyring first and then ~/.gemini/oauth_creds.json. A
    Windows install whose login lives only in that file saw an empty home as
    signed out and opened a Google sign-in tab on every usage probe (Dec 2026);
    one signed in through the keyring did not, so it hid on our machine.
    """
    for relative in ("oauth_creds.json", "google_accounts.json", "installation_id",
                     "antigravity-cli/installation_id"):
        source = os.path.abspath(os.path.join(gemini_dir, relative))
        dest = os.path.join(home, ".gemini", relative)
        if os.path.isfile(source) and not os.path.lexists(dest):
            os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
            if os.name == "posix":
                os.symlink(source, dest)
                continue
            # Windows symlinks need Developer Mode or admin; a hard link does
            # not, and removing the home later drops only the link.
            try:
                os.link(source, dest)
            except OSError:
                shutil.copy2(source, dest)


class AgyStepGateError(RuntimeError):
    """The gate is not verifiably installed, so agy is not started (in any
    mode, see _write_step_gate). The message reaches the user as is, hence
    Turkish; a `code` (with its `params`) lets the UI show its own language."""

    def __init__(self, message: str, *, code: Optional[str] = None, **params):
        super().__init__(message)
        self.code = code
        self.params = params


_GATE_HEAD = ("Onay kapısı kurulamadığı için agy başlatılmadı (kapı olmadan agy kritik "
              "yazma ve komutları da onay sormadan çalıştırırdı).\n")
_GATE_HEAD_AUTO = ("Onay kapısı kurulamadığı için agy başlatılmadı. Otomatik moddasınız, ama "
                   "kapı olmadan başlayan bir agy, konuşma sırasında Güvenli oto moduna "
                   "geçseniz de her yazma ve komutu onay sormadan çalıştırmaya devam ederdi.\n")


def _gate_head(mode: str) -> str:
    return _GATE_HEAD_AUTO if mode == "auto" else _GATE_HEAD


def _gate_hooks_unreadable(path: str, detail, mode: str = BALANCED_MODE) -> str:
    return (_gate_head(mode)
            + f"Sorun: {path} dosyası okunamıyor ya da geçerli bir JSON nesnesi değil ({detail}).\n"
            "Bu dosyada size ait hook'lar olabileceği için Gamachine ona dokunmadı. Dosyayı "
            "düzeltin (en dışta { ... } olan geçerli bir JSON olmalı) ya da içinde sizin "
            "eklediğiniz bir şey yoksa silin; sonra mesajınızı yeniden gönderin.")


def _gate_write_failed(path: str, detail, mode: str = BALANCED_MODE) -> str:
    return (_gate_head(mode)
            + f"Sorun: {path} yazılamadı ({detail}).\n"
            "Dosyanın ve klasörünün yazılabilir olduğundan emin olun (izin, dolu disk, dosyayı "
            "kilitleyen bir program ya da çalışma klasörünün dışına yönlendirilmiş bir klasör "
            "olabilir); sonra mesajınızı yeniden gönderin.")


def _gate_not_verified(path: str, detail, mode: str = BALANCED_MODE) -> str:
    return (_gate_head(mode)
            + f"Sorun: {path} yazıldı ama geri okunduğunda onay kapısı doğrulanamadı ({detail}).\n"
            "Dosyayı aynı anda değiştiren başka bir program olabilir; onu kapatıp mesajınızı "
            "yeniden gönderin.")


def gate_state_path() -> str:
    return os.path.join(_gate_dir(), "step-gate.json")


def gate_mode_name(auto: bool = False, mode: Optional[str] = None) -> str:
    """The state-file mode for a published approval mode, or "side" during a
    read-only side question (tighter than balanced); anything else is
    balanced (fail closed: the strictest approval mode there is)."""
    if mode is not None:
        return mode if mode in ("auto", BALANCED_MODE, SIDE_MODE) else BALANCED_MODE
    return "auto" if auto else BALANCED_MODE


def write_gate_state(auto: bool = False, closed: bool = False, mode: Optional[str] = None,
                     workspace: Optional[str] = None) -> None:
    """Mode and launcher the hook reads on every call ("auto" allows every
    call, "balanced" applies agy_step_gate's rules: reads, the unityai bridge
    and the calls action_risk calls routine pass). `mode` wins over `auto`.
    Written at spawn and on every mode flip, so a flip in either direction
    bites on a running agy's next tool call. `closed` writes CLOSED_MODE,
    which denies every call: a closing session's child never needs a tool
    again (agy_session.close)."""
    if workspace is None:
        # Mode flips have no workspace argument; retain the last spawn's path.
        try:
            with open(gate_state_path(), encoding="utf-8") as f:
                workspace = json.load(f).get("workspace")
        except (OSError, ValueError, AttributeError):
            workspace = None
    elif workspace:
        workspace = os.path.realpath(workspace)
    if closed:
        write_state(gate_state_path(), CLOSED_MODE, "", workspace=workspace)
        return
    launcher = AgyProvider()._launcher_path("unityai")
    write_state(gate_state_path(), gate_mode_name(auto, mode), launcher, workspace=workspace)


def _read_json_config(path: str, default: dict = None) -> Optional[dict]:
    """A config file's top-level object, `default` (or {}) when the file is
    missing or empty, None when it exists but cannot be used.

    None means leave the file alone: these files hold the user's own entries
    (meshy, playwright, trustedWorkspaces), and rewriting an unparseable one
    from scratch deleted them (audit 25 Sep 2026: a stray comma, a cp1254
    byte or a top-level array each lost the user's data).
    """
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return dict(default or {})
    except OSError as e:
        logger.warning("[agy] %s could not be read (%s); left untouched", path, e)
        return None
    try:
        text = raw.decode("utf-8-sig")
        data = json.loads(text) if text.strip() else dict(default or {})
    except ValueError as e:
        logger.warning("[agy] %s is not valid UTF-8 JSON (%s); left untouched", path, e)
        return None
    if not isinstance(data, dict):
        logger.warning("[agy] %s top level is not an object; left untouched", path)
        return None
    return data


def _write_json_config(path: str, data: dict) -> bool:
    """Atomic write (temp file + os.replace), so a crash or a full disk
    mid-write cannot leave half a file. A symlinked config is written through
    to its target, and the target's permission bits are kept."""
    import stat
    import tempfile
    target = os.path.realpath(path)
    directory = os.path.dirname(target)
    tmp = None
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".gamachine-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if os.name != "nt" and os.path.exists(target):
            os.chmod(tmp, stat.S_IMODE(os.stat(target).st_mode))  # mkstemp made it 0600
        os.replace(tmp, target)
        return True
    except OSError as e:
        logger.warning("[agy] %s could not be written (%s)", path, e)
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def _short_path(path: str) -> str:
    """8.3 form of a Windows path, or the path unchanged if there is none.

    agy hands a hook command to the shell with its quotes escaped, so a quoted
    path with a space fails (measured: '\\"C:\\...' not found). A failing hook
    still blocks the tool, but the model then sees a shell error instead of the
    reason, so the path is shortened to lose the space.
    """
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
        return buf.value if 0 < n < len(buf) else path
    except Exception:
        return path


class AgyProvider(BaseCLIProvider):

    @staticmethod
    def _agy_binary() -> str:
        """agy CLI'ını kullanıcının PC'sinde bulur (gömülü değil — dış kurulum).
        PATH'te yoksa yaygın kurulum yollarına bakar, son çare 'agy'."""
        found = shutil.which("agy")
        if found:
            return found
        candidates = [
            os.path.expanduser("~/.local/bin/agy"),
            "/opt/homebrew/bin/agy",
            "/usr/local/bin/agy",
        ]
        if sys.platform == "win32":
            # The official installer uses LOCALAPPDATA on Windows.
            candidates.extend(os.path.join(path, "agy.exe") for path in agy_windows_bin_dirs())
        for cand in candidates:
            if os.path.exists(cand):
                return cand
        return "agy"  # PATH'e güven (subprocess başlatılınca çözülür)

    def _build_cmd(self, prompt: str = "", thinking_level: str = "auto", workspace: str = None) -> list:
        """Build persistent stream argv; user content is sent only through stdin."""
        self._pending_agy_model_slug = self._resolve_agy_model(self.binary_name, thinking_level)
        # Measured on agy 1.2.17 in this stdin chat form: flags select the
        # model and auto-approve while still enforcing the PreToolUse hook.
        # Claude effort is encoded in the slug; --effort is unmeasured.
        cmd = [self._agy_binary(), "--input-format", "stream-json",
               "--output-format", "stream-json", "-p=",
               "--model", self._pending_agy_model_slug,
               "--dangerously-skip-permissions"]
        if workspace:
            cmd += ["--add-dir", workspace]
        if getattr(self, "_resume_uuid", None):
            cmd += ["--conversation", self._resume_uuid]
        return cmd

    async def analyze_code(self, prompt: str, max_tokens: int = 4096,
                           images=None, thinking_level: str = "auto",
                           cwd: Optional[str] = None, interactive: bool = False):
        """One-shot path for callers that have no conversation (project analysis,
        compact summary, security check, validator).

        The persistent session belongs to a conversation; these callers own none,
        so a throwaway session runs exactly one turn and is closed. The generic
        one-shot spawn in cli_base no longer covers agy (removed with the
        stream-json migration, 2026-09-05), which would have left these callers
        with a bare error. Emits the same delta/final/error events the other CLI
        providers' one-shot path emits.
        """
        from providers.agy_session import AgyStreamSession
        workspace = cwd or "."
        session = AgyStreamSession(-(int(time.time() * 1000) & 0x7FFFFFFF), cwd=workspace)
        collected = ""
        from agent_guide import provider_guide
        from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
        session.agent_guide = provider_guide(self, project_open=bool(cwd),
                                             unity_running=unity_mcp_manager.is_running()).strip()
        inner = session.stream(prompt, model=self.binary_name, cwd=workspace,
                               thinking_level=thinking_level)
        try:
            async for ev in inner:
                kind = ev.get("type")
                if kind == "text":
                    piece = ev.get("content", "")
                    collected += piece
                    yield {"type": "delta", "text": piece}
                elif kind == "response":
                    yield {"type": "final", "text": ev.get("content") or collected}
                elif kind == "error":
                    yield {"type": "error", "content": ev.get("message", "")}
                    return
        finally:
            try:
                await inner.aclose()
            finally:
                await session.close()

    @staticmethod
    def _unityai_call_rules(unityai_cli: str, windows: bool = None) -> str:
        """The exact call shapes agy_step_gate allows, per platform.

        agy runs commands in Windows PowerShell 5.1 on Windows (measured). The
        bash heredoc once given here does not parse there; the model then fell
        back to a double-quoted here-string, which expanded $HOME inside the
        file content before unityai saw it (measured: the card showed the
        expanded text). The single-quoted here-string is literal.
        """
        windows = (sys.platform == "win32") if windows is None else windows
        if windows:
            call = f'& "{unityai_cli}"'
            write = (
                "1. CREATE or EDIT a file — pipe the content with a single-quoted\n"
                "   PowerShell here-string (the closing '@ starts its own line). Keep the\n"
                "   first line exactly as shown: without it non-ASCII letters become '?':\n"
                "   run_command:\n"
                f"   {PS_UTF8_PREFIX}\n"
                "   @'\n"
                "   ...full file content here...\n"
                f"   '@ | {call} save-file --path \"<rel/path>\" --content-stdin\n"
                "   Use @' '@ (single quotes) ONLY — @\" \"@ expands $ and corrupts the file.\n")
        else:
            # A path with a space or a non-ASCII letter (a Turkish user folder) is refused bare.
            call = unityai_cli if bare_word(unityai_cli) else f'"{unityai_cli}"'
            write = (
                "1. CREATE or EDIT a file — pipe the content via stdin (handles multiline):\n"
                f"   run_command: {call} save-file --path \"<rel/path>\" --content-stdin <<'UNITYAI_EOF'\n"
                "   ...full file content here...\n"
                "   UNITYAI_EOF\n")
        return (
            write
            + "   FORBIDDEN for writing files: python -c, printf, echo, cat, tee, Set-Content,\n"
            "   Out-File or redirection (>). They bypass approval and are refused.\n"
            f"2. DELETE a file:    run_command: {call} delete-file --path \"<rel/path>\"\n"
            "3. SHELL commands (git, npm, mkdir, rm, mv, etc.), one command per call:\n"
            f"   run_command: {call} bash --command \"<shell command>\"\n")

    def _stream_instructions(self) -> str:
        """Keep the existing tool approval bridge guidance on the stdin path."""
        unityai_cli = self._launcher_path("unityai")
        self._ensure_exec(unityai_cli)
        extra = (
            "- unityai also hosts enabled computer_* and browser_* tools.\n"
            if self._chat_home else
            "- If meshy is available, its calls cost credits. State the cost and get user confirmation first.\n"
        )
        return (
            "AVAILABLE MCP TOOLS — call these DIRECTLY when the task needs them:\n"
            "- unityMCP: Unity editor operations (manage_gameobject, manage_scene,\n"
            "  manage_material, refresh_unity, read_console,\n"
            "  find_gameobjects, etc.). Use directly for Unity queries/actions.\n"
            + extra + AGY_UNITYAI_MCP_HINT +
            "Call Unity editor tools directly through unityMCP.\n"
            "When resuming an unfinished job, check its status with its original task ID before restarting it.\n\n"
            "EFFICIENCY — answer directly, do NOT flail:\n"
            "- Respond to the user's actual request. Do NOT go on filesystem expeditions.\n"
            "- Do NOT call list_dir / grep_search / view_file / invoke_subagent / schedule\n"
            "  unless the task genuinely requires it. No self-scheduling, no timers, no\n"
            "  probing the .system_generated / brain / transcript folders. Just do the task.\n\n"
            "Create a file (or replace its whole content) with write_file, and change one\n"
            "exact, unique snippet with edit_file. On an older agy without those tools:\n"
            "Use write_to_file and replace_file_content to create or edit files.\n"
            "Safe Auto allows routine writes; a critical write shows an approval card\n"
            "and runs only after explicit approval.\n"
            "For an unverified replacement use write_file with the full content.\n"
            "Any other built-in tool that changes or runs something is refused.\n"
            "For deletes and shell commands use run_command calling 'unityai' with its\n"
            "ABSOLUTE PATH; the save-file call below remains a supported fallback:\n"
            f"  {unityai_cli}\n\n"
            "CRITICAL RULES — follow exactly:\n"
            + self._unityai_call_rules(unityai_cli) +
            "4. To READ a file or LIST a directory you MAY use your own view_file / list_dir.\n"
            "5. Run unityai ALONE: nothing before or after it in the same command, no\n"
            "   && ; | or redirection. Values in --path/--command may hold only ASCII\n"
            "   letters, digits, spaces, Turkish letters and - _ . / \\ : , + = @ # ~ * ? [ ] { }.\n"
            "   No quotes inside a value, none of ; $ ` & | < > ^ % ! ( ), and no\n"
            "   typographic quotes or dashes — such a command is refused.\n\n"
            "Every write, delete and shell command MUST go through unityai so the user can\n"
            "approve it in the IDE. SCOPE: Only the current workspace. No unprompted test files.\n\n"
            "REPLY STYLE — match the reply length to the task:\n"
            "- For file WRITE / DELETE / shell actions: reply with ONE short\n"
            "  sentence stating what you did (e.g. 'TestScripts.cs oluşturuldu.'). NEVER\n"
            "  paste the file's full content/code block — the IDE approval card already\n"
            "  shows the code and diff. NEVER explain approval mechanics ('onayınızı\n"
            "  bekliyor', 'onay verdikten sonra', 'komutu çalıştırdım'). Don't repeat.\n"
            "- For QUESTIONS, reading/analysis, or reports (e.g. 'read the GDD and tell me\n"
            "  the rules', 'check MCP access', 'what does X do'): give a COMPLETE, substantive\n"
            "  answer — actually report the findings, rules, values, or console output\n"
            "  you gathered. Do NOT collapse it into a passive one-liner like 'öğrenildi',\n"
            "  'incelendi' or 'test edildi'. Be genuinely informative, not terse.\n"
        )

    @staticmethod
    def _hook_argv(state_path: str) -> list:
        """argv of `backend agy-hook`, dev and frozen (same split as bridge_argv)."""
        if getattr(sys, "frozen", False):
            return [sys.executable, "agy-hook", "--state", state_path]
        main_py = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
        return [sys.executable, main_py, "agy-hook", "--state", state_path]

    @staticmethod
    def _step_gate_command() -> str:
        """Writes the shim that runs `backend agy-hook` and returns the hook
        command. Rewritten on every call, so an edited copy cannot linger.

        A shim because agy re-escapes quotes in a hook command (measured), so
        the backend's own path, which may hold spaces (Program Files), cannot
        be written into hooks.json directly; inside the shim quoting works.
        """
        gate_dir = _gate_dir()
        os.makedirs(gate_dir, exist_ok=True)
        argv = AgyProvider._hook_argv(os.path.join(gate_dir, "step-gate.json"))
        if sys.platform == "win32":
            path = os.path.join(gate_dir, "step-gate.cmd")
            line = " ".join('"%s"' % a.replace("%", "%%") for a in argv)
            body = "@echo off\r\n" + line + "\r\n"
        else:
            import shlex
            path = os.path.join(gate_dir, "step-gate.sh")
            body = "#!/bin/sh\nexec " + " ".join(shlex.quote(a) for a in argv) + "\n"
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(body)
        if sys.platform != "win32":
            os.chmod(path, 0o700)
        command = _short_path(path) if sys.platform == "win32" else path
        if " " in command:
            logger.warning("[agy] step gate path has a space (%s); the hook will fail "
                           "closed and the model sees a shell error, not the reason", command)
        return command

    def _write_step_gate(self, workspace: str, mode: str) -> bool:
        """Installs Gamachine's hook entry in the workspace `.agents/hooks.json`
        in EVERY mode, keeping every other hook the user has there, and writes
        the state file the hook reads on every call. Returns True; anything
        short of a verified gate raises AgyStepGateError, and the caller must
        not spawn.

        Why every mode: agy reads hooks.json only when it starts, and it always
        runs with --dangerously-skip-permissions. A process spawned without the
        entry could never be tightened: a flip to a gated mode during its
        turn, or between this call and the spawn, left that mode with an agy
        whose writes and shell commands ran with no card (verification round,
        26 Sep 2026). With the entry installed, the mode lives only in the state file:
        agy_session rewrites it on every flip, and the flip bites on the next
        tool call.

        Why auto mode refuses too: spawning ungated in auto would be safe only
        if a later flip to balanced could still reach that process, and nothing
        can (it has no hook to consult; killing it on the flip races its next
        tool call). The cost is that a broken hooks.json blocks agy in auto as
        well; the message says how to fix it.

        The hook's state file is written first: a hook that cannot read it
        denies. A malformed hooks.json is refused, not backed up and rewritten:
        agy's own parser may accept what json.load rejects (unmeasured), so the
        user's hooks could be live, and replacing the file would switch them
        off even with a backup kept.
        """
        from .workspace_config import ensure_gitignored, guvenli_config_yaz
        path = os.path.join(os.path.realpath(workspace), *STEP_GATE_HOOKS_FILE.split("/"))
        state_path = gate_state_path()
        try:
            write_gate_state(mode=mode, workspace=workspace)
        except OSError as e:
            # A stale "auto" state file would make an installed hook allow everything.
            logger.error("[agy] gate state not written (%s)", e)
            raise AgyStepGateError(_gate_write_failed(state_path, e, mode)) from e
        existed = os.path.exists(path)
        hooks = {}
        if existed:
            try:
                with open(path, encoding="utf-8-sig") as f:
                    hooks = json.load(f)
                if not isinstance(hooks, dict):
                    raise ValueError("top level is not an object")
            except (OSError, ValueError) as e:
                logger.error("[agy] %s is unreadable (%s); left untouched", path, e)
                raise AgyStepGateError(_gate_hooks_unreadable(path, e, mode)) from e
        try:
            command = self._step_gate_command()
        except OSError as e:
            raise AgyStepGateError(_gate_write_failed(_gate_dir(), e, mode)) from e
        hooks[STEP_GATE_KEY] = {"PreToolUse": _gate_entries(command, mode)}
        if not guvenli_config_yaz(workspace, STEP_GATE_HOOKS_FILE, json.dumps(hooks, indent=2)):
            logger.error("[agy] %s could not be written; gate not installed", path)
            raise AgyStepGateError(_gate_write_failed(path, "güvenli yazma reddedildi", mode))
        if not existed:
            # Only a file we created: it holds an absolute path of this machine.
            ensure_gitignored(workspace, [STEP_GATE_HOOKS_FILE])
        problem = self._step_gate_problem(path, state_path, command, mode)
        if problem:
            logger.error("[agy] gate not verified: %s", problem)
            raise AgyStepGateError(_gate_not_verified(path, problem, mode))
        return True

    def _step_gate_problem(self, path: str, state_path: str, command: str,
                           mode: str = BALANCED_MODE) -> Optional[str]:
        """What agy and the hook will read, re-read from disk; None when it is our gate."""
        want_mode = gate_mode_name(mode=mode)
        try:
            with open(state_path, encoding="utf-8") as f:
                state = json.load(f)
            if state.get("mode") != want_mode or state.get("launcher") != self._launcher_path("unityai"):
                return f"{state_path} beklenen modu ({want_mode}) göstermiyor"
            with open(path, encoding="utf-8-sig") as f:
                entries = json.load(f)[STEP_GATE_KEY]["PreToolUse"]
            if entries != _gate_entries(command, mode):
                return f"{path} içindeki {STEP_GATE_KEY} kaydı beklenenden farklı"
            if not os.path.isfile(command):
                return f"{command} bulunamadı"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            return f"{type(e).__name__}: {e}"
        return None

    _chat_home: Optional[str] = None

    def configure_chat_home(self, workspace: str) -> Optional[str]:
        """Keep agy's conversation store stable across restarts, separate from user MCPs.

        Each workspace needs its own config: a child can read it after the next
        workspace's spawn lock has already been released.
        """
        self._chat_home = chat_profile_home(workspace)
        return self._chat_home

    def chat_env(self, env: dict) -> dict:
        if self._chat_home:
            import local_token_file
            env.pop("GEMINI_CONFIG_DIR", None)
            env.update(HOME=self._chat_home, USERPROFILE=self._chat_home,
                       GAMACHINE_TOKEN_DIR=os.path.dirname(local_token_file.token_path()))
        return env

    def _gemini_path(self, relative: str) -> str:
        return os.path.join(self._chat_home or os.path.expanduser("~"), ".gemini", relative)

    def _register_agy_workspace(self, workspace: str = ""):
        """Register workspace trust and retain the existing disabled tools."""
        for path, default in (
            ("antigravity-cli/settings.json", {"colorScheme": "dark", "trustedWorkspaces": []}),
            ("settings.json", {}),
        ):
            settings_path = self._gemini_path(path)
            settings = _read_json_config(settings_path, default)
            if settings is None:
                continue
            trusted = settings.get("trustedWorkspaces", [])
            if workspace and not isinstance(trusted, list):
                logger.warning("[agy] %s trustedWorkspaces is not a list; left untouched", settings_path)
                continue
            settings["disabledTools"] = self._AGY_DISABLED_TOOLS
            if workspace:
                if workspace not in trusted:
                    trusted.append(workspace)
                settings["trustedWorkspaces"] = trusted
            _write_json_config(settings_path, settings)

        logger.info(f"[CLIProvider] agy trusted → {workspace}")

    def _write_cli_env(self, launcher: str, workspace: str, backend_url: str):
        """Writes ~/.unity_architect_ai/.unityai_cli.env, which the 'unityai' wrapper reads.

        Not beside the launcher: in the packaged macOS app that folder is inside
        the signed bundle, and a new file there breaks `codesign --verify`.
        `launcher` is kept for the callers' signature."""
        env_dir = os.path.join(self._chat_home or os.path.expanduser("~"), ".unity_architect_ai")
        env_path = os.path.join(env_dir, ".unityai_cli.env")
        lines = [f"UNITYAI_URL={backend_url}"]
        if "\n" in workspace or "\r" in workspace:
            # A line break would start a second assignment; the wrapper falls back to its cwd.
            logger.warning("[CLIProvider] workspace contains a line break; WORKSPACE not written to the CLI env")
        else:
            lines.append(f"WORKSPACE={workspace}")
        # LOCAL_APP_TOKEN bu env dosyasına yazılmıyor; 0600 dosyadan okunuyor.
        try:
            os.makedirs(env_dir, exist_ok=True)
            with open(env_path, "w") as f:
                f.write("\n".join(lines) + "\n")
            logger.info(f"[CLIProvider] unityai CLI env yazıldı: {env_path}")
        except Exception as e:
            logger.warning(f"[CLIProvider] unityai CLI env yazılamadı: {e}")

    def _register_mcp(self, launcher: str, workspace: str, backend_url: str):
        """Updates agy's config files.

        agy --print mode DOES start the MCP servers of its config: measured
        14 Jul 2026 (agy 1.1.2, see the migrated-path note below) and again on
        27 Sep 2026 (agy 1.2.11: the global servers started even for a custom
        agent with `tools: []`; vault note
        Teknik/Arastirmalar/Gamachine_Baslik_Modelleri_2026-09-27). The older
        claim here, that --print loads no MCP server, is superseded. The
        unityai CLI path (cli_base mcp_hint, .unityai_cli.env) and
        disabledTools (agy's real write tools off) stay in place as well.
        """
        # Bu env sözlüğü ~/.gemini/settings.json'a yazılıyor — token oraya
        # girmiyor: dosya paylaşımlı (Jarvan da aynı dosyayı kullanıyor) ve
        # sırrın config'e yayılması denetimin C grubu bulgusuydu.
        # GAMACHINE_SCRIPT_MAX_S: agy cancels every MCP call at 180 s, so run_script stops at 150 s.
        import script_tool
        env = {"UNITYAI_URL": backend_url, "WORKSPACE": workspace,
               script_tool.SCRIPT_MAX_ENV: str(script_tool.AGY_SCRIPT_MAX_S), **AGY_CHILD_SECRET_BLANKS}

        # 0. unityai CLI env dosyası — agy run_command env'i propagate etmese bile
        #    CLI doğru backend'e/token'a/workspace'e bağlanmayı garanti eder.
        self._write_cli_env(launcher, workspace, backend_url)
        unityai_entry = {
            "command": launcher, "args": ["--workspace", workspace],
            "env": env, "trust": True,
        }

        # Each file is read with _read_json_config: one that exists but cannot
        # be parsed is skipped and left as it is, never rebuilt from scratch.
        from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager
        # K3: `serverUrl` + `headers` (düz metin `X-API-Key`) yerine stdio
        # köprüsü. Bu dosya `~/.gemini`'de duruyor ve başka bir asistanla
        # PAYLAŞILIYOR (bkz. [[jarvan-asistan]]) — yani sırrın buraya
        # yazılması, ürünün kendi izole etmediği bir yüzeye sır koymaktı.
        # Köprü sırrı token dosyasından kendi okuyor.
        #
        # Şekil `unityai_entry` ile AYNI (`command`/`args`/`env`/`trust`) ve o
        # kayıt bu dosyada çalışıyor. Aynı biçim opencode ve copilot'ta canlı
        # doğrulandı (1 Ağu 2026). None → kayıt silinir.
        unity_mcp_url = unity_mcp_manager.mcp_url(host="127.0.0.1")
        ours = {"unityai": dict(unityai_entry)}
        if unity_mcp_url:
            from .codex_unitymcp_bridge import bridge_argv
            _argv = bridge_argv()
            ours["unityMCP"] = {
                "command": _argv[0], "args": _argv[1:],
                "env": {"UNITY_MCP_URL": unity_mcp_url, **AGY_CHILD_SECRET_BLANKS},
                "trust": True,
            }
        # Computer use and the agent browser: no chat id here, the files are
        # shared by every chat; it reaches the servers through agy's spawn env.
        from computer_use import registration as computer_registration
        from browser_use import registration as browser_registration
        from connectors import registration as connectors_registration
        switched = (("gamachineComputer", computer_registration), ("gamachineBrowser", browser_registration),
                    (connectors_registration.SERVER_NAME, connectors_registration))
        for name, registration in switched:
            entry = registration.stdio_entry()
            if entry is not None:
                ours[name] = {**entry, "env": {**entry["env"], **AGY_CHILD_SECRET_BLANKS}, "trust": True}
        if self._chat_home:
            self._write_chat_mcp(ours)
            return
        optional = ("unityMCP", *(name for name, _ in switched))

        def servers_of(cfg: Optional[dict], path: str) -> Optional[dict]:
            if cfg is None:
                return None
            servers = cfg.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                logger.warning("[agy] %s mcpServers is not an object; left untouched", path)
                return None
            return servers

        # 1. ~/.gemini/antigravity-cli/mcp_config.json
        config_path = os.path.expanduser("~/.gemini/antigravity-cli/mcp_config.json")
        config = _read_json_config(config_path)
        config_servers = servers_of(config, config_path)
        if config_servers is not None:
            config_servers.pop("antigravity", None)
            config_servers.update(ours)
            for name in optional:
                if name not in ours:
                    config_servers.pop(name, None)
            # disabledTools mcp_config.json'da OLMAMALI — agy geçersiz key görünce tüm dosyayı
            # yoksayarak MCP server'ları başlatmaz. disabledTools sadece settings.json'da olmalı.
            config.pop("disabledTools", None)
            if _write_json_config(config_path, config):
                logger.info(f"[CLIProvider] agy mcp_config.json güncellendi: {backend_url} → {workspace}")

        # 1b. GÖÇ SONRASI yol: ~/.gemini/config/mcp_config.json
        # KRİTİK (2026-07-14 canlı doğrulandı, agy 1.1.2): agy artık MCP server'larını
        # BU göç-sonrası yoldan okuyor (~/.gemini/config/.migrated marker'ı mevcut; CLI
        # issue #60). Eski antigravity-cli/mcp_config.json ARTIK OKUNMUYOR → sadece oraya
        # yazınca agy hiçbir MCP tool'u görmüyordu (yalnız built-in default_api:*). Aynı
        # config'i buraya da yazınca --print modunda unityMCP + meshy + unityai tool'ları
        # görünüyor (canlı: meshy_check_balance çağrısı PASS). Migrated dosyada zaten olan
        # (IDE'nin eklediği meshy/playwright gibi) server'ları koru; taze unityai/unityMCP öncelikli.
        migrated_path = os.path.expanduser("~/.gemini/config/mcp_config.json")
        migrated_cfg = _read_json_config(migrated_path)
        merged_servers = servers_of(migrated_cfg, migrated_path)
        if merged_servers is not None:
            # Legacy entries only fill gaps: the migrated file is what agy reads,
            # so a user entry there is current and its legacy copy may be stale.
            # Our own entries always win.
            for name, entry in (config_servers or {}).items():
                merged_servers.setdefault(name, entry)
            merged_servers.update(ours)
            merged_servers.pop("antigravity", None)
            for name in optional:
                if name not in ours:
                    # The merge above only adds; without this an old entry (e.g.
                    # the pre-K3 keyless http one) survives here while the server
                    # is off, and agy tries it on every start.
                    merged_servers.pop(name, None)
            migrated_cfg.pop("disabledTools", None)  # geçersiz key → agy tüm dosyayı yoksayar
            if _write_json_config(migrated_path, migrated_cfg):
                logger.info(f"[CLIProvider] agy MIGRATED mcp_config.json yazıldı ({len(merged_servers)} server): {migrated_path}")

        # 2. ~/.gemini/antigravity-cli/settings.json, 3. global ~/.gemini/settings.json.
        # No unityMCP here, and an old one is removed. agy does not read
        # mcpServers from settings.json at all (measured 25 Sep 2026, agy
        # 1.2.8: a server declared only here was never started), and the old
        # keyless entry only answered 401. Adding the X-API-Key header would
        # work for agy's own http client (measured), but would put the secret
        # back into a ~/.gemini file shared with another assistant (K3). The
        # stdio bridge in mcp_config.json above is the one working entry.
        for path, default in (
            ("~/.gemini/antigravity-cli/settings.json", {"colorScheme": "dark", "trustedWorkspaces": []}),
            ("~/.gemini/settings.json", {}),
        ):
            settings_path = os.path.expanduser(path)
            settings = _read_json_config(settings_path, default)
            servers = servers_of(settings, settings_path)
            if servers is None:
                continue
            servers.pop("antigravity", None)
            servers["unityai"] = dict(unityai_entry)
            servers.pop("unityMCP", None)
            settings["disabledTools"] = self._AGY_DISABLED_TOOLS
            if _write_json_config(settings_path, settings):
                logger.info(f"[CLIProvider] agy {settings_path} güncellendi: {backend_url} → {workspace}")

    def _write_chat_mcp(self, servers: dict) -> None:
        from unity_ai_mcp.chat_tools import pack_desktop
        pack_desktop(servers)
        # Only agy itself needs a private home. The original home locates the
        # Unity bridge token and driver state, neither belongs in the profile.
        home = os.path.expanduser("~")
        for entry in servers.values():
            entry["env"].update(HOME=home, USERPROFILE=home)
        link_agy_login_files(self._chat_home, os.path.join(home, ".gemini"))
        for directory in ("antigravity-cli", "config"):
            path = self._gemini_path(os.path.join(directory, "mcp_config.json"))
            if not _write_json_config(path, {"mcpServers": servers}):
                raise RuntimeError("Cannot install agy's isolated MCP configuration")
