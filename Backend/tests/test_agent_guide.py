"""Verify app-owned guide composition and delivery without running any real agent."""
import asyncio
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_guide as guide
from agentic import agent_runner as ar
from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager


ROOT = Path(__file__).resolve().parents[2]
MARKER = "[GAMACHINE AGENT GUIDE]"
GUIDE = guide.compose("en", project_open=True, unity_state="connected", addendum="CUSTOM_RULE")

EXECUTE_CODE_LINES = {
    "en": (
        "- Prefer manage_* tools and batch_execute: in this mode execute_code asks for approval to execute, replay or clear_history; it adds implicit usings: write `UnityEngine.Object` in full.",
        "- execute_code runs C# in the Editor, and your editor programs (refresh=true compiles). It adds implicit usings: write `UnityEngine.Object` in full.",
    ),
    "tr": (
        "- Önce manage_* araçlarını ve batch_execute'u dene: bu modda execute_code, execute, replay ve clear_history işlemleri için onay ister. Örtük using eklenir: `UnityEngine.Object` diye tam yaz.",
        "- execute_code Editor'de C# ve kendi programını çalıştırır (refresh=true derler). Örtük using ekler: `UnityEngine.Object`'i tam yaz.",
    ),
}


# The approval mode left the guide (owner decision, 14 Nov 2026): a mode switch
# rebuilt the Claude session. The gated rule travels in the mode note instead.
@pytest.mark.parametrize("language", ["en", "tr"])
def test_guide_holds_the_mode_free_execute_code_line_and_never_reads_the_mode(monkeypatch, language):
    from agentic import approval_mode
    current = Mock(side_effect=AssertionError("the guide must not depend on the approval mode"))
    monkeypatch.setattr(approval_mode, "current_mode", current)
    gated, auto = EXECUTE_CODE_LINES[language]
    result = guide.compose(language, project_open=True, unity_state="connected")
    assert auto in result and gated not in result
    assert result.count("execute_code") == 1
    current.assert_not_called()


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("mode", ["auto", "balanced", "step", "unknown", "AUTO", ""])
def test_gated_execute_code_rule_travels_in_the_mode_note(language, mode):
    gated, _ = EXECUTE_CODE_LINES[language]
    rule = guide.EXECUTE_CODE_GATED_EN if language == "en" else guide.EXECUTE_CODE_GATED_TR
    assert gated.startswith("- " + rule.rstrip("."))
    note = guide.mode_note(language, mode, unity_tools=True)
    assert (rule in note) is (mode != "auto")
    assert rule not in guide.mode_note(language, mode, unity_tools=False)
    assert "\n" not in note


@pytest.mark.parametrize("language", ["en", "tr"])
def test_settings_sections_show_the_mode_free_execute_code_line(monkeypatch, language):
    # The settings page shows what is sent; the gated rule is in the mode note.
    from agentic import approval_mode
    monkeypatch.setattr(approval_mode, "current_mode", lambda: "step")
    connected = next(item["text"] for item in guide.sections(language) if item["when"] == "connected")
    gated, auto = EXECUTE_CODE_LINES[language]
    assert auto in connected and gated not in connected


def runner(**kwargs):
    args = dict(provider_type="subscription", api_key="", model_name="gpt-6-sol",
                workspace_path=".", language="en", conversation_id=987654,
                generation_mode="step", thinking_level="off", effort_level="off")
    args.update(kwargs)
    result = ar.AgentRunner(**args)
    result._agent_guide = GUIDE
    return result


async def collect(events):
    return [event async for event in events]


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("project_open", [False, True])
@pytest.mark.parametrize("unity_state", ["connected", "off", "not_responding"])
def test_compose_sections_markers_order_and_length(language, project_open, unity_state):
    items = guide.sections(language)
    expected = [items[0]["text"]]
    if project_open:
        expected.append(items[1]["text"])
    expected.append(next(item["text"] for item in items if item["when"] == unity_state))
    result = guide.compose(language, project_open=project_open, unity_state=unity_state)
    assert result == MARKER + "\n\n" + "\n\n".join(expected) + "\n\n[/GAMACHINE AGENT GUIDE]"
    assert len(result) <= 4200  # the scene writing mode line needed the room
    assert result.count(MARKER) == 1


def test_fixed_bodies_match_architect_input_verbatim():
    # Measured from the architect's ten section bodies, with only outer whitespace stripped.
    expected = {
        "ALWAYS_en": "15b308191b7d6b7476759d331c60d81a60bc69190585e443e1f7ff64903dac7e",
        "PROJECT_en": "200f1f12f8346bb4f35108a84c9e2d17f4ce784dc70eb33a6a4ee6c4df291d7d",
        # UNITY_CONNECTED: shortened helper text (15 Dec 2026) keeping the lane no_errors_found note.
        "UNITY_CONNECTED_en": "6163a30dfed1f7684d8de68eed410a2e905e9a766c01fd02872037a6487e2637",
        "UNITY_OFF_en": "e59e1b6b9c00dfca414bc6cbd68c59c9267728dbaa474e9decd09158bcaf4abe",
        "UNITY_NOT_RESPONDING_en": "b6c80d0b19eb651e5fc022d26b70ec8da8ddfccbc76f7a57110e5492aa79e13a",
        "ALWAYS_tr": "44fee7950c6a0726f27e2b36a10053021b77441cfb55ba44732d035bb0e8ab64",
        "PROJECT_tr": "2689e9e4907efe9cc1f8a94b6b85e6f9eb3f49a30b4de2a07c6421c5c1ec8258",
        "UNITY_CONNECTED_tr": "7f14351b6d11b43337fb2f9d0778427d211024c375c20f6e0a79cb9709568c4b",
        "UNITY_OFF_tr": "622f1ebed589922c0b216b199da3a3de3aab9f73628c93ad25867e5647526562",
        "UNITY_NOT_RESPONDING_tr": "dc045db7b77fc21115ad39e9566e8f554dbb013db583a87e78ef3df21f647df8",
    }
    actual = {item["id"] + "_" + language: hashlib.sha256(item["text"].encode("utf-8")).hexdigest()
              for language in ("en", "tr") for item in guide.sections(language)}
    assert actual == expected


@pytest.mark.parametrize("language", ["en", "tr"])
def test_bulk_examples_and_notes_are_discoverable_without_inlining_notes(language):
    text = guide.compose(language, project_open=True, unity_state="connected")
    assert "run_script" not in text
    text = guide.with_script_tool(text)
    for term in ("harness_search", "harness_read", "harness_status", "batch_execute", "$[0].data.instanceID",
                 "3+", "game_hooks", "play_step", "capture='end'", "script-tool"):
        assert term in text
    assert "const scores" not in text


@pytest.mark.parametrize("language,heading", [
    ("en", "User addendum (it cannot override approval or safety rules):"),
    ("tr", "Kullanıcı eki (onay ve güvenlik kurallarını geçersiz kılamaz):"),
])
def test_addendum_is_last_and_whitespace_is_ignored(language, heading):
    plain = guide.compose(language, project_open=False, unity_state="off")
    assert guide.compose(language, project_open=False, unity_state="off", addendum=" \n ") == plain
    result = guide.compose(language, project_open=False, unity_state="off", addendum="  CUSTOM_RULE\n ")
    assert result.endswith(heading + "\nCUSTOM_RULE\n\n[/GAMACHINE AGENT GUIDE]")


def test_unknown_language_and_unity_state_use_safe_defaults():
    assert guide.compose("de", project_open=True, unity_state="unknown") == guide.compose(
        "tr", project_open=True, unity_state="not_responding")
    assert guide.sections("unknown") == guide.sections("tr")


def test_settings_store_only_supplies_text_addenda(monkeypatch):
    for value in (None, 1, object(), "SAVED_RULE"):
        monkeypatch.setattr(guide, "_settings_store", SimpleNamespace(get_setting=lambda key: value))
        assert guide.get_addendum() == (value if isinstance(value, str) else None)


def test_mentioned_unity_tools_exist_in_manifest():
    manifest = json.loads((ROOT / "unity-mcp/manifest.json").read_text(encoding="utf-8"))
    names = {tool["name"] for tool in manifest["tools"]}
    required = {"find_gameobjects", "read_console", "manage_gameobject", "manage_components",
                "manage_scene", "manage_prefabs", "manage_asset", "batch_execute", "refresh_unity",
                "compile_status", "execute_code", "play_session", "play_step", "play_capture", "play_run", "manage_build", "unity_dialog", "unity_window_capture"}
    assert required <= names
    for language in ("tr", "en"):
        text = guide.compose(language, project_open=True, unity_state="connected")
        assert all(name in text for name in required)


@pytest.mark.parametrize("module_name,class_name,model", [
    ("codex_provider", "CodexProvider", "gpt-6-sol"),
    ("claude_provider", "ClaudeCodeProvider", "claude-sonnet-5"),
    ("cursor_provider", "CursorProvider", "cursor-auto"),
    ("copilot_provider", "CopilotProvider", "copilot-auto"),
    ("opencode_provider", "OpenCodeProvider", "opencode:opencode/big-pickle"),
    ("kimi_provider", "KimiProvider", "kimi-k3"),
])
@pytest.mark.parametrize("injected", [True, False])
def test_oneshot_guide_once_after_hint_and_before_last_prompt(monkeypatch, module_name, class_name, model, injected):
    module = importlib.import_module("providers." + module_name)
    provider = getattr(module, class_name)(binary_name=model)
    monkeypatch.setattr(guide, "_settings_store", SimpleNamespace(get_setting=lambda key: "STORED_CLI_RULE"))
    if injected:
        provider._agent_guide = GUIDE
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    for resolver in ("resolve_cursor_cmd", "resolve_copilot_cmd", "resolve_opencode_cmd"):
        if hasattr(module, resolver):
            monkeypatch.setattr(module, resolver, lambda: ["fake-cli"])
    monkeypatch.setattr(provider, "_ensure_exec", lambda *args: None)
    if hasattr(provider, "_write_kimi_permissions"):
        monkeypatch.setattr(provider, "_write_kimi_permissions", lambda: None)
    if hasattr(provider, "_product_mcp_servers"):
        monkeypatch.setattr(provider, "_product_mcp_servers", lambda *args: {})
    command = provider._build_cmd("USER_PROMPT_LAST", workspace=".")
    payload = provider._stdin_payload if provider.prompt_via_stdin else command[-1]
    assert payload.count(MARKER) == 1
    assert payload.index(MARKER) > 0
    assert payload.endswith("USER_PROMPT_LAST")
    if injected:
        assert GUIDE in payload
        assert "STORED_CLI_RULE" not in payload
    else:
        assert "STORED_CLI_RULE" in payload
    hint = payload[:payload.index(MARKER)]
    assert not re.search(r"(?:respond|reply|answer).*Turkish|Turkish.*(?:sentence|answer)", hint, re.I)


def test_codex_scene_save_hint_uses_manage_scene(monkeypatch):
    from providers.codex_provider import CodexProvider
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: True)
    provider = CodexProvider(binary_name="gpt-6-sol")
    provider._agent_guide = GUIDE
    provider._build_cmd("hello")
    assert re.search(r"Save scene:\s+unityMCP/manage_scene", provider._stdin_payload)


@pytest.mark.parametrize("running,answer,state", [
    (False, False, "off"), (True, True, "connected"),
    (True, False, "not_responding"), (True, RuntimeError("unavailable"), "not_responding"),
    (True, asyncio.TimeoutError(), "not_responding"),
])
def test_unity_mapping_checks_once_with_two_second_overall_timeout(monkeypatch, running, answer, state):
    check = AsyncMock(side_effect=answer if isinstance(answer, Exception) else None,
                      return_value=answer if isinstance(answer, bool) else False)
    monkeypatch.setattr(unity_mcp_manager, "enabled", True)
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: running)
    monkeypatch.setattr(unity_mcp_manager, "check_unity_connected", check)
    monkeypatch.setattr(ar, "get_addendum", lambda: "SAVED_RULE")
    current = runner(language="tr", workspace_path="")
    with patch.object(ar.asyncio, "wait_for", wraps=asyncio.wait_for) as wait:
        asyncio.run(current._prepare_agent_guide())
    # The guide follows the toggle only; the live state is the per-turn note.
    assert current._agent_guide == guide.compose("tr", project_open=False, unity_state="connected", addendum="SAVED_RULE")
    assert current._unity_note == guide.unity_note("tr", state)
    assert check.await_count == int(running)
    if running:
        assert wait.call_args.kwargs["timeout"] == 2.0
    else:
        wait.assert_not_called()


def test_unity_timeout_actually_cancels_a_stalled_check(monkeypatch):
    async def scenario():
        cancelled = asyncio.Event()
        async def check(*, workspace):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        monkeypatch.setattr(unity_mcp_manager, "enabled", True)
        monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: True)
        monkeypatch.setattr(unity_mcp_manager, "check_unity_connected", check)
        monkeypatch.setattr(ar, "get_addendum", lambda: None)
        current = runner()
        await asyncio.wait_for(current._prepare_agent_guide(), timeout=3.0)
        assert cancelled.is_set()
        assert current._agent_guide == guide.compose("en", project_open=True, unity_state="connected")
        assert current._unity_note == guide.unity_note("en", "not_responding")
    asyncio.run(scenario())


def test_guide_is_prepared_once_per_public_turn(monkeypatch):
    current = runner(provider_type="openai")
    prepare = AsyncMock()
    monkeypatch.setattr(current, "_prepare_agent_guide", prepare)
    monkeypatch.setattr(current, "_prepare_videos", AsyncMock(return_value=("hello", [])))
    async def fake(message):
        yield ar.AgentEvent("done", {})
    monkeypatch.setattr(current, "_run_openai", fake)
    asyncio.run(collect(current.run("hello")))
    assert prepare.await_count == 1


def test_partial_runner_uses_default_language_and_no_project(monkeypatch):
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(ar, "get_addendum", lambda: None)
    current = ar.AgentRunner.__new__(ar.AgentRunner)
    asyncio.run(current._prepare_agent_guide())
    assert current._agent_guide == guide.compose("tr", project_open=False, unity_state="off")


def test_agy_guide_and_hint_only_on_a_new_process_not_on_a_kept_one():
    from . import test_agy_stream_session as fixture
    from providers.agy_provider import AgyProvider
    async def scenario():
        harness = fixture.TestAgyStreamSession()
        await harness.asyncSetUp()
        try:
            session = fixture.agy_session.get_session(11)
            session.agent_guide = GUIDE
            with patch.object(AgyProvider, "_stream_instructions", return_value="PATCHED_HINT\n"):
                for message in ("first", "second"):
                    await harness.collect(session=session, message=message)
            assert len(harness.processes) == 1
            lines = harness.processes[0].stdin.lines
            first = json.loads(lines[0])["message"]["content"]
            second = json.loads(lines[1])["message"]["content"]
            assert first == guide.with_script_tool(GUIDE) + "\n\nPATCHED_HINT\n" + "first"
            assert first.count(MARKER) == 1 and first.count("PATCHED_HINT") == 1
            assert second == "second"
        finally:
            await harness.asyncTearDown()
    asyncio.run(scenario())


def test_agy_hint_has_no_forced_turkish_reply(monkeypatch):
    from providers.agy_provider import AgyProvider
    provider = AgyProvider(binary_name="gemini-3.6-flash")
    monkeypatch.setattr(provider, "_ensure_exec", lambda *args: None)
    text = provider._stream_instructions()
    assert not re.search(r"(?:respond|reply|answer).*Turkish|short Turkish|Turkish answer|Never drift to English", text, re.I)


def test_claude_sdk_guide_inside_preset_append_once(monkeypatch):
    from providers import claude_sdk_session as sdk
    options = []
    class Client:
        def __init__(self, *, options):
            self.options = options
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
    def make_options(**kwargs):
        options.append(kwargs)
        return SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", SimpleNamespace(
        ClaudeSDKClient=Client, ClaudeAgentOptions=make_options, HookMatcher=SimpleNamespace))
    monkeypatch.setattr(sdk, "claude_ikilisini_coz", lambda: None)
    monkeypatch.setattr(sdk.ClaudeSDKSession, "_reader_loop", AsyncMock())
    async def scenario():
        session = sdk.ClaudeSDKSession(987654, agent_guide=GUIDE)
        try:
            await session.start()
            await session.start()
        finally:
            await session.close()
    asyncio.run(scenario())
    assert len(options) == 1
    assert {"PostToolUse", "PostToolUseFailure"} <= options[0]["hooks"].keys()
    prompt = options[0]["system_prompt"]
    assert prompt["type"] == "preset" and prompt["preset"] == "claude_code"
    assert prompt["append"] == sdk._APP_SYSTEM_APPEND + "\n\n" + GUIDE
    assert prompt["append"].count(MARKER) == 1


@pytest.mark.parametrize("context", ["", "HANDOFF_CONTEXT"])
def test_codex_only_first_turn_of_each_thread_includes_guide(monkeypatch, context):
    from providers import codex_session
    from providers.codex_provider import CodexProvider
    current = runner(context=context)
    messages = []
    session = SimpleNamespace(_ctx_injected=False, is_live=False)
    async def stream(message, **kwargs):
        messages.append(message)
        session.is_live = True
        yield {"type": "done"}
    session.stream = stream
    monkeypatch.setattr(codex_session, "_SESSIONS", {})
    # The Codex path asks whether Unity MCP runs, which probes 127.0.0.1:8080: the owner's live port.
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(codex_session, "get_session", lambda *args, **kwargs: session)
    monkeypatch.setattr(CodexProvider, "_write_mcp_config", lambda *args: None)
    async def scenario():
        await collect(current._run_codex_session("first"))
        await collect(current._run_codex_session("second"))
        session.is_live = False
        await collect(current._run_codex_session("new thread"))
    asyncio.run(scenario())
    assert [message.count(MARKER) for message in messages] == [1, 0, 1]
    assert messages[0].startswith(guide.with_script_tool(GUIDE)) and messages[0].index(MARKER) < messages[0].index("first")
    assert messages[0].endswith("first")
    assert messages[1] == "second"
    assert messages[2].startswith(guide.with_script_tool(GUIDE)) and messages[2].index(MARKER) < messages[2].index("new thread")
    assert messages[2].endswith("new thread")
    if context:
        assert [message.count(context) for message in messages] == [1, 0, 1]
        for message, request in ((messages[0], "first"), (messages[2], "new thread")):
            assert message.index(MARKER) < message.index(context) < message.rindex(request)


@pytest.mark.parametrize("provider_type,method", [
    ("google", "_gemini_loop"), ("anthropic", "_anthropic_loop"), ("openai", "_openai_loop"),
])
def test_api_outgoing_system_receives_guide_once(monkeypatch, provider_type, method):
    current = runner(provider_type=provider_type, model_name="test-model", context="CONTEXT")
    monkeypatch.setattr(current, "_get_architect_wisdom", lambda: "")
    requests = []
    def capture(**kwargs):
        requests.append(kwargs)
        raise RuntimeError("captured request; no real API")
    async def capture_async(**kwargs):
        return capture(**kwargs)
    monkeypatch.setattr(ar.genai, "Client", lambda **kwargs: SimpleNamespace(
        models=SimpleNamespace(generate_content=capture)))
    monkeypatch.setattr(ar.anthropic, "AsyncAnthropic", lambda **kwargs: SimpleNamespace(
        messages=SimpleNamespace(create=capture_async)))
    monkeypatch.setattr(ar.openai, "AsyncOpenAI", lambda **kwargs: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=capture_async))))
    asyncio.run(collect(getattr(current, method)("hello")))
    assert len(requests) == 1
    request = requests[0]
    if provider_type == "google":
        text = request["config"].system_instruction
    elif provider_type == "anthropic":
        text = "\n".join(block["text"] for block in request["system"])
    else:
        text = request["messages"][0]["content"]
    assert text.count(MARKER) == 1
    assert GUIDE in text
    assert text.index(MARKER) > text.index(ar.SYSTEM_PROMPT)


def test_settings_endpoints_store_limits_language_and_token_guard(monkeypatch):
    from routes import config_routes
    values = {}
    db = SimpleNamespace(get_setting=lambda key: values.get(key),
                         set_setting=lambda key, value: values.__setitem__(key, value))
    monkeypatch.setattr(guide, "_settings_store", None)
    monkeypatch.setenv("LOCAL_APP_TOKEN", "guide-test-token")
    app = FastAPI()
    app.include_router(config_routes.create_config_router(db))
    client = TestClient(app)
    headers = {"X-Session-Token": "guide-test-token"}
    assert client.get("/agent-guide").status_code == 401
    assert client.put("/agent-guide/addendum", json={"text": "denied"}).status_code == 401
    assert values == {}
    for language in ("tr", "en"):
        response = client.get("/agent-guide", params={"lang": language}, headers=headers)
        assert response.status_code == 200
        assert response.json() == {"language": language, "sections": guide.sections(language), "addendum": ""}
    assert client.get("/agent-guide", headers=headers).json()["language"] == "tr"
    assert client.get("/agent-guide?lang=de", headers=headers).status_code == 422
    assert client.put("/agent-guide/addendum", json={"text": "  SAVED_RULE\n"}, headers=headers).status_code == 200
    assert guide.get_addendum() == "SAVED_RULE"
    assert client.get("/agent-guide", headers=headers).json()["addendum"] == "SAVED_RULE"
    assert client.put("/agent-guide/addendum", json={"text": "x" * 4000}, headers=headers).status_code == 200
    for body in ({"text": "x" * 4001}, {"text": None}, {"text": 1}, {"text": []}, {}, []):
        assert client.put("/agent-guide/addendum", json=body, headers=headers).status_code == 400
        assert guide.get_addendum() == "x" * 4000
    assert client.put("/agent-guide/addendum", json={"text": " \n "}, headers=headers).status_code == 200
    assert client.get("/agent-guide", headers=headers).json()["addendum"] == ""


def test_changed_guide_gives_session_rebuild_reason_and_unchanged_does_not():
    from providers import claude_sdk_session as sdk
    existing = SimpleNamespace(effort=None, model=None, cwd=".", mcp_servers={}, read_only=False,
                               agent_guide=GUIDE)
    common = dict(model=None, effort=None, workspace=".", mcp_servers={}, read_only=False)
    other = guide.compose("en", project_open=True, unity_state="not_responding", addendum="CUSTOM_RULE")
    assert ar._oturum_yeniden_kurma_gerekceleri(existing, agent_guide=GUIDE, **common) == []
    assert ar._oturum_yeniden_kurma_gerekceleri(existing, agent_guide=other, **common)
    sess = SimpleNamespace(cwd=".", model=None, effort=None, read_only=False, agent_guide=GUIDE)
    assert sdk._identity_mismatch(sess, {"agent_guide": GUIDE}) is None
    assert sdk._identity_mismatch(sess, {"agent_guide": other})


def _oneshot_argv_units(monkeypatch, cli_key, module_name, class_name, model, current_guide, scene_craft=""):
    module = importlib.import_module("providers." + module_name)
    provider = getattr(module, class_name)(binary_name=model)
    for resolver in ("resolve_cursor_cmd", "resolve_copilot_cmd", "resolve_opencode_cmd"):
        if hasattr(module, resolver):
            monkeypatch.setattr(module, resolver, lambda: ["fake-cli"])
    monkeypatch.setattr(provider, "_ensure_exec", lambda *args: None)
    if hasattr(provider, "_write_kimi_permissions"):
        monkeypatch.setattr(provider, "_write_kimi_permissions", lambda: None)
    if hasattr(provider, "_product_mcp_servers"):
        monkeypatch.setattr(provider, "_product_mcp_servers", lambda *args: {})
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    provider.resume_session_id = None
    sizes = []
    async def analyze_code(prompt, **kwargs):
        command = provider._build_cmd(prompt, workspace=".")
        units = lambda text: len(text.encode("utf-16-le")) // 2
        sizes.append(sum(units(part) + 1 for part in command))
        yield {"type": "final", "text": "ok"}
    provider.analyze_code = analyze_code
    from providers.oneshot_cli import _SESSIONS
    _SESSIONS.clear()
    current = runner(context="x" * 100000, model_name=model, conversation_id=991)
    current._agent_guide = current_guide
    current._scene_craft_note = scene_craft
    async def scenario():
        with patch("ai_providers.AIProviderManager.get_provider", return_value=provider):
            return await collect(current._run_oneshot_cli_session("short question", cli_key))
    events = asyncio.run(scenario())
    _SESSIONS.clear()
    return sizes, events


@pytest.mark.parametrize("cli_key,module_name,class_name,model", [
    ("kimi", "kimi_provider", "KimiProvider", "kimi-k3"),
    ("cursor", "cursor_provider", "CursorProvider", "cursor-auto"),
])
@pytest.mark.parametrize("language", ["en", "tr"])
def test_oneshot_argv_stays_within_windows_limit_with_largest_addendum(
        monkeypatch, cli_key, module_name, class_name, model, language):
    big = guide.compose(language, project_open=True, unity_state="not_responding", addendum="😀" * 4000)
    scene_craft = guide.with_scene_craft("", language=language)
    sizes, events = _oneshot_argv_units(monkeypatch, cli_key, module_name, class_name, model, big, scene_craft)
    assert len(sizes) == 1, events
    assert sizes[0] <= 32767


def test_oneshot_refuses_when_guide_leaves_no_room(monkeypatch):
    sizes, events = _oneshot_argv_units(monkeypatch, "kimi", "kimi_provider", "KimiProvider", "kimi-k3", "g" * 23500)
    assert sizes == []
    assert [event.type for event in events] == ["error"]
