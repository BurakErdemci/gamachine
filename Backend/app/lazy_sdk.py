"""Provider SDK modules that load on first use instead of at backend start.

Importing anthropic, openai, ollama and google-genai was most of the backend's
start-up time (22 Dec 2026), and a chat over a CLI subscription never calls
them. Each name here stands in for its module: the real import runs at the
first attribute read, so callers keep writing `openai.AsyncOpenAI(...)`.

The imports are plain statements inside functions, not importlib calls with a
name, so PyInstaller still finds them.
"""
import asyncio
import sys
from typing import Any, Callable


class _LazyModule:
    """Reads and writes go to the real module, so patching one name in a test
    (or at runtime) is seen by every user of the SDK, as with a plain import."""

    def __init__(self, load: Callable[[], Any]):
        object.__setattr__(self, "_load", load)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_load")(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_load")(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(object.__getattribute__(self, "_load")(), name)


def _anthropic():
    import anthropic
    return anthropic


def _openai():
    import openai
    return openai


def _ollama():
    import ollama
    return ollama


def _genai():
    from google import genai
    return genai


def _genai_types():
    from google.genai import types
    return types


anthropic = _LazyModule(_anthropic)
openai = _LazyModule(_openai)
ollama = _LazyModule(_ollama)
genai = _LazyModule(_genai)
genai_types = _LazyModule(_genai_types)


async def load_for(provider_type: str) -> None:
    """Import an API provider's SDK off the event loop: the first import takes 1-2 s of CPU,
    and the loop also carries the other chats' streams."""
    name, load = {
        "google": ("google.genai", _genai_types),
        "anthropic": ("anthropic", _anthropic),
        "ollama": ("ollama", _ollama),
    }.get(provider_type, ("openai", _openai))
    if name not in sys.modules:
        await asyncio.to_thread(load)
