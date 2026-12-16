"""Exercise the split at the encrypted bridge boundary."""
import asyncio
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from remote import crypto as C
from remote.peer_client import hello, open_ack, pair_request, parse_invite
from remote.session import handle_hello
from remote.store import RemoteStore
from tests.remote_fakes import FakePhone
from tests.test_remote_bridge import enable, env, pair_phone, until  # noqa: F401


async def pending_peer(env, name, project):
    start = await env.bridge.start_pairing("team", project)
    phone = FakePhone(env.relay, name)
    env.phones.append(phone)
    task = asyncio.create_task(phone.pair(start["qr_url"]))
    await until(lambda: env.bridge.pending_pairing() is not None)
    assert env.bridge.pending_pairing()["kind"] == "peer"
    return phone, task


async def peer_request(phone, method, **params):
    await phone.send_frame(phone.seal({"id": method, "type": method, **params}))
    return await asyncio.wait_for(phone.pushes.get(), 2)


async def test_peer_never_enters_any_phone_handler_or_gets_broadcasts(env, monkeypatch):
    await enable(env)
    peer, task = await pending_peer(env, "Other", "game")
    await env.bridge.approve_pairing()
    assert "ok" in await task
    await peer.connect()
    assert (await peer.hello())["type"] == "hello_ack"
    spy = AsyncMock()
    monkeypatch.setattr(env.bridge.rpc, "handle", spy)
    assert (await peer_request(peer, "team_hello", name="Other", team_v=1, project_label="game"))["ok"]
    env.bridge._broadcast({"type": "card_opened"})
    await asyncio.sleep(0)
    for method in [*env.bridge.rpc.handlers, "anything_else"]:
        assert await peer_request(peer, method) == {"re": method, "ok": False, "error": "not_allowed"}
    spy.assert_not_called()
    assert env.bridge.status()["phones_online"] == 0


@pytest.mark.parametrize("source,claimed,expected", [
    ("team", "web", "peer"), ("team", "phone", "peer"), ("team", None, "peer"),
    ("qr", "peer", "phone"), ("qr", "web", "web"), ("qr", "phone", "phone"),
])
async def test_only_the_offer_can_assign_peer(env, source, claimed, expected):
    await enable(env)
    start = await env.bridge.start_pairing(source)
    invite = parse_invite(start["qr_url"])
    req, sas, _ = pair_request(invite, C.KeyPair.generate(), "Device")
    req["client"] = claimed
    env.bridge._pairs["pair"] = "local"
    assert await env.bridge.pairing.on_request("pair", "local", C.compact_json(req)) is None
    assert env.bridge.pending_pairing()["sas"] == sas
    # Capture pair_ok locally. The synthetic pairing socket isn't on the relay.
    env.bridge._send_to = AsyncMock(return_value=True)
    device = (await env.bridge.approve_pairing())["device"]
    assert env.bridge.store.get_device(device["device_id"]).kind == expected


def set_kind(env, phone, kind):
    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("UPDATE remote_devices SET kind=? WHERE device_id=?", (kind, phone.device_id))


@pytest.mark.parametrize("has_column,kind", [(False, None), (True, None), (True, "bogus")])
def test_legacy_device_hello_and_push_after_upgrade(tmp_path, has_column, kind):
    db = SimpleNamespace(db_path=tmp_path / "legacy.db")
    hub, phone, eph = (C.KeyPair.generate() for _ in range(3))
    device_id = C.random_b64u(16)
    token_hash = C.token_hash(C.random_b64u(32))
    subscription = {"endpoint": "legacy"}
    now = 1_700_000_000
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("""CREATE TABLE remote_devices (
            device_id TEXT PRIMARY KEY, name TEXT NOT NULL, phone_pub TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE, created REAL NOT NULL, last_seen REAL,
            push_subscription TEXT)""")
        conn.execute("INSERT INTO remote_devices VALUES (?, 'Old', ?, ?, ?, NULL, ?)",
                     (device_id, C.b64u(phone.public_raw), token_hash, now, C.compact_json(subscription)))
        if has_column:
            conn.execute("ALTER TABLE remote_devices ADD COLUMN kind TEXT")
            conn.execute("UPDATE remote_devices SET kind = ?", (kind,))

    store = RemoteStore(db)
    assert store.peer() is None
    shared = phone.ecdh(hub.public_raw)
    ack, session = handle_hello(hello(device_id, shared, eph, now), token_hash, store, hub, now)
    if kind == "bogus":
        assert store.get_device(device_id).kind == "bogus"
        assert ack == {"type": "hello_reject", "reason": "unknown_device"}
        assert session is None
        assert store.push_targets() == []
    else:
        assert ack["type"] == "hello_ack"
        device, channel = session
        assert device.kind == "phone"
        assert device.push_subscription == subscription
        assert store.push_targets() == [device]
        client = open_ack(ack, shared, eph)
        assert channel.open(client.seal({"id": 1})) == {"id": 1}


def test_legacy_upgrade_preserves_peer_and_web(tmp_path):
    db = SimpleNamespace(db_path=tmp_path / "mixed.db")
    store = RemoteStore(db)
    store.add_device("old", "Old", b"a" * 65, "h1")
    peer = store.add_device("peer", "Other", b"b" * 65, "h2", "peer")
    web = store.add_device("web", "Browser", b"c" * 65, "h3", "web")
    for _ in range(2):
        upgraded = RemoteStore(db)
        assert upgraded.get_device("old").kind == "phone"
        assert upgraded.peer() == peer
        assert upgraded.get_device("web") == web
        assert upgraded.count_devices() == 3


@pytest.mark.parametrize("kind", [None, "", "unknown", "Peer", "peer "])
async def test_unknown_stored_kind_refuses_valid_hello(env, kind):
    phone = await pair_phone(env, connect=False)
    set_kind(env, phone, kind)
    await phone.connect()
    assert await phone.hello() == {"type": "hello_reject", "reason": "unknown_device"}
    assert not env.bridge.sessions


@pytest.mark.parametrize("kind", ["phone", "web"])
async def test_ordinary_sessions_cannot_call_team_methods(env, kind):
    phone = await pair_phone(env, connect=False)
    set_kind(env, phone, kind)
    await phone.connect()
    assert (await phone.hello())["type"] == "hello_ack"
    for method in ("team_hello", "team_list_chats", "team_note", "team_presence"):
        reply = await phone.request(method)
        assert reply == {"id": phone.seq, "ok": False, "error": "not_allowed"}


async def test_replacement_requires_approval_and_drops_only_old_peer(env):
    phone = await pair_phone(env)
    first, task = await pending_peer(env, "First", "first")
    await env.bridge.approve_pairing()
    assert "ok" in await task
    await first.connect()
    assert (await first.hello())["type"] == "hello_ack"
    second, task = await pending_peer(env, "Second", "second")
    assert env.bridge.store.peer().device_id == first.device_id
    assert env.bridge.team_link.project == "first"
    assert first.close_code is None
    await env.bridge.approve_pairing()
    assert "ok" in await task
    await until(lambda: first.close_code == 4001)
    assert env.bridge.team_link.project == "second"
    assert env.bridge.store.peer().device_id == second.device_id
    assert env.bridge.store.get_device(first.device_id) is None
    assert set(env.relay.rooms[first.pair_id].tokens) == {C.token_hash(p.token) for p in (second, phone)}
    assert (await phone.request("list_chats"))["ok"]
