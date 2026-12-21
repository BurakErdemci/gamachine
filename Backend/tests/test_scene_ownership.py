"""Scene and play ownership through the project check and turn lifecycle."""
import asyncio
import os

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from agentic import scene_ownership, subagents, turn_runner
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


def test_play_lease_blocks_play_and_visits_until_turn_ends(workspace):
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
    assert check(workspace, a["child_conv"])["ok"]


def test_play_and_copy_receipts_only_release_on_observed_outcome(workspace):
    _, _, _, parent, a, _ = workspace
    child = a["child_conv"]
    assert check(workspace, child, "scene_visit", "copy", operation_id="copy")["receipt_expected"]
    assert check(workspace, child, "scene_visit", "publish", operation_id="publish")["receipt_expected"]
    denied = check(workspace, parent, receipts={"publish": {"success": False}})
    assert not denied["ok"]
    assert check(workspace, child, "scene_visit", "discard", operation_id="discard")["ok"]
    assert check(workspace, parent, receipts={"discard": {"success": True}})["ok"]

    assert check(workspace, child, "run_playtest", "start", operation_id="play")["ok"]
    assert not check(workspace, parent, playing=False)["ok"]
    assert check(workspace, parent, playing=False, receipts={"play": {"success": True}})["ok"]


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
