"""Provider SDKs load on first use: importing them was most of the backend's start (22 Dec 2026)."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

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
