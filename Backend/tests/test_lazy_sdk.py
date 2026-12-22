"""Provider SDKs load on first use: importing them was most of the backend's start (22 Dec 2026)."""
import asyncio
import os
import subprocess
import sys
import threading
from importlib.util import spec_from_loader
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import lazy_sdk

APP = Path(__file__).resolve().parent.parent / "app"


def test_the_provider_and_agent_modules_load_no_sdk():
    code = ("import sys; import providers, agentic.agent_runner; "
            "print([m for m in ('anthropic', 'openai', 'ollama', 'google.genai') if m in sys.modules])")
    done = subprocess.run([sys.executable, "-c", code], cwd=APP, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(APP), "PYTHONUTF8": "1"})
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == "[]"


def test_every_stand_in_reaches_its_module():
    import anthropic
    import ollama
    import openai
    from google import genai
    from google.genai import types

    assert lazy_sdk.anthropic.AsyncAnthropic is anthropic.AsyncAnthropic
    assert lazy_sdk.openai.APIStatusError is openai.APIStatusError
    assert lazy_sdk.ollama.chat is ollama.chat
    assert lazy_sdk.genai.Client is genai.Client
    assert lazy_sdk.genai_types.Part is types.Part


def test_a_patched_name_is_seen_everywhere_and_restored():
    import openai

    real = openai.OpenAI
    with patch("providers.api_providers.openai.OpenAI") as fake:
        assert openai.OpenAI is fake
        assert lazy_sdk.openai.OpenAI is fake
    assert openai.OpenAI is real


@pytest.mark.parametrize("provider, module, loader", [
    ("google", "google.genai", "_genai_types"), ("anthropic", "anthropic", "_anthropic"),
    ("ollama", "ollama", "_ollama"), ("openai", "openai", "_openai"), ("groq", "openai", "_openai")])
def test_the_first_api_turn_loads_its_sdk_off_the_event_loop(monkeypatch, provider, module, loader):
    ran_on = []
    monkeypatch.setattr(lazy_sdk, loader, lambda: ran_on.append(threading.current_thread()))
    monkeypatch.delitem(sys.modules, module, raising=False)
    asyncio.run(lazy_sdk.load_for(provider))
    assert len(ran_on) == 1 and ran_on[0] is not threading.main_thread()
    monkeypatch.setitem(sys.modules, module, object())
    asyncio.run(lazy_sdk.load_for(provider))
    assert len(ran_on) == 2 and ran_on[1] is not threading.main_thread()


def test_a_second_request_keeps_the_loop_ticking_during_the_first_import(monkeypatch):
    importing = threading.Event()
    allow_finish = threading.Event()
    finished_on_timer = []

    class SlowOpenAI:
        def create_module(self, spec):
            return None

        def exec_module(self, module):
            importing.set()
            finished_on_timer.append(allow_finish.wait(2))
            module.ready = True

        def find_spec(self, fullname, path=None, target=None):
            if fullname == "openai":
                return spec_from_loader(fullname, self)
            return None

    monkeypatch.delitem(sys.modules, "openai", raising=False)
    monkeypatch.setattr(sys, "meta_path", [SlowOpenAI(), *sys.meta_path])

    async def read_sdk():
        await lazy_sdk.load_for("openai")
        return lazy_sdk.openai.ready

    async def run():
        first = asyncio.create_task(lazy_sdk.load_for("openai"))
        try:
            assert await asyncio.to_thread(importing.wait, 2)
            assert "openai" in sys.modules
            second = asyncio.create_task(read_sdk())
            for _ in range(5):
                await asyncio.sleep(0.01)
            allow_finish.set()
            assert await second is True
        finally:
            allow_finish.set()
            await first

    asyncio.run(run())
    assert finished_on_timer == [True]


def test_the_agent_dispatch_awaits_the_loader_before_entering_the_provider(monkeypatch):
    from agentic import agent_runner

    loaded = []

    async def load_for(provider):
        await asyncio.sleep(0)
        loaded.append(provider)

    async def run_openai(message):
        assert loaded == ["openrouter"]
        yield message

    monkeypatch.setattr(lazy_sdk, "load_for", load_for)
    runner = SimpleNamespace(read_only=True, provider_type="openrouter", _run_openai=run_openai)

    async def run():
        return [event async for event in agent_runner.AgentRunner._run_inner(runner, "hello")]

    assert asyncio.run(run()) == ["hello"]


def test_compaction_awaits_the_loader_before_accessing_the_sdk(monkeypatch):
    from agentic import agent_runner, api_compaction

    loaded = []

    async def load_for(provider):
        await asyncio.sleep(0)
        loaded.append(provider)

    async def generate_content(**kwargs):
        return SimpleNamespace(text=" summary ")

    def client(**kwargs):
        assert loaded == ["google"]
        return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))

    monkeypatch.setattr(lazy_sdk, "load_for", load_for)
    monkeypatch.setattr(agent_runner, "genai", SimpleNamespace(Client=client))
    assert asyncio.run(api_compaction.summarize("google", "key", "model", "prompt")) == "summary"
