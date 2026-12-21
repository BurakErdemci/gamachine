"""Images and files an agent shares with the user in a chat (`show_image`, `send_file`).

The tool names a file on disk; this module checks it and keeps a COPY under
<data dir>/chat_files/<conversation_id>/<id>.<ext>, so the asset survives the
agent's temp cleanup and a reload, and goes away with the chat. The data dir is
the folder of the database (`db.db_path`), the same base the Fernet key uses.

Both tools refuse Gamachine data directories, relative paths,
UNC or device paths, Gamachine secrets, linked or special files, and files
above the kind's size cap (20 MiB for images, 30 MiB for general files). Images
additionally require PNG/JPEG/GIF/WEBP magic bytes and a bounded pixel count.
"""
import io
import logging
import mimetypes
import ntpath
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
import uuid
from contextlib import closing
from functools import lru_cache
from mmap import ACCESS_READ, mmap
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import action_risk
from chat_file_audio import AudioBytes, has_audio_header

logger = logging.getLogger(__name__)

FRAME_TYPE = "chat_file"
KIND_IMAGE = "image"
KIND_FILE = "file"
KINDS = (KIND_IMAGE, KIND_FILE)
MAX_BYTES = 20 * 1024 * 1024
MAX_FILE_BYTES = 30 * 1024 * 1024
# Width x height above which an image is refused: a 137 KiB PNG of 12000x12000
# needed 1.4 GB to re-encode (measured 4 Nov 2026).
MAX_PIXELS = 40_000_000
QUOTA_BYTES = 300 * 1024 * 1024
CAPTION_MAX = 200
FOLDER = "chat_files"

# Refusal code -> what the agent is told (Turkish, like the tool's other answers).
REASONS = {
    "bad_path": "Dosya yolu mutlak ve yerel bir yol olmalı.",
    "secret": "Bu dosya Gamachine'in gizli dosyalarından biri; gösterilemez.",
    "not_found": "Dosya bulunamadı ya da okunamadı.",
    "not_file": "Bu bir düz dosya değil (bağlantı ya da özel dosya).",
    "too_large": "Dosya 20 MB'tan büyük; gösterilemez.",
    "not_image": "Dosya png, jpg, gif ya da webp bir görüntü değil (ya da bozuk).",
    "too_many_pixels": "Görüntü çok büyük (40 megapikselden fazla); gösterilemez.",
    "gone": "Sohbet artık yok.",
    "quota": "Bu sohbetin görüntü kotası (300 MB) dolu.",
    "failed": "Görüntü saklanamadı.",
    "bad_kind": "Geçersiz dosya türü.",
}

_FILE_REASONS = {
    "secret": "Bu dosya Gamachine'in gizli dosyalarından biri; gönderilemez.",
    "too_large": "Dosya 30 MB'tan büyük; gönderilemez.",
    "quota": "Bu sohbetin dosya kotası (300 MB) dolu.",
    "failed": "Dosya saklanamadı.",
}

_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
_EXTRA_MIME = {
    ".txt": "text/plain",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".html": "text/html",
    ".htm": "text/html",
    ".xhtml": "application/xhtml+xml",
    ".css": "text/css",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".ts": "text/typescript",
    ".tsx": "text/typescript",
    ".json": "application/json",
    ".xml": "application/xml",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
    ".toml": "application/toml",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
    ".gz": "application/gzip",
    ".tar": "application/x-tar",
    ".tgz": "application/gzip",
    ".7z": "application/x-7z-compressed",
    ".rar": "application/vnd.rar",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".weba": "audio/webm",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".wasm": "application/wasm",
    ".cs": "text/plain",
    ".py": "text/x-python",
    ".shader": "text/plain",
    ".hlsl": "text/plain",
    ".glsl": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".epub": "application/epub+zip",
}
_ZIP_CONTAINER_EXTS = {".docx", ".xlsx", ".pptx", ".epub", ".jar", ".apk", ".odt", ".ods", ".odp"}
_BIDI_CONTROLS = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_lock = threading.Lock()


def reason_message(reason: str, kind: str = KIND_IMAGE) -> str:
    if kind == KIND_FILE and reason in _FILE_REASONS:
        return _FILE_REASONS[reason]
    return REASONS.get(reason, _FILE_REASONS["failed"] if kind == KIND_FILE else REASONS["failed"])


def sniff_mime(head: bytes) -> Optional[str]:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def sniff_file_mime(data: AudioBytes, name: str = "") -> str:
    """Best-effort MIME type for an arbitrary file from magic bytes, extension, or UTF-8 check.
    Never refuses a file by type."""
    ext = os.path.splitext(name or "")[1].lower()
    guessed = _EXTRA_MIME.get(ext) or mimetypes.guess_type(name or "", strict=False)[0]
    if guessed and (guessed.startswith("text/") or guessed in {
            "application/json", "application/xml", "application/toml", "application/xhtml+xml", "image/svg+xml"}):
        return guessed
    if guessed and has_audio_header(data, guessed):
        return guessed
    head = data[:512]
    img = sniff_mime(head)
    if img is not None:
        return img
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        if ext in _ZIP_CONTAINER_EXTS:
            return _EXTRA_MIME.get(ext) or mimetypes.guess_type(name, strict=False)[0] or "application/zip"
        return "application/zip"
    if head.startswith(b"\x1f\x8b"):
        return "application/gzip"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "application/x-7z-compressed"
    if head.startswith(b"Rar!\x1a\x07"):
        return "application/vnd.rar"
    if ext != ".m4a" and len(head) >= 12 and head[4:8] == b"ftyp":
        return "video/mp4"
    if ext != ".weba" and head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if head.startswith(b"\x00asm"):
        return "application/wasm"
    # An audio extension alone is insufficient for the card's inline player.
    if guessed and not guessed.startswith("audio/"):
        return guessed
    if head and b"\x00" not in head:
        # Trim up to 3 trailing bytes in case the sample cut a multibyte UTF-8 sequence.
        for trim in range(min(4, len(head))):
            sample = head[:-trim] if trim else head
            try:
                sample.decode("utf-8")
                return "text/plain"
            except UnicodeDecodeError:
                continue
    return "application/octet-stream"


def _clean_name(name: str) -> str:
    return _BIDI_CONTROLS.sub("", name or "")[:200] or "file"


def clean_caption(caption: Any) -> str:
    """One line without brackets or backslashes, so it cannot break the markdown
    image `![caption](gamachine-file:id)` or link `[📎 name](gamachine-file:id)`."""
    text = caption if isinstance(caption, str) else ""
    for ch in "[]\\":
        text = text.replace(ch, " ")
    return " ".join(text.split())[:CAPTION_MAX].strip()


def _root(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), FOLDER)


def _folder(db_path: str, conversation_id: int) -> str:
    return os.path.join(_root(db_path), str(int(conversation_id)))


def file_path(db_path: str, record: Dict[str, Any]) -> str:
    kind = record.get("kind") or KIND_IMAGE
    ext = _EXT.get(record["mime"], ".bin") if kind == KIND_IMAGE else ".bin"
    return os.path.join(_folder(db_path, record["conversation_id"]), record["id"] + ext)


def _is_local_path(path: str) -> bool:
    """A plain absolute path on a local disk, decided from the text alone.

    Mixed slashes such as `\\/host/share` or `/\\host\\share` passed a
    starts-with check yet Windows opens them as UNC paths, and touching a UNC
    path sends the user's NTLM hash to that host (measured 4 Nov 2026). So the
    drive part must be exactly one letter, after normalising the slashes, and a
    mapped network drive is refused too.
    """
    if os.name != "nt":
        return path.startswith("/") and not path.startswith("//")
    norm = path.replace("/", "\\")
    drive, rest = ntpath.splitdrive(norm)
    if not re.fullmatch(r"[A-Za-z]:", drive) or not rest.startswith("\\"):
        return False
    try:
        import ctypes
        # DRIVE_REMOTE = 4: a letter mapped to a network share.
        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") != 4
    except Exception:
        return False


def _in_data_tree(path: str, real: str, db_path: str) -> bool:
    source = Path(os.path.abspath(path))
    target = Path(real)
    for root in (Path.home() / ".unity_architect_ai", Path(os.path.abspath(db_path)).parent):
        if source.is_relative_to(root) or target.is_relative_to(root.resolve()):
            return True
    return False


def _read_source(path: Any, db_path: str, max_bytes: int = MAX_BYTES) -> Tuple[Optional[bytes], Optional[str]]:
    """The source's bytes, or a refusal code. The file is opened once and every
    check runs on that descriptor, so the path cannot be swapped in between."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        return None, "bad_path"
    path = path.strip()
    # Before any call that touches the file system (the secret check stats the path).
    if not _is_local_path(path):
        return None, "bad_path"
    try:
        real = os.path.realpath(path)
        # A junction or symlink can still lead to a share: judge where it resolved to.
        if not _is_local_path(real):
            return None, "bad_path"
        if (_in_data_tree(path, real, db_path) or action_risk.gamachine_secret_target(path)
                or action_risk.gamachine_secret_target(real)):
            return None, "secret"
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(real, flags)
    except OSError:
        return None, "not_found"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            return None, "not_file"
        # The descriptor must be the file that was checked, not one swapped in since.
        checked = os.stat(real)
        if (info.st_dev, info.st_ino) != (checked.st_dev, checked.st_ino):
            return None, "not_file"
        if info.st_size > max_bytes:
            return None, "too_large"
        with os.fdopen(fd, "rb", closefd=False) as src:
            data = src.read(max_bytes + 1)
    except OSError:
        return None, "not_found"
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        return None, "too_large"
    return data, None


def _check_decodes(data: bytes) -> Optional[str]:
    """None when the bytes are a whole image of a sane size, else a refusal code.
    The size comes from the header, before anything is decoded."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > MAX_PIXELS:
                return "too_many_pixels"
            img.verify()
        # verify() leaves the image unusable and does not read the pixel data.
        with Image.open(io.BytesIO(data)) as img:
            img.load()
    except Image.DecompressionBombError:
        return "too_many_pixels"
    except Exception:
        return "not_image"
    return None


def markdown(record: Dict[str, Any]) -> str:
    if (record.get("kind") or KIND_IMAGE) == KIND_FILE:
        label = clean_caption(record.get("name") or "") or "dosya"
        caption = clean_caption(record.get("caption") or "")
        text = f"📎 {label} — {caption}" if caption else f"📎 {label}"
        return f"[{text}](gamachine-file:{record['id']})"
    return f"![{record['caption']}](gamachine-file:{record['id']})"


def add_file(db: Any, conversation_id: int, src_path: Any, caption: Any = "",
             post: bool = False, kind: str = KIND_IMAGE) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Check and copy an image (`kind='image'`) or arbitrary file (`kind='file'`) into
    the chat's folder: (record, None), or (None, refusal code).

    With `post` the chat's message (`![caption](gamachine-file:id)` for images,
    `[📎 name](gamachine-file:id)` for files) is written in the same transaction as
    the row, after checking that the chat still exists ("gone" if not), so a deleted
    chat cannot get a row back and `prune_unreferenced` cannot take this file before
    its message exists. The record then carries `message_id` and `created_at`.
    """
    if kind not in KINDS:
        return None, "bad_kind"
    cap = MAX_FILE_BYTES if kind == KIND_FILE else MAX_BYTES
    data, reason = _read_source(src_path, db.db_path, max_bytes=cap)
    if reason:
        return None, reason
    name = _clean_name(os.path.basename(src_path.strip().replace("\\", "/")))
    if kind == KIND_IMAGE:
        mime = sniff_mime(data[:16])
        if mime is None:
            return None, "not_image"
        reason = _check_decodes(data)
        if reason:
            return None, reason
    else:
        mime = sniff_file_mime(data, name)
    record = {
        "id": str(uuid.uuid4()), "conversation_id": int(conversation_id),
        "name": name,
        "caption": clean_caption(caption), "mime": mime, "size": len(data), "created": time.time(),
        "kind": kind,
    }
    folder = _folder(db.db_path, conversation_id)
    final = file_path(db.db_path, record)
    temp = os.path.join(folder, record["id"] + ".tmp")
    # One writer at a time, so two files cannot both pass the quota check.
    with _lock:
        try:
            with closing(sqlite3.connect(db.db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                if post and conn.execute("SELECT 1 FROM conversations WHERE id = ?",
                                         (record["conversation_id"],)).fetchone() is None:
                    return None, "gone"
                used = conn.execute("SELECT COALESCE(SUM(size), 0) FROM chat_files WHERE conversation_id = ?",
                                    (record["conversation_id"],)).fetchone()[0]
                if used + record["size"] > QUOTA_BYTES:
                    return None, "quota"
                os.makedirs(folder, exist_ok=True)
                with open(temp, "wb") as out:
                    out.write(data)
                os.replace(temp, final)
                try:
                    with conn:
                        conn.execute(
                            "INSERT INTO chat_files (id, conversation_id, name, caption, mime, size, created, kind) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (record["id"], record["conversation_id"], record["name"], record["caption"],
                             record["mime"], record["size"], record["created"], record["kind"]))
                        if post:
                            record["message_id"], record["created_at"] = db.insert_message_in(
                                conn, record["conversation_id"], "assistant", markdown(record))
                except sqlite3.Error:
                    os.unlink(final)
                    raise
        except (OSError, sqlite3.Error) as e:
            logger.warning("[chat_files] store failed: %s", e)
            for leftover in (temp, final):
                try:
                    os.unlink(leftover)
                except OSError:
                    pass
            return None, "failed"
    return record, None


_REF = re.compile(r"gamachine-file:([A-Za-z0-9-]{8,64})")
_COLUMNS = ("id", "conversation_id", "name", "caption", "mime", "size", "created", "kind")


def copy_for_branch(conn: sqlite3.Connection, db_path: str, source_id: int, new_id: int,
                    made: List[str]) -> None:
    """Give the branch `new_id` its own copy of every image its copied messages
    show (new id, new file, markdown rewritten, rows counted in its quota), so
    deleting the source chat cannot take the branch's pictures. Runs in the
    caller's transaction; the files made are appended to `made`, for the caller
    to remove if that transaction fails. An image whose file is gone keeps its
    old id."""
    fresh: Dict[str, str] = {}
    rows = conn.execute("SELECT id, content FROM messages WHERE conversation_id = ? "
                        "AND content LIKE '%gamachine-file:%'", (new_id,)).fetchall()

    def swap(match):
        old = match.group(1)
        if old not in fresh:
            fresh[old] = _clone(conn, db_path, source_id, new_id, old, made) or old
        return "gamachine-file:" + fresh[old]

    for message_id, content in rows:
        rewritten = _REF.sub(swap, content or "")
        if rewritten != content:
            conn.execute("UPDATE messages SET content = ? WHERE id = ?", (rewritten, message_id))


def _clone(conn: sqlite3.Connection, db_path: str, source_id: int, new_id: int,
           old: str, made: List[str]) -> Optional[str]:
    row = conn.execute("SELECT " + ", ".join(_COLUMNS) + " FROM chat_files WHERE id = ? AND conversation_id = ?",
                       (old, source_id)).fetchone()
    if row is None:
        return None
    record = dict(zip(_COLUMNS, row))
    record["name"] = _clean_name(record["name"])
    src = file_path(db_path, record)
    record["id"], record["conversation_id"] = str(uuid.uuid4()), int(new_id)
    dst = file_path(db_path, record)
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError as e:
        # Keeping the source's id would leave the branch pointing at a file its
        # source owns, gone with that chat's next delete or compaction. Fail the
        # branch instead; create_branch rolls back and removes the copies made.
        logger.warning("[chat_files] branch copy of %s failed: %s", old, e)
        raise
    made.append(dst)
    placeholders = ", ".join("?" for _ in _COLUMNS)
    conn.execute("INSERT INTO chat_files (" + ", ".join(_COLUMNS) + ") VALUES (" + placeholders + ")",
                 tuple(record[c] for c in _COLUMNS))
    return record["id"]


def _is_reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _plain_directory(path: str) -> bool:
    info = os.lstat(path)
    return stat.S_ISDIR(info.st_mode) and not _is_reparse_point(info)


def _plain_blob(root: str, path: str) -> Optional[os.stat_result]:
    folder = os.path.dirname(path)
    if os.path.dirname(folder) != root or not (_plain_directory(root) and _plain_directory(folder)):
        return None
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
        return None
    if not Path(os.path.realpath(path, strict=True)).is_relative_to(os.path.realpath(root, strict=True)):
        return None
    return info


def discard_files(db_path: str, paths: Iterable[str]) -> None:
    root = _root(db_path)
    for path in paths:
        try:
            if _plain_blob(root, path) is not None:
                os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning("[chat_files] deferred removal of %s: %s", path, e)


def sweep_orphans(db_path: str) -> None:
    """Retry failed prunes and chat deletions at startup, including after a crash."""
    root = _root(db_path)
    if not os.path.isdir(root):
        return

    try:
        if not _plain_directory(root):
            return
        with _lock, closing(sqlite3.connect(db_path)) as conn:
            # A store or branch transaction can create the file before its row.
            conn.execute("BEGIN IMMEDIATE")
            for folder in os.scandir(root):
                if not re.fullmatch(r"[0-9]+", folder.name) or not _plain_directory(folder.path):
                    continue
                live = {row[0] for row in conn.execute(
                    "SELECT id FROM chat_files WHERE conversation_id = ?", (folder.name,))}
                for entry in os.scandir(folder.path):
                    stem, ext = os.path.splitext(entry.name)
                    if (stem not in live and (ext in (".bin", ".tmp") or ext in _EXT.values())
                            and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", stem)
                            and entry.is_file(follow_symlinks=False)):
                        discard_files(db_path, [entry.path])
                if not live:
                    try:
                        os.rmdir(folder.path)
                    except OSError:
                        pass  # Still locked or contains unrelated files.
    except (OSError, sqlite3.Error) as e:
        logger.warning("[chat_files] orphan cleanup failed: %s", e)


def prune_unreferenced(db_path: str, conversation_id: int) -> None:
    """Delete the chat's images that none of its messages shows any more (a
    compaction removes the messages, not the files). Failures are logged."""
    gone: List[str] = []
    try:
        with _lock, closing(sqlite3.connect(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            shown = set()
            for (content,) in conn.execute("SELECT content FROM messages WHERE conversation_id = ? "
                                           "AND content LIKE '%gamachine-file:%'", (conversation_id,)):
                shown.update(_REF.findall(content or ""))
            rows = conn.execute("SELECT " + ", ".join(_COLUMNS) + " FROM chat_files WHERE conversation_id = ?",
                                (conversation_id,)).fetchall()
            with conn:
                for row in rows:
                    if row[0] not in shown:
                        conn.execute("DELETE FROM chat_files WHERE id = ?", (row[0],))
                        gone.append(file_path(db_path, dict(zip(_COLUMNS, row))))
    except (OSError, sqlite3.Error) as e:
        logger.warning("[chat_files] prune failed: %s", e)
    else:
        discard_files(db_path, gone)


def get_file(db: Any, file_id: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(file_id, str):
        return None
    with closing(sqlite3.connect(db.db_path)) as conn:
        row = conn.execute(
            "SELECT " + ", ".join(_COLUMNS) + " FROM chat_files WHERE id = ?",
            (file_id,)).fetchone()
    if row is None:
        return None
    rec = dict(zip(_COLUMNS, row))
    rec["name"] = _clean_name(rec["name"])
    rec["kind"] = rec.get("kind") or KIND_IMAGE
    return rec


def stored_file_details(db_path: str, record: Dict[str, Any]) -> Tuple[str, int, str]:
    """Recheck MIME for stored audio candidates before exposing metadata or bytes."""
    path = file_path(db_path, record)
    info = _plain_blob(_root(db_path), path)
    if info is None:
        raise FileNotFoundError(path)
    mime = record["mime"] or "application/octet-stream"
    if mime.split(";", 1)[0].strip().lower().startswith("audio/"):
        mime = "application/octet-stream"
        if 0 < info.st_size <= MAX_FILE_BYTES:
            # Read the needed headers even when a container stores them after the audio data.
            with open(path, "rb") as stored, mmap(stored.fileno(), 0, access=ACCESS_READ) as data:
                mime = sniff_file_mime(data, record["name"])
    return path, info.st_size, mime


# Header walks over millions of records took 2-16 s in the parser audit.
# This allows a 30 MiB GIF's full-size data sub-blocks (about 123,000).
_IMAGE_HEADER_WORK_LIMIT = 131_072
# Browsers decode an animation frame by frame, so MAX_PIXELS guards memory and this only stops
# absurd totals. 160 million refused ordinary screen recordings: 1920x1080 with 407 frames in
# 8 MB (28 of 378 real GIFs, 21 Dec 2026).
_MAX_ANIMATION_PIXELS = 50 * MAX_PIXELS


class _HeaderBudget:
    def __init__(self):
        self.remaining = _IMAGE_HEADER_WORK_LIMIT

    def use(self, units=1):
        if self.remaining < units:
            raise ValueError("Image header work limit exceeded")
        self.remaining -= units


class _JpegHeaderReader(io.BufferedReader):
    def __init__(self, raw, budget):
        super().__init__(raw)
        self.budget = budget

    def read(self, size=-1):
        self.budget.use()
        return super().read(size)


def _gif_inline_ok(data: mmap, budget: _HeaderBudget) -> bool:
    width, height = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    pixels = width * height
    if not 0 < pixels <= MAX_PIXELS:
        return False

    # GIF has no frame count in its screen header. Walk the frame descriptors
    # and skip the compressed sub-blocks without loading any image data.
    def color_table_size(flags):
        return 3 << ((flags & 7) + 1) if flags & 128 else 0

    offset = 13 + color_table_size(data[10])
    frames = 0
    while offset < len(data):
        budget.use()
        block = data[offset]
        offset += 1
        if block == 0x3B:  # trailer
            return frames > 0
        if block == 0x21:  # extension label
            offset += 1
        elif block == 0x2C:
            left, top, cols, rows = (
                int.from_bytes(data[pos:pos + 2], "little") for pos in range(offset, offset + 8, 2))
            if not (cols and rows):
                return False
            # Some encoders leave the logical screen smaller than the actual frame.
            width = max(width, left + cols)
            height = max(height, top + rows)
            pixels = width * height
            frames += 1
            if pixels > MAX_PIXELS or frames * pixels > _MAX_ANIMATION_PIXELS:
                return False
            offset += 9 + color_table_size(data[offset + 8]) + 1  # skip LZW code size
            if data[offset] == 0:
                return False
        else:
            return False
        while data[offset]:
            budget.use()
            offset += data[offset] + 1
        offset += 1
    return frames > 0


def _webp_chunks(data: mmap, offset: int, end: int, budget: _HeaderBudget):
    while offset + 8 <= end:
        budget.use()
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        start = offset + 8
        next_chunk = start + size + (size & 1)
        if next_chunk > end:
            break
        yield data[offset:offset + 4], start, size
        offset = next_chunk
    if offset != end:
        raise ValueError("Truncated WebP chunk")


def _webp_frame_size(data: mmap, tag: bytes, start: int, size: int):
    if (tag == b"VP8 " and size >= 10 and not data[start] & 1
            and data[start + 3:start + 6] == b"\x9d\x01\x2a"):
        return (int.from_bytes(data[start + 6:start + 8], "little") & 0x3FFF,
                int.from_bytes(data[start + 8:start + 10], "little") & 0x3FFF)
    if tag == b"VP8L" and size >= 5 and data[start] == 0x2F:
        bits = int.from_bytes(data[start + 1:start + 5], "little")
        if bits >> 29 == 0:
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return 0, 0


def _webp_inline_ok(data: mmap, budget: _HeaderBudget) -> bool:
    # Pillow's WebP animation decoder can allocate the canvas at Image.open().
    # Read the RIFF and frame headers directly to avoid touching that buffer.
    end = 8 + int.from_bytes(data[4:8], "little")
    if not 12 < end <= len(data):
        return False

    def u24(start):
        return int.from_bytes(data[start:start + 3], "little")

    canvas = None
    animated = False
    frames = 0
    for tag, start, size in _webp_chunks(data, 12, end, budget):
        if tag == b"VP8X":
            if start != 20 or size != 10:
                return False
            canvas = u24(start + 4) + 1, u24(start + 7) + 1
            if canvas[0] * canvas[1] > MAX_PIXELS:
                return False
            animated = bool(data[start] & 2)
        elif tag == b"ANMF":
            if not animated or size <= 16:
                return False
            width, height = u24(start + 6) + 1, u24(start + 9) + 1
            if u24(start) * 2 + width > canvas[0] or u24(start + 3) * 2 + height > canvas[1]:
                return False
            frame_sizes = [
                _webp_frame_size(data, inner, pos, length)
                for inner, pos, length in _webp_chunks(data, start + 16, start + size, budget)
                if inner in (b"VP8 ", b"VP8L")
            ]
            if frame_sizes != [(width, height)]:
                return False
            frames += 1
            if frames * canvas[0] * canvas[1] > _MAX_ANIMATION_PIXELS:
                return False
        elif tag in (b"VP8 ", b"VP8L"):
            if animated or frames:
                return False
            width, height = _webp_frame_size(data, tag, start, size)
            if not 0 < width * height <= MAX_PIXELS or (canvas is not None and canvas != (width, height)):
                return False
            frames += 1
    return frames > 0


def _png_frame_count(data: mmap, budget: _HeaderBudget) -> int:
    offset = 8
    declared = None
    frames = 0
    has_image_data = False
    separate_default = False
    while offset + 12 <= len(data):
        # Pillow also interprets the metadata and verifies chunk CRCs.
        budget.use(8)
        size = int.from_bytes(data[offset:offset + 4], "big")
        tag = data[offset + 4:offset + 8]
        start = offset + 8
        offset = start + size + 4  # payload and CRC
        if offset > len(data):
            break
        if tag == b"acTL":
            if declared is not None or has_image_data or size != 8:
                raise ValueError("Invalid PNG animation control")
            declared = int.from_bytes(data[start:start + 4], "big")
        elif tag == b"fcTL":
            if frames == 0:
                separate_default = has_image_data
            frames += 1
        elif tag == b"IDAT":
            has_image_data = True
        elif tag == b"IEND":
            if has_image_data and declared is None and frames == 0:
                return 1
            if has_image_data and frames > 0 and declared == frames:
                return frames + int(separate_default)
            break
    raise ValueError("Incomplete PNG image or animation")


def image_inline_ok(path: str, mime: str) -> bool:
    """Read dimensions and animation structure without decoding image pixels."""
    if mime not in _EXT:
        return False
    from PIL import Image

    try:
        budget = _HeaderBudget()
        with open(path, "rb", buffering=0) as source:
            if not 0 < os.fstat(source.fileno()).st_size <= MAX_FILE_BYTES:
                return False
            head = source.read(24)
            if sniff_mime(head) != mime:
                return False
            if mime == "image/jpeg":
                source.seek(0)
                with _JpegHeaderReader(source, budget) as reader, Image.open(reader, formats=["JPEG"]) as image:
                    image.verify()
                    return 0 < image.width * image.height <= MAX_PIXELS

            with mmap(source.fileno(), 0, access=ACCESS_READ) as data:
                if mime == "image/gif":
                    return _gif_inline_ok(data, budget)
                if mime == "image/webp":
                    return _webp_inline_ok(data, budget)
                if len(head) < 24 or head[8:16] != b"\x00\x00\x00\x0dIHDR":
                    return False
                width = int.from_bytes(head[16:20], "big")
                height = int.from_bytes(head[20:24], "big")
                pixels = width * height
                if not 0 < pixels <= MAX_PIXELS or pixels * _png_frame_count(data, budget) > _MAX_ANIMATION_PIXELS:
                    return False
                with Image.open(data, formats=["PNG"]) as image:
                    image.verify()
                    return True
    except (OSError, ValueError, SyntaxError, IndexError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as error:
        # A failed read says nothing about the picture, so it must not be cached as a refusal.
        # Pillow's own format errors are OSErrors without an errno.
        if isinstance(error, OSError) and error.errno is not None:
            raise
        return False


@lru_cache(maxsize=256)
def _stored_image_inline_ok(path: str, size: int, mtime_ns: int, mime: str) -> bool:
    return image_inline_ok(path, mime)


def stored_file_metadata(db_path: str, record: Dict[str, Any]) -> Tuple[str, bool]:
    path, size, mime = stored_file_details(db_path, record)
    if mime not in _EXT or not 0 < size <= MAX_FILE_BYTES:
        return mime, False
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
        return mime, False
    try:
        return mime, _stored_image_inline_ok(path, info.st_size, info.st_mtime_ns, mime)
    except OSError:
        return mime, False


def stored_pdf_path(db_path: str, record: Dict[str, Any]) -> str:
    path = file_path(db_path, record)
    if record["kind"] != KIND_FILE or _plain_blob(_root(db_path), path) is None:
        raise FileNotFoundError(path)
    return path


def _to_8bit(img: Any) -> Any:
    """16-bit and float grayscale to 8-bit `L`; `convert("RGB")` alone clips them to white."""
    if img.mode.startswith("I;16"):
        return img.point(lambda v: v * (1 / 256)).convert("L")
    if img.mode in ("I", "F"):
        low, high = img.getextrema()
        if low >= 0 and high <= 255:
            return img.convert("L")
        scale = 1 / 256 if img.mode == "I" and low >= 0 and high <= 65535 else 255 / max(high - low, 1)
        offset = 0 if scale == 1 / 256 else -low * scale
        return img.point(lambda v: v * scale + offset).convert("L")
    return img


def _shrink(data: bytes, max_bytes: int) -> Optional[bytes]:
    """The image as a JPEG of at most `max_bytes`, trying smaller sides and lower
    quality in turn; None when none fits (or the image cannot be decoded)."""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > MAX_PIXELS:
                return None
            img.seek(0)
            if img.format == "JPEG":
                # The decoder reads it at a fraction of the size when that is enough.
                img.draft("RGB", (1600, 1600))
            img.load()
            small = ImageOps.exif_transpose(_to_8bit(img))
            small.thumbnail((1600, 1600))
            if small.mode in ("RGBA", "LA", "P", "PA"):
                rgba = small.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
            else:
                flat = small.convert("RGB")
        for side in (1600, 1200, 900):
            small = flat.copy()
            small.thumbnail((side, side))
            for quality in (85, 70):
                out = io.BytesIO()
                small.save(out, "JPEG", quality=quality)
                if out.tell() <= max_bytes:
                    return out.getvalue()
    except Exception as e:
        logger.warning("[chat_files] re-encode failed: %s", e)
    return None


def read_image(db: Any, record: Dict[str, Any], max_bytes: Optional[int] = None) -> Tuple[Optional[bytes], str]:
    """(bytes, mime) of a stored image; with `max_bytes` smaller than the file,
    a re-encoded JPEG that fits, else (None, mime) for "does not fit"."""
    try:
        with open(file_path(db.db_path, record), "rb") as f:
            data = f.read()
    except OSError:
        return None, record["mime"]
    if max_bytes is None or len(data) <= max_bytes:
        return data, record["mime"]
    return _shrink(data, max_bytes), "image/jpeg"


def remove_folders(db_path: str, conversation_ids: Iterable[int]) -> None:
    """Delete the picture folders of deleted chats. Only a folder this module made
    (a number under chat_files/) is touched; a failure is logged, never raised."""
    from pdf_preview import forget_folder

    root = _root(db_path)
    for cid in conversation_ids:
        folder = _folder(db_path, cid)
        try:
            if not _plain_directory(root):
                return
            info = os.lstat(folder)
            if os.name == "nt" and getattr(info, "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT:
                os.rmdir(folder)  # Windows removes a junction entry with rmdir.
            elif stat.S_ISLNK(info.st_mode):
                os.unlink(folder)
            elif stat.S_ISDIR(info.st_mode) and not _is_reparse_point(info):
                shutil.rmtree(folder)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning("[chat_files] could not remove %s: %s", folder, e)
        finally:
            forget_folder(folder)
