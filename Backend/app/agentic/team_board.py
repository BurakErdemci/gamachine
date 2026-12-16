"""Advisory project path claims. Only the hub opens the board."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from threading import Lock

MAX_PATHS = 20
MAX_ENTRY = 60
TTL = timedelta(hours=6)
_lock = Lock()


class BoardError(Exception):
    def __init__(self, code: str, message: str, conflicts=None):
        self.code = code
        self.message = message
        self.conflicts = conflicts
        super().__init__(message)


def normalize_path(p: str) -> str:
    if isinstance(p, str) and p.strip() and len(p) <= 300:
        path = p.replace("\\", "/").removesuffix("/")
        if (not any(c in path for c in "*?\0")
                and not (len(path) >= 2 and path[0].isalpha() and path[1] == ":")
                and all(part not in ("", ".", "..") for part in path.split("/"))):
            return path
    raise BoardError("bad_path", f"Geçersiz proje yolu: {p}")


def normalize_paths(paths, *, release=False) -> list[str]:
    if release and paths is None:
        return []
    if not isinstance(paths, list) or (not paths and not release):
        raise BoardError("bad_path", "Proje yollarını liste olarak belirt.")
    if len(paths) > MAX_PATHS:
        raise BoardError("too_many", f"Bir seferde en fazla {MAX_PATHS} yol belirtilebilir.")
    unique = {}
    for raw in paths:
        path = normalize_path(raw)
        unique.setdefault(path.casefold(), path)
    return list(unique.values())


def overlaps(a: str, b: str) -> bool:
    a, b = a.casefold(), b.casefold()
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def revision(db) -> int:
    return getattr(db, "_team_board_rev", 0)


def _now():
    return datetime.now(timezone.utc)


@contextmanager
def _transaction(db):
    # Keep the revision and the SQLite commit in order even across local threads.
    with _lock, closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        now = _now()
        conn.execute("DELETE FROM team_board WHERE updated_at <= ?", ((now - TTL).isoformat(),))
        rejected = None
        try:
            yield conn, now.isoformat()
        except BoardError as exc:
            # All rejections precede the claim write. Expiry still takes effect.
            rejected = exc
        conn.commit()
        if conn.total_changes:
            db._team_board_rev = revision(db) + 1
        if rejected:
            raise rejected


def _entry(row) -> dict:
    return {**row, "paths": json.loads(row["paths"])}


def _entries(conn):
    return [_entry(row) for row in conn.execute("SELECT * FROM team_board ORDER BY id")]


def get(db) -> dict:
    with _transaction(db) as (conn, _):
        return {"entries": _entries(conn), "rev": revision(db) + int(bool(conn.total_changes))}


def _check_chat(side, chat_id):
    if side not in ("hub", "peer") or type(chat_id) is not int or not 0 < chat_id < 2**63:
        raise BoardError("unknown_chat", "Sohbet bulunamadı.")


def claim(db, side, owner_name, chat, paths, doing) -> dict:
    with _transaction(db) as (conn, now):
        paths = normalize_paths(paths)
        if (not isinstance(chat, dict) or not isinstance(chat.get("title"), str)
                or not isinstance(owner_name, str) or not isinstance(doing, str)):
            raise BoardError("bad_request", "Sohbet, ad veya iş açıklaması eksik.")
        _check_chat(side, chat.get("id"))
        key = side, chat["id"]
        merged = {}
        conflicts = []
        for entry in _entries(conn):
            if (entry["side"], entry["chat_id"]) == key:
                merged = {path.casefold(): path for path in entry["paths"]}
                continue
            for path in paths:
                for held in entry["paths"]:
                    if overlaps(path, held):
                        conflicts.append({"path": path, "held_path": held, "owner_name": entry["owner_name"],
                                          "chat_title": entry["chat_title"], "doing": entry["doing"]})
        if conflicts:
            raise BoardError("conflict", "Bu yollar başka bir sohbet tarafından ayrılmış.", conflicts)
        for path in paths:
            merged.setdefault(path.casefold(), path)
        if len(merged) > MAX_ENTRY:
            raise BoardError("too_many", f"Bir sohbet en fazla {MAX_ENTRY} yol ayırabilir.")
        conn.execute(
            "INSERT INTO team_board (side, chat_id, owner_name, chat_title, paths, doing, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(side, chat_id) DO UPDATE SET "
            "owner_name=excluded.owner_name, chat_title=excluded.chat_title, paths=excluded.paths, "
            "doing=excluded.doing, updated_at=excluded.updated_at",
            (*key, owner_name, chat["title"], json.dumps(list(merged.values())), doing, now))
        row = conn.execute("SELECT * FROM team_board WHERE side=? AND chat_id=?", key).fetchone()
        return {"status": "claimed", "entry": _entry(row)}


def release(db, side, chat_id, paths=None) -> dict:
    with _transaction(db) as (conn, now):
        _check_chat(side, chat_id)
        removed = {p.casefold() for p in normalize_paths(paths, release=True)}
        row = conn.execute("SELECT * FROM team_board WHERE side=? AND chat_id=?", (side, chat_id)).fetchone()
        entry = _entry(row) if row else None
        if entry:
            kept = [p for p in entry["paths"] if removed and p.casefold() not in removed]
            if not kept:
                conn.execute("DELETE FROM team_board WHERE id=?", (entry["id"],))
                entry = None
            elif kept != entry["paths"]:
                conn.execute("UPDATE team_board SET paths=?, updated_at=? WHERE id=?",
                             (json.dumps(kept), now, entry["id"]))
                entry.update(paths=kept, updated_at=now)
        return {"status": "released", "entry": entry}


def clear(db) -> None:
    with _transaction(db) as (conn, _):
        conn.execute("DELETE FROM team_board")
