"""The pictures of the game that play tools leave on disk, found in what the tools returned.

Only paths are read here, never files: the window opens a picture through its own guarded channel, so a
path is untrusted text on the way there. The renderer finds them the same way (lib/playtest-script.ts).
"""
import re
from typing import Any, Iterator, Optional

# Every play tool writes here; another picture in a returned value is not a look at the game.
_CAPTURE_RE = re.compile(r"[\\/]GamachineCaptures[\\/]", re.I)
_PICTURE_RE = re.compile(r"\.(?:png|jpe?g)$", re.I)
MAX_PATH = 600
_MAX_DEPTH = 8
_MAX_NODES = 4000


def is_picture(path: Any) -> bool:
    return (isinstance(path, str) and 0 < len(path) <= MAX_PATH and _PICTURE_RE.search(path) is not None
            and not any(ord(c) < 32 for c in path))


def is_capture(path: Any) -> bool:
    return is_picture(path) and _CAPTURE_RE.search(path) is not None


def captures_in(value: Any, most: int = 40) -> list[dict]:
    """[{"path", "frame"?}] in the value's own order, each path once, the newest `most`."""
    found: dict = {}
    left = [_MAX_NODES]

    def walk(node: Any, depth: int, frame: Optional[int]) -> Iterator[tuple]:
        left[0] -= 1
        if left[0] < 0 or depth > _MAX_DEPTH:
            return
        if isinstance(node, str):
            if is_capture(node):
                yield node, frame
        elif isinstance(node, dict):
            if node.get("error") is not None and is_picture(node.get("path")):
                return
            own = node.get("frame")
            own = own if type(own) is int else None
            for item in node.values():
                yield from walk(item, depth + 1, own if isinstance(item, str) else None)
        elif isinstance(node, (list, tuple)):
            for item in node:
                yield from walk(item, depth + 1, None)

    for path, frame in walk(value, 0, None):
        found.setdefault(path, {"path": path} if frame is None else {"path": path, "frame": frame})
    return list(found.values())[-most:]
