"""PDF preview routes, child isolation and attachment lifecycle."""
import hashlib
import io
import runpy
import struct
import subprocess
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import chat_files
import pdf_preview
from remote import ui_dispatch
from .test_chat_files import env, _write  # noqa: F401 (shared route fixture)

TOKEN = {"X-Session-Token": "pdf-preview-test"}


@pytest.fixture(autouse=True)
def require_token(monkeypatch):
    monkeypatch.setenv("LOCAL_APP_TOKEN", TOKEN["X-Session-Token"])


def _pdf(width=612, height=792, pages=2, encrypted=False):
    page_ids = " ".join(f"{n} 0 R" for n in range(3, 3 + pages))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {pages} /Kids [{page_ids}] >>".encode(),
    ]
    streams = []
    for index in range(pages):
        color = "0.8 0.4 0.15" if index % 2 == 0 else "0.15 0.4 0.8"
        stream = f"{color} rg 20 20 200 200 re f\n".encode()
        contents = 3 + pages + index
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] /Contents {contents} 0 R >>".encode())
        streams.append(b"<< /Length %d >>\nstream\n%sendstream" % (len(stream), stream))
    objects += streams
    encryption_entry = b""
    if encrypted:
        # A Standard security dictionary with entries that reject an empty password.
        objects.append(b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <"
                       + b"11" * 32 + b"> /U <" + b"22" * 32 + b"> >>")
        document_id = b"<" + b"33" * 16 + b">"
        encryption_entry = b" /Encrypt %d 0 R /ID [%s %s]" % (len(objects), document_id, document_id)
    output = io.BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(output.tell())
        output.write(b"%d 0 obj\n%s\nendobj\n" % (index, obj))
    xref = output.tell()
    output.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        output.write(b"%010d 00000 n \n" % offset)
    output.write(b"trailer\n<< /Size %d /Root 1 0 R%s >>\nstartxref\n%d\n%%%%EOF\n"
                 % (len(objects) + 1, encryption_entry, xref))
    return output.getvalue()


def _rc4(key, data):
    box, j = list(range(256)), 0
    for i in range(256):
        j = (j + box[i] + key[i % len(key)]) % 256
        box[i], box[j] = box[j], box[i]
    out, i, j = bytearray(), 0, 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + box[i]) % 256
        box[i], box[j] = box[j], box[i]
        out.append(byte ^ box[(box[i] + box[j]) % 256])
    return bytes(out)


def _restricted_pdf():
    """Encrypted with an owner password only: every reader opens it, printing is restricted."""
    padding = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")
    # Algorithms 2 and 4 of the PDF standard security handler, revision 2, empty user password.
    key = hashlib.md5(padding + b"\x11" * 32 + struct.pack("<i", -4) + b"\x33" * 16).digest()[:5]
    return _pdf(encrypted=True).replace(b"22" * 32, _rc4(key, padding).hex().encode())


def _share(env, payload, owner=1, name="report.pdf"):
    chat = env.db.create_conversation(owner, "PDF")
    path = _write(env, name, payload)
    if owner != 1:
        # The local API cannot add a file on behalf of this user.
        from chat_files import add_file
        record, reason = add_file(env.db, chat, path, kind="file")
        assert reason is None
        file_id = record["id"]
    else:
        response = env.client.post("/chat-files", headers=TOKEN, json={
            "path": path, "conversation_id": chat, "kind": "file",
        })
        assert response.status_code == 200, response.text
        file_id = response.json()["id"]
    return chat, f"/chat-files/{file_id}/pdf"


def _size(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.format == "JPEG"
        image.load()
        return image.size


def test_count_and_page_from_source_child(env):
    _, route = _share(env, _pdf(), name="document.txt")
    info = env.client.get(route, headers=TOKEN)
    assert info.status_code == 200
    assert info.json() == {"pages": 2}
    first = env.client.get(route + "/1", headers=TOKEN)
    assert _size(first) == (1000, 1294)
    with Image.open(io.BytesIO(first.content)) as image:
        red, green, blue = image.getpixel((100, 1200))
        assert red > green > blue

    page = env.client.get(route + "/2", headers=TOKEN)
    assert _size(page) == (1000, 1294)
    with Image.open(io.BytesIO(page.content)) as image:
        red, green, blue = image.getpixel((100, 1200))
        assert red < green < blue
    for response in (info, page):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "private, max-age=3600"
        assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert env.client.get(route + "/3", headers=TOKEN).status_code == 404
    assert env.client.get(route + "/0", headers=TOKEN).status_code == 404
    assert not any(name == "pypdfium2" or name.startswith("pypdfium2.") for name in sys.modules)


@pytest.mark.parametrize("requested, expected", [(-10, 200), (6000, 2000)])
def test_width_is_clamped(env, requested, expected):
    _, route = _share(env, _pdf())
    assert _size(env.client.get(f"{route}/1?width={requested}", headers=TOKEN))[0] == expected


def test_jpeg_shrinks_to_the_requested_wire_budget(env):
    _, route = _share(env, _pdf())
    full = env.client.get(route + "/1", headers=TOKEN)
    smaller = env.client.get(route + "/1?max_bytes=800", headers=TOKEN)
    assert len(smaller.content) <= 800 < len(full.content)
    assert _size(smaller)[0] < _size(full)[0]
    impossible = env.client.get(route + "/1?max_bytes=1", headers=TOKEN)
    assert impossible.status_code == 422
    assert impossible.json() == {"detail": "unreadable"}


@pytest.mark.parametrize("payload, refusal", [
    (_pdf(encrypted=True), "encrypted"),
    (b"%PDF-1.4\n1 0 obj\n", "unreadable"),
])
def test_bad_pdfs_return_refusal_codes(env, payload, refusal):
    _, route = _share(env, payload)
    info = env.client.get(route, headers=TOKEN)
    assert (info.status_code, info.json()) == (200, {"error": refusal})
    page = env.client.get(route + "/1", headers=TOKEN)
    assert (page.status_code, page.json()) == (422, {"detail": refusal})
    for response in (info, page):
        assert response.headers["cache-control"] == "no-store"


def test_a_pdf_that_only_restricts_printing_is_previewed(env):
    _, route = _share(env, _restricted_pdf())
    assert env.client.get(route, headers=TOKEN).json() == {"pages": 2}
    assert env.client.get(route + "/1", headers=TOKEN).headers["content-type"] == "image/jpeg"


def test_a_second_page_waits_for_the_first(env):
    _, route = _share(env, _pdf())
    pdf_preview._child_lock.acquire()
    threading.Timer(0.5, pdf_preview._child_lock.release).start()
    assert env.client.get(route + "/1", headers=TOKEN).status_code == 200


def test_pdf_extension_and_mime_are_not_enough(env):
    _, route = _share(env, b"Not PDF bytes")
    assert env.client.get(route, headers=TOKEN).status_code == 404
    assert env.client.get(route + "/1", headers=TOKEN).status_code == 404


def test_huge_page_box_has_bounded_raster(env):
    _, route = _share(env, _pdf(width=20_000_000, height=160_000_000))
    width, height = _size(env.client.get(route + "/1?width=2000", headers=TOKEN))
    assert 0 < width * height <= 8_000_000
    assert width < 2000
    assert 7.9 <= height / width <= 8.1


def test_tall_page_keeps_requested_width_within_pixel_budget(env):
    _, route = _share(env, _pdf(width=1000, height=60_000))
    assert _size(env.client.get(route + "/1?width=200", headers=TOKEN)) == (200, 12_000)


def test_frozen_child_uses_the_backend_executable(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert pdf_preview._child_command("stored.bin", 2, 1000, 480000) == [
        sys.executable, "pdf-preview", "stored.bin", "2", "1000", "480000",
    ]


def test_child_timeout_kills_only_preview_process(env, monkeypatch):
    _, route = _share(env, _pdf())
    popen = subprocess.Popen
    launched = []

    def track_child(*args, **kwargs):
        child = popen(*args, **kwargs)
        launched.append(child)
        return child

    sibling = popen(
        [sys.executable, "-B", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        monkeypatch.setattr(pdf_preview, "CHILD_TIMEOUT", 0.2)
        monkeypatch.setattr(pdf_preview, "_child_command", lambda *args: [
            sys.executable, "-B", "-c", "import time; time.sleep(30)",
        ])
        with monkeypatch.context() as scope:
            scope.setattr(pdf_preview.subprocess, "Popen", track_child)
            response = env.client.get(route, headers=TOKEN)
        assert (response.status_code, response.json()) == (200, {"error": "timeout"})
        assert response.headers["cache-control"] == "no-store"
        assert len(launched) == 1 and launched[0].poll() is not None
        assert sibling.poll() is None
        assert sibling.communicate(b"alive", timeout=5)[0] == b"alive"
    finally:
        if sibling.poll() is None:
            sibling.kill()
            sibling.communicate()


def test_busy_and_unreadable_child_output(env, monkeypatch):
    _, route = _share(env, _pdf())
    monkeypatch.setattr(pdf_preview, "BUSY_WAIT", 0.05)
    with pdf_preview._child_lock:
        info = env.client.get(route, headers=TOKEN)
        page = env.client.get(route + "/1", headers=TOKEN)
    assert (info.status_code, info.json()) == (200, {"error": "busy"})
    assert (page.status_code, page.json()) == (503, {"detail": "busy"})
    for response in (info, page):
        assert response.headers["cache-control"] == "no-store"

    for child_code in ("raise SystemExit(7)", "print('invalid output')"):
        monkeypatch.setattr(pdf_preview, "_child_command", lambda *args: [
            sys.executable, "-B", "-c", child_code,
        ])
        response = env.client.get(route + "/1", headers=TOKEN)
        assert (response.status_code, response.json()) == (422, {"detail": "unreadable"})


def test_both_routes_require_token_and_owner(env):
    _, own = _share(env, _pdf())
    _, foreign = _share(env, _pdf(), owner=2)
    for suffix in ("", "/1"):
        assert env.client.get(own + suffix).status_code == 401
        assert env.client.get("/chat-files/missing/pdf" + suffix).status_code == 401
        assert env.client.get(foreign + suffix, headers=TOKEN).status_code == 403


def test_deleted_chat_never_serves_cached_info_or_page(env, monkeypatch):
    chat, route = _share(env, _pdf())
    assert env.client.get(route, headers=TOKEN).json() == {"pages": 2}
    original = env.client.get(route + "/1", headers=TOKEN)
    assert _size(original)[0] == 1000

    def unexpected_render(*args):
        pytest.fail("warm preview started another child")

    monkeypatch.setattr(pdf_preview, "_run_child", unexpected_render)
    assert env.client.get(route, headers=TOKEN).json() == {"pages": 2}
    assert env.client.get(route + "/1", headers=TOKEN).content == original.content

    env.db.delete_conversation(chat)
    assert env.client.get(route, headers=TOKEN).status_code == 404
    assert env.client.get(route + "/1", headers=TOKEN).status_code == 404
    file_id = route.split("/")[-2]
    assert not any(file_id in key[0] for key in pdf_preview._cache)


def test_remote_accepts_only_pdf_get_routes_with_numeric_pages():
    for path in ("/chat-files/id/pdf", "/chat-files/id/pdf/17"):
        assert ui_dispatch.http_allowed("GET", path)
        assert not ui_dispatch.http_allowed("POST", path)
    for page in ("abc", "1.5", "-1", "1/2"):
        assert not ui_dispatch.http_allowed("GET", "/chat-files/id/pdf/" + page)


def _stored_pdf(env, route):
    file_id = route.split("/")[-2]
    return Path(chat_files.file_path(env.db.db_path, chat_files.get_file(env.db, file_id)))


def test_replaced_pdf_does_not_return_cached_count_or_page(env):
    _, route = _share(env, _pdf())
    assert env.client.get(route, headers=TOKEN).json() == {"pages": 2}
    assert _size(env.client.get(route + "/1", headers=TOKEN))[1] == 1294
    stored = _stored_pdf(env, route)
    replacement = stored.with_suffix(".replacement")
    replacement.write_bytes(_pdf(height=612, pages=3))
    replacement.replace(stored)

    assert env.client.get(route, headers=TOKEN).json() == {"pages": 3}
    assert _size(env.client.get(route + "/1", headers=TOKEN)) == (1000, 1000)


def test_pdf_swapped_during_render_is_neither_served_nor_cached(env, monkeypatch):
    _, route = _share(env, _pdf())
    stored = _stored_pdf(env, route)
    run_child = pdf_preview._run_child

    def swap_after_render(*args):
        result = run_child(*args)
        replacement = stored.with_suffix(".replacement")
        replacement.write_bytes(_pdf(height=612))
        replacement.replace(stored)
        return result

    with monkeypatch.context() as scope:
        scope.setattr(pdf_preview, "_run_child", swap_after_render)
        response = env.client.get(route + "/1", headers=TOKEN)
    assert response.status_code == 404
    assert not any(key[0] == str(stored) for key in pdf_preview._cache)
    assert _size(env.client.get(route + "/1", headers=TOKEN)) == (1000, 1000)


@pytest.mark.parametrize("length, entries", [(16 * 1024 * 1024, 2), (1, 256)])
def test_pdf_cache_evicts_oldest_at_byte_and_entry_limits(tmp_path, monkeypatch, length, entries):
    path = tmp_path / "fixture.pdf"
    path.write_bytes(b"%PDF-")
    payload = b"x" * length
    launches = []

    def child(path, page, width, max_bytes):
        launches.append(width)
        return payload, None

    monkeypatch.setattr(pdf_preview, "_cache", OrderedDict())
    monkeypatch.setattr(pdf_preview, "_run_child", child)
    for width in range(200, 201 + entries):
        pdf_preview.preview(str(path), 1, width)
    assert len(pdf_preview._cache) == entries
    assert sum(map(len, pdf_preview._cache.values())) <= 32 * 1024 * 1024
    pdf_preview.preview(str(path), 1, 200 + entries)
    assert len(launches) == entries + 1
    pdf_preview.preview(str(path), 1, 200)
    assert launches[-1] == 200


def test_backend_spec_includes_pdfium_components(monkeypatch):
    spec = Path(__file__).resolve().parents[1] / "backend.spec"
    monkeypatch.chdir(spec.parent)

    def collect(package):
        return [(package + "/data", package)], [(package + "/binary", package)], [package + ".module"]

    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", SimpleNamespace(collect_all=collect))
    analysis = runpy.run_path(str(spec), init_globals={
        "Analysis": lambda scripts, **kwargs: SimpleNamespace(scripts=scripts, pure=[], zipped_data=[],
                                                              zipfiles=[], **kwargs),
        "PYZ": lambda *args: None,
        "EXE": lambda *args, **kwargs: None,
        "COLLECT": lambda *args, **kwargs: None,
    })["a"]
    for package in ("pypdfium2", "pypdfium2_raw"):
        assert (package + "/data", package) in analysis.datas
        assert (package + "/binary", package) in analysis.binaries
        assert package + ".module" in analysis.hiddenimports


def test_pdf_child_exits_without_a_parent_timeout():
    app = Path(pdf_preview.__file__).parent
    child = subprocess.run(
        [sys.executable, "-B", "-c", (
            "import pdf_preview, sys, time; "
            "assert pdf_preview.CHILD_SELF_TIMEOUT == 25; "
            "pdf_preview.CHILD_SELF_TIMEOUT = 0.05; "
            "pdf_preview._read_pdf = lambda *args: time.sleep(0.5); "
            "sys.argv = ['pdf-preview', 'stored.pdf', 'info', '1000']; "
            "sys.exit(pdf_preview.child_main())"
        )],
        cwd=app, capture_output=True, timeout=5,
    )
    assert child.stderr == b""
    assert child.returncode == 1
    assert child.stdout == b""
