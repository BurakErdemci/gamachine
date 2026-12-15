import io

from PIL import Image

from tools import screenshot_tool


def test_editor_preview_preserves_aspect_and_allows_detail(monkeypatch):
    buf = io.BytesIO()
    Image.new("RGB", (1920, 1080)).save(buf, "PNG")
    monkeypatch.setattr(screenshot_tool.platform, "system", lambda: "Windows")
    monkeypatch.setattr(screenshot_tool, "_capture_windows", buf.getvalue)
    preview = screenshot_tool.capture_unity_screenshot()
    full = screenshot_tool.capture_unity_screenshot(full=True)
    assert (preview["width"], preview["height"]) == (768, 432)
    assert (full["width"], full["height"]) == (1280, 720)
