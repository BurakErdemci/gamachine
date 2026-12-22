"""Reads of one chat must not scan every message: they run on the event loop (22 Dec 2026)."""
import sqlite3
from contextlib import closing

import pytest

from database import DatabaseManager

READS = (
    "SELECT id, role, content FROM messages WHERE conversation_id = ? ORDER BY id ASC",
    "SELECT provider, model FROM messages WHERE conversation_id = ? AND provider IS NOT NULL "
    "AND model IS NOT NULL ORDER BY id DESC LIMIT 1",
    "SELECT MAX(id) FROM messages WHERE conversation_id = ?",
)


def _plans(path):
    with closing(sqlite3.connect(path)) as conn:
        return [" ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", (1,))) for sql in READS]


@pytest.mark.parametrize("upgraded", [False, True])
def test_chat_reads_use_the_index(tmp_path, upgraded):
    path = str(tmp_path / "g.db")
    db = DatabaseManager(path)
    if upgraded:
        chat = db.create_conversation(1, "old")
        db.add_message(chat, "user", "kept")
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("DROP INDEX idx_messages_conv")
        assert not any("idx_messages_conv" in plan for plan in _plans(path))
        db = DatabaseManager(path)
        assert [m["content"] for m in db.get_conversation_messages(chat)] == ["kept"]
    for plan in _plans(path):
        assert "idx_messages_conv" in plan and "SCAN" not in plan and "TEMP B-TREE" not in plan
