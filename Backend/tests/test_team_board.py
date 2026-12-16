"""Hub board invariants, using the mailbox suite's isolated database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from agentic import team_board as board
from database import DatabaseManager
from tests.test_mailbox import env  # noqa: F401


def claim(db, paths, side="hub", cid=1, doing="Lighting"):
    return board.claim(db, side, "Ada", {"id": cid, "title": "Level"}, paths, doing)["entry"]


@pytest.mark.parametrize("raw,expected", [
    ("Assets/Scenes/", "Assets/Scenes"), ("Assets\\Scenes\\Main.unity", "Assets/Scenes/Main.unity"),
    ("ProjectSettings\\", "ProjectSettings"), ("Assets/A..B", "Assets/A..B"), ("A" * 300, "A" * 300),
])
def test_normalize(raw, expected):
    assert board.normalize_path(raw) == expected


@pytest.mark.parametrize("raw", [
    None, 5, "", " ", "/", "/Assets", "\\Assets", "\\\\share\\file", "D:game", "c:\\Assets",
    "..", "../Assets", "Assets/../Main", "Assets\\..\\Main", "Assets/..", "Assets//Scenes",
    "Assets//", "Assets/*", "a?b", "a\0b", "A" * 301,
])
def test_bad_path_names_the_input(raw):
    with pytest.raises(board.BoardError) as error:
        board.normalize_path(raw)
    assert error.value.code == "bad_path" and str(raw) in error.value.message


@pytest.mark.parametrize("left,right,overlap", [
    ("Assets/Scene", "Assets/Scenes", False),
    ("Assets/Scenes", "Assets/Scenes/Main.unity", True),
    ("assets/SCENES", "Assets/Scenes", True),
    ("Assets/Scenes/main.unity", "ASSETS", True),
    ("Assets/A", "Assets/B", False),
    ("Assets/A.cs", "Assets/A.cs.meta", False),
])
def test_overlap_is_symmetric(left, right, overlap):
    assert board.overlaps(left, right) is overlap
    assert board.overlaps(right, left) is overlap


@pytest.mark.parametrize("side,cid", [("peer", 1), ("hub", 2)])
def test_all_conflicts_and_no_partial_merge(env, side, cid):
    claim(env.db, ["Assets/Scenes", "Assets/Lights/Sun.prefab"])
    claim(env.db, ["Scripts"], side, cid)
    before = board.get(env.db)
    with pytest.raises(board.BoardError) as error:
        claim(env.db, ["New", "assets\\Scenes\\Main.unity", "Assets/Lights"], side, cid, "Changed")
    assert error.value.code == "conflict"
    owner = {"owner_name": "Ada", "chat_title": "Level", "doing": "Lighting"}
    assert error.value.conflicts == [
        {**owner, "path": "assets/Scenes/Main.unity", "held_path": "Assets/Scenes"},
        {**owner, "path": "Assets/Lights", "held_path": "Assets/Lights/Sun.prefab"},
    ]
    assert board.get(env.db) == before


def test_merge_refreshes_in_place_and_survives_reopen(env, monkeypatch):
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    monkeypatch.setattr(board, "_now", lambda: now)
    first = claim(env.db, ["Assets/Scene/", "ASSETS/SCENE"])
    now += timedelta(hours=5)
    second = claim(env.db, ["assets/scene", "Assets/Scenes"], doing="Sky")
    assert second == {**first, "paths": ["Assets/Scene", "Assets/Scenes"],
                      "doing": "Sky", "updated_at": now.isoformat()}
    now += timedelta(hours=1)
    assert board.get(env.db) == {"entries": [second], "rev": 2}
    assert board.get(DatabaseManager(env.db.db_path))["entries"] == [second]


@pytest.mark.parametrize("remaining", [None, [], ["Assets/B"]])
def test_partial_release_and_last_path_delete(env, remaining):
    claim(env.db, ["Assets/A", "Assets/B"])
    peer = claim(env.db, ["Other"], "peer")
    partial = board.release(env.db, "hub", 1, ["assets\\a/"])
    assert partial["status"] == "released" and partial["entry"]["paths"] == ["Assets/B"]
    assert board.release(env.db, "hub", 1, remaining) == {"status": "released", "entry": None}
    assert board.get(env.db) == {"entries": [peer], "rev": 4}
    board.release(env.db, "hub", 1)
    assert board.get(env.db)["rev"] == 4
    board.clear(env.db)
    assert board.get(env.db) == {"entries": [], "rev": 5}


@pytest.mark.parametrize("operation", ["get", "claim", "release", "conflict"])
def test_expiry_on_next_access(env, monkeypatch, operation):
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    monkeypatch.setattr(board, "_now", lambda: now)
    old = claim(env.db, ["Assets"])
    now += timedelta(hours=6, microseconds=-1)
    fresh = claim(env.db, ["Scripts"], "peer")
    assert board.get(env.db)["entries"] == [old, fresh]
    now += timedelta(microseconds=1)
    if operation == "claim":
        assert claim(env.db, ["Assets"], "peer")["paths"] == ["Scripts", "Assets"]
    elif operation == "release":
        assert board.release(env.db, "hub", 1, ["Other"])["entry"] is None
    elif operation == "conflict":
        with pytest.raises(board.BoardError) as error:
            claim(env.db, ["Scripts"])
        assert error.value.code == "conflict"
    else:
        assert board.get(env.db) == {"entries": [fresh], "rev": 3}
    assert [e["side"] for e in board.get(env.db)["entries"]] == ["peer"]


@pytest.mark.parametrize("paths", [[], None, "Assets", ["Assets", "../Other"], [True]])
def test_invalid_claim_stores_nothing(env, paths):
    with pytest.raises(board.BoardError) as error:
        claim(env.db, paths)
    assert error.value.code == "bad_path"
    assert board.get(env.db) == {"entries": [], "rev": 0}


def test_limits_before_deduplication_and_after_merge(env):
    paths = [f"Assets/{i}" for i in range(60)]
    for start in range(0, 60, 20):
        claim(env.db, paths[start:start + 20])
    assert claim(env.db, ["assets/0"])["paths"] == paths
    before = board.get(env.db)
    for action in (lambda: claim(env.db, ["Assets/60"]), lambda: claim(env.db, ["Assets/0"] * 21),
                   lambda: board.release(env.db, "hub", 1, paths[:21])):
        with pytest.raises(board.BoardError) as error:
            action()
        assert error.value.code == "too_many"
        assert board.get(env.db) == before


def test_concurrent_claims_have_one_winner(env):
    def attempt(side):
        try:
            return claim(env.db, ["Assets"], side)["side"]
        except board.BoardError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["hub", "peer"]))
    (winner,) = board.get(env.db)["entries"]
    assert sorted(results) == ["conflict", winner["side"]]
