"""Exercise the ownership check through the Unity request middleware."""
import asyncio
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from transport import project_scope
from transport.unity_instance_middleware import ToolError, UnityInstanceMiddleware


def test_scene_decisions_bypass_scope_cache_and_send_completion(monkeypatch):
    sent = []
    replies = [
        {"ok": True, "receipt_expected": True, "receipts_applied": True},
        {"ok": False, "detail": "Scene owned by Builder.", "receipts_applied": True},
        {"ok": True, "receipts_applied": True},
    ]

    class Backend:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def post(self, url, *, json, headers):
            sent.append((url, json))
            body = replies.pop(0)
            return SimpleNamespace(status_code=200, json=lambda: body)

    monkeypatch.setenv("LOCAL_APP_TOKEN", "token")
    monkeypatch.setattr(project_scope, "_cache", {})
    monkeypatch.setattr(project_scope, "_RECEIPTS", {})
    monkeypatch.setattr(project_scope.httpx, "AsyncClient", Backend)
    monkeypatch.setattr(project_scope, "_resolve_project_path", AsyncMock(return_value="/main"))
    monkeypatch.setattr(project_scope, "_editor_playing", AsyncMock(return_value=False))

    mw = UnityInstanceMiddleware()
    monkeypatch.setattr(mw, "_request_conversation_id", lambda: 7)
    monkeypatch.setattr(mw, "_inject_unity_instance", AsyncMock())
    approval = AsyncMock()
    monkeypatch.setattr(mw, "_require_approval", approval)
    ctx = SimpleNamespace(fastmcp_context=SimpleNamespace(get_state=AsyncMock(return_value="Main@123")))
    result = {"success": True, "data": {"saved": True}}
    call_next = AsyncMock(return_value=result)

    async def check():
        ctx.message = SimpleNamespace(name="scene_visit", arguments={"target": "Assets/Level.unity", "action": "edit"})
        assert await mw.on_call_tool(ctx, call_next) == result
        with pytest.raises(ToolError, match="owned by Builder"):
            await mw.on_call_tool(ctx, call_next)
        ctx.message.arguments["target"] = "Assets/Other.unity"
        assert await mw.on_call_tool(ctx, call_next) == result

    asyncio.run(check())
    assert call_next.await_count == approval.await_count == 2
    assert all(url.endswith("/mcp-project-check") for url, _ in sent)
    first, second, third = [body for _, body in sent]
    assert first["tool"] == "scene_visit"
    assert first["args"] == {"target": "Assets/Level.unity", "action": "edit"}
    assert second["receipts"] == {first["operation_id"]: {"success": True, "unsent": False}}
    assert third["receipts"] == {}
    assert third["args"]["target"] == "Assets/Other.unity"
    assert project_scope._cache == {}


@pytest.fixture
def admit(monkeypatch, tmp_path):
    app = Path(__file__).resolve().parents[3] / "Backend" / "app"
    monkeypatch.syspath_prepend(str(app))
    # These packages' own __init__ files load every AI provider, which the server environment lacks.
    for name in ("agentic", "providers"):
        package = ModuleType(name)
        package.__path__ = [str(app / name)]
        monkeypatch.setitem(sys.modules, name, package)
    from agentic import scene_ownership

    db = SimpleNamespace(
        get_conversation_owner=lambda chat: 1,
        get_conversation_title=lambda chat: f"Builder {chat}",
        get_subagent_by_child=lambda chat: None,
        lane_operations=lambda project: [],
    )

    def call(chat, tool, args, **kwargs):
        return scene_ownership.admit(db, str(tmp_path), chat, tool, args, **kwargs)

    scene_ownership.reset()
    yield call
    scene_ownership.reset()


@pytest.mark.parametrize("path", [
    "Edit/Play Mode/Play", "Edit/Play", "Edit/Pause", "Edit/Step", "Edit/Stop",
])
def test_direct_menu_reaches_lease_check_before_dispatch(monkeypatch, admit, path):
    assert admit(1, "play_session", {"action": "start"}) == (None, False)
    requests = []

    class Backend:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def post(self, url, *, json, headers):
            requests.append((url, json))
            detail, receipt = admit(json["conversation_id"], json["tool"], json["args"],
                                    playing=json["playing"], ticket=json["operation_id"])
            body = {"ok": detail is None, "detail": detail, "receipt_expected": receipt}
            return SimpleNamespace(status_code=200, json=lambda: body)

    monkeypatch.setenv("LOCAL_APP_TOKEN", "token")
    monkeypatch.setattr(project_scope.httpx, "AsyncClient", Backend)
    monkeypatch.setattr(project_scope, "_resolve_project_path", AsyncMock(return_value="/main"))
    monkeypatch.setattr(project_scope, "_editor_playing", AsyncMock(return_value=True))
    mw = UnityInstanceMiddleware()
    monkeypatch.setattr(mw, "_request_conversation_id", lambda: 2)
    monkeypatch.setattr(mw, "_inject_unity_instance", AsyncMock())
    approval = AsyncMock()
    monkeypatch.setattr(mw, "_require_approval", approval)
    ctx = SimpleNamespace(
        message=SimpleNamespace(name="execute_menu_item", arguments={"MENU_PATH_": path}),
        fastmcp_context=SimpleNamespace(get_state=AsyncMock(return_value="Main@123")),
    )
    dispatch = AsyncMock()

    with pytest.raises(ToolError, match="Busy, played by Builder 1"):
        asyncio.run(mw.on_call_tool(ctx, dispatch))
    approval.assert_not_awaited()
    dispatch.assert_not_awaited()
    project_scope._editor_playing.assert_awaited_once()
    [(url, body)] = requests
    assert url.endswith("/mcp-project-check")
    assert body["args"] == {"MENU_PATH_": path}


@pytest.mark.parametrize(("tool", "params"), [
    ("manage_editor", {"ACTION_": "play"}),
    ("run_tests", {"m_ode": "PlayMode"}),
    ("execute_menu_item", {"menuPath_": "Edit/Stop"}),
])
def test_nested_batch_preserves_play_intent_and_omits_tool_payloads(admit, tool, params):
    assert admit(1, "play_session", {"action": "start"}) == (None, False)
    projected = project_scope.project_check("batch_execute", {"commands": [
        {"tool": "batch_execute", "params": {"commands_": [
            {"tool": tool, "params": {**params, "code": "unused", "contents": "unused"}},
        ]}},
    ]})
    assert projected.args == {"commands": [
        {"tool": "batch_execute", "params": {"commands_": [
            {"tool": tool, "params": params},
        ]}},
    ]}
    detail, _ = admit(2, projected.tool, projected.args)
    assert "Busy, played by Builder 1" in detail


def test_projected_harmless_menu_is_admitted_with_play_lease(admit):
    assert admit(1, "play_session", {"action": "start"}) == (None, False)
    check = project_scope.project_check("execute_menu_item", {"menuPath": "Edit/Copy"})
    assert admit(2, check.tool, check.args) == (None, False)


def test_scene_visit_preserves_target_source_and_step_fields(admit):
    edit_fields = {"Action_": "edit", "Target_": "Assets/Level.unity"}
    step_fields = {"ACTION_": "modify", "Ta_rget": "Sphere", "Mode_": "local"}
    check = project_scope.project_check("scene_visit", {
        **edit_fields,
        "Steps_": [{"tool": "manage_gameobject", "params": {**step_fields, "properties": {"x": 1}}}],
    })
    assert check.args == {**edit_fields, "Steps_": [{"tool": "manage_gameobject", "params": step_fields}]}
    assert admit(1, check.tool, check.args, ticket="visit") == (None, True)

    copy_fields = {"Action_": "copy", "Source_": "Assets/Main.unity", "Target_": "Assets/Level.unity"}
    check = project_scope.project_check("scene_visit", {**copy_fields, "capture": False})
    assert check.args == copy_fields
    detail, _ = admit(2, check.tool, check.args)
    assert "owned by Builder 1" in detail


@pytest.mark.parametrize(("tool", "args", "field"), [
    ("execute_menu_item", {"menu_path": "Edit/Copy", "MENU_PATH_": "Edit/Play"}, "menupath"),
    ("batch_execute", {"commands": [
        {"tool": "run_tests", "params": {"mode": "EditMode", "mode_": "PlayMode"}},
    ]}, "mode"),
    ("scene_visit", {"action": "edit", "target": "Assets/Level.unity", "steps": [
        {"tool": "manage_gameobject", "params": {"action": "create", "action_": "modify"}},
    ]}, "action"),
    ("batch_execute", {
        "commands": [{"tool": "manage_editor", "params": {"action": "play", "code": "one"}}],
        "commands_": [{"tool": "manage_editor", "params": {"action": "play", "code": "two"}}],
    }, "commands"),
])
def test_projected_alias_conflicts_are_refused_by_backend(admit, tool, args, field):
    check = project_scope.project_check(tool, args)
    detail, receipt = admit(1, check.tool, check.args, ticket="operation")
    assert detail == f"Conflicting spellings for '{field}'."
    assert receipt is False
