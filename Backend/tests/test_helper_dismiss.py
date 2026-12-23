"""Dismissing finished helpers from the UI strip while keeping their DB rows."""
import sqlite3
from contextlib import closing

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

import routes.subagent_routes as sr
from agentic import subagents
from database import DatabaseManager


def _ep(router, path, method=None):
    return next(
        r.endpoint for r in router.routes
        if getattr(r, "path", "") == path and (method is None or method in r.methods)
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = DatabaseManager(str(tmp_path / "dismiss.db"))
    srouter = sr.create_subagent_router(db)
    subagents.configure(db=db)
    yield db, srouter
    subagents.reset()


async def test_dismiss_hides_only_non_running_and_list_keeps_all(env):
    db, srouter = env
    parent = db.create_conversation(1, "Ana")
    done = db.create_subagent(parent, 1, "done-one", "subscription", "m", "high", "done")
    running = db.create_subagent(parent, 1, "run-one", "subscription", "m", "high", "running")
    stopped = db.create_subagent(parent, 1, "stop-one", "subscription", "m", "high", "stopped")
    err = db.create_subagent(parent, 1, "err-one", "subscription", "m", "high", "error")
    idle = db.create_subagent(parent, 1, "idle-one", "subscription", "m", "high", "idle")
    interrupted = db.create_subagent(parent, 1, "int-one", "subscription", "m", "high", "interrupted")

    listed_before = await _ep(srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert len(listed_before["agents"]) == 6
    assert all(a["dismissed"] is False for a in listed_before["agents"])

    res = await _ep(srouter, "/subagents/dismiss")(
        body={"conversation_id": parent}, x_session_token=""
    )
    assert res["dismissed"] == 5

    # Repeating dismiss when nothing new finished returns 0.
    res_again = await _ep(srouter, "/subagents/dismiss")(
        body={"conversation_id": parent}, x_session_token=""
    )
    assert res_again == {"dismissed": 0}

    listed_after = await _ep(srouter, "/subagents/list")(conversation_id=parent, x_session_token="")
    assert len(listed_after["agents"]) == 6
    by_id = {a["id"]: a for a in listed_after["agents"]}
    assert by_id[running["id"]]["dismissed"] is False
    for row in (done, stopped, err, idle, interrupted):
        assert by_id[row["id"]]["dismissed"] is True

    # Agent-facing text list still includes every helper.
    for row in (done, running, stopped, err, idle, interrupted):
        assert f'"{row["name"]}"' in listed_after["text"]


async def test_status_change_to_running_clears_dismissed(env):
    db, _ = env
    parent = db.create_conversation(1, "Ana")
    row = db.create_subagent(parent, 1, "worker", "subscription", "m", "high", "done")
    assert db.dismiss_finished_subagents(parent) == 1
    assert db.get_subagent(row["id"])["dismissed"] is True

    # A guarded transition that does not match leaves dismissed alone.
    assert db.set_subagent_status(row["id"], "running", only_from=("stopped",)) is False
    assert db.get_subagent(row["id"])["dismissed"] is True

    # A real transition to running clears dismissed so the helper shows up again.
    assert db.set_subagent_status(row["id"], "running") is True
    updated = db.get_subagent(row["id"])
    assert updated["status"] == "running"
    assert updated["dismissed"] is False


async def test_dismiss_refuses_other_owner_side_or_child_like_list(env):
    db, srouter = env
    parent = db.create_conversation(1, "Ana")
    kid = db.create_subagent(parent, 1, "child", "subscription", "m", "high", "done")
    side = db.create_side_chat(parent, 1)
    assert side is not None
    other_conv = db.create_conversation(2, "Baska")

    dismiss_ep = _ep(srouter, "/subagents/dismiss")
    for bad_conv, expected_status in ((other_conv, 404), (88888, 404), (None, 404), (side, 403), (kid["child_conv"], 403)):
        with pytest.raises(HTTPException) as exc:
            await dismiss_ep(body={"conversation_id": bad_conv}, x_session_token="")
        assert exc.value.status_code == expected_status

    # Verify the DB row was untouched.
    assert db.get_subagent(kid["id"])["dismissed"] is False


def test_migrates_existing_subagents_table_without_dismissed(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db_path = str(tmp_path / "legacy.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """CREATE TABLE subagents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_conv INTEGER NOT NULL,
                child_conv INTEGER NOT NULL UNIQUE,
                name TEXT NOT NULL,
                provider_type TEXT NOT NULL,
                model_name TEXT NOT NULL,
                effort TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                last_result TEXT)"""
        )
        conn.execute(
            "INSERT INTO subagents (parent_conv, child_conv, name, provider_type, model_name, effort, status, created_at, updated_at) "
            "VALUES (1, 2, 'old', 'subscription', 'm', 'high', 'done', 1.0, 1.0)"
        )
    db = DatabaseManager(db_path)
    rows = db.list_subagents(1)
    assert len(rows) == 1
    assert rows[0]["dismissed"] is False
    assert db.dismiss_finished_subagents(1) == 1
    assert db.list_subagents(1)[0]["dismissed"] is True


async def test_single_dismiss_and_undo_leave_other_batches_alone(env):
    db, router = env
    parent = db.create_conversation(1, "Parent")
    foreign = db.create_conversation(1, "Other")
    a, b, c = [db.create_subagent(parent, 1, name, "subscription", "m", "high", "done")
               for name in ("A", "B", "C")]
    other = db.create_subagent(foreign, 1, "Other", "subscription", "m", "high", "done")
    dismiss = _ep(router, "/subagents/dismiss")
    restore = _ep(router, "/subagents/restore")
    db.dismiss_finished_subagents(parent, a["id"])

    one = await dismiss({"conversation_id": parent, "agent_id": str(b["id"])}, x_session_token="")
    assert one["agent_ids"] == [b["id"]]
    assert db.get_subagent(b["id"])["dismissed"]
    assert not db.get_subagent(c["id"])["dismissed"]
    assert await restore({"conversation_id": parent, "dismissed_at": one["dismissed_at"]},
                         x_session_token="") == {"restored": 1}
    assert db.get_subagent(a["id"])["dismissed"]
    assert not db.get_subagent(b["id"])["dismissed"]
    for route in (dismiss, restore):
        with pytest.raises(HTTPException) as refused:
            await route({"conversation_id": parent, "agent_id": other["id"]}, x_session_token="")
        assert refused.value.status_code == 404
