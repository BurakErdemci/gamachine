"""GET /subagents/overview: the helpers of every chat in one read, for the chat list."""
import pytest
from cryptography.fernet import Fernet

import routes.subagent_routes as sr
from agentic import subagents
from database import DatabaseManager


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = DatabaseManager(str(tmp_path / "overview.db"))
    router = sr.create_subagent_router(db)
    subagents.configure(db=db)
    read = next(r.endpoint for r in router.routes if getattr(r, "path", "") == "/subagents/overview")
    yield db, read
    subagents.reset()


async def test_lists_helpers_of_all_chats_without_the_cleared_ones(env):
    db, read = env
    one, two = db.create_conversation(1, "Bir"), db.create_conversation(1, "Iki")
    a = db.create_subagent(one, 1, "cleared", "subscription", "m", "high", "done")
    db.dismiss_finished_subagents(one)
    b = db.create_subagent(two, 1, "works", "subscription", "m", "high", "running")
    c = db.create_subagent(one, 1, "done", "subscription", "m", "high", "running")
    db.set_subagent_status(c["id"], "done", "a long report")

    rows = (await read(x_session_token=""))["agents"]
    assert [(r["parent_conv"], r["id"]) for r in rows] == [(one, c["id"]), (two, b["id"])]
    assert a["id"] not in [r["id"] for r in rows]
    assert all("last_result" not in r for r in rows)


async def test_progress_is_cut_to_what_a_row_says(env):
    db, read = env
    parent = db.create_conversation(1, "Ana")
    row = db.create_subagent(parent, 1, "works", "subscription", "m", "high", "running")
    assert (await read(x_session_token=""))["agents"][0]["progress"] is None
    subagents.note_turn_start(row["child_conv"])
    assert set((await read(x_session_token=""))["agents"][0]["progress"]) == {"phase", "step", "steps_done", "idle_s"}


async def test_deleting_the_chat_takes_its_helpers_out(env):
    db, read = env
    parent = db.create_conversation(1, "Ana")
    db.create_subagent(parent, 1, "works", "subscription", "m", "high", "done")
    db.delete_conversation(parent)
    assert (await read(x_session_token=""))["agents"] == []


async def test_a_restart_keeps_them_listed_as_cut_off(env):
    db, read = env
    parent = db.create_conversation(1, "Ana")
    db.create_subagent(parent, 1, "works", "subscription", "m", "high", "running")
    db.interrupt_running_subagents()
    assert [r["status"] for r in (await read(x_session_token=""))["agents"]] == ["interrupted"]


def test_the_paired_phone_may_read_it():
    from remote import ui_dispatch
    import re
    assert any("GET" in methods and re.fullmatch(path, "/subagents/overview") for methods, path in _rules(ui_dispatch))


def _rules(module):
    return next(v for v in vars(module).values()
                if isinstance(v, (tuple, list)) and v and isinstance(v[0], tuple)
                and any("subagents" in str(e) for e in v))
