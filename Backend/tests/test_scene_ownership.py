"""Scene and play ownership through the project check and turn lifecycle."""
import asyncio
import os

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from agentic import approval_policy, scene_ownership, subagents, turn_runner
from database import DatabaseManager
from routes.conversation_routes import create_conversation_router

SCENE = "Assets/Level.unity"
TOKEN = {"X-Session-Token": "test-token"}


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    scene_ownership.reset()
    monkeypatch.setenv("LOCAL_APP_TOKEN", TOKEN["X-Session-Token"])
    game = str(tmp_path / "Game")
    os.mkdir(game)
    db = DatabaseManager(str(tmp_path / "test.db"))
    db.save_workspace(1, game)
    parent = db.create_conversation(1, "Director")
    app = FastAPI()
    app.include_router(create_conversation_router(db))
    a = db.create_subagent(parent, 1, "Builder A", "subscription", "model", "high", subagents.RUNNING)
    b = db.create_subagent(parent, 1, "Builder B", "subscription", "model", "high", subagents.RUNNING)
    monkeypatch.setattr(subagents, "_DB", db)
    with TestClient(app) as client:
        yield client, db, game, parent, a, b
    scene_ownership.reset()


def check(workspace, chat, tool="scene_visit", action="edit", target=SCENE, **extra):
    client, _, game, *_ = workspace
    return client.post("/mcp-project-check", headers=TOKEN, json={
        "conversation_id": chat, "project_path": game, "tool": tool,
        "args": {"action": action, "target": target}, **extra,
    }).json()


def test_scene_ownership_is_case_insensitive_and_main_can_visit(workspace):
    _, _, _, parent, a, b = workspace
    assert check(workspace, parent)["ok"]
    assert check(workspace, a["child_conv"])["ok"]
    for chat in (parent, b["child_conv"]):
        result = check(workspace, chat, target="Assets/LEVEL.UNITY")
        assert not result["ok"]
        assert "Builder A" in result["detail"]


@pytest.mark.parametrize("event", ["finish", "stop", "close"])
def test_scene_lifecycle_releases_owner(workspace, monkeypatch, event):
    _, db, _, parent, a, b = workspace
    child = a["child_conv"]
    assert check(workspace, child)["ok"]
    if event == "finish":
        monkeypatch.setattr(turn_runner, "start_background_turn", lambda *args: "queued")
        monkeypatch.setattr(subagents, "_ensure_sweep", lambda: None)
        subagents._finish_turn(a, child, subagents.DONE, "Built the scene.", "")
    elif event == "stop":
        asyncio.run(subagents._stop_row(a))
    else:
        db.set_subagent_status(a["id"], subagents.DONE)
        monkeypatch.setattr(subagents, "_ensure_sweep", lambda: None)
        asyncio.run(subagents.close(parent, a["id"]))
    assert check(workspace, b["child_conv"])["ok"]


def test_lane_claim_refuses_another_helper(workspace):
    _, db, game, _, a, b = workspace
    db.begin_lane_operation(os.path.normcase(os.path.realpath(game)), "build", a["child_conv"], [SCENE])
    reply = check(workspace, b["child_conv"])
    assert not reply["ok"]
    assert "Builder A" in reply["detail"]


def test_play_lease_blocks_play_and_visits_until_stopped_after_turn(workspace):
    _, _, _, parent, a, b = workspace

    async def turn_body(turn):
        assert check(workspace, parent, "play_session", "start")["ok"]
        assert "Director" in check(workspace, a["child_conv"])["detail"]
        assert "Director" in check(workspace, b["child_conv"], "manage_editor", "play")["detail"]
        yield "turn done"

    async def run():
        turn = turn_runner.TurnInput(conversation_id=parent, origin="user")
        return [frame async for frame in turn_runner.run_turn(turn, turn_body)]

    assert asyncio.run(run()) == ["turn done"]
    assert not check(workspace, a["child_conv"], playing=True)["ok"]
    assert not check(workspace, a["child_conv"])["ok"]
    assert check(workspace, a["child_conv"], playing=False)["ok"]


def test_owner_resumes_play_unless_another_chat_is_first(workspace):
    _, _, _, parent, a, _ = workspace
    assert check(workspace, parent, "play_session", "start")["ok"]
    scene_ownership.release_play(parent)
    assert check(workspace, parent, "play_step", playing=True)["ok"]
    child = a["child_conv"]
    assert not check(workspace, child, "play_session", "stop", playing=True)["ok"]
    assert check(workspace, parent, "play_step", playing=True)["ok"]
    scene_ownership.release_play(parent)
    assert not check(workspace, parent, "play_step", playing=True)["ok"]
    assert check(workspace, child, "play_session", "stop", playing=True)["ok"]


def test_idle_timeout_cannot_displace_a_working_owner(workspace, monkeypatch):
    _, _, game, parent, a, _ = workspace
    now = 0
    monkeypatch.setattr(scene_ownership, "monotonic", lambda: now)
    with approval_policy.ambient_turn(game, "agent", parent):
        assert check(workspace, parent, "play_session", "start")["ok"]
        now += scene_ownership.CALL_TTL_S + 1
        assert not check(workspace, a["child_conv"], "play_session", "stop", playing=True)["ok"]
        assert check(workspace, parent, "play_step", playing=True)["ok"]
    now += scene_ownership.CALL_TTL_S + 1
    assert check(workspace, a["child_conv"], "play_session", "stop", playing=True)["ok"]


def test_play_timeout_respects_the_gate_before_the_runner_starts(workspace, monkeypatch):
    _, _, _, parent, a, _ = workspace
    now = 0
    monkeypatch.setattr(scene_ownership, "monotonic", lambda: now)
    assert check(workspace, parent, "play_session", "start")["ok"]
    now += scene_ownership.CALL_TTL_S + 1
    monkeypatch.setattr(turn_runner, "busy", lambda cid: cid == parent)
    assert not check(workspace, a["child_conv"], "play_session", "stop", playing=True)["ok"]
    assert check(workspace, parent, "play_step", playing=True)["ok"]


@pytest.mark.parametrize("already_owned", [False, True])
def test_lost_visit_expires_only_its_own_reservation(workspace, monkeypatch, already_owned):
    _, _, _, _, a, b = workspace
    now = 0
    monkeypatch.setattr(scene_ownership, "monotonic", lambda: now)
    if already_owned:
        assert check(workspace, a["child_conv"])["ok"]
    assert check(workspace, a["child_conv"], action="copy", operation_id="lost")["receipt_expected"]
    now += scene_ownership.CALL_TTL_S + 1
    assert check(workspace, b["child_conv"], playing=False)["ok"] is not already_owned


def test_play_and_copy_receipts_only_release_on_observed_outcome(workspace):
    _, _, _, parent, a, _ = workspace
    child = a["child_conv"]
    assert check(workspace, child, "scene_visit", "copy", operation_id="copy")["receipt_expected"]
    assert check(workspace, child, "scene_visit", "publish", operation_id="publish",
                 receipts={"copy": {"success": True}})["receipt_expected"]
    denied = check(workspace, parent, receipts={"publish": {"success": False}})
    assert not denied["ok"]
    assert check(workspace, child, "scene_visit", "discard", operation_id="discard")["ok"]
    assert check(workspace, parent, receipts={"discard": {"success": True}})["ok"]

    assert check(workspace, child, "run_playtest", "start", operation_id="play")["ok"]
    assert not check(workspace, parent, playing=False)["ok"]
    assert check(workspace, parent, playing=False, receipts={"play": {"success": True}})["ok"]


@pytest.mark.parametrize(("tool", "params"), [
    ("manage_editor", {"ACTION_": "play"}),
    ("run_tests", {"Mode_": "PlayMode"}),
    ("execute_menu_item", {"menuPath": "Edit/Play"}),
    ("execute_menu_item", {"menu_path": "Edit/Play Mode/Play"}),
])
def test_spelled_play_starts_reserve_lease(workspace, tool, params):
    _, _, _, _, a, b = workspace
    batch = {"Commands_": [{"Tool": tool, "Params_": params}]}
    assert check(workspace, a["child_conv"], "batch_execute", args=batch)["ok"]
    reply = check(workspace, b["child_conv"], "play_session", "start")
    assert not reply["ok"]
    assert "Builder A" in reply["detail"]


@pytest.mark.parametrize("path", [
    "Edit/Play", "Edit/Pause", "Edit/Step", "Edit/Stop", "Edit//Play/", "Edit/ Play %p", "Edit/Play Mode/Play Focused",
    "Edit/Play Mode/Play", "edit/play mode/pause", "Edit/Play Mode/Step", "Edit/Play Mode/Stop",
])
def test_play_control_menu_items_require_the_lease(workspace, path):
    _, _, _, _, a, b = workspace
    assert check(workspace, a["child_conv"], "play_session", "start")["ok"]
    menu = {"MenuPath_": path}
    reply = check(workspace, b["child_conv"], "execute_menu_item", args=menu)
    assert not reply["ok"]
    assert "Builder A" in reply["detail"]
    harmless = check(workspace, b["child_conv"], "execute_menu_item",
                     args={"menu_path": "GameObject/Align With View"})
    assert harmless["ok"]


def test_stop_menu_requires_confirmation_after_dispatch(workspace):
    _, _, _, _, a, b = workspace
    assert check(workspace, a["child_conv"], "play_session", "start")["ok"]
    stop = check(workspace, a["child_conv"], "execute_menu_item", operation_id="stop",
                 args={"menu_path": "Edit/Stop"})
    assert stop["receipt_expected"]
    assert not check(workspace, b["child_conv"], "play_session", "start")["ok"]
    assert not check(workspace, b["child_conv"], "play_session", "start",
                     receipts={"stop": {"success": True}}, playing=True)["ok"]
    assert check(workspace, b["child_conv"], "play_session", "start", playing=False)["ok"]


def test_editor_queue_fifo_retry_and_progress(workspace, monkeypatch):
    _, _, _, parent, a, b = workspace
    first, second = a["child_conv"], b["child_conv"]
    now = 10
    monkeypatch.setattr(scene_ownership, "monotonic", lambda: now)
    assert check(workspace, parent, "play_session", "start")["ok"]
    now += 4
    refused = check(workspace, first, operation_id="denied")
    assert not refused["ok"] and not refused["receipt_expected"]
    assert all(s in refused["detail"] for s in ("Director", "#1", "4s", "retry"))
    assert "#2" in check(workspace, second, "play_session", "start")["detail"]
    assert "#1" in check(workspace, first)["detail"]
    wait = subagents.row_progress(b)["wait"]
    assert wait["holder"] == "Director" and wait["position"] == 2 and wait["for"] == "play"
    assert not check(workspace, second, "play_session", "start", playing=False)["ok"]
    assert not check(workspace, parent, "play_session", "start", playing=False)["ok"]
    assert check(workspace, first, operation_id="visit", playing=False)["ok"]
    assert not check(workspace, second, "play_session", "start", playing=False)["ok"]
    assert check(workspace, second, "play_session", "start", playing=False,
                 receipts={"visit": {"success": True}})["ok"]
    assert not (subagents.row_progress(b) or {}).get("wait")


@pytest.mark.parametrize("reason", ["expire", "cancel", "stop"])
def test_editor_queue_drops_absent_waiters(workspace, monkeypatch, reason):
    _, _, _, parent, a, b = workspace
    now = 0
    monkeypatch.setattr(scene_ownership, "monotonic", lambda: now)
    assert check(workspace, parent, "manage_editor", "play")["ok"]
    assert not check(workspace, a["child_conv"])["ok"]
    if reason == "stop":
        asyncio.run(subagents._stop_row(a))
    elif reason == "cancel":
        scene_ownership.release_play(a["child_conv"])
    else:
        now += scene_ownership.WAIT_TTL_S + 1
    assert check(workspace, b["child_conv"], playing=False)["ok"]


def test_editor_queue_scene_owner_can_publish_without_losing_waiter_order(workspace):
    _, _, _, parent, a, b = workspace
    assert check(workspace, a["child_conv"])["ok"]
    assert "#1" in check(workspace, b["child_conv"])["detail"]
    assert "#2" in check(workspace, parent)["detail"]
    assert check(workspace, a["child_conv"], action="publish", operation_id="p")["ok"]
    assert not check(workspace, parent, receipts={"p": {"success": True}})["ok"]
    assert check(workspace, b["child_conv"])["ok"]


def test_killed_owner_lost_receipt_and_explicit_recovery(workspace, monkeypatch):
    _, _, _, parent, a, b = workspace
    now = 0
    monkeypatch.setattr(scene_ownership, "monotonic", lambda: now)
    assert check(workspace, a["child_conv"], "play_session", "start", operation_id="lost")["ok"]
    asyncio.run(subagents._stop_row(a))
    now += 1000
    assert not check(workspace, parent, playing=True)["ok"]
    assert check(workspace, parent, "play_session", "stop", playing=True, operation_id="recover")["ok"]
    assert not check(workspace, b["child_conv"], playing=True)["ok"]
    assert check(workspace, parent, receipts={"recover": {"success": True, "playing": False}})["ok"]


def test_failed_delivery_releases_scene_but_held_result_waits(workspace, monkeypatch):
    _, db, _, parent, a, b = workspace
    monkeypatch.setattr(subagents, "_ensure_sweep", lambda: None)
    def fail(*args):
        raise RuntimeError("queue unavailable")
    monkeypatch.setattr(turn_runner, "start_background_turn", fail)
    assert check(workspace, a["child_conv"])["ok"]
    subagents._finish_turn(a, a["child_conv"], subagents.DONE, "Done.", "")
    assert check(workspace, b["child_conv"])["ok"]
    monkeypatch.setattr(subagents, "_PAUSED", {parent})
    subagents._finish_turn(b, b["child_conv"], subagents.DONE, "Done.", "")
    assert not check(workspace, parent)["ok"]
    monkeypatch.setattr(db, "queue_turn_input", fail)
    with pytest.raises(RuntimeError):
        subagents.on_user_message(parent)
    assert check(workspace, parent)["ok"]


def test_folded_scene_paths_are_checked_for_ownership(workspace):
    _, _, _, _, a, b = workspace
    assert check(workspace, a["child_conv"], args={"Action_": "edit", "Target_": SCENE})["ok"]
    reply = check(workspace, b["child_conv"], "play_session", args={"Action_": "START", "Scene_": SCENE})
    assert not reply["ok"]
    assert "Builder A" in reply["detail"]


@pytest.mark.parametrize(("tool", "params", "field"), [
    ("manage_editor", {"action": "play", "action_": "stop"}, "action"),
    ("execute_menu_item", {"menu_path": "Edit/Play", "menuPath": "Edit/Pause"}, "menupath"),
    ("scene_visit", {"action": "copy", "source": SCENE, "Source_": "Assets/Other.unity"}, "source"),
    ("scene_visit", {"Action_": "edit", "Target": SCENE, "Steps_": [
        {"tool": "manage_scene", "params": {"action": "get_hierarchy", "Action_": "validate"}},
    ]}, "action"),
    ("batch_execute", {"commands": [
        {"tool": "manage_editor", "params": {"action": "play"}},
        {"tool": "run_tests", "params": {"mode": "PlayMode", "Mode_": "EditMode"}},
    ]}, "mode"),
])
def test_conflicting_parameter_spellings_refuse_the_whole_call(workspace, tool, params, field):
    _, _, _, _, a, b = workspace
    reply = check(workspace, a["child_conv"], tool, args=params)
    assert not reply["ok"]
    assert reply["detail"] == f"Conflicting spellings for '{field}'."
    assert check(workspace, b["child_conv"], "play_session", "start")["ok"]


@pytest.mark.parametrize("alias", ["Assets/Scenes./Main.unity", "Assets/Scenes /Main.unity", "Assets/SCENES~1/Main.unity"])
def test_windows_aliases_of_a_scene_cannot_be_played(workspace, alias):
    _, _, _, _, a, _ = workspace
    assert check(workspace, a["child_conv"], "play_session", args={"action": "start", "scene": "Assets/Scenes/Main.unity"})["ok"]
    assert not check(workspace, a["child_conv"], "play_session", args={"action": "start", "scene": alias})["ok"]
    assert not check(workspace, a["child_conv"], args={"action": "edit", "target": alias})["ok"]


@pytest.mark.parametrize("spelling", [f" {SCENE} ", SCENE.replace("Assets/", "Assets/./", 1),
                                      SCENE.replace("Assets/", "Assets//", 1)])
def test_other_spellings_of_an_owned_scene_cannot_be_played(workspace, spelling):
    _, _, _, _, a, b = workspace
    assert check(workspace, a["child_conv"], args={"action": "edit", "target": SCENE})["ok"]
    assert not check(workspace, b["child_conv"], "play_session", args={"action": "start", "scene": spelling})["ok"]


def test_identical_parameter_spellings_are_unambiguous(workspace):
    _, _, _, _, a, b = workspace
    request = {"action": "play", "Action_": "play"}
    assert check(workspace, a["child_conv"], "manage_editor", args=request)["ok"]
    assert not check(workspace, b["child_conv"], "play_session", "start")["ok"]


def test_editorless_helper_routes_its_tools_to_its_main_project(workspace, tmp_path):
    client, db, game, parent, *_ = workspace
    lane = os.path.join(game, ".gamachine", "lanes", "helper")
    os.makedirs(lane)
    row = db.create_subagent(parent, 1, "Lane helper", "subscription", "model", "high",
                             subagents.RUNNING, workspace=lane)
    child = row["child_conv"]
    db.begin_lane_operation(os.path.normcase(os.path.realpath(game)), "helper", child, [])
    db.save_workspace(1, str(tmp_path / "AnotherProject"))
    for tool in sorted(scene_ownership.EDITORLESS_TOOLS):
        response = client.post("/mcp-chat-workspace", headers=TOKEN, json={
            "conversation_id": child, "tool": tool,
        })
        assert os.path.samefile(response.json()["workspace"], game)
        assert check(workspace, child, tool, "status")["ok"]
    assert check(workspace, child, "manage_scene") == {
        "ok": False, "detail": "Editorless helper: use compile_check in the lane.",
    }
