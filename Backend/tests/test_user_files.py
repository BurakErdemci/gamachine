"""Tests for user-attached non-image files: schema validation, path security,
materialization & cleanup, CLI prompt suffixes, API inline vs binary note, and route wiring.
"""
import asyncio
import base64
import os
import sys
import tempfile
import types as py_types
import unittest
from pathlib import Path
from unittest import mock

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

import action_risk
import agentic.agent_runner as ar
from agentic.agent_runner import AgentRunner
from agentic.turn_runner import TurnInput
from providers._attachments import (
    API_TEXT_FILE_MAX_BYTES,
    MAX_USER_FILE_BYTES,
    build_api_file_blocks,
    cleanup_dir,
    format_cli_files_suffix,
    materialize_files,
    materialize_images,
    sanitize_filename,
)
from schemas import ChatRequest
from tests.test_turn_runner import _frames, _idle, _open, _Runner, db, router


def _b64_uri(raw: bytes, mime: str = "text/plain") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


# ── 1. Schema validation ─────────────────────────────────────────────────────


def test_chat_request_files_default_none():
    req = ChatRequest(conversation_id=1, message="hi", user_id=1)
    assert req.files is None


def test_chat_request_files_accepts_path_and_data():
    req = ChatRequest(
        conversation_id=1,
        message="hi",
        user_id=1,
        files=[
            {"name": "notes.txt", "path": "C:/work/notes.txt"},
            {"name": "log.txt", "data": _b64_uri(b"hello world")},
        ],
    )
    assert len(req.files) == 2
    assert req.files[0]["path"] == "C:/work/notes.txt"


def test_chat_request_files_max_length_10():
    ok = [{"name": f"f{i}.txt", "data": _b64_uri(b"x")} for i in range(10)]
    req = ChatRequest(conversation_id=1, message="hi", user_id=1, files=ok)
    assert len(req.files) == 10

    too_many = [{"name": f"f{i}.txt", "data": _b64_uri(b"x")} for i in range(11)]
    with pytest.raises(ValidationError):
        ChatRequest(conversation_id=1, message="hi", user_id=1, files=too_many)


@pytest.mark.parametrize(
    "bad_item",
    [
        {"path": "C:/a.txt"},  # missing name
        {"name": "", "path": "C:/a.txt"},  # empty name
        {"name": 123, "path": "C:/a.txt"},  # non-str name
        {"name": "a.txt"},  # neither path nor data
        {"name": "a.txt", "path": "C:/a.txt", "data": _b64_uri(b"x")},  # both
        {"name": "a.txt", "data": 123},  # non-string data
    ],
)
def test_chat_request_files_rejects_malformed_items(bad_item):
    with pytest.raises(ValidationError):
        ChatRequest(conversation_id=1, message="hi", user_id=1, files=[bad_item])


def test_staging_refuses_oversize_data_uri(tmp_path):
    oversize_raw = b"a" * (MAX_USER_FILE_BYTES + 1)
    req = ChatRequest(conversation_id=1, message="hi", user_id=1,
                      files=[{"name": "big.bin", "data": _b64_uri(oversize_raw, "application/octet-stream")}])
    entries, directory, errors = materialize_files(req.files, str(tmp_path), "oversize")
    assert not entries and directory is None
    assert errors[0]["code"] == "user_file_refused"


def test_turn_input_carries_files():
    ti = TurnInput(conversation_id=7, files=[{"name": "a.txt", "data": _b64_uri(b"hi")}])
    assert ti.files == [{"name": "a.txt", "data": _b64_uri(b"hi")}]


# ── 2. Path refusals & materialization + cleanup ─────────────────────────────


def test_materialize_files_writes_data_and_copies_path_into_shared_dir(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    src = tmp_path / "external.txt"
    src.write_text("from disk", encoding="utf-8")

    # Tiny valid 1x1 PNG data-URI for materialize_images
    png_1x1 = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    img_paths, att_dir = materialize_images(
        [_b64_uri(png_1x1, "image/png")], str(ws), "test_conv1"
    )
    assert att_dir is not None and len(img_paths) == 1

    entries, returned_dir, errors = materialize_files(
        [
            {"name": "../../weird:file?.txt", "data": _b64_uri(b"from data")},
            {"name": "external.txt", "path": str(src)},
            {"name": "external.txt", "data": _b64_uri(b"duplicate name")},
        ],
        str(ws),
        "test_conv1",
        turn_dir=att_dir,
    )
    assert errors == []
    assert returned_dir == att_dir
    assert len(entries) == 3
    assert os.path.dirname(entries[0].path) == os.path.abspath(att_dir)
    assert os.path.basename(entries[0].path) == sanitize_filename("../../weird:file?.txt")
    assert os.path.basename(entries[1].path) == "external.txt"
    assert os.path.basename(entries[2].path) == "external_1.txt"
    assert open(entries[1].path, "rb").read() == b"from disk"
    assert open(entries[2].path, "rb").read() == b"duplicate name"

    cleanup_dir(returned_dir)
    assert not os.path.exists(returned_dir)


@pytest.mark.parametrize("workspace", [None, "", "missing-workspace"])
@pytest.mark.parametrize("kind", ["file", "image"])
def test_attachments_use_os_temp_without_a_workspace(tmp_path, monkeypatch, workspace, kind):
    os_temp = tmp_path / "os-temp"
    os_temp.mkdir()
    backend_cwd = tmp_path / "backend-cwd"
    backend_cwd.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(os_temp))
    monkeypatch.chdir(backend_cwd)
    if workspace:
        workspace = str(tmp_path / workspace)
    if kind == "image":
        paths, directory = materialize_images([_b64_uri(b"image", "image/png")], workspace, "test")
    else:
        entries, directory, errors = materialize_files(
            [{"name": "note.txt", "data": _b64_uri(b"note")}], workspace, "test",
        )
        assert not errors
        paths = [entry.path for entry in entries]
    try:
        assert directory
        assert Path(directory).parent == os_temp
        assert len(paths) == 1
        assert Path(paths[0]).parent == Path(directory)
        assert not (backend_cwd / ".gamachine_tmp").exists()
    finally:
        cleanup_dir(directory)
    assert not list(os_temp.iterdir())


@pytest.mark.parametrize("relative_path", [".gamachine_tmp", ".gamachine_tmp/attachments"])
def test_attachments_bypass_linked_workspace_staging(tmp_path, monkeypatch, relative_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    os_temp = tmp_path / "os-temp"
    os_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(os_temp))
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / relative_path
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)

    directory = None
    try:
        entries, directory, errors = materialize_files(
            [{"name": "note.txt", "data": _b64_uri(b"note")}], str(workspace), "test",
        )
        assert not errors
        assert directory
        assert Path(directory).resolve().parent == os_temp.resolve()
        assert len(entries) == 1
        assert Path(entries[0].path).read_bytes() == b"note"
        assert not list(outside.iterdir())
    finally:
        cleanup_dir(directory)
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
    assert not list(os_temp.iterdir())


def test_materialize_files_refuses_unc_relative_missing_dir_secret_and_oversize(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    subdir = tmp_path / "adir"
    subdir.mkdir()

    # Oversize sparse file (> 30 MB)
    big_file = tmp_path / "huge.bin"
    with open(big_file, "wb") as f:
        f.truncate(MAX_USER_FILE_BYTES + 1)

    # Secret target path (fake DB_PATH inside tmp_path so we never touch user home)
    secret_db = tmp_path / "unity_master_v3.db"
    secret_db.write_bytes(b"secret")
    monkeypatch.setenv("DB_PATH", str(secret_db))
    assert action_risk.gamachine_secret_target(str(secret_db), str(ws)) is not None

    items = [
        {"name": "unc1.txt", "path": r"\\fileserver\share\unc1.txt"},
        {"name": "unc2.txt", "path": "//fileserver/share/unc2.txt"},
        {"name": "rel.txt", "path": "relative/path.txt"},
        {"name": "dir", "path": str(subdir)},
        {"name": "missing.txt", "path": str(tmp_path / "nope.txt")},
        {"name": "secret.db", "path": str(secret_db)},
        {"name": "huge.bin", "path": str(big_file)},
    ]
    entries, att_dir, errors = materialize_files(items, str(ws), "refuse", language="en")
    assert entries == []
    assert att_dir is None
    assert len(errors) == len(items)
    for err in errors:
        assert err["code"] == "user_file_refused"
        assert err["message"]


@pytest.mark.skipif(os.name != "nt", reason="Mapped network drive letters are Windows-only")
def test_materialize_files_refuses_mapped_network_drive(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr("providers._attachments._get_drive_type", lambda _root: 4)  # DRIVE_REMOTE
    entries, att_dir, errors = materialize_files(
        [{"name": "net.txt", "path": r"Z:\folder\net.txt"}],
        str(ws),
        "mapped",
        language="en",
    )
    assert entries == []
    assert att_dir is None
    assert len(errors) == 1
    assert "mapped" in errors[0]["message"].lower()


def test_agent_runner_emits_clear_error_for_refused_file_without_crashing(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    r = AgentRunner(
        provider_type="google",
        api_key="k",
        model_name="gemini-2.5-flash",
        workspace_path=str(ws),
        language="en",
        files=[{"name": "unc.txt", "path": r"\\server\share\unc.txt"}],
    )

    async def collect():
        return [e async for e in r.run("")]

    events = asyncio.run(collect())
    assert any(e.type == "warning" and e.data.get("code") == "user_file_refused" for e in events)
    assert events[-1].type == "error"
    assert events[-1].data.get("code") == "user_file_refused"
    assert events[-1].data.get("message")


# ── 3. CLI provider prompt suffixes & cleanup ────────────────────────────────


def test_cli_suffix_contains_heading_name_size_and_path(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    entries, att_dir, errors = materialize_files(
        [{"name": "design.md", "data": _b64_uri(b"# Design\n")}],
        str(ws),
        "sfx",
    )
    try:
        assert not errors
        suffix = format_cli_files_suffix(entries)
        assert "[EKLİ DOSYALAR]" in suffix
        assert "design.md" in suffix
        assert "9 B" in suffix
        assert entries[0].path in suffix
    finally:
        cleanup_dir(att_dir)


def test_claude_codex_agy_and_oneshot_cli_receive_files_and_cleanup(tmp_path, monkeypatch):
    from providers.codex_provider import CodexProvider
    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

    profile = Path.home()
    assert profile.is_relative_to(tmp_path)
    assert Path(os.environ["HOME"]) == Path(os.environ["USERPROFILE"]) == profile
    assert Path(os.environ["CODEX_HOME"]) == profile / ".codex"
    assert Path(os.environ["CLAUDE_CONFIG_DIR"]) == profile / ".claude"
    assert Path(os.environ["GEMINI_CONFIG_DIR"]) == profile / ".gemini"

    spawn = mock.Mock(side_effect=OSError("this test must not start subprocesses"))
    monkeypatch.setattr("subprocess.Popen", spawn)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(unity_mcp_manager, "mcp_url", lambda: None)
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(CodexProvider, "_write_mcp_config", lambda *_: None)
    ws = tmp_path / "ws"
    ws.mkdir()
    files = [{"name": "spec.txt", "data": _b64_uri(b"hello spec")}]

    # --- Claude ---
    captured_claude = []

    class FakeClaudeSession:
        session_id = "s1"
        cwd = str(ws)
        auto_approve = True

        async def stream(self, message):
            captured_claude.append(message)
            # Materialized file exists while streaming
            assert os.path.isdir(os.path.join(str(ws), ".gamachine_tmp", "attachments"))
            yield {"type": "text", "content": "ok"}
            yield {"type": "done", "stop_reason": "complete"}

    with mock.patch("providers.claude_sdk_session.get_session", return_value=FakeClaudeSession()), \
         mock.patch("providers.claude_sdk_session.peek_session", return_value=None), \
         mock.patch("providers.claude_sdk_session.take_reset_notice", return_value=""), \
         mock.patch("subprocess.run"):
        r = AgentRunner("subscription", "", "claude-sonnet-4-6", str(ws), conversation_id=101, files=files)
        evs = asyncio.run(_collect_gen(r._run_claude_session("check this")))
    assert "[EKLİ DOSYALAR]" in captured_claude[0]
    assert "spec.txt" in captured_claude[0]
    assert "10 B" in captured_claude[0]
    assert any(e.type == "done" for e in evs)
    assert os.listdir(os.path.join(str(ws), ".gamachine_tmp", "attachments")) == []

    # --- Codex ---
    captured_codex = []

    class FakeCodexSession:
        thread_id = "t1"
        is_live = True
        _ctx_injected = True
        auto_approve = True

        async def stream(self, message, image_paths=None):
            captured_codex.append(message)
            yield {"type": "text", "content": "ok"}
            yield {"type": "done", "stop_reason": "complete"}

    with mock.patch("providers.codex_session.get_session", return_value=FakeCodexSession()):
        r = AgentRunner("subscription", "", "gpt-5-codex", str(ws), conversation_id=102, files=files)
        evs = asyncio.run(_collect_gen(r._run_codex_session("check this")))
    assert "[EKLİ DOSYALAR]" in captured_codex[0]
    assert "spec.txt" in captured_codex[0]
    assert os.listdir(os.path.join(str(ws), ".gamachine_tmp", "attachments")) == []

    # --- agy ---
    captured_agy = []

    class FakeAgySession:
        session_id = "a1"
        cwd = str(ws)
        auto_approve = True
        turn_notes = ()
        agent_guide = ""

        async def stream(self, message, **_kw):
            captured_agy.append(message)
            yield {"type": "text", "content": "ok"}
            yield {"type": "done", "stop_reason": "complete"}

    with mock.patch("providers.agy_session.get_session", return_value=FakeAgySession()):
        r = AgentRunner("subscription", "", "gemini-3-pro-agy", str(ws), conversation_id=103, files=files)
        evs = asyncio.run(_collect_gen(r._run_agy_session("check this")))
    assert "[EKLİ DOSYALAR]" in captured_agy[0]
    assert "spec.txt" in captured_agy[0]
    assert os.listdir(os.path.join(str(ws), ".gamachine_tmp", "attachments")) == []

    # --- generic CLI (oneshot_cli: cursor / opencode) ---
    captured_cli = []

    class FakeCliProvider:
        async def analyze_code(self, prompt, **_kw):
            captured_cli.append(prompt)
            yield {"type": "delta", "text": "ok"}
            yield {"type": "final", "text": "ok"}

    class FakeOneshotSess:
        session_id = None
        ctx_injected = False
        auto_approve = True
        active_provider = None
        context_reading = None
        context_reading_at = 0.0

    with mock.patch("ai_providers.AIProviderManager.get_provider", return_value=FakeCliProvider()), \
         mock.patch("providers.oneshot_cli.get_session", return_value=FakeOneshotSess()):
        r = AgentRunner("subscription", "", "opencode-glm-5", str(ws), conversation_id=104, files=files)
        evs = asyncio.run(_collect_gen(r._run_oneshot_cli_session("check this", "opencode")))
    assert "[EKLİ DOSYALAR]" in captured_cli[0]
    assert "spec.txt" in captured_cli[0]
    assert os.listdir(os.path.join(str(ws), ".gamachine_tmp", "attachments")) == []
    assert not spawn.called


@pytest.mark.parametrize("relative_path", [
    ".codex/config.toml",
    ".claude.json",
    ".gemini/settings.json",
    ".gemini/antigravity-cli/mcp_config.json",
    ".gemini/config/mcp_config.json",
])
def test_provider_config_guard_detects_content_changes_with_same_mtime(
    tmp_path, guard_provider_config_contents, relative_path,
):
    config = tmp_path / relative_path
    config.parent.mkdir(parents=True, exist_ok=True)
    content = (b'[mcp_servers.unityai]\ncommand = "old"\n' if config.suffix == ".toml"
               else b'{"mcpServers": {"unityai": {"command": "old"}}}')
    config.write_bytes(content)
    original = config.stat()
    with pytest.raises(AssertionError) as error, guard_provider_config_contents(tmp_path):
        config.write_bytes(content.replace(b'old', b'new'))
        os.utime(config, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert relative_path in str(error.value)


def test_provider_config_guard_ignores_unrelated_claude_keys(tmp_path, guard_provider_config_contents):
    config = tmp_path / ".claude.json"
    config.write_text('{"numStartups": 1, "mcpServers": {"unityai": {"command": "test", "args": []}}}',
                      encoding="utf-8")
    original = config.stat()
    with guard_provider_config_contents(tmp_path):
        config.write_text('{"mcpServers": {"unityai": {"args": [], "command": "test"}}, "numStartups": 2}',
                          encoding="utf-8")
        os.utime(config, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))


@pytest.mark.parametrize(("relative_path", "contents"), [
    (".codex/config.toml", 'model = "old"\n[mcp_servers.unityai]\ncommand = "test"\n'),
    (".gemini/settings.json", '{"ui":{"theme":"old"},"mcpServers":{"unityai":{"command":"test"}}}'),
    (".gemini/antigravity-cli/settings.json", '{"colorScheme":"old","mcpServers":{"unityai":{"command":"test"}}}'),
    (".gemini/antigravity-cli/mcp_config.json", '{"colorScheme":"old","mcpServers":{"unityai":{"command":"test"}}}'),
    (".gemini/config/mcp_config.json", '{"colorScheme":"old","mcpServers":{"unityai":{"command":"test"}}}'),
])
def test_provider_config_guard_ignores_unrelated_settings(
    tmp_path, guard_provider_config_contents, relative_path, contents,
):
    config = tmp_path / relative_path
    config.parent.mkdir(parents=True)
    config.write_text(contents, encoding="utf-8")
    with guard_provider_config_contents(tmp_path):
        config.write_text(contents.replace('"old"', '"new"'), encoding="utf-8")


def test_provider_config_guard_detects_agy_settings_mcp_change(tmp_path, guard_provider_config_contents):
    relative_path = ".gemini/antigravity-cli/settings.json"
    config = tmp_path / relative_path
    config.parent.mkdir(parents=True)
    config.write_text('{"mcpServers":{"unityai":{"command":"old"}}}', encoding="utf-8")
    with pytest.raises(AssertionError, match=relative_path), guard_provider_config_contents(tmp_path):
        config.write_text('{"mcpServers":{"unityai":{"command":"new"}}}', encoding="utf-8")


def test_provider_config_guard_ignores_gemini_conversation_wal(tmp_path, guard_provider_config_contents):
    wal = tmp_path / ".gemini" / "antigravity-cli" / "conversations" / "session.db-wal"
    wal.parent.mkdir(parents=True)
    with guard_provider_config_contents(tmp_path):
        wal.write_bytes(b"active session data")


def test_provider_config_guard_ignores_timestamp_only_changes(tmp_path, guard_provider_config_contents):
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_bytes(b'[mcp_servers.unityai]\ncommand = "test"\n')
    original = config.stat()
    with guard_provider_config_contents(tmp_path):
        os.utime(config, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))


# ── 4. API providers: UTF-8 <= 200 KB inline vs binary/oversize note ─────────


def test_api_file_blocks_inline_text_and_note_binary_or_large(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    big_text = b"x" * (API_TEXT_FILE_MAX_BYTES + 1)
    entries, att_dir, errors = materialize_files(
        [
            {"name": "hello.cs", "data": _b64_uri("using UnityEngine;\n// türkçe".encode("utf-8"))},
            {"name": "sprite.bin", "data": _b64_uri(b"\x89PNG\x00\xff\xfe", "application/octet-stream")},
            {"name": "big.txt", "data": _b64_uri(big_text)},
        ],
        str(ws),
        "api",
    )
    try:
        assert not errors
        blocks = build_api_file_blocks(entries)
        assert len(blocks) == 3
        assert "hello.cs" in blocks[0]
        assert "using UnityEngine;" in blocks[0]
        assert "sprite.bin" in blocks[1]
        assert "\n" not in blocks[1]
        assert "binary" in blocks[1].lower() or "ikili" in blocks[1].lower()
        assert "big.txt" in blocks[2]
        assert "\n" not in blocks[2]
    finally:
        cleanup_dir(att_dir)


def test_api_adapters_receive_file_blocks_and_cleanup(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    files = [
        {"name": "readme.txt", "data": _b64_uri(b"project readme content")},
        {"name": "data.bin", "data": _b64_uri(b"\x00\x01\x02\xff", "application/octet-stream")},
    ]

    from providers import model_catalog

    for provider_type, model_name, adapter_cls in (
        ("google", "gemini-2.5-flash", ar._GeminiAdapter),
        ("anthropic", "claude-sonnet-4-6", ar._AnthropicAdapter),
        ("openai", "gpt-4o", ar._OpenAIAdapter),
        ("openai", "gpt-6", ar._OpenAIResponsesAdapter),
    ):
        runner = AgentRunner(provider_type, "test-key", model_name, str(ws), conversation_id=201, files=files)
        adapter = adapter_cls()
        recorded_parts = []

        orig_prepare = adapter.prepare

        def wrapped_prepare(r, system, msg, imgs, _orig=orig_prepare, _ad=adapter, _rec=recorded_parts):
            _orig(r, system, msg, imgs)
            if hasattr(_ad, "contents"):
                _rec.append([getattr(p, "text", None) for p in _ad.contents[-1].parts])
            elif hasattr(_ad, "input"):
                _rec.append([p.get("text") for p in _ad.input[-1]["content"] if isinstance(p, dict)])
            else:
                _rec.append([p.get("text") for p in _ad.messages[-1]["content"] if isinstance(p, dict)])

        adapter.prepare = wrapped_prepare
        adapter.refresh_tools = lambda _r: None

        async def _fake_req(_r):
            return object()

        adapter.request = _fake_req
        adapter.view = lambda _resp: ar._APITurn(["ok"], [], [], False, 1, 1)

        with mock.patch.object(model_catalog, "context_window", return_value=100_000):
            evs = asyncio.run(_collect_gen(runner._api_turns(adapter, "inspect", None)))
        assert any(e.type == "done" for e in evs)
        texts = [t for t in recorded_parts[0] if t]
        joined = "\n".join(texts)
        assert "readme.txt" in joined
        assert "project readme content" in joined
        assert "data.bin" in joined
        assert os.listdir(os.path.join(str(ws), ".gamachine_tmp", "attachments")) == []


async def _collect_gen(gen):
    return [ev async for ev in gen]


@pytest.mark.parametrize("partial", [False, True], ids=["empty", "partial"])
def test_failed_copy_leaves_no_staging_directory(tmp_path, monkeypatch, partial):
    source = tmp_path / "source.txt"
    source.write_text("source", encoding="utf-8")

    def fail_copy(_source, dest):
        if partial:
            with open(dest, "wb") as output:
                output.write(b"partial copy")
        raise OSError("copy failed")

    monkeypatch.setattr("providers._attachments.shutil.copyfile", fail_copy)
    entries, directory, errors = materialize_files(
        [{"name": "source.txt", "path": str(source)}], str(tmp_path), "test")
    cleanup_dir(directory)
    assert not entries
    assert errors[0]["code"] == "user_file_refused"
    assert not list((tmp_path / ".gamachine_tmp" / "attachments").iterdir())


@pytest.mark.parametrize("provider", ["api", "simple", "agy", "oneshot", "claude", "codex"])
def test_closing_turn_at_file_warning_cleans_staging(tmp_path, monkeypatch, provider):
    from ai_providers import AIProviderManager
    from providers import agy_session, claude_sdk_session, codex_session, oneshot_cli
    from providers.codex_provider import CodexProvider
    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

    files = [{"name": "ok.txt", "data": _b64_uri(b"ok")},
             {"name": "absent.txt", "path": str(tmp_path / "absent.txt")}]
    runner = AgentRunner("openai", "fake", "gpt-4o", str(tmp_path), conversation_id=101, files=files)
    fake_session = py_types.SimpleNamespace(
        cwd=str(tmp_path), session_id=None, thread_id=None, is_live=False, ctx_injected=False, _ctx_injected=False,
        context_reading=None, active_provider=None, auto_approve=True)
    for module in (agy_session, claude_sdk_session, codex_session, oneshot_cli):
        monkeypatch.setattr(module, "get_session", lambda *args, **kwargs: fake_session)
    monkeypatch.setattr(claude_sdk_session, "peek_session", lambda *_: None)
    monkeypatch.setattr(AIProviderManager, "get_provider", lambda *_: py_types.SimpleNamespace())
    monkeypatch.setattr(unity_mcp_manager, "mcp_url", lambda: None)
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(CodexProvider, "_write_mcp_config", lambda *_: None)
    monkeypatch.setattr("subprocess.run", mock.Mock())

    async def close_at_warning():
        if provider == "api":
            stream = runner._api_turns(ar._OpenAIAdapter(), "read this", None)
        elif provider == "oneshot":
            stream = runner._run_oneshot_cli_session("read this", "opencode")
        elif provider == "simple":
            stream = runner._run_simple("read this")
        else:
            stream = getattr(runner, f"_run_{provider}_session")("read this")
        try:
            event = await anext(stream)
            assert event.type == "warning" and event.data["code"] == "user_file_refused"
            assert list(tmp_path.glob(".gamachine_tmp/attachments/*/ok.txt"))
        finally:
            await stream.aclose()
        assert not list((tmp_path / ".gamachine_tmp" / "attachments").iterdir())

    asyncio.run(close_at_warning())


@pytest.mark.asyncio
async def test_chat_stream_close_at_file_warning_cleans_staging(db, router, tmp_path, monkeypatch):
    from routes import conversation_routes

    monkeypatch.setattr(conversation_routes, "AgentRunner", AgentRunner)
    monkeypatch.setattr(AgentRunner, "_prepare_agent_guide", mock.AsyncMock())
    cid = db.create_conversation(1, "Interrupted file turn")
    db.save_ai_config(1, "openai", "gpt-4o", "fake-key")
    db.save_workspace(1, str(tmp_path))
    files = [{"name": "ok.txt", "data": _b64_uri(b"ok")},
             {"name": "absent.txt", "path": str(tmp_path / "absent.txt")}]
    response = await _open(router, cid, "read this", files=files)
    try:
        assert "turn_meta" in await anext(response.body_iterator)
        assert "user_file_refused" in await anext(response.body_iterator)
        assert list(tmp_path.glob(".gamachine_tmp/attachments/*/ok.txt"))
    finally:
        await response.body_iterator.aclose()
    assert not list((tmp_path / ".gamachine_tmp" / "attachments").iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True], ids=["next-http", "background"])
async def test_disconnected_queued_files_are_delivered_or_reported(db, router, background):
    cid = db.create_conversation(1, "Queued files")
    db.save_ai_config(1, "subscription", "gpt-6-luna", "")
    first = await _open(router, cid, "first")
    assert "turn_meta" in await anext(first.body_iterator)
    files = [{"name": "queued.txt", "data": _b64_uri(b"queued attachment")}]
    queued = await _open(router, cid, "queued with files", files=files, language="en")
    assert "turn_queued" in await anext(queued.body_iterator)
    await queued.body_iterator.aclose()

    following = None
    if not background:
        following = await _open(router, cid, "following")
        assert "turn_queued" in await anext(following.body_iterator)
    await _frames(first)
    if following is not None:
        await _frames(following)
    await _idle(cid)

    assert "queued with files" in _Runner.messages[-1]
    messages = db.get_conversation_messages(cid)
    assert _Runner.kwargs[-1]["files"] == files or any(
        row["role"] == "system" and "file attachment" in row["content"]
        and "not delivered" in row["content"] for row in messages
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["not-a-data-uri", "data:text/plain;base64,!!!"])
async def test_invalid_file_data_uri_is_refused_in_chat(db, router, monkeypatch, invalid):
    import httpx
    from fastapi import FastAPI
    from routes import conversation_routes

    class ApiRunner(AgentRunner):
        def run(self, message):
            return self._api_turns(ar._OpenAIAdapter(), message, None)

    monkeypatch.setattr(conversation_routes, "AgentRunner", ApiRunner)
    cid = db.create_conversation(1, "Invalid file")
    db.save_ai_config(1, "openai", "gpt-4o", "fake-key")
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/chat-stream", headers={"X-Session-Token": ""}, json={
            "conversation_id": cid, "user_id": 1, "message": "", "language": "en",
            "files": [{"name": "broken.txt", "data": invalid}],
        })
    assert response.status_code == 200
    assert '"code": "user_file_refused"' in response.text
    assert '"type": "error"' in response.text
    assert "broken.txt" in response.text
