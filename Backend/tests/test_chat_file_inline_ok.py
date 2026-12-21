"""send_file metadata reports which image headers allow an inline preview."""
import io
import struct
import zlib

import pytest
from PIL import Image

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


def test_gif_frame_budget_counts_the_whole_canvas(env):
    assert _metadata(env, "within.gif", _large_canvas_gif(4))["inline_ok"] is True
    assert _metadata(env, "over.gif", _large_canvas_gif(5))["inline_ok"] is False


def test_show_image_keeps_its_metadata_contract(env):
    meta = _metadata(env, "capture.png", _image("PNG"), kind="image")
    assert meta["kind"] == "image"
    assert "inline_ok" not in meta
