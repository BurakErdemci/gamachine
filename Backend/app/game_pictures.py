"""The pictures of the game that play tools leave on disk, found in what the tools returned or in its text.

Only paths are read here, never files: the window opens a picture through its own guarded channel, so a
path is untrusted text on the way there. The renderer finds them the same way (lib/playtest-script.ts);
both are held to Frontend/frontend/__tests__/fixtures/capture-paths.json.
"""
import json
import re
from typing import Any, Iterator, Optional

# Every play tool writes here; another picture in a returned value is not a look at the game.
_CAPTURE_RE = re.compile(r"[\\/]GamachineCaptures[\\/]", re.I)
_PICTURE_RE = re.compile(r"\.(?:png|jpe?g)$", re.I)
# Steps whose reply can hold captures of the game; a wrapper call (Codex, agy) hides the tool's own name.
_PLAY_STEP = re.compile(r"(?:play_\w+|run_playtest|execute_code|run_script|mcpToolCall|call_mcp_tool|mcp_tool)$")
MAX_PATH = 600
_MAX_DEPTH = 8
_MAX_NODES = 4000


def is_picture(path: Any) -> bool:
    return (isinstance(path, str) and 0 < len(path) <= MAX_PATH and _PICTURE_RE.search(path) is not None
            and not any(ord(c) < 32 for c in path))


def is_play_tool(name: Any) -> bool:
    return isinstance(name, str) and _PLAY_STEP.search(name) is not None


def is_capture(path: Any) -> bool:
    return is_picture(path) and _CAPTURE_RE.search(path) is not None


def captures_in(value: Any, most: int = 40) -> list[dict]:
    """[{"path", "frame"?}] in the value's own order, each path once, the newest `most`."""
    found: dict = {}
    left = [_MAX_NODES]

    def walk(node: Any, depth: int, frame: Optional[int]) -> Iterator[tuple]:
        left[0] -= 1
        if depth > _MAX_DEPTH:
            return
        if isinstance(node, str):
            if is_capture(node):
                yield node, frame
        elif isinstance(node, dict):
            if node.get("error") is not None and is_picture(node.get("path")):
                return
            own = node.get("frame")
            own = own if type(own) is int else None
            for key, item in node.items():
                if key == "timeline":  # thousands of sampled values, no pictures, before the captures
                    continue
                if left[0] <= 0:
                    return
                yield from walk(item, depth + 1, own if isinstance(item, str) else None)
        elif isinstance(node, (list, tuple)):
            for item in node:
                if left[0] <= 0:
                    return
                yield from walk(item, depth + 1, None)

    for path, frame in walk(value, 0, None):
        found.setdefault(path, {"path": path} if frame is None else {"path": path, "frame": frame})
    return list(found.values())[-most:]


# Only from a quote that is not escaped: tried from each of many escaped ones it took 3 s for 200 000 characters.
_QUOTED_RE = re.compile(r'(?<!\\)"((?:[^"\\]|\\.){1,1200}?\.(?:png|jpe?g))"', re.I)
_SCAN_CHARS = 200_000


def captures_in_text(text: Any, most: int = 6) -> list[str]:
    """Capture paths quoted in a tool's reply text, oldest first. The reply is JSON that may be cut
    anywhere or sit as a string inside another reply, so it is searched and not parsed."""
    if not isinstance(text, str):
        try:
            text = json.dumps(text, ensure_ascii=False)
        except (TypeError, ValueError, RecursionError):
            return []
    text = text[-_SCAN_CHARS:]
    for _ in range(3):
        found: dict = {}
        for match in _QUOTED_RE.finditer(text):
            try:
                path = json.loads(f'"{match.group(1)}"')
            except ValueError:
                continue
            if is_capture(path):
                found.pop(path, None)
                found[path] = True
        if found:
            return list(found)[-most:]
        if '\\"' not in text:
            break
        text = text.replace('\\"', '"').replace("\\\\", "\\")
    return []
