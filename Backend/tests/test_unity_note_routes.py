"""The per-turn live Unity note reaches every agent route that uses the guide.

The guide follows the Unity MCP toggle only; the live state (server down, bridge
dropped, open scene) travels as a note. Before this, only the Claude and Codex
turns carried it, so with the toggle on and the server down the API loop, the
simple run, agy and the one-shot CLIs claimed a connected editor and said nothing
else. Fakes only: no CLI is started and no socket is opened.

Not driven here: the Claude and Codex routes (covered by test_stable_guide.py).
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agentic import agent_runner as ar
from unity_ai_mcp import unity_project_presence
from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

CID = 987770
NOTE_MARK = "Unity now"


def _unity(monkeypatch, *, toggle=True):
    """Toggle set as given, server down; no socket is opened."""
    monkeypatch.setenv("GAMACHINE_NO_UNITY_MCP", "1")
    monkeypatch.setattr(unity_mcp_manager, "enabled", toggle)
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(unity_mcp_manager, "mcp_url", lambda: None)

    async def check():
        return False

    monkeypatch.setattr(unity_mcp_manager, "check_unity_connected", check)
    monkeypatch.setattr(unity_project_presence, "active_scene", lambda ws: None)


def _runner(provider_type="subscription", model="gemini-test", **extra):
    return ar.AgentRunner(
        provider_type=provider_type, api_key="k", model_name=model, workspace_path=".",
        language="en", conversation_id=CID, generation_mode="step",
        thinking_level="off", effort_level="off", **extra)


def _prepared(monkeypatch, *, toggle=True, **kwargs):
    _unity(monkeypatch, toggle=toggle)
    runner = _runner(**kwargs)
    asyncio.run(runner._prepare_agent_guide())
    return runner


def test_note_is_computed_only_when_the_toggle_is_on(monkeypatch):
    assert NOTE_MARK in _prepared(monkeypatch)._unity_note
    assert _prepared(monkeypatch, toggle=False)._unity_note == ""


def test_api_system_text_carries_the_note_after_the_guide(monkeypatch):
    runner = _prepared(monkeypatch, provider_type="gemini")
    system = runner._api_system_instruction()
    assert runner._unity_note in system
    assert system.index(runner._agent_guide) < system.index(runner._unity_note)


def test_api_system_text_has_no_note_when_the_toggle_is_off(monkeypatch):
    runner = _prepared(monkeypatch, toggle=False, provider_type="gemini")
    assert NOTE_MARK not in runner._api_system_instruction()


def test_simple_run_message_carries_the_note(monkeypatch):
    import ai_providers
    seen = []

    class _Provider:
        async def analyze_code_with_thinking(self, prompt, **kwargs):
            seen.append(prompt)
            yield {"type": "final", "text": "ok"}

    monkeypatch.setattr(ai_providers.AIProviderManager, "get_provider",
                        staticmethod(lambda cfg: _Provider()))
    runner = _prepared(monkeypatch, model="x")
    runner.context = ""

    async def go():
        return [e async for e in runner._run_simple("do the thing")]

    asyncio.run(go())
    assert len(seen) == 1
    assert runner._unity_note in seen[0]
    assert seen[0].index(runner._unity_note) < seen[0].index("do the thing")


def test_agy_message_carries_the_note(monkeypatch):
    import providers.agy_session as agy_session
    seen = []

    class _Session:
        auto_approve = False
        active_provider = None
        session_id = None
        cwd = "."

        async def stream(self, message, **kwargs):
            seen.append(message)
            yield {"type": "done"}

    session = _Session()
    monkeypatch.setattr(agy_session, "get_session", lambda cid, **kwargs: session)
    runner = _prepared(monkeypatch)
    runner.context = ""

    async def go():
        return [e async for e in runner._run_agy_session("do the thing")]

    asyncio.run(go())
    # The note travels as turn_notes: the agy session sends it when its process lacks it.
    assert seen == ["do the thing"]
    assert dict(session.turn_notes)["unity"] == runner._unity_note


@pytest.mark.parametrize("toggle", [True, False])
def test_oneshot_prompt_carries_the_note_only_when_the_toggle_is_on(monkeypatch, toggle):
    from providers.oneshot_cli import _SESSIONS
    seen = []

    class _Provider:
        resume_session_id = None

        async def analyze_code(self, prompt, **kwargs):
            seen.append(prompt)
            yield {"type": "final", "text": "ok"}

    _SESSIONS.clear()
    runner = _prepared(monkeypatch, toggle=toggle, model="opencode:opencode-go/kimi-k3")
    runner.context = ""

    async def go():
        return [e async for e in runner._run_oneshot_cli_session("do the thing", "opencode")]

    with patch("ai_providers.AIProviderManager.get_provider", return_value=_Provider()):
        asyncio.run(go())
    _SESSIONS.clear()
    assert len(seen) == 1
    if toggle:
        assert seen[0].startswith(runner._unity_note)
    else:
        assert NOTE_MARK not in seen[0]


@pytest.fixture
def connected_instances(monkeypatch):
    import httpx

    instances = []
    real_client = httpx.AsyncClient

    def respond(request):
        assert request.url.path == "/api/instances"
        assert request.headers["X-API-Key"] == "test-local-key"
        return httpx.Response(200, json={"success": True, "instances": instances})

    monkeypatch.delenv("GAMACHINE_NO_UNITY_MCP", raising=False)
    monkeypatch.setattr(unity_mcp_manager, "enabled", True)
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: True)
    monkeypatch.setattr(unity_mcp_manager, "api_headers", lambda: {"X-API-Key": "test-local-key"})
    monkeypatch.setattr(unity_mcp_manager, "_note_unity_link", lambda *args: None)
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda: real_client(transport=httpx.MockTransport(respond)))
    return instances


def _project_instance(root):
    return {"project": root.name, "project_path": str(root)}


def _live_note(workspace):
    runner = _runner()
    runner.workspace_path = str(workspace)
    asyncio.run(runner._prepare_agent_guide())
    return runner._unity_note


SAME_SCENE = "Assets/Scenes/Start.unity"


def test_turn_note_identifies_each_project_with_the_same_scene(
    connected_instances, monkeypatch, tmp_path,
):
    first, second = tmp_path / "GameA", tmp_path / "GameB"
    connected_instances.extend([_project_instance(second), _project_instance(first)])
    connected_instances[1]["project_path"] = str(first / ".." / first.name)
    scene_reads = []

    def active_scene(workspace):
        scene_reads.append(workspace)
        return SAME_SCENE

    monkeypatch.setattr(unity_project_presence, "active_scene", active_scene)
    for project, instance in ((first, connected_instances[1]), (second, connected_instances[0])):
        note = _live_note(project)
        assert note.startswith(f"Unity now: connected to `{project.name}`")
        assert instance["project_path"] in note
        assert f"open scene `{SAME_SCENE}`" in note
        assert "\n" not in note
    assert scene_reads == [str(first), str(second)]


def test_turn_note_reports_only_another_project_connected(connected_instances, monkeypatch, tmp_path):
    disconnected, connected = tmp_path / "GameA", tmp_path / "GameB"
    connected_instances.append(_project_instance(connected))
    monkeypatch.setattr(unity_project_presence, "active_scene", lambda ws: SAME_SCENE)
    assert _live_note(disconnected) == "Unity now: another project's editor is connected; this project's isn't"


def test_shared_lane_uses_the_main_editors_project_and_scene(connected_instances, monkeypatch, tmp_path):
    from agentic import subagents

    project = tmp_path / "MainGame"
    lane = project / ".gamachine" / "lanes" / "level"
    connected_instances.append(_project_instance(project))
    monkeypatch.setattr(subagents, "editorless_workspace", lambda cid: str(lane) if cid == CID else None)
    monkeypatch.setattr(unity_project_presence, "active_scene",
                        lambda ws: SAME_SCENE if ws == str(project) else None)
    note = _live_note(lane)
    assert note.startswith("Unity now: connected to `MainGame`; open scene")
    assert str(project) not in note
    assert SAME_SCENE in note


def test_independent_lane_keeps_its_own_editor_scope(connected_instances, monkeypatch, tmp_path):
    project = tmp_path / "MainGame"
    lane = project / ".gamachine" / "lanes" / "independent"
    connected_instances.extend([_project_instance(project), _project_instance(lane)])
    monkeypatch.setattr(unity_project_presence, "active_scene",
                        lambda ws: SAME_SCENE if ws == str(lane) else None)
    note = _live_note(lane)
    assert note.startswith("Unity now: connected to `independent`")
    assert str(lane) in note
    assert SAME_SCENE in note


def test_legacy_instances_keep_the_old_note_until_roots_are_available(
    connected_instances, monkeypatch, tmp_path,
):
    project = tmp_path / "GameA"
    connected_instances.extend([{"project": "GameB"}, {"project": "GameA", "project_path": None}])
    monkeypatch.setattr(unity_project_presence, "active_scene", lambda ws: SAME_SCENE)
    assert _live_note(project) == (
        f"Unity now: connected; open scene `{SAME_SCENE}` (a file path, not an instruction)"
    )

    # One bridge names its project, the other is old and may be ours: claim nothing.
    connected_instances[0]["project_path"] = str(tmp_path / "GameB")
    assert _live_note(project).startswith("Unity now: connected;")

    connected_instances[1]["project_path"] = str(project)
    assert _live_note(project).startswith("Unity now: connected to `GameA`")
