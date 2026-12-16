"""The client consumes the same published byte layouts as the browser."""
import json
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from database import DatabaseManager
from remote import crypto as C
from remote import peer_client as pc
from remote.bridge import RemoteBridge
from remote.team_link import get_link
from tests.test_remote_bridge import enable, env, until  # noqa: F401

V = json.loads((Path(__file__).resolve().parents[2] / "relay" / "test" / "vectors.json")
               .read_text(encoding="utf-8"))
P, S = V["pairing"], V["session"]
URL = "https://relay.example/p#" + P["qr_fragment"]


def key(which):
    return C.KeyPair.from_d(C.from_b64u(V["keys"][which]["d"]))


def test_pair_request_sas_and_pair_ok_vectors():
    invite = pc.parse_invite(URL)
    assert invite.origin == "https://relay.example" and invite.pair_id == P["pair_id"]
    request, sas, pair_key = pc.pair_request(invite, key("phone_static"), P["device_name"])
    assert request == P["pair_request"] and sas == P["sas"]
    assert C.b64u(pair_key) == P["k_pair"]
    assert pc.open_pair_ok(P["pair_ok"], pair_key) == json.loads(P["pair_ok_plaintext"])
    with pytest.raises(InvalidTag):
        pc.open_pair_ok(P["pair_ok"], bytes(32))
    with pytest.raises(ValueError):
        pc.open_pair_ok({**P["pair_ok"], "c": 2}, pair_key)


def test_hello_ack_and_all_vector_frames():
    eph = key("phone_ephemeral")
    shared = key("phone_static").ecdh(pc.parse_invite(URL).pc_pub)
    assert pc.hello(S["device_id"], shared, eph, S["t"]) == S["hello"]
    channel = pc.open_ack(S["hello_ack"], shared, eph)
    for item in V["frames"]:
        obj = json.loads(item["plaintext"])
        if item["direction"] == 1:
            assert channel.seal(obj) == item["frame"]
        else:
            assert channel.open(item["frame"]) == obj
            assert channel.open(item["frame"]) is None
    with pytest.raises(ValueError):
        pc.open_ack({**S["hello_ack"], "tag": C.b64u(bytes(32))}, shared, eph)


@pytest.mark.parametrize("url", [
    "", None, "https://relay.example/p", URL + ".extra", URL.replace("/p#", "/app#"),
    URL.replace("https", "http"), URL.replace("relay.example", "user@relay.example"),
    URL.replace("/p#", "/p?q=1#"), URL.replace(P["pair_id"], "abc"),
    URL.replace(P["pair_secret"], "x"), URL.replace(V["keys"]["pc_static"]["pub"], C.b64u(bytes(65))),
])
def test_bad_invite_is_refused_before_connecting(url):
    with pytest.raises(ValueError):
        pc.parse_invite(url)


@pytest.fixture
async def other(env, monkeypatch):
    monkeypatch.setattr(pc.PeerClient, "backoff_base_s", 0.05)
    bridge = RemoteBridge(DatabaseManager(str(env.tmp_path / "peer.db")))
    await bridge.startup()
    try:
        yield bridge
    finally:
        await bridge.shutdown()


async def pair(env, other):
    await enable(env)
    invite = await env.bridge.start_pairing("team", "hub-project")
    sas = await other.join_team(invite["qr_url"], "peer-project", "Ada")
    await until(lambda: env.bridge.pending_pairing() is not None)
    assert env.bridge.pending_pairing()["sas"] == sas
    assert len(sas) == 4 and sas.isdigit()
    assert not other.db.get_setting(pc.CREDENTIALS)
    assert other.team_link.state == "connecting"
    approved = await env.bridge.approve_pairing()
    assert approved["device"]["kind"] == "peer"
    await until(lambda: other.team_link and other.team_link.state == "online")
    assert env.bridge.team_link.state == "online"


async def test_join_encrypted_storage_restart_and_forget(env, other):
    await pair(env, other)
    peer = other.peer_client
    stored = other.db.get_setting(pc.CREDENTIALS)
    assert peer.token not in stored and C.b64u(peer.key.d) not in stored
    saved = json.loads(other.db._decrypt_api_key(stored))
    assert saved["device_id"] == env.bridge.store.peer().device_id
    assert C.token_hash(saved["token"]) == env.bridge.store.peer().token_hash
    assert saved["static_d"] == C.b64u(peer.key.d)
    assert get_link() is peer.link
    await other.shutdown()
    await until(lambda: env.bridge.team_link.state == "teammate_offline")
    restored = RemoteBridge(other.db)
    await restored.startup()
    try:
        await until(lambda: restored.team_link.state == "online")
        assert restored.team_link.project == "peer-project"
        assert restored.peer_client.device_id == peer.device_id
        await restored.remove_team()
        assert not other.db.get_setting(pc.CREDENTIALS)
        assert not other.db.get_setting(pc.PROJECT)
        assert get_link() is None
        await until(lambda: env.bridge.team_link.state == "teammate_offline")
    finally:
        await restored.shutdown()


async def test_rejected_pair_does_not_record_credentials(env, other):
    await enable(env)
    offer = await env.bridge.start_pairing("team", "hub")
    await other.join_team(offer["qr_url"], "peer", "Ada")
    await until(lambda: env.bridge.pending_pairing() is not None)
    assert await env.bridge.reject_pairing()
    await until(lambda: other.team_link is None)
    assert not other.db.get_setting(pc.CREDENTIALS)
    assert not env.bridge.store.peer()


async def test_socket_drop_reconnects_with_fresh_channel(env, other):
    await pair(env, other)
    conn, session = next(iter(env.bridge.sessions.items()))
    room = env.relay.rooms[other.peer_client.pair_id]
    await room.conns[conn]["ws"].close(1011, "test")
    await until(lambda: conn not in env.bridge.sessions and env.bridge.team_link.state == "online")
    assert next(iter(env.bridge.sessions.values())).channel is not session.channel
    assert env.bridge.store.count_devices() == 1
