"""Team settings require desktop proof in addition to the local session."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentic import mailbox, team_inbox, wake_queue
from agentic.approval_policy import ambient_turn
from remote import team_link
from routes import team_mail_routes, team_routes
from tests.test_mailbox import env  # noqa: F401
from tests.test_team_inbox import _note, project  # noqa: F401
from tests.test_team_link import TOKEN, UI, auth  # noqa: F401


@pytest.fixture
def api(env, auth, project, monkeypatch):
    path, _ = project
    hub = team_link.TeamLink(env.db, "hub", path, "Ada", "peer")
    monkeypatch.setattr(team_link, "_link", hub)
    monkeypatch.setattr(team_mail_routes, "_service", None)
    bridge = SimpleNamespace(
        team_link=hub, pending_pairing=lambda: {"source": "team"},
        start_pairing=AsyncMock(return_value={"qr_url": "invite"}),
        approve_pairing=AsyncMock(return_value={"device": {"kind": "peer"}}),
        reject_pairing=AsyncMock(return_value=True),
        join_team=AsyncMock(return_value="0123"), remove_team=AsyncMock(),
    )
    app = FastAPI()
    app.include_router(team_routes.create_team_router(bridge))
    app.include_router(team_mail_routes.create_team_mail_router(env.db))
    with TestClient(app) as client:
        yield client


def assert_guarded(api, method, path, body):
    secret_only = {"X-Gamachine-UI-Secret": "desktop"}
    assert api.request(method, path, headers=secret_only, json=body).status_code == 401
    for headers in (TOKEN, {**TOKEN, "X-Gamachine-UI-Secret": "wrong"}):
        response = api.request(method, path, headers=headers, json=body)
        assert response.status_code == 403
        assert response.json()["detail"] == "Takım bağlantısı yalnız uygulama arayüzünden açılabilir."


@pytest.mark.parametrize("method,path,body,expected", [
    ("POST", "/team/invite", {"project_path": "game"}, {"link": "invite", "qr_url": "invite"}),
    ("POST", "/team/approve", None, {"device": {"kind": "peer"}}),
    ("POST", "/team/reject", None, {"rejected": True}),
    ("POST", "/team/join", {"link": "invite", "project_path": "game", "name": "Ada"}, {"sas": "0123"}),
    ("DELETE", "/team", None, {"state": "off"}),
])
def test_link_changes_require_both_headers(api, method, path, body, expected):
    assert_guarded(api, method, path, body)
    response = api.request(method, path, headers=UI, json=body)
    assert response.status_code == 200 and response.json() == expected


def test_auto_wake_read_and_write(api):
    path = "/team/auto-wake"
    for enabled in (False, True):
        body = {"enabled": enabled}
        assert_guarded(api, "PUT", path, body)
        assert api.get(path, headers=TOKEN).json() == {"enabled": not enabled}
        assert api.put(path, headers=UI, json=body).json() == body
        assert api.get(path, headers=TOKEN).json() == body


def test_only_verified_ui_can_release_outside_a_turn(api, project):
    path, chat = project
    for route in ("status", "pending", "board", "chats"):
        assert api.get("/team/" + route, headers=TOKEN).status_code == 200
    body = {"conversation_id": chat}
    claim = {**body, "paths": ["Assets"], "doing": "Lighting"}
    release = {**body, "from_ui": True}
    with ambient_turn(path, "auto", chat):
        assert api.post("/team/claim", headers=TOKEN, json=claim).status_code == 200
        assert_guarded(api, "POST", "/team/release", release)
        assert api.post("/team/release", headers=TOKEN, json=body).json()["status"] == "released"
        assert api.post("/team/claim", headers=TOKEN, json=claim).status_code == 200
    assert api.post("/team/release", headers=TOKEN, json=body).status_code == 403
    assert_guarded(api, "POST", "/team/release", release)
    assert api.post("/team/release", headers=UI, json=release).json()["status"] == "released"
    assert api.get("/team/board", headers=TOKEN).json()["entries"] == []


def test_peer_quota_is_per_destination_across_sender_ids(env, project, monkeypatch):
    path, chat = project
    limit = 2 * mailbox.PAIR_LIMIT
    for sender in range(1, limit + 1):
        note = _note(chat, from_chat={"id": sender, "title": "Sender"})
        assert team_inbox.deliver(env.db, path, "peer", note) == {"status": "accepted"}
    extra = _note(chat, from_chat={"id": limit + 1, "title": "Sender"})
    assert team_inbox.deliver(env.db, path, "peer", extra) == team_inbox.error("rate_limited")
    assert team_inbox.deliver(env.db, path, "peer", note) == {"status": "accepted"}
    assert wake_queue.pending(chat) == limit
    other = env.db.create_conversation(1, "Other", workspace=path)
    assert team_inbox.deliver(env.db, path, "peer", _note(other)) == {"status": "accepted"}
    assert team_inbox.deliver(env.db, path, "other", extra) == {"status": "accepted"}
    later = datetime.now() + timedelta(seconds=mailbox.PAIR_WINDOW_S + 1)
    monkeypatch.setattr(team_inbox, "datetime", SimpleNamespace(now=lambda: later))
    assert team_inbox.deliver(env.db, path, "peer", _note(chat)) == {"status": "accepted"}
