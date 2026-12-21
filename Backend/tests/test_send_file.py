"""`send_file`: an agent hands the user any regular file up to 30 MiB in the chat.

Covers:
- storage for kind="file" (arbitrary types, sniffed/extension MIME, 30 MiB cap, 300 MiB shared quota)
- safe source read refusals still hold (secret, UNC/mixed-slash, relative, hardlink, folder, TOCTOU swap)
- image kind keeps its 20 MiB cap and image validation unchanged
- DB migration adds `kind` defaulting to 'image' on legacy chat_files tables
- POST /chat-files, GET /chat-files/{id}/meta, GET /chat-files/{id} & /stream headers (attachment, UTF-8 filename*, nosniff, CSP sandbox)
- branch copy, compaction prune, and chat delete for file refs
- tool registration across unityai MCP, mail MCP, Claude allowlist, CLI tool texts, and API tool_registry
- remote ui_dispatch: >1 MiB file fails inline ui_http with too_large and streams in chunks via ui_stream_open
"""
import asyncio
import base64
import io
import os
import sqlite3
import stat
import types
import wave
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import chat_files
from agentic import agent_runner, mailbox, wake_queue
from database import DatabaseManager
from providers import agy_provider, claude_sdk_session, unityai_tool_text
from remote import rpc, ui_dispatch
from routes.chat_files_routes import _content_disposition, _file_chunks, create_chat_files_router
from tools import tool_registry
from unity_ai_mcp.mail_server import create_server as create_mail_server
from unity_ai_mcp.server import create_server as create_unityai_server
from unity_ai_mcp.tools import show_tools

H = {"X-Session-Token": ""}
UNC = chr(92) * 2 + "server" + chr(92) + "share" + chr(92) + "report.pdf"


def _png():
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (40, 120, 220)).save(out, "PNG")
    return out.getvalue()


def _wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\x00" * 80)
    return out.getvalue()


_MP3_FRAME = b"\xff\xfb\x90\x64" + bytes(413)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    (tmp_path / "data").mkdir()
    db = DatabaseManager(str(tmp_path / "data" / "sf.db"))
    monkeypatch.setenv("DB_PATH", db.db_path)
    wake_queue.reset_all()
    app = FastAPI()
    router = create_chat_files_router(db)
    app.include_router(router)
    src = tmp_path / "src"
    src.mkdir()
    with TestClient(app) as client:
        yield types.SimpleNamespace(
            db=db, client=client, app=app, router=router, src=src,
            root=os.path.join(str(tmp_path / "data"), "chat_files"),
        )
    wake_queue.reset_all()


@pytest.fixture
def send_tool(env, monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        show_tools.httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.ASGITransport(app=env.app), timeout=kw.get("timeout")),
    )
    return show_tools.send_file


def _write(env, name, data):
    path = env.src / name
    path.write_bytes(data)
    return str(path)


def _rows(env, sql, args=()):
    with closing(sqlite3.connect(env.db.db_path)) as conn:
        return conn.execute(sql, args).fetchall()


# ── storage & MIME ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("filename,payload,expected_mime", [
    ("index.html", b"<!doctype html><script>alert(1)</script>", "text/html"),
    ("clip.mp3", b"ID3\x03\x00\x00\x00\x00\x08\x00" + bytes(1024) + _MP3_FRAME, "audio/mpeg"),
    ("sound.wav", _wav(), "audio/wav"),
    ("bundle.zip", b"PK\x03\x04" + b"\x00" * 20, "application/zip"),
    ("report.docx", b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("sheet.xlsx", b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("slides.pptx", b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ("book.epub", b"PK\x03\x04", "application/epub+zip"),
    ("picture.png", _png(), "image/png"),
    ("cut.unknownext", b"a" * 509 + "📎".encode(), "text/plain"),
    ("report.pdf", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n", "application/pdf"),
    ("notes.txt", "Merhaba dünya\n".encode("utf-8"), "text/plain"),
    ("notes.TXT", b"ID3 tag notes", "text/plain"),
    ("info.md", b"OggS is a container", "text/markdown"),
    ("track.csv", b"fLaC,1,2\n", "text/csv"),
    ("example.json", b"ID3\x03\x00\x00\x00\x00\x00\x00", "application/json"),
    ("renamed.mp3", b"ordinary words", "text/plain"),
    ("untagged.mp3", _MP3_FRAME, "audio/mpeg"),
    ("blob.weirdext", b"\x00\x01\x02\xff\xfe", "application/octet-stream"),
    ("empty.bin", b"", "application/octet-stream"),
])
def test_file_kind_accepts_any_regular_file_and_detects_mime(env, filename, payload, expected_mime):
    chat = env.db.create_conversation(1, "A")
    rec, reason = chat_files.add_file(env.db, chat, _write(env, filename, payload), "açıklama", kind="file")
    assert reason is None
    assert rec["kind"] == "file"
    assert rec["name"] == filename
    assert rec["size"] == len(payload)
    assert rec["mime"] == expected_mime
    stored = chat_files.file_path(env.db.db_path, rec)
    assert os.path.isfile(stored) and stored.endswith(".bin")
    with open(stored, "rb") as f:
        assert f.read() == payload
    fetched = chat_files.get_file(env.db, rec["id"])
    assert fetched["kind"] == "file" and fetched["name"] == filename and fetched["mime"] == expected_mime


def test_file_kind_allows_exactly_30_mib_and_refuses_one_byte_more(env):
    chat = env.db.create_conversation(1, "A")
    limit = 30 * 1024 * 1024
    path = env.src / "boundary.bin"
    with path.open("wb") as f:
        f.truncate(limit)
    rec, reason = chat_files.add_file(env.db, chat, str(path), kind="file")
    assert reason is None and rec["size"] == limit
    with path.open("ab") as f:
        f.write(b"x")
    assert chat_files.add_file(env.db, chat, str(path), kind="file") == (None, "too_large")
    assert "30 MB" in chat_files.reason_message("too_large", "file")
    assert "20 MB" in chat_files.reason_message("too_large", "image")


def test_safe_source_refusals_hold_for_file_kind(env, monkeypatch):
    chat = env.db.create_conversation(1, "A")
    # Secret file
    secret = os.path.join(os.path.dirname(env.db.db_path), "api_key_fernet.key")
    with open(secret, "wb") as f:
        f.write(b"top-secret")
    assert chat_files.add_file(env.db, chat, secret, "", kind="file") == (None, "secret")
    # UNC & relative & empty
    assert chat_files.add_file(env.db, chat, UNC, "", kind="file") == (None, "bad_path")
    assert chat_files.add_file(env.db, chat, "//server/share/a.txt", "", kind="file") == (None, "bad_path")
    assert chat_files.add_file(env.db, chat, "relative.txt", "", kind="file") == (None, "bad_path")
    assert chat_files.add_file(env.db, chat, "", "", kind="file") == (None, "bad_path")
    # Hardlink
    orig = _write(env, "orig.txt", b"hello")
    hlink = str(env.src / "hard.txt")
    os.link(orig, hlink)
    assert chat_files.add_file(env.db, chat, hlink, "", kind="file") == (None, "not_file")
    # Folder
    rec, reason = chat_files.add_file(env.db, chat, str(env.src), "", kind="file")
    assert rec is None and reason in ("not_file", "not_found")
    # Quota shared with images
    monkeypatch.setattr(chat_files, "QUOTA_BYTES", 10)
    assert chat_files.add_file(env.db, chat, _write(env, "six.txt", b"123456"), "", kind="file")[1] is None
    assert chat_files.add_file(env.db, chat, _write(env, "five.txt", b"12345"), "", kind="file") == (None, "quota")


def test_app_and_database_trees_are_private_but_sibling_folders_are_not(env, tmp_path, monkeypatch):
    home = tmp_path / "fake-home"
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    monkeypatch.delenv("DB_PATH", raising=False)
    chat = env.db.create_conversation(1, "A")
    for path in (home / ".unity_architect_ai" / "nested" / "settings.json",
                 tmp_path / "data" / "sf.db.bak", tmp_path / "data" / "nested" / "image.png"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_png())
        for kind in ("file", "image"):
            assert chat_files.add_file(env.db, chat, str(path), kind=kind) == (None, "secret")
    for sibling in (home / ".unity_architect_ai-old", tmp_path / "data-project"):
        sibling.mkdir()
        path = sibling / "report.txt"
        path.write_bytes(b"hello")
        assert chat_files.add_file(env.db, chat, str(path), kind="file")[1] is None


def test_legacy_db_without_kind_column_migrates_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db_path = str(tmp_path / "legacy.db")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("""CREATE TABLE chat_files (
            id TEXT PRIMARY KEY,
            conversation_id INTEGER NOT NULL,
            name TEXT,
            caption TEXT,
            mime TEXT NOT NULL,
            size INTEGER NOT NULL,
            created REAL NOT NULL)""")
        conn.execute(
            "INSERT INTO chat_files VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("11111111-1111-1111-1111-111111111111", 1, "old.png", "cap", "image/png", 10, 1.0),
        )
        conn.commit()
    for _ in range(2):
        db = DatabaseManager(db_path)
        rec = chat_files.get_file(db, "11111111-1111-1111-1111-111111111111")
        assert rec["kind"] == "image" and rec["name"] == "old.png"
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT kind FROM chat_files").fetchall() == [("image",)]
            assert conn.execute("PRAGMA index_info(idx_chat_files_conv)").fetchone()[2] == "conversation_id"


# ── markdown, routes & security headers ──────────────────────────────────────

def test_download_name_sanitizes_both_header_parameters():
    header = _content_disposition('a"\r\nX: ö/dir\\file;%.txt')
    fallback, encoded = header.split("; filename*=UTF-8''")
    assert header.isascii() and "\r" not in header and "\n" not in header
    assert fallback == 'attachment; filename="a__X_ __dir_file__.txt"'
    assert unquote(encoded) == "a'_X: ö_dir_file;%.txt"
    assert "%25" in encoded and "%C3%B6" in encoded


def test_post_file_writes_link_markdown_and_serves_safe_attachment_headers(env):
    chat = env.db.create_conversation(1, "A")
    html = b"<html><body><script>window.pwn=1</script></body></html>"
    src = _write(env, "rapor özeti [1].html", html)

    r = env.client.post("/chat-files", headers=H, json={
        "conversation_id": chat, "path": src, "caption": "son [çıktı]\nözet", "kind": "file",
    })
    assert r.status_code == 200
    body = r.json()
    fid = body["id"]
    assert body["kind"] == "file" and body["mime"] == "text/html" and body["size"] == len(html)

    # Message uses link form (not image `![]`) and preserves gamachine-file:<id>
    [msg] = env.db.get_conversation_messages(chat)
    assert not msg["content"].startswith("!")
    assert msg["content"] == f"[📎 rapor özeti 1 .html — son çıktı özet](gamachine-file:{fid})"

    # Metadata endpoint
    meta = env.client.get(f"/chat-files/{fid}/meta", headers=H)
    assert meta.status_code == 200
    assert meta.json() == {
        "id": fid, "name": "rapor özeti [1].html", "caption": "son çıktı özet",
        "mime": "text/html", "size": len(html), "kind": "file", "inline_ok": False,
    }
    assert meta.headers["x-content-type-options"] == "nosniff"

    # Download endpoint & /stream endpoint serve raw bytes with attachment + UTF-8 filename* + nosniff + sandbox CSP
    for url in (f"/chat-files/{fid}", f"/chat-files/{fid}?max_bytes=10", f"/chat-files/{fid}/stream"):
        res = env.client.get(url, headers=H)
        assert res.status_code == 200
        assert res.content == html
        assert res.headers["content-length"] == str(len(html))
        assert res.headers["content-type"].startswith("text/html")
        cd = res.headers["content-disposition"]
        assert cd.startswith("attachment;")
        assert "filename*=UTF-8''" in cd
        assert "%C3%B6zeti" in cd
        assert res.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in res.headers["content-security-policy"]
        assert "private" in res.headers["cache-control"]


def test_bidi_controls_are_removed_from_stored_names_messages_and_downloads(env):
    chat = env.db.create_conversation(1, "A")
    controls = "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    name = f"invoice{controls}gpj.exe"
    rec, _ = chat_files.add_file(env.db, chat, _write(env, name, b"bytes"), post=True, kind="file")
    assert _rows(env, "SELECT name FROM chat_files") == [("invoicegpj.exe",)]
    assert "invoicegpj.exe" in env.db.get_conversation_messages(chat)[0]["content"]
    # A row written by an older version also needs a safe display and download name.
    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("UPDATE chat_files SET name = ?", (name,))
    url = f"/chat-files/{rec['id']}"
    assert env.client.get(url + "/meta", headers=H).json()["name"] == "invoicegpj.exe"
    assert env.client.get(url, headers=H).headers["content-disposition"].endswith("''invoicegpj.exe")


@pytest.mark.parametrize("filename,payload", [
    ("notes.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00"),
    ("truncated.mp3", _MP3_FRAME[:5]),
    ("notes.ogg", b"OggS is a container"),
    ("notes.flac", b"fLaC is a codec name"),
    ("notes.wav", b"RIFFxxxxWAVE this is plain text"),
    ("notes.m4a", b"abcdftyp this is plain text"),
    ("notes.weba", b"\x1a\x45\xdf\xa3"),
])
def test_short_signatures_do_not_qualify_as_audio(env, filename, payload):
    chat = env.db.create_conversation(1, "A")
    record, reason = chat_files.add_file(env.db, chat, _write(env, filename, payload), kind="file")
    assert reason is None
    assert not record["mime"].startswith("audio/")
    base = f"/chat-files/{record['id']}"
    assert not env.client.get(base + "/meta", headers=H).json()["mime"].startswith("audio/")
    assert not env.client.get(base, headers=H).headers["content-type"].startswith("audio/")


@pytest.mark.parametrize("name,payload,old_mime,served_mime", [
    ("notes.mp3", b"ordinary words", "audio/mpeg", "text/plain"),
    ("notes.ogg", b"OggS is a container", "audio/ogg", "text/plain"),
    ("song.wav", _wav(), "audio/wav", "audio/wav"),
])
def test_legacy_audio_mime_is_checked_against_stored_bytes(env, name, payload, old_mime, served_mime):
    chat = env.db.create_conversation(1, "A")
    record, _ = chat_files.add_file(env.db, chat, _write(env, name, payload), kind="file")
    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("UPDATE chat_files SET mime = ? WHERE id = ?", (old_mime, record["id"]))
    base = f"/chat-files/{record['id']}"
    assert env.client.get(base + "/meta", headers=H).json()["mime"] == served_mime
    for url in (base, base + "/stream"):
        response = env.client.get(url, headers=H)
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == served_mime
        assert response.content == payload


def test_invalid_kind_and_foreign_owner_and_side_chat_are_refused(env):
    chat = env.db.create_conversation(1, "A")
    side = env.db.create_side_chat(chat, 1)
    foreign = env.db.create_conversation(2, "B")
    path = _write(env, "doc.txt", b"hi")

    assert env.client.post("/chat-files", headers=H, json={
        "conversation_id": chat, "path": path, "kind": "exe",
    }).status_code == 422
    assert env.client.post("/chat-files", headers=H, json={
        "conversation_id": side, "path": path, "kind": "file",
    }).status_code == 403

    rec, _ = chat_files.add_file(env.db, foreign, path, "", kind="file")
    assert env.client.get(f"/chat-files/{rec['id']}/meta", headers=H).status_code == 403
    assert env.client.get(f"/chat-files/{rec['id']}", headers=H).status_code == 403
    assert env.client.get(f"/chat-files/{rec['id']}/stream", headers=H).status_code == 403


# ── branch & prune lifecycle ─────────────────────────────────────────────────

def test_branch_copies_files_and_compaction_prunes_unreferenced_files(env):
    chat = env.db.create_conversation(1, "A")
    r1 = env.client.post("/chat-files", headers=H, json={
        "conversation_id": chat, "path": _write(env, "first.pdf", b"%PDF-1.4\nfirst"), "kind": "file",
    })
    assert r1.status_code == 200
    f1 = r1.json()["id"]

    # Branch clones the file with a new id and survives deleting the source chat
    branch = env.db.create_branch(chat)["id"]
    [bmsg] = env.db.get_conversation_messages(branch)
    b_id = bmsg["content"].split("gamachine-file:")[1].rstrip(")")
    assert b_id != f1 and bmsg["content"].startswith("[📎 first.pdf](")
    brec = chat_files.get_file(env.db, b_id)
    assert brec["kind"] == "file" and brec["conversation_id"] == branch

    # Add a second file in the source chat, compact away the first
    sep = env.db.add_message(chat, "user", "keep after this")
    r2 = env.client.post("/chat-files", headers=H, json={
        "conversation_id": chat, "path": _write(env, "second.zip", b"PK\x03\x04two"), "kind": "file",
    })
    assert r2.status_code == 200
    f2 = r2.json()["id"]
    env.db.compact_conversation(chat, "summary", through_id=sep)
    src_ids = [r[0] for r in _rows(env, "SELECT id FROM chat_files WHERE conversation_id = ?", (chat,))]
    assert src_ids == [f2] and f1 not in src_ids

    # Delete source chat -> branch file still downloadable
    env.db.delete_conversation(chat)
    res = env.client.get(f"/chat-files/{b_id}", headers=H)
    assert res.status_code == 200 and res.content == b"%PDF-1.4\nfirst"


# ── tool registration everywhere ─────────────────────────────────────────────

def test_send_file_is_registered_everywhere_show_image_is():
    async def tool_names(server):
        return {t.name: t for t in await server.list_tools()}

    unityai_tools = asyncio.run(tool_names(create_unityai_server(".")))
    mail_tools = asyncio.run(tool_names(create_mail_server()))

    assert "send_file" in unityai_tools and "show_image" in unityai_tools
    assert "send_file" in mail_tools and "show_image" in mail_tools
    assert "show_image" in unityai_tools["send_file"].description
    assert "send_file" in unityai_tools["show_image"].description
    # Keep send_file out of run_script, like show_image
    if "run_script" in unityai_tools:
        assert "tools.send_file(" not in unityai_tools["run_script"].description

    # Claude allowlist
    assert "mcp__gamachineMail__send_file" in mailbox.CLAUDE_TOOL_NAMES
    assert "send_file" not in mailbox.MAIL_TOOLS

    # Three CLI tool texts
    cli_text = unityai_tool_text.mail_and_fallback(unityai_tool_text.mcp_double_underscore)
    assert "mcp__unityai__send_file" in cli_text
    assert "send_file" in claude_sdk_session._APP_SYSTEM_APPEND
    assert "send_file" in agy_provider.AGY_UNITYAI_MCP_HINT

    # API tool registry (schema, conv id injection set, async dispatch)
    defs = {t["name"]: t for t in tool_registry.TOOL_DEFINITIONS}
    assert "send_file" in defs
    assert "show_image" in defs["send_file"]["description"]
    assert "send_file" in tool_registry._TOOLS_NEEDING_CONV_ID
    assert tool_registry.is_async_tool("send_file")

    # Read-only API runner refuses send_file
    ro = agent_runner.AgentRunner(
        provider_type="openai", api_key="", model_name="gpt-x",
        workspace_path=".", conversation_id=1, read_only=True,
    )
    assert "send_file" not in {t["name"] for t in ro._tool_definitions()}


def test_mcp_and_api_send_file_tools_work_and_respect_read_only(env, send_tool, monkeypatch):
    chat, other = env.db.create_conversation(1, "A"), env.db.create_conversation(1, "B")
    path = _write(env, "guide.md", b"# Hello\n")

    # MCP tool uses env conversation id
    monkeypatch.setenv("GAMACHINE_CONVERSATION_ID", str(chat))
    assert asyncio.run(send_tool(path, "kılavuz")) == show_tools.SENT
    msgs = env.db.get_conversation_messages(chat)
    assert len(msgs) == 1 and msgs[0]["content"].startswith("[📎 guide.md — kılavuz](gamachine-file:")

    # Read-only env refuses
    monkeypatch.setenv("GAMACHINE_READ_ONLY", "1")
    assert asyncio.run(send_tool(path, "")).startswith("Read-only turn")
    monkeypatch.delenv("GAMACHINE_READ_ONLY")

    # API tool drops model-supplied conversation_id and uses runner's chat
    res = asyncio.run(tool_registry.execute_tool_async(
        "send_file", {"path": path, "caption": "api", "conversation_id": other}, ".", chat,
    ))
    assert res == {"success": True, "content": show_tools.SENT}
    assert len(env.db.get_conversation_messages(chat)) == 2
    assert len(env.db.get_conversation_messages(other)) == 0


# ── phone web remote streaming dispatch ──────────────────────────────────────

@pytest.mark.parametrize("delete", [False, True])
def test_paused_download_does_not_block_cleanup(env, delete):
    chat = env.db.create_conversation(1, "A")
    rec, _ = chat_files.add_file(env.db, chat, _write(env, "a.bin", b"x" * 200_000), post=True, kind="file")
    stored = chat_files.file_path(env.db.db_path, rec)
    with closing(_file_chunks(stored)) as chunks:
        assert len(next(chunks)) == 64 * 1024
        if delete:
            env.db.delete_conversation(chat)
            assert not os.path.exists(os.path.dirname(stored))
        else:
            through = env.db.add_message(chat, "user", "after")
            env.db.compact_conversation(chat, "summary", through_id=through)
        assert not os.path.exists(stored)
        assert chat_files.get_file(env.db, rec["id"]) is None


def test_restart_removes_locked_orphans_and_preserves_live_files(env, monkeypatch):
    def locked(path):
        raise PermissionError(path)

    chat = env.db.create_conversation(1, "A")
    src = _write(env, "a.bin", b"bytes")
    stale, _ = chat_files.add_file(env.db, chat, src, kind="file")
    live, _ = chat_files.add_file(env.db, chat, src, post=True, kind="file")
    path = chat_files.file_path(env.db.db_path, stale)
    with monkeypatch.context() as patch:
        patch.setattr(chat_files.os, "unlink", locked)
        chat_files.prune_unreferenced(env.db.db_path, chat)
    assert os.path.isfile(path) and chat_files.get_file(env.db, stale["id"]) is None
    DatabaseManager(env.db.db_path)
    assert not os.path.exists(path)
    assert os.path.isfile(chat_files.file_path(env.db.db_path, live))
    with monkeypatch.context() as patch:
        patch.setattr(chat_files.shutil, "rmtree", locked)
        env.db.delete_conversation(chat)
    assert os.path.isdir(os.path.dirname(path))
    DatabaseManager(env.db.db_path)
    assert not os.path.exists(os.path.dirname(path))


def test_sweep_cleans_crashed_store_temps_and_empty_chat_folder(env):
    root = Path(env.root)
    empty_chat = root / "1"
    other_chat = root / "2"
    empty_chat.mkdir(parents=True)
    other_chat.mkdir()
    temp_name = "2d7cb8a9-a3c1-407e-aaf3-afe1ab84296b.tmp"
    (empty_chat / temp_name).write_bytes(b"incomplete store")
    (other_chat / temp_name).mkdir()
    (other_chat / "notes.tmp").write_bytes(b"unrelated file")

    chat_files.sweep_orphans(env.db.db_path)

    assert not empty_chat.exists()
    assert (other_chat / temp_name).is_dir()
    assert (other_chat / "notes.tmp").read_bytes() == b"unrelated file"


def test_remove_folders_removes_numeric_directory_link_itself(env):
    root = Path(env.root)
    root.mkdir()
    linked_folder = root / "1"
    target = env.src / "archive"
    target.mkdir()
    note = target / "note.txt"
    note.write_bytes(b"retained")
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(target), str(linked_folder))
        remove_link = linked_folder.rmdir
    else:
        linked_folder.symlink_to(target, target_is_directory=True)
        remove_link = linked_folder.unlink
    try:
        chat_files.remove_folders(env.db.db_path, [1])
        assert not os.path.lexists(linked_folder)
        assert note.read_bytes() == b"retained"
    finally:
        if os.path.lexists(linked_folder):
            remove_link()


@pytest.mark.parametrize("blocked_by", ["folder_reparse", "blob_reparse", "resolved_path"])
def test_prune_only_unlinks_plain_blobs_inside_chat_files(env, monkeypatch, blocked_by):
    chat = env.db.create_conversation(1, "A")
    record, _ = chat_files.add_file(env.db, chat, _write(env, "note.txt", b"note"), kind="file")
    blob = chat_files.file_path(env.db.db_path, record)
    folder = os.path.dirname(blob)
    lstat, realpath, unlink = os.lstat, os.path.realpath, os.unlink
    deletes = []

    def file_info(path, *args, **kwargs):
        info = lstat(path, *args, **kwargs)
        if (blocked_by, os.fspath(path)) in (("folder_reparse", folder), ("blob_reparse", blob)):
            return types.SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return info

    def resolve(path, *args, **kwargs):
        if blocked_by == "resolved_path" and os.fspath(path) == blob:
            return str(env.src / "outside.bin")
        return realpath(path, *args, **kwargs)

    def record_unlink(path, *args, **kwargs):
        if os.fspath(path) == blob:
            deletes.append(path)
        else:
            unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", file_info)
        patch.setattr(os.path, "realpath", resolve)
        patch.setattr(os, "unlink", record_unlink)
        chat_files.prune_unreferenced(env.db.db_path, chat)
    assert chat_files.get_file(env.db, record["id"]) is None
    assert deletes == []


class _FakeSession:
    def __init__(self, device_label="phone:test"):
        self.device_label = device_label
        self.sent = []

    async def reply(self, msg):
        self.sent.append(msg)
        return True

    async def send(self, msg):
        self.sent.append(msg)
        return True


def test_remote_dispatch_streams_large_file_over_1mb_in_chunks(env, monkeypatch):
    assert ui_dispatch.http_allowed("GET", "/chat-files/abc-123")
    assert ui_dispatch.http_allowed("GET", "/chat-files/abc-123/meta")
    assert ui_dispatch.http_allowed("GET", "/chat-files/abc-123/stream")
    assert not ui_dispatch.http_allowed("POST", "/chat-files")

    chat = env.db.create_conversation(1, "A")
    # 1.25 MiB deterministic payload — larger than REPLY_ROOM (~696 KB)
    payload = bytes(i % 251 for i in range(1_250_000))
    rec, reason = chat_files.add_file(env.db, chat, _write(env, "archive.zip", b"PK\x03\x04" + payload), "", kind="file")
    assert reason is None
    expected = b"PK\x03\x04" + payload

    monkeypatch.setattr(ui_dispatch, "read_local_app_token", lambda: "")
    bridge = types.SimpleNamespace(current_desktop_ui=lambda: {"lang": "tr"})
    disp = ui_dispatch.UiDispatcher(bridge=bridge, app=env.app)

    def assert_released():
        stored = chat_files.file_path(env.db.db_path, rec)
        os.rename(stored, stored + ".check")
        os.rename(stored + ".check", stored)

    class DroppingSession(_FakeSession):
        async def send(self, msg):
            await super().send(msg)
            return msg.get("seq") != 3

    async def run():
        # Inline ui_http refuses > REPLY_ROOM with too_large
        s_http = _FakeSession()
        with pytest.raises(rpc.RpcError) as exc:
            await disp.http(s_http, {"method": "GET", "path": f"/chat-files/{rec['id']}"}, rid=1)
        assert exc.value.error == "too_large"
        await asyncio.sleep(0.1)
        assert_released()

        dropped = DroppingSession()
        await disp.stream_open(dropped, {"method": "GET", "path": f"/chat-files/{rec['id']}/stream"}, rid=4)
        assert dropped.sent[-1]["seq"] == 3
        await asyncio.sleep(0.1)
        assert_released()

        # /meta fits in a single ui_http frame
        meta_out = await disp.http(s_http, {"method": "GET", "path": f"/chat-files/{rec['id']}/meta"}, rid=2)
        assert meta_out["status"] == 200 and "archive.zip" in meta_out["body"]

        # Both /chat-files/{id} and /chat-files/{id}/stream stream cleanly through ui_stream_open
        for route in (f"/chat-files/{rec['id']}", f"/chat-files/{rec['id']}/stream"):
            sess = _FakeSession()
            res = await disp.stream_open(sess, {"method": "GET", "path": route}, rid=3)
            assert res is rpc._REPLIED
            first = sess.sent[0]
            assert first["ok"] is True and first["result"]["status"] == 200
            assert first["result"]["content_type"] == "application/zip"
            chunks = [m for m in sess.sent if m.get("type") == "ui_stream_chunk"]
            assert len(chunks) >= 19  # 1.25 MiB / 64 KiB
            assert [c["seq"] for c in chunks] == list(range(len(chunks)))
            reassembled = b"".join(base64.b64decode(c["data_b64"]) for c in chunks)
            assert reassembled == expected
            end = sess.sent[-1]
            assert end["type"] == "ui_stream_end" and "error" not in end
            assert_released()

    asyncio.run(run())
