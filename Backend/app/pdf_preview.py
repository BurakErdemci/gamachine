"""PDF preview subprocess, wire format, and bounded cache."""
import io
import json
import math
import os
import subprocess
import sys
import threading
from collections import OrderedDict
from contextlib import closing
from pathlib import Path

from spawn_env import build_spawn_env

MAX_PIXELS = 8_000_000
MIN_WIDTH = 200
MAX_WIDTH = 2000
DEFAULT_WIDTH = 1000
CHILD_TIMEOUT = 20
CHILD_SELF_TIMEOUT = 25
# A child takes about 0.25 s a page (8 real PDFs, 21 Dec 2026): two cards on screen or a page
# fetched ahead should wait their turn, not fail.
BUSY_WAIT = 3
_CACHE_BYTES = 32 * 1024 * 1024
_CACHE_ENTRIES = 256
_child_lock = threading.Lock()
_cache_lock = threading.Lock()
_cache = OrderedDict()


def _pdf_signature(path):
    with open(path, "rb") as source:
        if source.read(5) != b"%PDF-":
            raise FileNotFoundError(path)
        stat = os.fstat(source.fileno())
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def forget_folder(folder):
    with _cache_lock:
        for key in list(_cache):
            if os.path.dirname(key[0]) == folder:
                del _cache[key]


def _cached_preview(path, page, width, max_bytes):
    with _cache_lock:
        try:
            signature = _pdf_signature(path)
        except OSError:
            signature = None
        for key in list(_cache):
            if key[0] == path and key[1] != signature:
                del _cache[key]
        if signature is None:
            raise FileNotFoundError(path)
        key = (path, signature, page, width, max_bytes)
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
        return key, cached


def preview(path: str, page: int | None = None, width: int = DEFAULT_WIDTH,
            max_bytes: int | None = None) -> tuple[int | bytes | None, str | None]:
    """Return a page count or JPEG, or a refusal code. Missing PDFs raise FileNotFoundError."""
    width = max(MIN_WIDTH, min(MAX_WIDTH, width)) if page is not None else DEFAULT_WIDTH
    _, cached = _cached_preview(path, page, width, max_bytes)
    if cached is not None:
        return cached, None
    if not _child_lock.acquire(timeout=BUSY_WAIT):
        return None, "busy"
    try:
        # A concurrent request may have completed while this request waited.
        key, cached = _cached_preview(path, page, width, max_bytes)
        if cached is not None:
            return cached, None
        result, error = _run_child(path, page, width, max_bytes)
        with _cache_lock:
            if _pdf_signature(path) != key[1]:
                raise FileNotFoundError(path)
            if result is not None:
                _cache[key] = result
                total = sum(len(data) for data in _cache.values() if isinstance(data, bytes))
                while total > _CACHE_BYTES or len(_cache) > _CACHE_ENTRIES:
                    _, evicted = _cache.popitem(last=False)
                    if isinstance(evicted, bytes):
                        total -= len(evicted)
        return result, error
    finally:
        _child_lock.release()


def _child_command(path, page, width, max_bytes):
    argv = [sys.executable]
    if not getattr(sys, "frozen", False):
        argv += ["-B", str(Path(__file__).with_name("main.py"))]
    argv += ["pdf-preview", path, "info" if page is None else str(page), str(width)]
    if max_bytes is not None:
        argv.append(str(max_bytes))
    return argv


def _run_child(path, page, width, max_bytes):
    try:
        # subprocess.run kills and reaps this Popen instance on timeout.
        child = subprocess.run(
            _child_command(path, page, width, max_bytes),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=CHILD_TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=build_spawn_env(),
        )
        if child.returncode != 0:
            return None, "unreadable"
        if page is not None and child.stdout.startswith(b"\xff\xd8\xff"):
            if max_bytes is None or len(child.stdout) <= max_bytes:
                return child.stdout, None
            return None, "unreadable"
        message = json.loads(child.stdout)
        if page is None and type(message.get("pages")) is int and message["pages"] > 0:
            return message["pages"], None
        if message.get("error") in ("encrypted", "unreadable", "page_not_found"):
            return None, message["error"]
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, ValueError, AttributeError):
        pass
    return None, "unreadable"


def _raster_size(page, target_width):
    left, bottom, right, top = page.get_bbox()
    w, h = page.get_size()
    if (not all(math.isfinite(x) for x in (left, bottom, right, top, w, h))
            or right <= left or top <= bottom or w <= 0 or h <= 0):
        raise ValueError("Invalid PDF page box")
    # JPEG has its own dimension limit. A subpixel axis still gets one pixel.
    max_height = 65_500
    scale = min(target_width / w, max_height / h, math.sqrt(MAX_PIXELS / (w * h)))
    cols = max(1, min(target_width, round(w * scale)))
    rows = max(1, min(max_height, MAX_PIXELS // cols, round(h * scale)))
    return cols, rows


def _jpeg(image, max_bytes):
    # Exhaust the quality steps before halving the dimensions.
    for quality in (85, 70, 55, 40):
        with io.BytesIO() as output:
            image.save(output, "JPEG", quality=quality, optimize=True)
            if max_bytes is None or output.tell() <= max_bytes:
                return output.getvalue()
    if image.size == (1, 1):
        return None
    with image.resize((max(1, image.width // 2), max(1, image.height // 2))) as smaller:
        return _jpeg(smaller, max_bytes)


def _read_pdf(path, request, width, max_bytes):
    # The normal backend only imports this module's subprocess and cache code.
    import pypdfium2 as pdfium
    from pypdfium2 import raw

    try:
        # A file that only restricts printing or copying opens without a password, as in any
        # reader; one that needs a password raises FPDF_ERR_PASSWORD here.
        with closing(pdfium.PdfDocument(path)) as doc:
            count = len(doc)
            if request == "info":
                return {"pages": count}
            index = int(request) - 1
            if not 0 <= index < count:
                return {"error": "page_not_found"}
            with closing(doc[index]) as page:
                cols, rows = _raster_size(page, width)
                # Render only page content. There is no form environment or script action.
                with closing(pdfium.PdfBitmap.new_native(cols, rows, raw.FPDFBitmap_BGR)) as bitmap:
                    bitmap.fill_rect((255, 255, 255, 255), 0, 0, cols, rows)
                    raw.FPDF_RenderPageBitmap(
                        bitmap, page, 0, 0, cols, rows, 0, raw.FPDF_RENDER_LIMITEDIMAGECACHE)
                    with bitmap.to_pil() as image:
                        return _jpeg(image, max_bytes) or {"error": "unreadable"}
    except pdfium.PdfiumError as exc:
        if exc.err_code in (raw.FPDF_ERR_PASSWORD, raw.FPDF_ERR_SECURITY):
            return {"error": "encrypted"}
        return {"error": "unreadable"}


def child_main():
    """Write one JSON result or JPEG to stdout for the parent process."""
    # The parent's subprocess timeout cannot reap this child after the parent exits.
    watchdog = threading.Timer(CHILD_SELF_TIMEOUT, os._exit, args=(1,))
    watchdog.daemon = True
    watchdog.start()
    try:
        try:
            path, request, width, *args = sys.argv[1:]
            width = max(MIN_WIDTH, min(MAX_WIDTH, int(width)))
            max_bytes = int(args[0]) if args else None
            result = _read_pdf(path, request, width, max_bytes)
        except Exception:
            result = {"error": "unreadable"}
        stdout = sys.stdout.buffer
        stdout.write(result if isinstance(result, bytes) else json.dumps(result).encode("ascii"))
        stdout.flush()
        return 0
    finally:
        watchdog.cancel()
