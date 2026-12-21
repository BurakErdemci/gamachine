"""Exercise the ownership check through the Unity request middleware."""
import asyncio
from types import SimpleNamespace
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
