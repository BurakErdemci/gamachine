"""A Claude chat's live background task owns its computer cards after the turn ended."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import providers.claude_sdk_session as css
from agentic import approval_mode, approval_policy, cards
from agentic.command_gates import GATE_OWNERS
from computer_use import settings
from routes import subagent_routes
from routes.conversation_routes import create_conversation_router

SECRET = "bg-task-owner-secret"
PARAMS = {"pid": 4242, "bundle_id": "com.apple.TextEdit", "app_name": "TextEdit",
          "risky": False, "risk_reason": "", "summary": "Click OK", "foreground": False}
CID = 7


@pytest.fixture
def env(tmp_path, monkeypatch):
    # No AgentRunner turn anywhere: only the session can vouch.
    monkeypatch.setattr(approval_policy, "conversation_turn_in_flight", lambda cid: False)
    rows = {}
    db = MagicMock()
    db.db_path = str(tmp_path / "db.sqlite")
    db.get_setting.side_effect = rows.get
    db.set_setting.side_effect = rows.__setitem__
    db.get_conversation_owner.return_value = 1
    db.get_conversation_parent.return_value = None
    db.get_side_of.return_value = None
    approval_mode.set_ui_secret(SECRET)
    approval_mode.set_mode("auto", source="test")
    settings.set_enabled(db, True)
    cards.reset()
    app = FastAPI()
    app.include_router(create_conversation_router(db, {}))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield SimpleNamespace(db=db, rows=rows, client=client)
    for card in cards.list_pending():
        GATE_OWNERS.pop(card["card_id"], None)
    cards.reset()
    approval_mode.set_ui_secret("")


def _session(monkeypatch, *, task=True, foreground=False, reader_done=False, broken=False,
             backgrounded=True, kind="agent"):
    """A real session in the module registry, no CLI: the turn is over and one task runs."""
    sess = css.ClaudeSDKSession(conversation_id=CID)
    sess._started = True
    sess._client = MagicMock()
    sess._reader_task = SimpleNamespace(done=lambda: reader_done)
    assert sess._turn_active is False
    if task:
        sess._active_tasks["t1"] = "Build round.autoplay hook baseline"
        sess._task_meta["t1"] = {"kind": kind, "started_at": 0.0,
                                 "foreground": foreground, "subagent_owned": False,
                                 "backgrounded": backgrounded}
    sess._broken = broken
    monkeypatch.setitem(css._SESSIONS, CID, sess)
    return sess


def request(env, gate_id, **params):
    return env.client.post("/mcp-approval-request", json={
        "gate_id": gate_id, "tool": "computer_click", "conversation_id": CID,
        "params": {**PARAMS, **params}}).json()


def answer(env, gate_id, approved=True, **extra):
    return env.client.post("/mcp-approval-respond/" + gate_id,
                           headers={"X-Gamachine-UI-Secret": SECRET},
                           json={"approved": approved, **extra}).json()


def owner(env, gate_id):
    return env.client.get("/mcp-pending").json()["pending"][gate_id]["conversation_id"]


def test_live_background_task_owns_card_and_session_grant_sticks(env, monkeypatch):
    _session(monkeypatch)
    assert request(env, "bg-1")["status"] == "ok"
    assert owner(env, "bg-1") == CID
    answer(env, "bg-1", remember=False)
    assert settings.grants(env.db) == []
    # The second call of the same task needs no card: the session grant holds.
    second = request(env, "bg-2")
    assert second["status"] == "resolved" and second["approved"] is True
    assert "bg-2" not in env.client.get("/mcp-pending").json()["pending"]


def test_cards_off_applies_to_a_background_task(env, monkeypatch):
    _session(monkeypatch)
    assert env.client.post("/computer-use/settings/cards", json={"cards_off": True},
                           headers={"X-Gamachine-UI-Secret": SECRET}).status_code == 200
    r = request(env, "bg-off")
    assert r["status"] == "resolved" and r["approved"] is True


def test_no_task_and_no_turn_stays_unowned(env, monkeypatch):
    _session(monkeypatch, task=False)
    assert request(env, "idle-1")["status"] == "ok"
    assert owner(env, "idle-1") is None
    answer(env, "idle-1", remember=False)
    # Unowned: the approval covered that call only.
    assert request(env, "idle-2")["status"] == "ok"


def test_unowned_again_after_the_last_task_ends(env, monkeypatch):
    sess = _session(monkeypatch)
    assert request(env, "end-1")["status"] == "ok"
    assert owner(env, "end-1") == CID
    desc, counted = sess._task_ended("t1", "completed")
    assert counted
    assert request(env, "end-2")["status"] == "ok"
    assert owner(env, "end-2") is None


def test_retired_session_stops_vouching(env, monkeypatch):
    # Retiring clears the tasks too; the flag alone must already refuse, as a
    # retired session still in a stale reference may keep its list.
    sess = _session(monkeypatch)
    sess._retired = True
    assert sess._active_tasks
    assert sess.trusted_background_task is False
    assert request(env, "retired")["status"] == "ok"
    assert owner(env, "retired") is None


@pytest.mark.parametrize("kwargs", [
    {"reader_done": True},   # the reader hit EOF: the task list is stale
    {"broken": True},
    # A foreground tool left over (is_backgrounded=false at start) is not background work.
    {"foreground": True, "backgrounded": False},
    {"backgrounded": False}, # the CLI never said is_backgrounded=true
    {"kind": "bash"},        # a backgrounded shell (a dev server) makes no tool calls
])
def test_unproven_task_stays_unowned(env, monkeypatch, kwargs):
    _session(monkeypatch, **kwargs)
    assert request(env, "unproven")["status"] == "ok"
    assert owner(env, "unproven") is None


def test_task_of_another_chat_does_not_vouch(env, monkeypatch):
    sess = _session(monkeypatch)
    monkeypatch.delitem(css._SESSIONS, CID)
    sess.conversation_id = 8
    monkeypatch.setitem(css._SESSIONS, 8, sess)
    assert request(env, "other")["status"] == "ok"
    assert owner(env, "other") is None


def test_subagent_start_rule_is_unchanged_by_a_background_task(monkeypatch):
    # Sub-agents stay managed from a running turn only (see the lane report).
    monkeypatch.setattr(approval_policy, "conversation_turn_in_flight", lambda cid: False)
    _session(monkeypatch)
    assert subagent_routes._turn_in_flight(CID) is False


def test_task_with_no_meta_stays_unowned(env, monkeypatch):
    sess = _session(monkeypatch)
    sess._task_meta.clear()
    assert sess.trusted_background_task is False
    assert request(env, "no-meta")["status"] == "ok"
    assert owner(env, "no-meta") is None


def _started(task_id, task_type, **raw):
    from claude_agent_sdk import TaskStartedMessage
    data = {"task_id": task_id, "description": task_id, **raw}
    return TaskStartedMessage(subtype="task_started", data=data, task_id=task_id,
                              description=task_id, uuid="u-" + task_id, session_id="s1",
                              task_type=task_type)


def _updated(task_id, patch):
    from claude_agent_sdk import TaskUpdatedMessage
    return TaskUpdatedMessage(subtype="task_updated", data={}, task_id=task_id, patch=patch,
                              status=patch.get("status"))


def test_only_an_explicit_is_backgrounded_from_the_cli_vouches(monkeypatch):
    import asyncio
    sess = _session(monkeypatch, task=False)

    async def run():
        await sess._on_message(_started("plain", "local_agent"))
        assert sess.trusted_background_task is False
        await sess._on_message(_started("shell", "local_bash", is_backgrounded=True))
        assert sess.trusted_background_task is False
        await sess._on_message(_started("fg", "local_agent", is_backgrounded=False))
        assert sess.trusted_background_task is False
        # A later move to the background arrives as a task_updated patch.
        await sess._on_message(_updated("fg", {"is_backgrounded": True}))
        assert sess.trusted_background_task is True
        await sess._on_message(_updated("fg", {"status": "completed"}))
        assert sess.trusted_background_task is False
        await sess._on_message(_started("bg", "local_agent", is_backgrounded=True))
        assert sess.trusted_background_task is True

    asyncio.run(run())


def test_browser_claim_from_a_background_task_stays_unowned(env, monkeypatch):
    _session(monkeypatch)
    r = env.client.post("/browser/command", json={
        "tool": "browser_click", "args": {"snapshot_id": "s1", "ref": "9"},
        "conversation_id": CID}).json()
    assert r["ok"] is False and "turn is running" in r["error"]


def test_connector_claim_from_a_background_task_stays_unowned(env, monkeypatch):
    _session(monkeypatch)
    response = env.client.post("/connectors/gate", json={
        "conversation_id": CID, "connector": "blender", "tool": "look"})
    assert response.status_code == 200
    r = response.json()
    assert r.get("ok") is not True
    assert "turn is running" in str(r)


def _unity_card(env, gate_id):
    # A delete is critical, so balanced opens the card.
    approval_mode.set_mode("balanced", source="test")
    r = env.client.post("/mcp-approval-request", json={
        "gate_id": gate_id, "tool": "manage_gameobject", "conversation_id": CID,
        "params": {"action": "delete"}, "workspace_path": ""}).json()
    assert r["status"] == "ok", r
    return owner(env, gate_id)


def test_unity_mcp_card_from_a_background_task_is_owned(env, monkeypatch):
    _session(monkeypatch)
    assert _unity_card(env, "unity-bg") == CID
    # Owned means the chat's Stop answers it, as for a running turn.
    assert env.client.post(f"/chat-stop/{CID}").status_code == 200
    assert "unity-bg" not in env.client.get("/mcp-pending").json()["pending"]
    assert env.client.get("/mcp-approval-result/unity-bg").json()["approved"] is False


def test_unity_mcp_card_without_a_task_stays_unowned(env, monkeypatch):
    _session(monkeypatch, task=False)
    assert _unity_card(env, "unity-idle") is None


def test_backgrounded_shell_task_leaves_the_computer_card_unowned(env, monkeypatch):
    _session(monkeypatch, kind="bash")
    assert request(env, "shell")["status"] == "ok"
    assert owner(env, "shell") is None


@pytest.mark.parametrize("tool,params", [
    ("bash", {"command": "rm -rf build"}),
    ("delete_file", {"path": "Assets/a.cs"}),
    ("write_file", {"path": "Assets/a.cs", "content": "x"}),
    ("not_a_unity_tool", {"action": "delete"}),
])
def test_bridge_tool_card_from_a_background_task_stays_unowned(env, monkeypatch, tool, params):
    _session(monkeypatch)
    approval_mode.set_mode("balanced", source="test")
    r = env.client.post("/mcp-approval-request", json={
        "gate_id": "bridge-" + tool.replace("_", "-"), "tool": tool, "conversation_id": CID,
        "params": params, "workspace_path": ""}).json()
    assert r["status"] == "ok", r
    assert owner(env, r["gate_id"]) is None


def test_move_to_background_and_back_keeps_one_state(monkeypatch):
    import asyncio
    sess = _session(monkeypatch, task=False)

    async def run():
        await sess._on_message(_started("sub", "local_agent", is_backgrounded=False))
        meta = sess._task_meta["sub"]
        assert meta["foreground"] is True and sess._bg_subagents_running() is False
        assert sess.trusted_background_task is False
        # Moved to the background: Stop treats it as background work (no
        # interrupt, not stopped alone) and it vouches.
        await sess._on_message(_updated("sub", {"is_backgrounded": True}))
        assert meta["foreground"] is False and sess._bg_subagents_running() is True
        assert sess.trusted_background_task is True
        # Moved back to the foreground: it is the turn's tool again and stops vouching.
        await sess._on_message(_updated("sub", {"is_backgrounded": False}))
        assert meta["foreground"] is True and sess._bg_subagents_running() is False
        assert sess.trusted_background_task is False

    asyncio.run(run())


def test_subagent_owned_task_never_counts_as_foreground(monkeypatch):
    import asyncio
    sess = _session(monkeypatch, task=False)

    async def run():
        await sess._on_message(_started("inner", "local_bash", is_backgrounded=False,
                                        owned_by_subagent=True))
        await sess._on_message(_updated("inner", {"is_backgrounded": False}))
        assert sess._task_meta["inner"]["foreground"] is False

    asyncio.run(run())


def _results(sess):
    out = []

    async def emit(ev):
        out.append(ev)
    sess._emit = emit
    return out


def _notification(task_id, status):
    from claude_agent_sdk import TaskNotificationMessage
    return TaskNotificationMessage(subtype="task_notification", data={}, task_id=task_id,
                                   status=status, output_file="", summary="done",
                                   uuid="u", session_id="s")


@pytest.mark.parametrize("kind", ["local_agent", "local_bash"])
@pytest.mark.parametrize("notification_first", [False, True])
def test_terminal_patch_and_notification_show_one_result(monkeypatch, kind, notification_first):
    import asyncio
    sess = _session(monkeypatch, task=False)
    out = _results(sess)

    async def run():
        await sess._on_message(_started("work", kind, is_backgrounded=True))
        # Claude Code 2.1.347 sent both events, in this order, for both kinds.
        ends = [_updated("work", {"status": "completed", "end_time": 1797334611112}),
                _notification("work", "completed")]
        if notification_first:
            ends.reverse()
        await sess._on_message(ends[0])
        assert not sess.trusted_background_task
        await sess._on_message(ends[1])

    asyncio.run(run())
    results = [e for e in out if e["type"] == "tool_result"]
    assert len(results) == 1 and results[0]["success"]
    assert "work" in results[0]["summary"]
    assert "done" in results[0]["summary"]
    assert sess._done_tasks == ["work"]


def test_notification_without_a_start_is_shown_once_without_waking(monkeypatch):
    import asyncio
    sess = _session(monkeypatch, task=False)
    out = _results(sess)

    async def run():
        await sess._on_message(_notification("unseen", "failed"))
        await sess._on_message(_notification("unseen", "failed"))

    asyncio.run(run())
    results = [e for e in out if e["type"] == "tool_result"]
    assert len(results) == 1 and not results[0]["success"]
    assert not sess._done_tasks


def test_new_start_with_the_same_id_gets_its_own_result(monkeypatch):
    import asyncio
    sess = _session(monkeypatch, task=False)
    out = _results(sess)

    async def run():
        await sess._on_message(_started("work", "local_agent", is_backgrounded=True))
        await sess._on_message(_updated("work", {"status": "killed"}))
        await sess._on_message(_started("work", "local_agent", is_backgrounded=True))
        await sess._on_message(_notification("work", "completed"))

    asyncio.run(run())
    assert [e["success"] for e in out if e["type"] == "tool_result"] == [False, True]
    assert not sess.trusted_background_task


@pytest.mark.parametrize("identity", ["tool_use_id", "run_id"])
def test_late_end_cannot_consume_a_reused_task_id(monkeypatch, identity):
    import asyncio
    sess = _session(monkeypatch, task=False)
    out = _results(sess)

    def tag(message, run):
        message.data[identity] = run
        if identity == "tool_use_id":
            message.tool_use_id = run
        else:
            message.data["tool_use_id"] = "same-tool"
        return message

    async def run():
        await sess._on_message(tag(_started("id", "local_agent", is_backgrounded=True), "old"))
        await sess._on_message(_updated("id", {"status": "killed"}))
        await sess._on_message(tag(_started("id", "local_agent", is_backgrounded=True), "new"))
        old = tag(_notification("id", "stopped"), "old")
        old.summary = "first run stopped"
        await sess._on_message(old)
        assert sess.trusted_background_task
        await sess._on_message(tag(_updated("id", {"status": "failed"}), "old"))
        assert sess.trusted_background_task
        await sess._on_message(tag(_notification("id", "completed"), "new"))
        assert not sess.trusted_background_task

    asyncio.run(run())
    results = [e for e in out if e["type"] == "tool_result"]
    assert [e["success"] for e in results] == [False, True]
    assert "first run stopped" in results[0]["summary"]
    assert "done" in results[1]["summary"]


@pytest.mark.parametrize("retire", [False, True])
def test_terminal_patch_without_notification_has_one_fallback(monkeypatch, retire):
    import asyncio
    sess = _session(monkeypatch, task=False)
    monkeypatch.setattr(css, "_TASK_NOTIFICATION_WAIT_S", 0)

    async def run():
        sess._out_q = asyncio.Queue()
        await sess._on_message(_started("work", "local_agent", is_backgrounded=True))
        await sess._on_message(_updated("work", {"status": "killed"}))
        assert not sess.trusted_background_task
        if retire:
            sess._retire()
        await asyncio.sleep(0.01)
        await sess._on_message(_notification("work", "stopped"))
        assert not sess._pending_task_results
        events = [sess._out_q.get_nowait() for _ in range(sess._out_q.qsize())]
        results = [e for e in events if e["type"] == "tool_result"]
        assert len(results) == 1 and "killed" in results[0]["summary"]
        assert not results[0]["success"]

    asyncio.run(run())


@pytest.mark.parametrize("patch,status,ok", [
    ({"end_time": 1765800000000}, "completed", True),
    ({"end_time": 0}, "completed", True),
    ({"error": "boom"}, "failed", False),
])
def test_end_without_status_stops_vouching_and_reports_once(monkeypatch, patch, status, ok):
    import asyncio
    sess = _session(monkeypatch, task=False)
    out = _results(sess)

    async def run():
        await sess._on_message(_started("sub", "local_agent", is_backgrounded=True))
        assert sess.trusted_background_task is True
        await sess._on_message(_updated("sub", patch))
        # Ownership ends at once; no result is guessed from a status-less end.
        assert sess.trusted_background_task is False
        assert [e for e in out if e.get("type") == "tool_result"] == []
        await sess._on_message(_notification("sub", status))

    asyncio.run(run())
    results = [e for e in out if e.get("type") == "tool_result"]
    assert len(results) == 1 and results[0]["success"] is ok
    assert "sub" not in sess._active_tasks


@pytest.mark.parametrize("patch", [{"end_time": None, "error": None}, {"error": ""}])
def test_empty_end_fields_keep_vouching(monkeypatch, patch):
    import asyncio
    sess = _session(monkeypatch, task=False)
    _results(sess)

    async def run():
        await sess._on_message(_started("sub", "local_agent", is_backgrounded=True))
        await sess._on_message(_updated("sub", patch))
        assert sess.trusted_background_task is True

    asyncio.run(run())


def test_patch_without_an_end_keeps_the_task(monkeypatch):
    import asyncio
    sess = _session(monkeypatch, task=False)

    async def run():
        await sess._on_message(_started("sub", "local_agent", is_backgrounded=True))
        await sess._on_message(_updated("sub", {"description": "renamed"}))
        assert sess.trusted_background_task is True

    asyncio.run(run())


def _bash_card_owner(env, gate_id):
    approval_mode.set_mode("balanced", source="test")
    r = env.client.post("/mcp-approval-request", json={
        "gate_id": gate_id, "tool": "bash", "conversation_id": CID,
        "params": {"command": "rm -rf x"}, "workspace_path": ""}).json()
    assert r["status"] == "ok", r
    return owner(env, gate_id)


def test_ledger_error_keeps_a_bridge_card_unowned(env, monkeypatch):
    import unity_tool_policy
    _session(monkeypatch)
    ledger = unity_tool_policy._load()

    def boom(*_a, **_k):
        raise ValueError("corrupt ledger")
    monkeypatch.setattr(ledger, "load_ledger", boom)
    assert _bash_card_owner(env, "ledger-raises") is None


def test_ledger_without_is_critical_keeps_a_bridge_card_unowned(env, monkeypatch):
    import unity_tool_policy
    _session(monkeypatch)
    monkeypatch.delattr(unity_tool_policy._load(), "is_critical")
    assert _bash_card_owner(env, "ledger-incomplete") is None
