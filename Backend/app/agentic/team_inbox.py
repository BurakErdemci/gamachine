"""Receive and queue notes for the chats of the linked project."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import os
import sqlite3
from threading import Lock
from uuid import UUID

from agentic import mailbox, wake_queue
from agentic.approval_policy import conversation_turn_in_flight

AUTO_WAKE_SETTING = "team.auto_wake"
TEAMMATE = "Takım arkadaşı"
ERRORS = {
    "not_bound": "Takım bağlantısı bir projeye bağlı değil.",
    "unknown_chat": "Hedef sohbet bağlı projede bulunamadı.",
    "empty": "Not boş veya eksik.",
    "too_long": f"Not en fazla {mailbox.MAX_BODY_CHARS} karakter olabilir.",
    "chain_limit": "Takım notu zinciri burada durur. Kullanıcıya bırak.",
    "rate_limited": "Bu sohbete son 10 dakikada 5 not gönderildi. Biraz bekle.",
}

_DEPTHS: dict[int, list[int]] = {}
_LOCK = Lock()


@contextmanager
def team_turn(conversation_id: int, depth: int):
    if not depth:
        yield
        return
    with _LOCK:
        _DEPTHS.setdefault(conversation_id, []).append(depth)
    try:
        yield
    finally:
        with _LOCK:
            depths = _DEPTHS[conversation_id]
            depths.remove(depth)
            if not depths:
                del _DEPTHS[conversation_id]


def turn_depth(conversation_id: int) -> int:
    with _LOCK:
        return max(_DEPTHS.get(conversation_id, ()), default=0)


def auto_wake_enabled(db) -> bool:
    return db.get_setting(AUTO_WAKE_SETTING) not in {"0", "false", "off"}


def error(code: str) -> dict:
    return {"error": code, "message": ERRORS[code]}


def body_error(body) -> str | None:
    if not isinstance(body, str) or not body.strip():
        return "empty"
    if len(body.strip()) > mailbox.MAX_BODY_CHARS:
        return "too_long"
    return None


def _project_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _shared(workspace: str | None, project_key: str) -> bool:
    return bool(workspace) and _project_key(workspace) == project_key


def list_shared_chats(db, project_path: str) -> list[dict]:
    if not project_path:
        return []
    project_key = _project_key(project_path)
    with closing(sqlite3.connect(db.db_path)) as conn:
        rows = conn.execute(
            'SELECT id, title, workspace FROM conversations '
            'WHERE workspace IS NOT NULL AND side_of IS NULL AND agent_of IS NULL '
            'ORDER BY updated_at DESC, id DESC').fetchall()
    return [{"id": cid, "title": title or "", "busy": conversation_turn_in_flight(cid)}
            for cid, title, workspace in rows if _shared(workspace, project_key)]


def deliver(db, project_path: str, peer_id: str, note: dict) -> dict:
    if not project_path:
        return error("not_bound")
    if not isinstance(note, dict):
        return error("empty")
    try:
        note_uuid = UUID(note.get("uuid", ""))
    except (ValueError, AttributeError, TypeError):
        return error("empty")
    if note_uuid.version != 4:
        return error("empty")

    uuid = str(note_uuid)
    to = note.get("to")
    depth = note.get("depth")
    sender = note.get("from_chat")
    name = note.get("from_name")
    body = note.get("body")
    accepted = {"status": "accepted"}
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        # Serialize target validation, deduplication and quota checks with
        # concurrent deliveries and chat deletion.
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM mailbox WHERE remote_uuid = ?', (uuid,)).fetchone():
            return accepted
        if type(to) is not int or not 0 < to < 2**63:
            return error("unknown_chat")
        target = conn.execute(
            'SELECT workspace FROM conversations '
            'WHERE id = ? AND side_of IS NULL AND agent_of IS NULL', (to,)).fetchone()
        if target is None or not _shared(target[0], _project_key(project_path)):
            return error("unknown_chat")
        if code := body_error(body):
            return error(code)
        if type(depth) is not int or depth not in (1, 2):
            return error("chain_limit")
        if (not isinstance(sender, dict) or type(sender.get("id")) is not int
                or not 0 < sender["id"] < 2**63 or not isinstance(sender.get("title"), str)
                or not isinstance(name, str)):
            return error("empty")

        now = datetime.now()
        since = now - timedelta(seconds=mailbox.PAIR_WINDOW_S)
        # The peer supplies the sender ID, so also count all its notes to this chat.
        pair_count, peer_count = conn.execute(
            'SELECT COUNT(CASE WHEN remote_from_chat_id = ? THEN 1 END), COUNT(*) '
            'FROM mailbox WHERE remote_peer_id = ? AND to_conv = ? AND created_at >= ?',
            (sender["id"], peer_id, to, since.strftime("%Y-%m-%d %H:%M:%S"))).fetchone()
        if pair_count >= mailbox.PAIR_LIMIT or peer_count >= 2 * mailbox.PAIR_LIMIT:
            return error("rate_limited")
        # Zero is reserved for remote senders. Their IDs are in a separate
        # namespace and must never match a local deletion or automatic reply.
        conn.execute(
            'INSERT INTO mailbox (from_conv, to_conv, body, status, depth, created_at, remote_uuid, '
            'remote_from_name, remote_from_chat_id, remote_from_title, remote_depth, remote_peer_id) '
            'VALUES (0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (to, body.strip(), mailbox.STATUS_QUEUED, depth, now.strftime("%Y-%m-%d %H:%M:%S"),
             uuid, name, sender["id"], sender["title"], depth, peer_id))
        conn.commit()

    if auto_wake_enabled(db):
        wake_queue.enqueue(to, mailbox.TEAM_NOTICE)
    return accepted
