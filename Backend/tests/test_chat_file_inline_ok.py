"""send_file metadata reports which image headers allow an inline preview."""
import io
import struct
import zlib

import pytest
from PIL import Image, PngImagePlugin

import chat_files

from .test_chat_files import H, env, _write  # noqa: F401 (shared route fixture)


def _image(fmt, frames=1):
    images = [Image.new("RGB", (8, 8), (0, n * 40, 180)) for n in range(frames)]
    with io.BytesIO() as output:
        options = {"save_all": True, "append_images": images[1:], "duration": 50} if frames > 1 else {}
        images[0].save(output, fmt, **options)
        return output.getvalue()


def _oversized_png():
    # Replace the dimensions and CRC of the IHDR chunk without allocating a canvas.
    normal = _image("PNG")
    header = normal[12:16] + struct.pack(">II", 12_000, 12_000) + normal[24:29]
    return normal[:12] + header + struct.pack(">I", zlib.crc32(header)) + normal[33:]


def _large_canvas_gif(frames):
    gif = _image("GIF", frames=frames)
    # Each small frame is composited into the same 36-million-pixel logical screen.
    return gif[:6] + struct.pack("<HH", 6000, 6000) + gif[10:]


def _metadata(env, name, content, kind="file"):
    chat = env.db.create_conversation(1, "Inline image")
    sent = env.client.post("/chat-files", headers=H, json={
        "conversation_id": chat, "path": _write(env, name, content), "kind": kind,
    })
    assert sent.status_code == 200, sent.text
    meta = env.client.get(f"/chat-files/{sent.json()['id']}/meta", headers=H)
    assert meta.status_code == 200
    return meta.json()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "GIF", "WEBP"])
def test_regular_images_are_inline_without_decoding(env, monkeypatch, fmt):
    data = _image(fmt)

    def no_pixels(*args, **kwargs):
        pytest.fail("metadata tried to decode pixels")

    monkeypatch.setattr(Image.Image, "load", no_pixels)
    from PIL import ImageFile
    monkeypatch.setattr(ImageFile.ImageFile, "load", no_pixels)
    assert _metadata(env, "photo." + fmt.lower(), data)["inline_ok"] is True


@pytest.mark.parametrize("name, payload", [
    ("large.png", _oversized_png()),
    ("corrupt.png", b"\x89PNG\r\n\x1a\ninvalid"),
    ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="5" height="3"/>'),
    ("notes.txt", b"Example text."),
])
def test_unsupported_or_unreadable_files_are_not_inline(env, name, payload):
    assert _metadata(env, name, payload)["inline_ok"] is False


@pytest.mark.parametrize("fmt", ["GIF", "PNG", "WEBP"])
def test_small_animated_images_are_inline(env, fmt):
    assert _metadata(env, "animated." + fmt.lower(), _image(fmt, frames=3))["inline_ok"] is True


def test_animation_total_allows_a_long_screen_recording(env, monkeypatch):
    # 5 frames of 6000x6000 declare 180 million pixels, like 90 frames of a 1080p recording.
    assert _metadata(env, "recording.gif", _large_canvas_gif(5))["inline_ok"] is True
    monkeypatch.setattr(chat_files, "_MAX_ANIMATION_PIXELS", 4 * 36_000_000)
    assert _metadata(env, "huge.gif", _large_canvas_gif(5))["inline_ok"] is False


def test_show_image_keeps_its_metadata_contract(env):
    meta = _metadata(env, "capture.png", _image("PNG"), kind="image")
    assert meta["kind"] == "image"
    assert "inline_ok" not in meta


def test_static_png_with_loop_text_is_inline(env):
    info = PngImagePlugin.PngInfo()
    info.add_text("loop", "0")
    with io.BytesIO() as output:
        Image.new("RGB", (8, 8)).save(output, "PNG", pnginfo=info)
        assert _metadata(env, "still.png", output.getvalue())["inline_ok"] is True


def test_gif_with_a_complete_frame_does_not_require_a_trailer(env):
    data = _image("GIF")
    assert data[-2:] == b"\0;"
    assert _metadata(env, "complete.gif", data[:-1])["inline_ok"] is True
    assert _metadata(env, "truncated.gif", data[:-2])["inline_ok"] is False


def test_gif_frame_can_extend_beyond_the_advertised_screen(env):
    data = _image("GIF")
    smaller_screen = data[:6] + struct.pack("<HH", 4, 4) + data[10:]
    assert _metadata(env, "smaller-screen.gif", smaller_screen)["inline_ok"] is True


def test_apng_frame_count_comes_from_animation_chunks(env):
    with io.BytesIO() as output:
        still = Image.new("RGB", (8, 8), "green")
        first = Image.new("RGB", (8, 8), "red")
        second = Image.new("RGB", (8, 8), "blue")
        still.save(output, "PNG", save_all=True, append_images=[first, second], default_image=True)
        data = output.getvalue()
    assert _metadata(env, "default.png", data)["inline_ok"] is True

    animation = data.index(b"acTL")
    bad_count = b"acTL" + struct.pack(">II", 3, 0)
    mismatch = data[:animation] + bad_count + struct.pack(">I", zlib.crc32(bad_count)) + data[animation + 16:]
    assert _metadata(env, "mismatch.png", mismatch)["inline_ok"] is False


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "GIF", "WEBP"])
def test_header_work_uses_one_budget(env, monkeypatch, fmt):
    data = _image(fmt, frames=2) if fmt == "WEBP" else _image(fmt)
    monkeypatch.setattr(chat_files, "_IMAGE_HEADER_WORK_LIMIT", 1, raising=False)
    assert _metadata(env, "budget." + fmt.lower(), data)["inline_ok"] is False


def test_inline_metadata_is_cached_and_invalidated_by_stored_file_changes(env, monkeypatch):
    path = _write(env, "cache.gif", _image("GIF"))
    sent = env.client.post("/chat-files", headers=H, json={
        "conversation_id": env.db.create_conversation(1, "Cached image"), "path": path, "kind": "file",
    })
    assert sent.status_code == 200
    file_id = sent.json()["id"]
    route = f"/chat-files/{file_id}/meta"
    parse = chat_files._gif_inline_ok
    calls = []

    def count(*args):
        calls.append(None)
        return parse(*args)

    monkeypatch.setattr(chat_files, "_gif_inline_ok", count)
    assert env.client.get(route, headers=H).json()["inline_ok"] is True
    assert env.client.get(route, headers=H).json()["inline_ok"] is True
    assert len(calls) == 1

    stored = chat_files.file_path(env.db.db_path, chat_files.get_file(env.db, file_id))
    with open(stored, "r+b") as source:
        source.seek(6)
        source.write(b"\x00\x00")
    assert env.client.get(route, headers=H).json()["inline_ok"] is False
    assert env.client.get(route, headers=H).json()["inline_ok"] is False
    assert len(calls) == 2


def test_a_failed_read_is_not_remembered_as_a_refusal(env, monkeypatch):
    path = _write(env, "locked.gif", _image("GIF"))
    sent = env.client.post("/chat-files", headers=H, json={
        "conversation_id": env.db.create_conversation(1, "Locked image"), "path": path, "kind": "file",
    })
    route = f"/chat-files/{sent.json()['id']}/meta"
    parse = chat_files._gif_inline_ok

    def locked(*args):
        raise PermissionError(13, "sharing violation")

    monkeypatch.setattr(chat_files, "_gif_inline_ok", locked)
    assert env.client.get(route, headers=H).json()["inline_ok"] is False
    monkeypatch.setattr(chat_files, "_gif_inline_ok", parse)
    assert env.client.get(route, headers=H).json()["inline_ok"] is True
