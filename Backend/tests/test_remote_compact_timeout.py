"""Tests for per-request remote HTTP timeout clamping/dispatch and shielded compact."""
import asyncio
import math
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from database import DatabaseManager
from remote import rpc, ui_dispatch as d
from routes import conversation_routes as routes


class FakeSession:
    def __init__(self, name="pixel"):
        self.device_label = f"phone:{name}"
        self.closed = False
        self.sent = []

    async def send(self, obj):
        if self.closed:
            return False
        self.sent.append(obj)
        return True

    async def reply(self, obj):
        await self.send(obj)


@pytest.mark.parametrize("req,expected", [
    ({}, 30.0),
    ({"timeout_s": None}, 30.0),
    ({"timeout_s": True}, 30.0),
    ({"timeout_s": "60"}, 30.0),
    ({"timeout_s": math.nan}, 30.0),
    ({"timeout_s": math.inf}, 30.0),
    ({"timeout_s": 1}, 30.0),
    ({"timeout_s": 5}, 30.0),
    ({"timeout_s": 29}, 30.0),
    ({"timeout_s": 60}, 60.0),
    ({"timeout_s": 500}, 180.0),
    ({"timeout_s": 10**309}, 180.0),
])
def test_http_timeout_s_clamps_and_falls_back(req, expected):
    assert d.http_timeout_s(req) == expected


async def test_ui_dispatcher_http_uses_http_timeout_s(monkeypatch):
    monkeypatch.setenv("LOCAL_APP_TOKEN", "tok-remote-timeout")
    monkeypatch.delenv("UNITYAI_ALLOW_NO_TOKEN", raising=False)
    app = FastAPI()

    @app.post("/conversations/{conv}/compact")
    async def slow_compact(conv: int):
        await asyncio.sleep(1.0)
        return {"status": "success"}

    disp = rpc.Dispatcher(SimpleNamespace(), app=app)
    session = FakeSession()
    monkeypatch.setattr(d, "http_timeout_s", lambda req: 0.2)

    with pytest.raises(rpc.RpcError) as exc:
        await disp.ui.http(session, {"method": "POST", "path": "/conversations/1/compact", "timeout_s": 60}, 1)
    assert exc.value.error == "timeout"


async def test_compact_route_survives_cancelled_caller(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = DatabaseManager(str(tmp_path / "compact.db"))
    cid = db.create_conversation(1, "remote compact shield")
    for i in range(8):
        db.add_message(cid, "user" if i % 2 == 0 else "assistant", f"message {i}")

    async def fake_summarize(provider_type, api_key, model_name, prompt):
        return "shielded summary"

    db_started = asyncio.Event()
    cli_done = asyncio.Event()
    cli_calls = []

    orig_compact = db.compact_conversation

    def tracked_compact(*args, **kwargs):
        db_started.set()
        return orig_compact(*args, **kwargs)

    async def fake_cli(db_arg, conv_id):
        await asyncio.sleep(0.05)
        cli_calls.append(conv_id)
        cli_done.set()
        return None

    monkeypatch.setattr(routes, "require_conversation_owner", lambda *args: (1, {}))
    monkeypatch.setattr(routes.chat_model, "chat_model",
                        lambda *args: {"provider_type": "openai", "model_name": "fake"})
    monkeypatch.setattr(routes.api_compaction, "summarize", fake_summarize)
    monkeypatch.setattr(db, "compact_conversation", tracked_compact)
    monkeypatch.setattr(routes, "_cli_baglamini_kucult", fake_cli)

    router = routes.create_conversation_router(db, {})
    endpoint = next(r.endpoint for r in router.routes
                    if r.path == "/conversations/{conv_id}/compact")

    caller = asyncio.create_task(endpoint(cid, "token", None))
    await asyncio.wait_for(db_started.wait(), timeout=2.0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    await asyncio.wait_for(cli_done.wait(), timeout=2.0)
    assert cli_calls == [cid]
    assert db.get_memory(cid) == "shielded summary"
