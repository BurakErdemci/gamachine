"""Exercise the scene craft block at each chat transport without a model or Unity."""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

import agent_guide
import harness_notes
from agentic import agent_runner as ar
from tests.test_agent_guide import collect, runner
from tests.test_guide_once_per_session import _claude_harness
from tests.test_stable_guide import _unity


HEADINGS = {"en": "## Making things in Unity", "tr": "## Unity'de bir şey yaparken"}


def test_block_matches_the_approved_input():
    expected = {
        "en": "04ffed23683534d4bbcdd75056c41b6af6585fa3c2c62bff6818c11eddd40f03",
        "tr": "69f796943491489d46036becdb4334a17bda351969046d386d9ce7b19e6dce76",
    }
    assert {language: hashlib.sha256(block.encode("utf-8")).hexdigest()
            for language, block in (("en", agent_guide.SCENE_CRAFT_EN),
                                    ("tr", agent_guide.SCENE_CRAFT_TR))} == expected


@pytest.mark.parametrize("query, expected", [
    ("güzel bir sahne kur", "unity-scene-craft"),
    ("how do I make a level look good", "unity-scene-craft"),
    ("bloom görünmüyor", "unity-silent-traps"),
    ("ayarım işe yaramıyor", "unity-silent-traps"),
    ("no error but nothing changed", "unity-silent-traps"),
])
def test_harness_search_ranks_the_new_note_first(query, expected):
    assert [result["id"] for result in harness_notes.search(query, limit=1)] == [expected]


def _capture_api(monkeypatch, current, path, messages):
    def capture(**kwargs):
        if path == "google":
            messages.append(kwargs["config"].system_instruction)
        elif path == "anthropic":
            messages.append("\n".join(block["text"] for block in kwargs["system"]))
        else:
            messages.append(kwargs["messages"][0]["content"])
        raise RuntimeError("captured request")

    async def capture_async(**kwargs):
        return capture(**kwargs)

    if path == "google":
        monkeypatch.setattr(ar.genai, "Client", lambda **kw: SimpleNamespace(
            models=SimpleNamespace(generate_content=capture)))
        return current._gemini_loop
    if path == "anthropic":
        monkeypatch.setattr(ar.anthropic, "AsyncAnthropic", lambda **kw: SimpleNamespace(
            messages=SimpleNamespace(create=capture_async)))
        return current._anthropic_loop
    monkeypatch.setattr(ar.openai, "AsyncOpenAI", lambda **kw: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=capture_async))))
    return current._openai_loop


def _capture_oneshot(monkeypatch, current, path, messages):
    from providers import oneshot_cli
    from providers.manager import AIProviderManager

    monkeypatch.setattr(oneshot_cli, "_SESSIONS", {})
    monkeypatch.setattr(oneshot_cli, "set_named_models_cap", lambda *args: None)
    provider = AIProviderManager.get_provider({
        "provider_type": "subscription", "model_name": current.model_name, "api_key": "",
    })
    monkeypatch.setattr(provider, "_ensure_exec", lambda *args: None)
    if hasattr(provider, "_write_kimi_permissions"):
        monkeypatch.setattr(provider, "_write_kimi_permissions", lambda: None)
    if hasattr(provider, "_product_mcp_servers"):
        monkeypatch.setattr(provider, "_product_mcp_servers", lambda *args: {})
    module = __import__(type(provider).__module__, fromlist=[""])
    for resolver in ("resolve_cursor_cmd", "resolve_copilot_cmd", "resolve_opencode_cmd"):
        if hasattr(module, resolver):
            monkeypatch.setattr(module, resolver, lambda: ["fake-cli"])

    async def analyze(prompt, **kwargs):
        provider._stdin_payload = None
        argv = provider._build_cmd(prompt, workspace=kwargs.get("cwd"))
        messages.append(provider._stdin_payload or "\n".join(argv))
        yield {"type": "session_meta", "session_id": "fake-session"}
        yield {"type": "final", "text": "ok"}

    monkeypatch.setattr(provider, "analyze_code", analyze)
    monkeypatch.setattr(AIProviderManager, "get_provider", lambda cfg: provider)
    return lambda text: current._run_oneshot_cli_session(text, path)


async def _capture_agy(current, messages, texts):
    from tests.test_agy_stream_session import TURNS, TestAgyStreamSession

    harness = TestAgyStreamSession()
    await harness.asyncSetUp()
    result = TURNS[1][-1]["result"]
    later_turns = [[{"event": "result", "result": {**result, "num_turns": n}}] for n in (3, 4)]
    harness.plans = [{"turns": [*TURNS, *later_turns]}]
    try:
        for text in texts:
            await current._prepare_agent_guide()
            await asyncio.wait_for(collect(current._run_agy_session(text)), 15)
            line = harness.processes[-1].stdin.lines[-1]
            messages.append(json.loads(line)["message"]["content"])
    finally:
        await harness.asyncTearDown()


MODELS = {
    "claude": "claude-sonnet-5", "codex": "gpt-6-sol", "agy": "gemini-4-argon",
    "copilot": "copilot-auto", "cursor": "cursor-auto",
    "opencode": "opencode:opencode/big-pickle", "kimi": "kimi-k3",
}
PERSISTENT = {"claude", "codex", "agy", "copilot", "cursor", "opencode"}
PATHS = (*MODELS, "google", "anthropic", "openai", "ollama")


def _capture(monkeypatch, current, path, texts):
    from providers import claude_sdk_session, codex_session
    from providers.codex_provider import CodexProvider
    from providers.manager import AIProviderManager

    messages = []
    if path == "agy":
        asyncio.run(_capture_agy(current, messages, texts))
        return messages
    if path == "claude":
        messages = _claude_harness(monkeypatch, claude_sdk_session.ClaudeSDKSession(987654))
        route = current._run_claude_session
    elif path == "codex":
        async def stream(message, **kwargs):
            messages.append(message)
            yield {"type": "done"}

        session = SimpleNamespace(_ctx_injected=False, is_live=True, stream=stream)
        monkeypatch.setattr(codex_session, "_SESSIONS", {})
        monkeypatch.setattr(codex_session, "get_session", lambda *a, **kw: session)
        monkeypatch.setattr(CodexProvider, "_write_mcp_config", lambda *args: None)
        route = current._run_codex_session
    elif path in MODELS:
        route = _capture_oneshot(monkeypatch, current, path, messages)
    elif path == "ollama":
        def analyze(prompt, **kwargs):
            messages.append(prompt)
            return "ok"

        monkeypatch.setattr(AIProviderManager, "get_provider", lambda cfg: SimpleNamespace(analyze_code=analyze))
        route = current._run_simple
    else:
        route = _capture_api(monkeypatch, current, path, messages)

    async def run():
        for text in texts:
            await current._prepare_agent_guide()
            await collect(route(text))

    asyncio.run(run())
    return messages


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("language", HEADINGS)
def test_scene_craft_reaches_each_provider_once(monkeypatch, path, language):
    _unity(monkeypatch)
    current = runner(language=language, model_name=MODELS.get(path, "test-model"),
                     provider_type="subscription" if path in MODELS else path)
    messages = _capture(monkeypatch, current, path, ["first", "second"])
    block = agent_guide.SCENE_CRAFT_EN if language == "en" else agent_guide.SCENE_CRAFT_TR
    other = HEADINGS["tr" if language == "en" else "en"]
    assert [text.count(block) for text in messages] == [1, int(path not in PERSISTENT)]
    assert all(other not in text for text in messages)
    assert [text.count(HEADINGS[language]) for text in messages] == [1, int(path not in PERSISTENT)]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("reason", ["disconnected", "no-project", "read-only", "disabled"])
def test_scene_craft_is_absent_when_unavailable(monkeypatch, path, reason):
    _unity(monkeypatch, connected=reason != "disconnected")
    if reason == "disabled":
        from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

        monkeypatch.setattr(unity_mcp_manager, "enabled", False)
    current = runner(workspace_path="" if reason == "no-project" else ".",
                     read_only=reason == "read-only", model_name=MODELS.get(path, "test-model"),
                     provider_type="subscription" if path in MODELS else path)
    messages = _capture(monkeypatch, current, path, ["question"])
    assert len(messages) == 1
    assert all(heading not in messages[0] for heading in HEADINGS.values())


@pytest.mark.parametrize("path", sorted(PERSISTENT))
def test_reconnect_teaches_only_a_session_that_has_not_heard_the_block(monkeypatch, path):
    state = _unity(monkeypatch, connected=False)
    current = runner(model_name=MODELS[path])

    def turns():
        for text, connected in (("first", False), ("connected", True), ("lost", False), ("back", True)):
            state.connected = connected
            yield text

    messages = _capture(monkeypatch, current, path, turns())
    assert [text.count(HEADINGS["en"]) for text in messages] == [0, 1, 0, 0]
