"""Measured agy 1.4.0 catalog, saved-model migration, and effort routing."""
import asyncio
import copy
import sqlite3
from unittest.mock import Mock, patch

import pytest

from agentic.chat_model import chat_model, turn_model
from providers.agy_provider import AgyProvider
from providers.cli_base import BaseCLIProvider
from providers.effort_caps import get_effort_caps
from tests.test_agy_cli_selection import AGY_SLUGS
from tests import test_agy_stream_session as stream_base


CLAUDE_MODELS = {
    "agy-claude-opus-5-5": "Claude Opus 5.5",
    "agy-claude-sonnet-5-5": "Claude Sonnet 5.5",
}
REPLACEMENTS = {
    "agy-claude-sonnet-4-6": "agy-claude-sonnet-5-5",
    "agy-claude-opus-4-6": "agy-claude-opus-5-5",
    **{
        f"gemini-{version}-flash{suffix}": "gemini-helium"
        for version in ("3.5", "3.6", "3.7", "3.8")
        for suffix in ("", "-low", "-medium", "-high", "-preview")
    },
    "gemini-3.1-pro-preview": "gemini-4-carbon",
    "gemini-3.1-pro-low": "gemini-4-carbon",
    "gemini-3.1-pro-high": "gemini-4-carbon",
    "gemini-4-argon": "gemini-4-carbon",
    "gemini-4-argon-low": "gemini-4-carbon",
    "gemini-4-argon-medium": "gemini-4-carbon",
    "gemini-4-argon-high": "gemini-4-carbon",
    "gemini-4-orchestrator-argon": "gemini-4-orchestrator-carbon",
    "gemini-pro-orchestrator-g1-pro": "gemini-4-orchestrator-carbon",
    "gemini-helium-low": "gemini-helium",
    "gemini-helium-medium": "gemini-helium",
    "gemini-helium-high": "gemini-helium",
    "gemini-helium-xhigh": "gemini-helium",
}


@pytest.fixture
def saved_config_db(monkeypatch):
    from database import DatabaseManager

    uri = "file:agy-model-config?mode=memory&cache=shared"
    connect = sqlite3.connect
    keeper = connect(uri, uri=True)
    keeper.execute(
        "CREATE TABLE ai_configs (user_id INTEGER PRIMARY KEY, provider_type TEXT, "
        "model_name TEXT, api_key TEXT, use_multi_agent INTEGER)"
    )
    monkeypatch.setattr(sqlite3, "connect", lambda path: connect(path, uri=True))
    db = DatabaseManager.__new__(DatabaseManager)
    db.db_path = uri
    try:
        yield db, keeper
    finally:
        keeper.close()


@pytest.mark.parametrize("old,new", REPLACEMENTS.items())
def test_default_subscription_config_normalizes_on_read_without_rewriting(saved_config_db, old, new):
    db, stored = saved_config_db
    db.save_ai_config(1, "subscription", old, "saved-key")

    assert db.get_ai_config(1) == ("subscription", new, "saved-key", True)
    assert stored.execute("SELECT model_name FROM ai_configs WHERE user_id = 1").fetchone() == (old,)


@pytest.mark.parametrize("provider,model", [
    *[("subscription", model) for model in REPLACEMENTS.values()],
    *[(provider, model) for provider in ("google", "anthropic", "ollama") for model in REPLACEMENTS],
    ("subscription", "claude-sonnet-4-6"), ("subscription", ""),
])
def test_default_config_preserves_current_and_non_subscription_models(saved_config_db, provider, model):
    db, _ = saved_config_db
    db.save_ai_config(1, provider, model, "saved-key")

    google_replacements = {
        "gemini-3.5-flash": "gemini-3.6-flash",
        "gemini-3.7-flash": "gemini-3.8-flash",
        "gemini-4-argon": "gemini-4-carbon",
    }
    expected = google_replacements.get(model, model) if provider == "google" else model
    assert db.get_ai_config(1) == (provider, expected, "saved-key", True)


def test_missing_default_config_is_preserved(saved_config_db):
    db, _ = saved_config_db
    assert db.get_ai_config(1) == ("subscription", "claude-sonnet-4-6", "", False)


def test_picker_and_map_match_the_measured_catalog(monkeypatch):
    from routes import config_routes

    # Keep the picker read entirely offline, including its local Ollama probe.
    monkeypatch.setattr(config_routes.urllib.request, "urlopen", Mock(side_effect=OSError("offline")))
    router = config_routes.create_config_router(Mock())
    models = asyncio.run(router.list_models(None))["subscription"]
    agy_models = [m for m in models if m["id"].startswith(("gemini-", "agy-"))]
    hydrogen_index = [m["id"] for m in models].index("gemini-4-hydrogen")
    assert models[hydrogen_index + 1] == {
        "id": "gemini-helium", "name": "Gemini Helium", "provider": "subscription", "tag": "recommended",
    }
    claude = {m["id"]: m["name"] for m in agy_models if m["id"].startswith("agy-claude-")}
    assert claude == CLAUDE_MODELS
    assert not set(REPLACEMENTS) & {m["id"] for m in models}
    assert not set(REPLACEMENTS) & BaseCLIProvider._AGY_MODEL_MAP.keys()
    assert not set(REPLACEMENTS) & BaseCLIProvider._AGY_EFFORT_LEVELS.keys()
    assert set(BaseCLIProvider._AGY_MODEL_MAP.values()) <= AGY_SLUGS
    for model in agy_models:
        assert BaseCLIProvider._resolve_agy_model(model["id"]) in AGY_SLUGS


@pytest.mark.parametrize("model,name", CLAUDE_MODELS.items())
@pytest.mark.parametrize("level,tier", [
    ("low", "low"), ("medium", "medium"), ("high", "high"),
    ("auto", "high"), (None, "high"), ("none", "high"), ("unknown", "high"),
])
def test_claude_effort_selects_the_slug(model, name, level, tier):
    provider = AgyProvider(binary_name=model)
    with patch.object(AgyProvider, "_agy_binary", return_value="fake-agy"):
        command = provider._build_cmd(thinking_level=level)
    assert provider._pending_agy_model_slug == f"{model.removeprefix('agy-')}-{tier}"
    assert provider._pending_agy_model_slug in AGY_SLUGS
    assert command[command.index("--model") + 1] == provider._pending_agy_model_slug


@pytest.mark.parametrize("model", CLAUDE_MODELS)
def test_claude_caps_and_unselected_effort(model):
    assert get_effort_caps("subscription", model)["levels"] == ["auto", "low", "medium", "high"]
    provider = AgyProvider(binary_name=model)
    with patch.object(AgyProvider, "_agy_binary", return_value="fake-agy"):
        provider._build_cmd()
    assert provider._pending_agy_model_slug == f"{model.removeprefix('agy-')}-high"


@pytest.mark.parametrize("model,levels", [
    ("gemini-4-neon", ["auto", "low", "medium", "high", "xhigh"]),
    ("gemini-4-orchestrator-neon", ["auto"]),
    ("gemini-4-hydrogen", ["auto", "low", "medium", "high", "xhigh"]),
    ("gemini-helium", ["auto", "low", "medium", "high", "xhigh"]),
    ("gemini-4-carbon", ["auto", "low", "medium", "high"]),
    ("gemini-4-orchestrator-carbon", ["auto"]),
    # gpt-oss keeps a fixed level.
    ("agy-gpt-oss-120b", ["auto"]),
])
def test_gemini_base_ids_expose_effort_and_fixed_models_stay_auto_only(model, levels):
    assert get_effort_caps("subscription", model)["levels"] == levels
    provider = AgyProvider(binary_name=model)
    with patch.object(AgyProvider, "_agy_binary", return_value="fake-agy"):
        provider._build_cmd(thinking_level="low")
    slug = BaseCLIProvider._AGY_MODEL_MAP[model]
    if "low" in levels:
        slug = slug.rsplit("-", 1)[0] + "-low"
    assert provider._pending_agy_model_slug == slug


@pytest.mark.parametrize("old,new", REPLACEMENTS.items())
@pytest.mark.parametrize("source", ["conversation", "message", "config"])
def test_saved_subscription_models_are_resolved_before_a_turn(old, new, source):
    db = Mock()
    db.get_conversation_model.return_value = ("subscription", old) if source == "conversation" else None
    db.get_latest_message_agent.return_value = ("agy", old) if source == "message" else None
    db.get_ai_config.return_value = ("subscription", old, "", None)
    db.set_conversation_model.return_value = True
    assert chat_model(db, 1, 7) == {"provider_type": "subscription", "model_name": new}
    assert turn_model(db, 1, 7) == ("subscription", new)
    slug = BaseCLIProvider._resolve_agy_model(old, "low")
    assert slug == BaseCLIProvider._resolve_agy_model(new, "low")
    assert slug in AGY_SLUGS
    assert get_effort_caps("subscription", old) == get_effort_caps("subscription", new)
    if source != "conversation":
        db.set_conversation_model.assert_called_once_with(7, "subscription", new, only_if_unset=True)


@pytest.mark.parametrize("provider,model,expected", [
    ("google", "gemini-3.5-flash", "gemini-3.6-flash"),
    ("google", "gemini-3.5-flash-medium", "gemini-3.5-flash-medium"),
    ("anthropic", "claude-sonnet-4-6", "claude-sonnet-4-6"),
    ("subscription", "claude-sonnet-4-6", "claude-sonnet-4-6"),
])
@pytest.mark.parametrize("source", ["conversation", "message", "config"])
def test_other_provider_models_keep_their_provider(provider, model, expected, source):
    db = Mock()
    db.get_conversation_model.return_value = (provider, model) if source == "conversation" else None
    agent = "claude" if provider == "subscription" else f"api-{provider}"
    db.get_latest_message_agent.return_value = (agent, model) if source == "message" else None
    db.get_ai_config.return_value = (provider, model, "", None)
    assert turn_model(db, 1, 7) == (provider, expected)


def test_a_concurrent_saved_model_winner_is_also_normalized():
    db = Mock()
    db.get_conversation_model.side_effect = [None, ("subscription", "agy-claude-opus-4-6")]
    db.get_latest_message_agent.return_value = None
    db.get_ai_config.return_value = ("subscription", "gemini-3.8-flash", "", None)
    db.set_conversation_model.return_value = False
    assert turn_model(db, 1, 7) == ("subscription", "agy-claude-opus-5-5")


@pytest.mark.parametrize("effort,thinking,expected", [("low", "high", "low"), (None, "medium", "medium"), (None, None, "auto")])
def test_runner_passes_the_chosen_effort(monkeypatch, effort, thinking, expected):
    from agentic.agent_runner import AgentRunner
    from providers import agy_session

    async def stream(message, **kwargs):
        assert kwargs["thinking_level"] == expected
        yield {"type": "done"}

    session = Mock(session_id=None, cwd=".")
    session.stream = stream
    monkeypatch.setattr(agy_session, "get_session", Mock(return_value=session))
    runner = AgentRunner(provider_type="subscription", api_key="", model_name="agy-claude-opus-5-5",
                         workspace_path=".", conversation_id=7, effort_level=effort, thinking_level=thinking)

    async def run():
        return [event async for event in runner._run_agy_session("hello")]

    events = asyncio.run(run())
    assert [event.type for event in events] == ["done"]


def test_one_shot_passes_effort_and_closes(monkeypatch):
    from providers import agy_session

    closed = []

    async def stream(self, message, **kwargs):
        assert kwargs["model"] == "agy-claude-sonnet-5-5"
        assert kwargs["thinking_level"] == "low"
        yield {"type": "response", "content": "answer"}

    async def close(self):
        closed.append(self.conversation_id)

    monkeypatch.setattr(agy_session.AgyStreamSession, "stream", stream)
    monkeypatch.setattr(agy_session.AgyStreamSession, "close", close)

    async def run():
        provider = AgyProvider(binary_name="agy-claude-sonnet-5-5")
        return [event async for event in provider.analyze_code("hello", thinking_level="low", cwd=".")]

    assert asyncio.run(run()) == [{"type": "final", "text": "answer"}]
    assert len(closed) == 1 and closed[0] < 0


@pytest.mark.parametrize("model,levels,slugs,spawn_count", [
    ("agy-claude-opus-5-5", ["low", "medium", "high", "auto", None, "unknown"],
     ["claude-opus-5-5-low", "claude-opus-5-5-medium", "claude-opus-5-5-high"], 3),
    # A saved tiered id migrates to its base id, so the effort picks the slug again.
    ("gemini-3.8-flash-medium", ["low", "high"], ["gemini-helium-low", "gemini-helium-high"], 2),
])
def test_session_restarts_only_when_the_effective_slug_changes(monkeypatch, model, levels, slugs, spawn_count):
    from providers import agy_provider, agy_session
    from tests.test_agy_stream_session import FakeProcess, SESSION_ID, TURNS

    processes = []
    commands = []
    register_workspace = Mock()

    async def spawn(*argv, **kwargs):
        commands.append(argv)
        turns = [copy.deepcopy(TURNS[0]) for _ in levels]
        for index, turn in enumerate(turns, 1):
            turn[-1]["result"]["num_turns"] = index
        process = FakeProcess(turns=turns)
        processes.append(process)
        return process

    monkeypatch.setattr(AgyProvider, "_agy_binary", Mock(return_value="fake-agy"))
    monkeypatch.setattr(AgyProvider, "_resolve_exec", staticmethod(lambda command: command))
    monkeypatch.setattr(AgyProvider, "_write_mcp_config", Mock())
    monkeypatch.setattr(AgyProvider, "_register_agy_workspace", register_workspace)
    monkeypatch.setattr(AgyProvider, "_write_step_gate", Mock(return_value=True))
    monkeypatch.setattr(AgyProvider, "_stream_instructions", Mock(return_value=""))
    monkeypatch.setattr(agy_provider, "write_gate_state", Mock())
    monkeypatch.setattr(agy_session, "_global_auto_mode", lambda: True)
    monkeypatch.setattr(agy_session.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(agy_session, "_SESSIONS", {})
    monkeypatch.setattr(agy_session, "_RESUME_IDS", {})

    async def run():
        monkeypatch.setattr(BaseCLIProvider, "_AGY_LOCK", asyncio.Lock())
        session = agy_session.get_session(7)
        try:
            async def collect(level):
                return [event async for event in session.stream("hello", model=model, thinking_level=level)]

            for level in levels:
                events = await asyncio.wait_for(collect(level), timeout=2)
                assert events[-1]["type"] == "done"
            assert session.model == model
            assert len(processes) == spawn_count
            assert [cmd[cmd.index("--model") + 1] for cmd in commands] == slugs
            assert register_workspace.call_count == spawn_count
            for command in commands[1:]:
                assert command[command.index("--conversation") + 1] == SESSION_ID
            assert all(process.returncode is not None for process in processes[:-1])
        finally:
            await session.close()

    asyncio.run(run())
    assert all(process.returncode is not None for process in processes)


class TestGeminiEffortReachesArgv(stream_base.TestAgyStreamSession):
    """The runner's effort level becomes the slug's tier suffix in the spawned argv."""

    async def run_runner(self, effort):
        from agentic.agent_runner import AgentRunner

        runner = AgentRunner(provider_type="subscription", api_key="", model_name="gemini-4-carbon",
                             workspace_path=".", conversation_id=11, effort_level=effort,
                             thinking_level=effort)
        return [event async for event in runner._run_agy_session("hello")]

    async def test_each_level_selects_its_own_slug(self):
        for level in ("low", "medium", "high"):
            self.spawns.clear()
            await self.run_runner(level)
            argv = self.spawns[-1][0]
            self.assertEqual(argv[argv.index("--model") + 1], f"gemini-4-carbon-{level}")
            await self.asyncTearDown()
            await self.asyncSetUp()


for _name in [n for n in dir(stream_base.TestAgyStreamSession) if n.startswith("test_")]:
    setattr(TestGeminiEffortReachesArgv, _name, None)
