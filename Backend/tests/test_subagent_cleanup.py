"""Private helper history retention, against temporary databases only."""
import asyncio
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

import chat_files
from agentic import cards, subagent_cleanup as cleanup, subagents
from database import DatabaseManager
from providers import manager
from remote.ui_dispatch import http_allowed
from routes import subagent_routes

DAY = 86400


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = DatabaseManager(str(tmp_path / "retention.db"))
    subagents.configure(db)
    yield db
    subagents.reset()


def _age(db, agent, days, now):
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("UPDATE subagents SET updated_at = ? WHERE id = ?", (now - days * DAY, agent))


def _helper(db, *, parent=None, status="done", workspace=None):
    if parent is None:
        parent = db.create_conversation(1, "Parent")
    row = db.create_subagent(parent, 1, "Review", "subscription", "codex", "high", status, workspace)
    return row["id"], parent, row["child_conv"]


def _ep(db, path, method="GET"):
    return next(route.endpoint for route in subagent_routes.create_subagent_router(db).routes
                if route.path == path and method in route.methods)


def _legacy_mail(db, sender, recipient, status):
    # New mailbox calls reject helper chats. Older rows still need protection.
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO mailbox (from_conv, to_conv, body, status) VALUES (?, ?, 'note', ?)",
            (sender, recipient, status),
        )


async def test_compacts_only_the_child_and_retains_result(store):
    agent, parent, child = _helper(store)
    now = time.time()
    store.set_subagent_status(agent, "done", "final report")
    _age(store, agent, 31, now)
    parent_result = subagents.format_result(store.get_subagent(agent), "final report")
    result_message = store.add_message(parent, "system", parent_result)
    store.add_turn_input(child, "user", "private steps", "user")
    store.save_cli_session(child, "codex", "saved-id")
    store.save_turn_settings(child, 1, "en", "en", "medium", "high", False)
    _legacy_mail(store, child, parent, "delivered")
    with closing(sqlite3.connect(store.db_path)) as conn, conn:
        conn.execute("INSERT INTO chat_files (id, conversation_id, mime, size, created) "
                     "VALUES ('test-blob', ?, 'text/plain', 1, ?)", (child, now))
    child_folder = Path(chat_files._folder(store.db_path, child))
    parent_folder = Path(chat_files._folder(store.db_path, parent))
    child_folder.mkdir(parents=True)
    parent_folder.mkdir()
    (child_folder / "step.txt").write_text("private steps")
    (parent_folder / "result.txt").write_text("parent file")
    before = store.get_subagent(agent)

    assert cleanup.sweep_once(store, now=now) == 1
    assert store.get_subagent(agent) == {**before, "compacted_at": now}
    assert not child_folder.exists()
    assert (parent_folder / "result.txt").read_text() == "parent file"
    with closing(sqlite3.connect(store.db_path)) as conn:
        for table in ("messages", "chat_files", "cli_sessions", "turn_inputs", "turn_settings"):
            assert conn.execute(f"SELECT 1 FROM {table} WHERE conversation_id = ?", (child,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM mailbox WHERE from_conv = ? OR to_conv = ?",
                            (child, child)).fetchone() is None
        assert conn.execute("SELECT content FROM messages WHERE id = ?", (result_message,)).fetchone() == (parent_result,)
    assert store.get_conversation_owner(child) is None
    returned = await _ep(store, "/subagents/list")(conversation_id=parent, agent_id=agent, x_session_token="")
    assert returned["agent"]["last_result"] == "final report"
    assert returned["agent"]["compacted_at"] == now

    with pytest.raises(subagents.SubagentError) as refused:
        subagents.message(parent, agent, "restart")
    assert refused.value.code == "compacted"
    assert "Start a new helper" in refused.value.message
    assert f"agent_result({agent})" in refused.value.message
    assert cleanup.sweep_once(store, now=now + DAY) == 0
    store.delete_conversation(parent)
    assert store.get_subagent(agent) is None


@pytest.mark.parametrize("protection", [
    "running", "waiting-status", "approval-card", "held", "lane-folder", "lane-branch", "lane-operation",
    "incoming-mail", "outgoing-mail", "parent-in-flight", "child-open",
])
def test_never_removes_protected_helper(store, tmp_path, monkeypatch, protection):
    now = time.time()
    workspace = None
    if protection == "lane-folder":
        lane = tmp_path / "project" / ".gamachine" / "lanes" / "review"
        lane.mkdir(parents=True)
        (lane / "work.txt").write_text("pending lane work")
        workspace = str(lane)
    if protection == "lane-branch":
        project = tmp_path / "project"
        git = project / ".git"
        ref = git / "refs" / "heads" / "gamachine" / "review"
        ref.parent.mkdir(parents=True)
        ref.write_text("b" * 40)
        (git / "HEAD").write_text("ref: refs/heads/main")
        workspace = str(project / ".gamachine" / "lanes" / "review")
    status = {"running": "running", "waiting-status": "waiting",
              "approval-card": "idle"}.get(protection, "done")
    agent, parent, child = _helper(store, status=status, workspace=workspace)
    _age(store, agent, 31, now)
    mid = store.add_message(child, "assistant", "saved")
    if protection == "held":
        report = subagents.format_result(store.get_subagent(agent), "held")
        held = store.add_message(parent, "system", report)
        store.add_held_result(parent, held)
    elif protection == "approval-card":
        monkeypatch.setattr(cards, "list_pending",
                            lambda conv=None: [{"conversation_id": child}] if conv in (None, child) else [])
    elif protection == "lane-operation":
        store.begin_lane_operation(str(tmp_path), "review", child, [])
    elif protection == "incoming-mail":
        _legacy_mail(store, parent, child, "queued")
    elif protection == "outgoing-mail":
        _legacy_mail(store, child, parent, "pending_approval")
    elif protection == "parent-in-flight":
        monkeypatch.setattr(subagent_routes, "_turn_in_flight", lambda conv: conv == parent)
    elif protection == "child-open":
        monkeypatch.setattr(manager, "has_live_session", lambda conv: conv == child)

    assert cleanup.sweep_once(store, now=now) == 0
    assert store.get_subagent(agent)["compacted_at"] is None
    assert store.get_conversation_owner(child) == 1
    with closing(sqlite3.connect(store.db_path)) as conn:
        assert conn.execute("SELECT content FROM messages WHERE id = ?", (mid,)).fetchone() == ("saved",)
    if protection == "lane-folder":
        assert (Path(workspace) / "work.txt").read_text() == "pending lane work"
    if protection == "lane-branch":
        assert ref.read_text() == "b" * 40


def test_revalidates_after_selection_when_helper_restarts(store, monkeypatch):
    now = time.time()
    agent, _, child = _helper(store)
    _age(store, agent, 31, now)
    candidates = store.subagent_cleanup_candidates

    def restart(*args):
        rows = candidates(*args)
        assert [row[0] for row in rows] == [agent]
        assert store.set_subagent_status(agent, "running")
        return rows

    monkeypatch.setattr(store, "subagent_cleanup_candidates", restart)
    assert cleanup.sweep_once(store, now=now) == 0
    assert store.get_subagent(agent)["status"] == "running"
    assert store.get_conversation_owner(child) == 1


def test_dismissal_starts_a_separate_seven_day_window(store):
    now = time.time()
    agent, parent, _ = _helper(store)
    _age(store, agent, 8, now)
    store.set_setting(cleanup.RETENTION_SETTING, "90")
    store.dismiss_finished_subagents(parent, agent, at=now)
    assert cleanup.sweep_once(store, now=now + 6 * DAY) == 0
    assert cleanup.sweep_once(store, now=now + 8 * DAY) == 1


def test_never_leaves_old_dismissed_helpers_intact(store):
    now = time.time()
    agent, parent, _ = _helper(store)
    _age(store, agent, 60, now)
    store.dismiss_finished_subagents(parent, agent, at=now - 50 * DAY)
    store.set_setting(cleanup.RETENTION_SETTING, "0")
    assert cleanup.sweep_once(store, now=now) == 0
    assert store.get_subagent(agent)["compacted_at"] is None


def test_merged_operation_allows_cleanup(store, tmp_path):
    now = time.time()
    workspace = tmp_path / ".gamachine" / "lanes" / "review"
    workspace.mkdir(parents=True)
    keep = workspace / "leftover.txt"
    keep.write_text("belongs to the workspace")
    agent, _, child = _helper(store, workspace=str(workspace))
    operation = store.begin_lane_operation(str(tmp_path), "review", child, [])
    store.finish_lane_operation(operation, {"result": "merged"})
    _age(store, agent, 31, now)
    assert cleanup.sweep_once(store, now=now) == 1
    assert keep.read_text() == "belongs to the workspace"


def test_recorded_editor_merge_allows_cleanup(store, tmp_path):
    now = time.time()
    workspace = str(tmp_path / ".gamachine" / "lanes" / "review")
    agent, _, _ = _helper(store, workspace=workspace)
    _age(store, agent, 31, now)
    assert cleanup.sweep_once(store, now=now) == 0
    store.finish_editor_lane(workspace, 1)
    assert cleanup.sweep_once(store, now=now) == 1


def test_cap_is_fifty_per_run(store):
    now = time.time()
    parent = store.create_conversation(1, "Batch")
    for _ in range(51):
        agent, _, _ = _helper(store, parent=parent)
        _age(store, agent, 31, now)
    assert cleanup.sweep_once(store, now=now) == 50
    assert sum(row["compacted_at"] is not None for row in store.list_subagents(parent)) == 50
    assert cleanup.sweep_once(store, now=now) == 1


async def test_schedule_waits_before_first_run_and_survives_failure(store, monkeypatch, caplog):
    delays = []
    calls = []

    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise asyncio.CancelledError

    async def run(sweep, db):
        assert delays and db is store and sweep is cleanup.sweep_once
        calls.append(sweep)
        if len(calls) == 1:
            raise ValueError("first sweep failed")

    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(asyncio, "to_thread", run)
    assert cleanup.start_cleanup(store) is None
    with pytest.raises(asyncio.CancelledError):
        await cleanup.cleanup_loop(store)
    assert delays == [180, 21600, 21600]
    assert len(calls) == 2
    assert "retention sweep failed" in caplog.text


async def test_retention_routes_validate_and_phone_is_read_only(store):
    get = _ep(store, "/subagents/retention")
    post = _ep(store, "/subagents/retention", "POST")
    assert await get(x_session_token="") == {"days": 30}
    for days in cleanup.RETENTION_OPTIONS:
        assert await post({"days": days}, x_session_token="") == {"days": days}
        assert await get(x_session_token="") == {"days": days}
    for days in (1, True, "7", 90.0, None):
        with pytest.raises(HTTPException) as refused:
            await post({"days": days}, x_session_token="")
        assert refused.value.status_code == 422
    assert http_allowed("GET", "/subagents/retention")
    assert not http_allowed("POST", "/subagents/retention")
    assert http_allowed("POST", "/subagents/dismiss")
    assert http_allowed("POST", "/subagents/restore")


def test_helpers_from_before_the_update_get_the_whole_period_from_then_on(store):
    """An update must not delete steps the user never heard could go, cleared ones included."""
    agent, _parent, child = _helper(store)
    cleared, _, cleared_child = _helper(store)
    installed = time.time()
    for row in (agent, cleared):
        _age(store, row, 200, installed)
    with closing(sqlite3.connect(store.db_path)) as conn, conn:
        conn.execute("UPDATE subagents SET dismissed = 1 WHERE id = ?", (cleared,))
    cleanup.mark_start(store, now=installed)
    cleanup.mark_start(store, now=installed + 5 * DAY)  # only the first start counts
    assert cleanup.sweep_once(store, now=installed + 60) == 0
    assert cleanup.sweep_once(store, now=installed + 6 * DAY) == 0
    assert cleanup.sweep_once(store, now=installed + 8 * DAY) == 1  # the cleared one: seven days
    assert store.get_conversation_owner(cleared_child) is None and store.get_conversation_owner(child) is not None
    assert cleanup.sweep_once(store, now=installed + 31 * DAY) == 1
