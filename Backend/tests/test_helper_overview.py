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


async def test_overview_and_poll_bound_queries_and_large_result_payloads(env, monkeypatch):
    import sqlite3
    import time
    from contextlib import closing

    db, read = env
    first = db.create_conversation(1, "One")
    second = db.create_conversation(1, "Two")
    now = time.time()
    report = "large result " * 500
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO subagents (parent_conv, child_conv, name, provider_type, model_name, "
            "effort, status, created_at, updated_at, last_result, dismissed) "
            "VALUES (?, ?, 'worker', 'subscription', 'm', 'high', 'done', ?, ?, ?, ?)",
            [(first if i < 300 else second, 1000 + i, now - 3 * 86400,
              now if i in (0, 300, 301) else now - 2 * 86400,
              report, int(i in (1, 301))) for i in range(2000)],
        )
    recorded = []
    connect = sqlite3.connect

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(recorded.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", trace)
    overview = await read(x_session_token="")
    assert len(recorded) == 2
    assert len(overview["agents"]) == 2
    assert overview["older"] == {first: 298, second: 1698}
    assert all("last_result" not in row for row in overview["agents"])

    page = await read(conversation_id=first, older=True, x_session_token="")
    assert len(page["agents"]) == 50 and page["cursor"]
    ids = [row["id"] for row in page["agents"]]
    assert ids == sorted(ids, reverse=True)
    page_two = await read(conversation_id=first, older=True, cursor=page["cursor"], x_session_token="")
    second_ids = [row["id"] for row in page_two["agents"]]
    assert len(second_ids) == 50 and max(second_ids) < min(ids)
    assert all(row["parent_conv"] == first for row in page_two["agents"])

    list_read = next(r.endpoint for r in sr.create_subagent_router(db).routes if r.path == "/subagents/list")
    recorded.clear()
    listing = await list_read(conversation_id=first, x_session_token="")
    assert len(recorded) == 2
    assert len(listing["agents"]) == 300
    assert sum(bool(row["last_result"]) for row in listing["agents"]) == 1
    assert sum(row["older"] for row in listing["agents"]) == 298
    assert len(listing["text"]) < 20000


async def test_old_helpers_with_held_reports_lanes_or_waiting_stay_in_overview(env, tmp_path):
    import sqlite3
    import time
    from contextlib import closing

    db, read = env
    parent = db.create_conversation(1, "Active work")
    lane = tmp_path / "project" / ".gamachine" / "lanes" / "editor"
    lane.mkdir(parents=True)
    held = db.create_subagent(parent, 1, "held", "subscription", "m", "high", "done")
    legacy = db.create_subagent(parent, 1, "editor lane", "subscription", "m", "high", "done", str(lane))
    pending = db.create_subagent(parent, 1, "editorless lane", "subscription", "m", "high", "done")
    waiting = db.create_subagent(parent, 1, "waiting", "subscription", "m", "high", "waiting")
    active = db.create_subagent(parent, 1, "running", "subscription", "m", "high", "running")
    old = db.create_subagent(parent, 1, "old", "subscription", "m", "high", "done")
    db.begin_lane_operation(str(tmp_path), "review", pending["child_conv"], [])
    mid = db.add_message(parent, "system", subagents.format_result(held, "report"))
    db.add_held_result(parent, mid)
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("UPDATE subagents SET updated_at = ?", (time.time() - 25 * 3600,))
    listing = await read(x_session_token="")
    assert [row["id"] for row in listing["agents"]] == [row["id"] for row in (held, legacy, pending, waiting, active)]
    assert listing["older"] == {parent: 1}
    page = await read(conversation_id=parent, older=True, x_session_token="")
    assert [row["id"] for row in page["agents"]] == [old["id"]]
