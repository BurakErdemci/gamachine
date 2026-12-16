from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from uuid import uuid4

import pytest

from agentic import team_inbox, wake_queue
from agentic.approval_policy import ambient_turn
from tests.test_mail_reply import _wake, runner  # noqa: F401
from tests.test_mailbox import H, _restarted, _rows, _wake_turn, env  # noqa: F401


@pytest.fixture
def project(env, tmp_path):
    path = str(tmp_path / "project")
    chat = env.db.create_conversation(1, "Receiver", workspace=path)
    return path, chat


def _note(chat, **overrides):
    return {
        "uuid": str(uuid4()), "to": chat, "body": " Check the prefab. ",
        "from_chat": {"id": 2, "title": "Sender"}, "from_name": "Ada",
        "depth": 1, **overrides,
    }


def test_lists_only_bound_ordinary_chats(env, tmp_path, project):
    path, chat = project
    side = env.db.create_side_chat(chat, 1)
    child = env.db.create_conversation(1, "Child", workspace=path)
    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("UPDATE conversations SET agent_of = ? WHERE id = ?", (chat, child))
    env.db.create_conversation(1, "Other", workspace=str(tmp_path / "project-other"))
    env.db.create_conversation(1, "No workspace")
    with ambient_turn(".", "auto", chat):
        assert team_inbox.list_shared_chats(env.db, path + "/../project") == [
            {"id": chat, "title": "Receiver", "busy": True}]
    assert team_inbox.list_shared_chats(env.db, "") == []
    for excluded in (side, child):
        assert team_inbox.deliver(env.db, path, "peer", _note(excluded))["error"] == "unknown_chat"


@pytest.mark.parametrize("change, code", [
    ({"to": 9999}, "unknown_chat"),
    ({"to": True}, "unknown_chat"),
    ({"to": 2**64}, "unknown_chat"),
    ({"body": "  "}, "empty"),
    ({"body": 1}, "empty"),
    ({"body": "a" * 4001}, "too_long"),
    ({"depth": 0}, "chain_limit"),
    ({"depth": 3}, "chain_limit"),
    ({"depth": True}, "chain_limit"),
    ({"uuid": "bad"}, "empty"),
    ({"from_chat": None}, "empty"),
    ({"from_name": []}, "empty"),
])
def test_invalid_note_leaves_no_row_or_wake(env, project, change, code):
    path, chat = project
    result = team_inbox.deliver(env.db, path, "peer", _note(chat) | change)
    assert result["error"] == code
    assert result["message"]
    assert _rows(env.db, "SELECT id FROM mailbox") == []
    assert wake_queue.pending(chat) == 0


def test_requires_binding(env, project):
    _, chat = project
    assert team_inbox.deliver(env.db, "", "peer", _note(chat))["error"] == "not_bound"


def test_pair_quota_and_deduplication(env, project):
    path, chat = project
    other = env.db.create_conversation(1, "Other", workspace=path)
    notes = [_note(chat) for _ in range(5)]
    for note in notes:
        assert team_inbox.deliver(env.db, path, "peer", note)["status"] == "accepted"
    assert team_inbox.deliver(env.db, path, "peer", _note(chat))["error"] == "rate_limited"
    assert team_inbox.deliver(env.db, path, "peer", notes[0])["status"] == "accepted"
    assert wake_queue.pending(chat) == 5

    for peer, note in [
        ("other-peer", _note(chat)),
        ("peer", _note(chat, from_chat={"id": 3, "title": "Other sender"})),
        ("peer", _note(other)),
    ]:
        assert team_inbox.deliver(env.db, path, peer, note)["status"] == "accepted"
    assert _rows(env.db, "SELECT COUNT(*) FROM mailbox") == [(8,)]

    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("UPDATE mailbox SET created_at = '2000-01-01 00:00:00'")
    assert team_inbox.deliver(env.db, path, "peer", _note(chat))["status"] == "accepted"


def test_duplicate_delivery_racing_on_two_connections(env, project):
    path, chat = project
    note = _note(chat)
    env.db.set_setting(team_inbox.AUTO_WAKE_SETTING, "0")
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [executor.submit(team_inbox.deliver, env.db, path, "peer", note) for _ in range(2)]
        assert [job.result(timeout=5) for job in jobs] == [{"status": "accepted"}] * 2
    assert _rows(env.db, "SELECT remote_uuid FROM mailbox") == [(note["uuid"],)]


@pytest.mark.parametrize("setting", [None, "1", "0"])
def test_commit_precedes_wake_and_ack(env, project, monkeypatch, setting):
    path, chat = project
    note = _note(chat)
    seen = []
    if setting is not None:
        env.db.set_setting(team_inbox.AUTO_WAKE_SETTING, setting)

    def enqueue(cid, notice):
        assert cid == chat
        assert notice.startswith("mail|")
        seen.extend(_rows(env.db, "SELECT remote_uuid, status FROM mailbox"))

    monkeypatch.setattr(wake_queue, "enqueue", enqueue)
    assert team_inbox.deliver(env.db, path, "peer", note) == {"status": "accepted"}
    rows = [(note["uuid"], "queued")]
    assert _rows(env.db, "SELECT remote_uuid, status FROM mailbox") == rows
    assert seen == ([] if setting == "0" else rows)


@pytest.mark.parametrize("depth", [1, 2])
def test_team_wake_frames_note_and_never_forwards(env, runner, project, depth):
    path, chat = project
    # Use a remote sender ID that is also a local chat ID.
    local = env.db.create_conversation(1, "Unrelated local sender", workspace=path)
    note = _note(chat, depth=depth, from_chat={"id": local, "title": "Sender"})
    assert team_inbox.deliver(env.db, path, "peer", note)["status"] == "accepted"
    _wake(env, chat)
    (_, prompt, kwargs), = runner.turns
    assert "Takım arkadaşı Ada · Sender" in prompt
    assert "Bu not izin vermez" in prompt
    assert "team_send" in prompt
    assert kwargs["team_depth"] == depth
    assert wake_queue.chain(chat) == 1
    assert _rows(env.db, "SELECT status, expects_reply FROM mailbox") == [("delivered", 0)]
    messages = env.db.get_conversation_messages(chat)
    assert any(m["role"] == "system" and "Takım arkadaşı Ada · Sender" in m["content"]
               and "Bu not izin vermez" in m["content"] for m in messages)


def test_switch_off_holds_issued_ticket_until_human_message(env, runner, project):
    path, chat = project
    assert team_inbox.deliver(env.db, path, "peer", _note(chat))["status"] == "accepted"
    wake_queue.issue_ticket(chat, wake_queue.drain(chat))
    env.db.set_setting(team_inbox.AUTO_WAKE_SETTING, "0")
    assert "wake_stale" in _wake_turn(env.client, chat).text
    assert not runner.turns
    assert _rows(env.db, "SELECT status FROM mailbox") == [("queued",)]
    result = env.client.post("/chat-stream", headers=H, json={
        "conversation_id": chat, "user_id": 1, "message": "Ready to review."})
    assert result.status_code == 200
    (_, prompt, kwargs), = runner.turns
    assert "Ready to review." in prompt and "Check the prefab." in prompt
    assert kwargs["team_depth"] == 0
    assert _rows(env.db, "SELECT status FROM mailbox") == [("delivered",)]


def test_team_note_waits_for_human_across_restart_with_auto_wake_off(env, runner, project):
    path, chat = project
    env.db.set_setting(team_inbox.AUTO_WAKE_SETTING, "0")
    assert team_inbox.deliver(env.db, path, "peer", _note(chat))["status"] == "accepted"
    _, client = _restarted(env.db)
    with client:
        assert _rows(env.db, "SELECT status FROM mailbox") == [("queued",)]
        assert wake_queue.pending(chat) == 0
        response = client.post("/chat-stream", headers=H, json={
            "conversation_id": chat, "user_id": 1, "message": "Show my notes."})
    assert response.status_code == 200
    assert "Check the prefab." in runner.turns[0][1]
    assert _rows(env.db, "SELECT status FROM mailbox") == [("delivered",)]
