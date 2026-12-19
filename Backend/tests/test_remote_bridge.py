"""Remote bridge end to end against loopback fakes (tests/remote_fakes.py):
relay connection, pairing, session crypto, every RPC, reconnects and limits.
No test reaches anything but 127.0.0.1."""
import asyncio
import json
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from agentic import cards, turn_events
from agentic.command_gates import (APPROVAL_GATES, APPROVAL_RESULTS, QUESTION_GATES,
                                   QUESTION_RESULTS, register_gate, release_gate)
from database import DatabaseManager
from remote import crypto as C
from remote import pairing as pairing_mod
from remote import session as session_mod
from remote.bridge import BridgeError, RemoteBridge
from remote.desktop_channel import CHANNEL
from remote.relay_client import RelayClient
from tests.remote_fakes import FakePhone, FakeRelay


async def until(cond, timeout=5.0, step=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        await asyncio.sleep(step)
    raise AssertionError("condition not reached")


class Clock:
    def __init__(self):
        self.offset = 0.0

    def __call__(self):
        return time.time() + self.offset


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    for name, value in (("backoff_base_s", 0.05), ("backoff_cap_s", 0.2), ("rate_limit_min_s", 0.5),
                        ("refused_delay_s", 0.3)):
        monkeypatch.setattr(RelayClient, name, value)
    cards.reset()
    turn_events.RING.reset()
    relay = await FakeRelay().start()
    db = DatabaseManager(str(tmp_path / "remote.db"))
    stops = []

    async def stop_chat(conv_id):
        stops.append(conv_id)
        return {"status": "ok"}

    clock = Clock()
    # No plan lock unless a test wires one (set_model refuses everything without it).
    bridge = RemoteBridge(db, stop_chat=stop_chat, clock=clock, plan_locked=lambda provider_type, model_name: False)
    bridge.store.set_relay_url(relay.url)
    await bridge.startup()
    phones = []
    ns = SimpleNamespace(relay=relay, db=db, bridge=bridge, stops=stops, clock=clock, phones=phones,
                         tmp_path=tmp_path)
    yield ns
    for p in phones:
        await p.close()
    await bridge.shutdown()
    await relay.stop()
    cards.set_ledger(None)
    for gid in list(APPROVAL_GATES) + list(QUESTION_GATES):
        release_gate(gid)
    cards.reset()
    turn_events.RING.reset()


async def enable(env):
    await env.bridge.enable()
    assert await env.bridge.client.wait_connected(5)


async def pair_phone(env, name="iPhone", connect=True) -> FakePhone:
    if not env.bridge.store.enabled():
        await enable(env)
    start = await env.bridge.start_pairing()
    phone = FakePhone(env.relay, name)
    env.phones.append(phone)
    task = asyncio.create_task(phone.pair(start["qr_url"]))
    await until(lambda: env.bridge.pending_pairing() is not None)
    pending = env.bridge.pending_pairing()
    assert pending["sas"] == phone.sas and pending["device_name"] == name
    await env.bridge.approve_pairing()
    result = await asyncio.wait_for(task, 5)
    assert "ok" in result, result
    if connect:
        await phone.connect()
        ack = await phone.hello()
        assert ack["type"] == "hello_ack", ack
    return phone


# ── connection ─────────────────────────────────────────────────────────────

async def test_off_means_no_connection(env):
    await asyncio.sleep(0.4)
    assert env.relay.pc_requests == [] and env.bridge.client is None
    assert env.bridge.status()["enabled"] is False
    await enable(env)
    await env.bridge.disable()
    before = len(env.relay.pc_requests)
    await asyncio.sleep(0.4)
    assert len(env.relay.pc_requests) == before and env.bridge.client is None


async def test_pc_socket_has_no_origin_and_carries_the_room_key(env):
    await enable(env)
    headers = env.relay.pc_requests[0]
    assert "Origin" not in headers
    keys = env.bridge.keys
    assert headers["Sec-WebSocket-Protocol"] == f"gamachine.v1, key.{keys.room_key}"
    assert list(env.relay.rooms) == [keys.pair_id]
    assert len(keys.room_key) == 43


async def test_backend_restart_reconnects_when_on(env):
    await enable(env)
    await env.bridge.shutdown()
    again = RemoteBridge(env.db)
    await again.startup()
    try:
        assert await again.client.wait_connected(5)
        assert again.keys.pair_id == env.bridge.keys.pair_id
    finally:
        await again.shutdown()


async def test_rate_limited_connect_backs_off_longer(env):
    env.relay.refuse_pc.append((429, 0.6))
    await env.bridge.enable()
    await until(lambda: env.bridge.status()["last_error"] == "rate_limited")
    assert await env.bridge.client.wait_connected(5)
    gap = env.relay.connect_times[1] - env.relay.connect_times[0]
    assert gap >= 0.55, gap


async def test_reconnect_after_relay_drops_the_pc(env):
    phone = await pair_phone(env)
    await env.relay.kick_pc(env.bridge.keys.pair_id)
    await until(lambda: env.relay.pc_connects == 2 and env.bridge.client.connected)
    assert (await phone.next_control())["type"] == "pc_offline"
    assert (await phone.next_control())["type"] == "pc_online"
    assert (await phone.hello())["type"] == "hello_ack"
    assert (await phone.request("list_chats"))["ok"] is True


async def test_recreated_room_gets_its_token_hashes_again(env):
    phone = await pair_phone(env, connect=False)
    pair_id = env.bridge.keys.pair_id
    await env.relay.wipe(pair_id, 4007)
    await until(lambda: pair_id in env.relay.rooms and env.relay.rooms[pair_id].tokens)
    assert env.relay.rooms[pair_id].tokens == [C.token_hash(phone.token)]
    await phone.connect()
    assert (await phone.hello())["type"] == "hello_ack"


async def test_a_second_pc_on_the_same_key_is_not_fought(env):
    await enable(env)
    keys = env.bridge.keys
    other = RelayClient(env.relay.ws_url, keys.pair_id, keys.room_key, lambda m: asyncio.sleep(0))
    other.start()
    try:
        await until(lambda: env.bridge.client.gave_up)
        assert env.bridge.status()["last_error"] == "replaced_by_another_pc"
        await asyncio.sleep(0.4)
        assert env.relay.pc_connects == 2
    finally:
        await other.stop()


# ── pairing ────────────────────────────────────────────────────────────────

async def test_pairing_stores_only_the_token_hash(env):
    phone = await pair_phone(env)
    assert len(phone.device_id) == 22 and len(phone.token) == 43
    assert phone.vapid_pub == C.b64u(env.bridge.keys.vapid.public_raw)
    assert env.relay.rooms[env.bridge.keys.pair_id].tokens == [C.token_hash(phone.token)]
    with closing(sqlite3.connect(env.db.db_path)) as conn:
        rows = conn.execute("SELECT * FROM remote_devices").fetchall()
        keys_row = conn.execute("SELECT value FROM app_settings WHERE key = 'remote.keys'").fetchone()
    assert len(rows) == 1 and phone.token not in json.dumps(rows)
    assert keys_row[0].startswith("enc:") and env.bridge.keys.room_key not in keys_row[0]
    assert env.bridge.devices()[0]["name"] == "iPhone" and env.bridge.devices()[0]["online"] is True


async def test_qr_link_layout(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    prefix, frag = start["qr_url"].split("#")
    assert prefix == f"{env.relay.url}/p"
    pair_id, pc_pub, secret = frag.split(".")
    assert (len(pair_id), len(pc_pub), len(secret)) == (22, 87, 22)
    assert pair_id == env.bridge.keys.pair_id and C.from_b64u(pc_pub) == env.bridge.keys.static.public_raw


async def test_rejected_pairing(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    phone = FakePhone(env.relay)
    task = asyncio.create_task(phone.pair(start["qr_url"]))
    await until(lambda: env.bridge.pending_pairing() is not None)
    assert await env.bridge.reject_pairing() is True
    assert await task == {"reject": "rejected"}
    assert env.bridge.store.count_devices() == 0


async def test_pair_secret_is_single_use(env):
    phone = await pair_phone(env, connect=False)
    thief = FakePhone(env.relay, "Thief")
    assert await thief.pair(f"{env.relay.url}/p#{phone.pair_id}.{C.b64u(phone.pc_pub)}."
                            f"{env.bridge.pairing.offer.secret_b64u}") == {"reject": "expired"}


async def test_pair_secret_expires_after_five_minutes(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    env.clock.offset = 301
    assert await FakePhone(env.relay).pair(start["qr_url"]) == {"reject": "expired"}


async def test_unanswered_approval_expires(env, monkeypatch):
    monkeypatch.setattr(pairing_mod, "APPROVAL_TTL_S", 0.3)
    await enable(env)
    start = await env.bridge.start_pairing()
    result = await FakePhone(env.relay).pair(start["qr_url"])
    assert result == {"reject": "expired"}
    assert env.bridge.pending_pairing() is None
    with pytest.raises(BridgeError):
        await env.bridge.approve_pairing()


async def test_bad_mac_is_refused_without_using_the_secret(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    assert await FakePhone(env.relay).pair(start["qr_url"], mac_ok=False) == {"reject": "rejected"}
    phone = FakePhone(env.relay)
    task = asyncio.create_task(phone.pair(start["qr_url"]))
    await until(lambda: env.bridge.pending_pairing() is not None)
    await env.bridge.approve_pairing()
    assert "ok" in await task


async def test_pairing_rate_limit_per_pairing_id(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    results = [await FakePhone(env.relay).pair(start["qr_url"], ip=f"203.0.113.{i}", mac_ok=False)
               for i in range(6)]
    assert results[:5] == [{"reject": "rejected"}] * 5
    assert results[5] == {"reject": "rate_limited"}
    # The window is a minute: a minute later the same id may try again.
    env.clock.offset += 61
    assert await FakePhone(env.relay).pair(start["qr_url"], mac_ok=False) == {"reject": "rejected"}


async def test_pairing_rate_limit_per_ip(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    for batch in range(4):
        for _ in range(5):
            r = await FakePhone(env.relay).pair(start["qr_url"], ip="203.0.113.50", mac_ok=False)
            assert r == {"reject": "rejected"}
        env.clock.offset += 61
        start = await env.bridge.start_pairing()
    assert await FakePhone(env.relay).pair(start["qr_url"], ip="203.0.113.50", mac_ok=False) == \
        {"reject": "rate_limited"}
    assert await FakePhone(env.relay).pair(start["qr_url"], ip="203.0.113.51", mac_ok=False) == \
        {"reject": "rejected"}


async def test_pairing_needs_remote_on(env):
    with pytest.raises(BridgeError) as exc:
        await env.bridge.start_pairing()
    assert exc.value.code == "remote_off"


async def _waiting_phone(env):
    """A phone whose pairing request waits for the desktop's approval."""
    await enable(env)
    start = await env.bridge.start_pairing()
    phone = FakePhone(env.relay)
    task = asyncio.create_task(phone.pair(start["qr_url"]))
    await until(lambda: env.bridge.pending_pairing() is not None)
    return start, phone, task


async def _assert_no_pending(env):
    assert env.bridge.pending_pairing() is None
    assert env.bridge.status()["pairing"]["pending"] is False
    with pytest.raises(BridgeError) as exc:
        await env.bridge.approve_pairing()
    assert (exc.value.code, exc.value.status) == ("no_pending_pairing", 404)


async def test_pending_pairing_waits_for_the_relay_when_the_connection_drops(env):
    # The relay may keep the pairing socket and list it in the next welcome;
    # the offer is spent, so dropping the pending here would kill the QR.
    _, _, task = await _waiting_phone(env)
    await env.bridge._on_disconnect()
    assert env.bridge.pending_pairing() is not None
    with pytest.raises(BridgeError) as exc:
        await env.bridge.approve_pairing()
    assert (exc.value.code, exc.value.status) == ("relay_reconnecting", 503)
    assert env.bridge.pending_pairing() is not None, "a refused approve does not consume it"
    task.cancel()


async def test_pending_pairing_ends_on_a_welcome_after_a_drop_without_its_socket(env):
    _, _, task = await _waiting_phone(env)
    await env.bridge._on_disconnect()
    await env.bridge._on_relay({"type": "welcome", "phones": [], "pairs": [], "tokens": 0})
    await _assert_no_pending(env)
    task.cancel()


async def test_pending_pairing_is_approvable_after_a_welcome_that_lists_its_socket_again(env):
    _, _, task = await _waiting_phone(env)
    conn = env.bridge.pairing.pending.conn
    await env.bridge._on_disconnect()
    await env.bridge._on_relay({"type": "welcome", "phones": [], "pairs": [{"conn": conn, "ip": "x"}],
                                "tokens": 0})
    assert env.bridge.pending_pairing() is not None
    await env.bridge.approve_pairing()
    assert "ok" in await asyncio.wait_for(task, 5)


async def test_pending_pairing_survives_a_half_open_pc_socket_being_replaced(env):
    # End to end: the PC's socket dies without the relay noticing, the PC
    # reconnects and replaces it, and the pairing socket stayed open.
    _, _, task = await _waiting_phone(env)
    await env.relay.drop_pc_half_open(env.bridge.keys.pair_id)
    await until(lambda: env.relay.pc_connects == 2 and env.bridge.client.connected)
    assert env.bridge.pending_pairing() is not None
    await env.bridge.approve_pairing()
    assert "ok" in await asyncio.wait_for(task, 5)


async def test_pending_pairing_ends_on_a_welcome_without_its_socket(env):
    _, _, task = await _waiting_phone(env)
    await env.bridge._on_relay({"type": "welcome", "phones": [], "pairs": [], "tokens": 0})
    await _assert_no_pending(env)
    task.cancel()


async def test_pending_pairing_survives_a_welcome_that_lists_its_socket(env):
    _, phone, task = await _waiting_phone(env)
    conn = env.bridge.pairing.pending.conn
    await env.bridge._on_relay({"type": "welcome", "phones": [], "pairs": [{"conn": conn, "ip": "x"}], "tokens": 0})
    assert env.bridge.pending_pairing() is not None
    await env.bridge.approve_pairing()
    assert "ok" in await asyncio.wait_for(task, 5)


async def test_pending_pairing_ends_when_the_relay_drops_the_pc(env):
    # End to end: the relay closes the pairing socket itself (pc_offline) and
    # no pair_close reaches the PC after it reconnects.
    _, _, task = await _waiting_phone(env)
    await env.relay.kick_pc(env.bridge.keys.pair_id)
    assert await asyncio.wait_for(task, 5) == {"error": "pc_offline"}
    await until(lambda: env.relay.pc_connects == 2 and env.bridge.client.connected)
    await _assert_no_pending(env)


async def test_pairing_request_from_a_socket_already_gone_is_ignored(env):
    await enable(env)
    start = await env.bridge.start_pairing()
    _, pc_pub, secret = FakePhone.parse_qr(start["qr_url"])
    key = C.KeyPair.generate()
    request = json.dumps({"type": "pair_request", "phone_pub": C.b64u(key.public_raw), "device_name": "iPhone",
                          "mac": C.b64u(C.pair_mac(secret, key.public_raw, "iPhone"))})
    await env.bridge._on_relay({"type": "pair_open", "conn": "gone-conn", "ip": "x"})
    # The request is handled in a task; the relay connection drops before it runs.
    await env.bridge._on_relay({"type": "from", "conn": "gone-conn", "data": request})
    await env.bridge._on_disconnect()
    await asyncio.sleep(0.1)
    assert env.bridge.pending_pairing() is None
    assert env.bridge.pairing.live_offer() is not None, "the offer is not spent on a dead socket"


# ── session ────────────────────────────────────────────────────────────────

async def test_unknown_device_and_clock_skew_are_rejected(env):
    phone = await pair_phone(env)
    assert (await phone.hello(device_id=C.random_b64u(16))) == {"type": "hello_reject", "reason": "unknown_device"}
    assert (await phone.hello(t=int(time.time()) - 400)) == {"type": "hello_reject", "reason": "clock"}
    assert (await phone.hello(t=int(time.time()) + 400)) == {"type": "hello_reject", "reason": "clock"}
    assert (await phone.hello())["type"] == "hello_ack"


async def test_hello_must_match_the_socket_token(env):
    first = await pair_phone(env, "iPhone")
    second = await pair_phone(env, "iPad")
    # iPad's socket, iPhone's device id: refused although both are paired.
    second.k_static = first.k_static
    assert (await second.hello(device_id=first.device_id)) == {"type": "hello_reject", "reason": "unknown_device"}


async def test_removed_device_is_rejected(env):
    phone = await pair_phone(env)
    env.bridge.store.remove_device(phone.device_id)
    assert (await phone.hello()) == {"type": "hello_reject", "reason": "unknown_device"}


async def test_remove_device_drops_its_token_at_the_relay(env):
    phone = await pair_phone(env)
    other = await pair_phone(env, "iPad")
    assert await env.bridge.remove_device(phone.device_id) is True
    await until(lambda: phone.close_code is not None)
    assert phone.close_code == 4001
    assert env.relay.rooms[env.bridge.keys.pair_id].tokens == [C.token_hash(other.token)]
    assert [d["name"] for d in env.bridge.devices()] == ["iPad"]
    assert (await other.request("list_chats"))["ok"] is True


def _age_device(env, device_id, days_created, days_seen):
    now = time.time()
    with closing(sqlite3.connect(env.db.db_path)) as conn, conn:
        conn.execute("UPDATE remote_devices SET created = ?, last_seen = ? WHERE device_id = ?",
                     (now - days_created * 86400, None if days_seen is None else now - days_seen * 86400,
                      device_id))


async def test_sweep_forgets_idle_devices_and_drops_their_tokens(env):
    old = await pair_phone(env, "old")
    never = await pair_phone(env, "never")
    fresh = await pair_phone(env, "fresh")
    _age_device(env, old.device_id, 200, 91)
    _age_device(env, never.device_id, 91, None)
    _age_device(env, fresh.device_id, 200, 89)
    assert env.bridge.store.expired_device_ids(time.time()) == [old.device_id, never.device_id]
    assert await env.bridge.sweep_expired_devices() == 2
    assert [d["name"] for d in env.bridge.devices()] == ["fresh"]
    assert env.relay.rooms[env.bridge.keys.pair_id].tokens == [C.token_hash(fresh.token)]
    await until(lambda: old.close_code is not None)
    assert await env.bridge.sweep_expired_devices() == 0


async def test_expired_device_hello_is_rejected_before_the_sweep(env):
    phone = await pair_phone(env)
    _age_device(env, phone.device_id, 200, 91)
    assert (await phone.hello()) == {"type": "hello_reject", "reason": "unknown_device"}
    assert env.bridge.store.get_device(phone.device_id) is not None


async def test_remove_all_devices(env):
    phone = await pair_phone(env)
    assert await env.bridge.remove_all_devices() == 1
    await until(lambda: phone.close_code is not None)
    assert phone.close_code == 4001 and env.relay.rooms[env.bridge.keys.pair_id].tokens == []


async def test_replayed_and_tampered_frames_are_dropped(env):
    phone = await pair_phone(env)
    assert (await phone.request("list_chats"))["ok"] is True
    replay = phone.sent_frames[-1]
    await phone.send_frame(replay)
    await asyncio.sleep(0.2)
    assert phone.pushes.empty()
    # A forged frame with the next counter does not move the PC's counter:
    # the genuine frame with that same counter is still accepted afterwards.
    genuine = phone.channel.seal({"id": 99, "type": "list_chats"})
    raw = bytearray(C.from_b64u(genuine["d"]))
    raw[-1] ^= 1
    await phone.send_frame({"c": genuine["c"], "d": C.b64u(bytes(raw))})
    await asyncio.sleep(0.2)
    slot = {"parts": [], "event": asyncio.Event()}
    phone._pending[99] = slot
    await phone.send_frame(genuine)
    await asyncio.wait_for(slot["event"].wait(), 5)
    assert slot["parts"][0]["ok"] is True
    assert env.bridge.sessions[next(iter(env.bridge.sessions))].channel.last_recv == genuine["c"]


async def test_forget_resets_the_room_and_deletes_keys(env):
    phone = await pair_phone(env)
    pair_id = env.bridge.keys.pair_id
    result = await env.bridge.forget()
    assert result["relay_reset"] is True and result["enabled"] is False
    await until(lambda: phone.close_code is not None)
    assert phone.close_code == 4006 and pair_id not in env.relay.rooms
    assert env.bridge.store.load_keys() is None and env.bridge.store.count_devices() == 0
    await asyncio.sleep(0.3)
    assert pair_id not in env.relay.rooms


# ── RPC ────────────────────────────────────────────────────────────────────

AGENT_MODELS = {"claude": "claude-sonnet-4-6", "codex": "gpt-5.5", "agy": "gemini-3-pro"}


def make_chat(db, title="Arena", provider="codex", model=None, stored=None):
    """A chat whose latest answer names `provider`; `stored` = (provider_type,
    model_name) is the chat's own model, which wins over that answer."""
    model = model or AGENT_MODELS.get(provider, "some-model")
    conv = db.create_conversation(1, title)
    db.add_message(conv, "user", "merhaba")
    db.add_message(conv, "assistant", "selam", provider=provider, model=model)
    if stored:
        db.set_conversation_model(conv, *stored)
    return conv


async def test_list_chats_and_pending_cards(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    register_gate("gate-1", conv, tool="git", summary="git commit -m x")
    r = await phone.request("list_chats")
    chat = next(c for c in r["result"]["chats"] if c["chat_id"] == str(conv))
    assert chat["title"] == "Arena" and chat["provider"] == "codex" and chat["model"] == "gpt-6.1-sol"
    assert chat["status"] == "awaiting_card" and isinstance(chat["last_activity"], int)
    r = await phone.request("pending_cards")
    card = r["result"]["cards"][0]
    assert card["card_id"] == "gate-1" and card["chat_id"] == str(conv)
    assert card["title"] == "git" and card["detail"] == "git commit -m x"
    assert "choices" not in card


async def test_answer_card_approve_runs_on_the_loop_thread(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    seen = []
    loop_thread = threading.get_ident()
    cards.open_card("card-a", conversation_id=conv, kind="command", tool="git",
                    resolver=lambda result: seen.append((threading.get_ident(), result)))
    r = await phone.request("answer_card", card_id="card-a", decision="approve")
    assert r["ok"] is True and r["result"]["outcome"] == "approved" and r["result"]["by"] == "phone:iPhone"
    assert seen == [(loop_thread, True)]


async def test_answer_card_resolves_a_real_gate(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    event = register_gate("gate-2", conv, tool="bash", summary="rm -rf build")
    r = await phone.request("answer_card", card_id="gate-2", decision="reject")
    assert r["ok"] is True and event.is_set() and APPROVAL_RESULTS["gate-2"] is False


async def test_first_answer_wins_against_the_desktop(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    register_gate("gate-3", conv, tool="git")
    assert cards.answer_card("gate-3", "approve", device="desktop")["status"] == "ok"
    r = await phone.request("answer_card", card_id="gate-3", decision="reject")
    assert r["ok"] is False and r["error"] == "already_answered" and r["by"] == "desktop" and r["at"]
    assert APPROVAL_RESULTS["gate-3"] is True
    register_gate("gate-4", conv, tool="git")
    assert (await phone.request("answer_card", card_id="gate-4", decision="approve"))["ok"] is True
    late = cards.answer_card("gate-4", "reject", device="desktop")
    assert late["status"] == "already_answered" and late["by"] == "phone:iPhone"


async def test_phone_answer_closes_the_desktop_card(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    q = CHANNEL.listen()
    try:
        register_gate("gate-c", conv, tool="git")
        r = await phone.request("answer_card", card_id="gate-c", decision="reject")
        assert r["ok"] is True
        frame = q.get_nowait()
        assert frame["type"] == "card_closed" and frame["card_id"] == "gate-c"
        assert frame["conversation_id"] == conv and frame["by"] == "phone:iPhone"
        assert frame["decision"] == "reject" and frame["outcome"] == "rejected"
        assert q.empty()
        # A refused or late answer closed nothing, so it says nothing.
        assert (await phone.request("answer_card", card_id="gate-c", decision="approve"))["error"] == "already_answered"
        register_gate("gate-d", conv, tool="git")
        assert cards.answer_card("gate-d", "approve", device="desktop")["status"] == "ok"
        assert (await phone.request("answer_card", card_id="gate-d", decision="reject"))["error"] == "already_answered"
        assert (await phone.request("answer_card", card_id="nope", decision="approve"))["error"] == "not_found"
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)


async def test_failed_card_closed_publish_keeps_the_winning_answer(env, monkeypatch):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    register_gate("gate-p", conv, tool="git")

    def boom(frame):
        raise RuntimeError("renderer channel failed")

    monkeypatch.setattr(CHANNEL, "publish", boom)
    r = await phone.request("answer_card", card_id="gate-p", decision="approve")
    assert r["ok"] is True and r["result"]["outcome"] == "approved" and r["result"]["by"] == "phone:iPhone"
    assert APPROVAL_RESULTS["gate-p"] is True
    late = cards.answer_card("gate-p", "reject", device="desktop")
    assert late["status"] == "already_answered" and late["by"] == "phone:iPhone"


async def test_question_card_choice(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    questions = [{"question": "Hangi motor?", "options": [{"label": "Unity"}, {"label": "Godot"}],
                  "multiSelect": False}]
    event = register_gate("q-1", conv, kind="question", tool="AskUserQuestion",
                          params={"questions": questions}, questions=questions,
                          summary="Hangi motor?")
    card = (await phone.request("pending_cards"))["result"]["cards"][0]
    assert card["choices"] == [{"id": "Unity", "label": "Unity"}, {"id": "Godot", "label": "Godot"}]
    bad = await phone.request("answer_card", card_id="q-1", decision="choice", choice="Unreal")
    assert bad["error"] == "bad_choice"
    assert (await phone.request("answer_card", card_id="q-1", decision="approve"))["error"] == "unsupported_on_phone"
    r = await phone.request("answer_card", card_id="q-1", decision="choice", choice="Godot")
    assert r["ok"] is True and event.is_set() and QUESTION_RESULTS["q-1"] == {"Hangi motor?": "Godot"}


async def test_open_chat_then_live_events_then_close(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    turn_events.append(conv, "turn_start", provider="codex", model="m", origin="user")
    turn_events.append(conv, "tool_call", name="bash", summary="ls")
    r = await phone.request("open_chat", chat_id=str(conv))
    res = r["result"]
    assert [m["text"] for m in res["messages"]] == ["merhaba", "selam"]
    assert [e["kind"] for e in res["events"]] == ["turn_start", "tool_call"]
    assert res["events"][1]["tool"] == "bash" and res["events"][1]["chat_id"] == str(conv)
    turn_events.text(conv, "yarım")
    turn_events.flush(conv)
    ev = await phone.next_push(lambda m: m.get("type") == "event" and m.get("kind") == "text")
    assert ev["text"] == "yarım" and ev["seq"] == res["last_seq"] + 1
    turn_events.append(conv, "turn_end", status="done")
    ev = await phone.next_push(lambda m: m.get("type") == "event" and m.get("kind") == "turn_end")
    assert ev["status"] == "done"
    assert (await phone.request("close_chat", chat_id=str(conv)))["result"] == {}
    turn_events.append(conv, "turn_start", provider="codex", model="m", origin="user")
    with pytest.raises(asyncio.TimeoutError):
        await phone.next_push(lambda m: m.get("type") == "event", timeout=0.4)


async def test_desktop_only_turn_kinds_never_reach_the_phone(env):
    # The phone page prints an unknown kind as a bare log line; the 2 s status
    # heartbeat would flood a followed chat with "status" lines.
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    turn_events.append(conv, "turn_start", provider="claude", model="m", origin="wake")
    turn_events.append(conv, "status", tokens=10, detail="")
    turn_events.append(conv, "tool_result", name="bash", success=True, summary="ok")
    r = await phone.request("open_chat", chat_id=str(conv))
    assert [e["kind"] for e in r["result"]["events"]] == ["turn_start"]
    turn_events.append(conv, "status", tokens=20, detail="")
    turn_events.append(conv, "tool_call", name="bash", summary="ls")
    ev = await phone.next_push(lambda m: m.get("type") == "event")
    assert ev["kind"] == "tool_call"
    r = await phone.request("open_chat", chat_id=conv, since_seq=0)
    assert [e["kind"] for e in r["result"]["events"]] == ["turn_start", "tool_call"]


async def test_open_chat_since_seq_replays_the_ring(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    for i in range(3):
        turn_events.append(conv, "tool_call", name=f"t{i}", summary="")
    r = await phone.request("open_chat", chat_id=conv, since_seq=1)
    assert [e["seq"] for e in r["result"]["events"]] == [2, 3] and r["result"]["gap"] is False
    r = await phone.request("open_chat", chat_id=conv, since_seq=50)
    assert r["result"]["gap"] is True


async def test_large_reply_is_split_under_the_relay_cap(env):
    phone = await pair_phone(env)
    conv = env.db.create_conversation(1, "Uzun")
    texts = [f"{i:03d}" + "ç" * 20_000 for i in range(40)]
    for t in texts:
        env.db.add_message(conv, "assistant", t)
    r = await phone.request("open_chat", chat_id=str(conv), timeout=15)
    assert r["_parts"] >= 2
    assert [m["text"] for m in r["result"]["messages"]] == texts
    assert max(len(f.encode("utf-8")) for f in env.relay.pc_frames) <= 1024 * 1024
    assert "too_large" not in env.relay.errors_sent


def test_split_reply_keeps_every_item_in_order():
    reply = {"id": 7, "ok": True, "result": {"chat_id": "1", "messages": [{"t": "x" * 50}] * 30,
                                              "events": [{"k": i} for i in range(20)]}}
    parts = session_mod.split_reply(reply, budget=600)
    assert len(parts) > 3
    assert all(len(C.compact_json(p).encode()) <= 600 for p in parts)
    assert [p["part"] for p in parts] == list(range(1, len(parts) + 1))
    assert sum((p["result"]["messages"] for p in parts), []) == reply["result"]["messages"]
    assert sum((p["result"]["events"] for p in parts), []) == reply["result"]["events"]
    assert all(p["id"] == 7 and p["result"]["chat_id"] == "1" for p in parts)


async def test_stop_uses_the_desktop_stop(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    r = await phone.request("stop", chat_id=str(conv))
    assert r["ok"] is True and r["result"]["status"] == "ok" and env.stops == [conv]
    assert (await phone.request("stop", chat_id="999999"))["error"] == "unknown_chat"


async def test_send_message_goes_to_the_renderer(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    r = await phone.request("send_message", chat_id=str(conv), text="Şu testi çalıştır 🙂")
    assert r["result"] == {"status": "desktop_not_ready"}
    q = CHANNEL.listen()
    try:
        r = await phone.request("send_message", chat_id=str(conv), text="Şu testi çalıştır 🙂")
        assert r["result"] == {"status": "accepted"}
        frame = q.get_nowait()
        assert frame["type"] == "remote_message" and frame["conversation_id"] == conv
        assert frame["text"] == "Şu testi çalıştır 🙂" and frame["source"] == "phone"
        assert frame["device_id"] == phone.device_id and frame["device_name"] == "iPhone"
    finally:
        CHANNEL.unlisten(q)
    assert (await phone.request("send_message", chat_id=str(conv), text="  "))["error"] == "bad_text"


async def test_send_message_passes_slash_commands_like_typed_text(env):
    # Owner decision, 28 Sep 2026: commands work from the phone. The backend
    # does not interpret them: the renderer handles /compact, the CLI the rest.
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    q = CHANNEL.listen()
    try:
        texts = ("/usage", "  /compact", "\n\t/model x", "\u200b/mode plan", "/skill arg", "a /usage")
        for text in texts:
            r = await phone.request("send_message", chat_id=str(conv), text=text)
            assert r["result"] == {"status": "accepted"}, repr(text)
        assert [q.get_nowait()["text"] for _ in texts] == list(texts)
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)


async def test_push_subscribe_stores_the_subscription(env, monkeypatch):
    from remote import webpush
    monkeypatch.setattr(webpush, "ALLOW_LOOPBACK_FOR_TESTS", False)
    phone = await pair_phone(env)
    ua = C.KeyPair.generate()
    sub = {"endpoint": "https://web.push.apple.com/QGx", "expirationTime": None,
           "keys": {"p256dh": C.b64u(ua.public_raw), "auth": C.random_b64u(16)}}
    assert (await phone.request("push_subscribe", subscription=sub))["result"] == {}
    stored = env.bridge.store.get_device(phone.device_id).push_subscription
    assert stored == {"endpoint": sub["endpoint"], "keys": sub["keys"]}
    for bad in ({**sub, "endpoint": "https://192.168.1.2/x"}, {**sub, "endpoint": "http://web.push.apple.com/x"},
                {**sub, "keys": {"p256dh": "AAAA", "auth": sub["keys"]["auth"]}}, "nope"):
        assert (await phone.request("push_subscribe", subscription=bad))["error"] == "bad_subscription"


async def test_bad_requests_get_errors_and_the_session_survives(env):
    phone = await pair_phone(env)
    assert (await phone.request("delete_everything"))["error"] == "unknown_type"
    assert (await phone.request("open_chat", chat_id="abc"))["error"] == "bad_chat_id"
    assert (await phone.request("open_chat", chat_id=True))["error"] == "bad_chat_id"
    assert (await phone.request("open_chat", chat_id="1", since_seq=-1))["error"] in ("bad_since_seq", "unknown_chat")
    assert (await phone.request("answer_card", card_id="", decision="approve"))["error"] == "bad_card_id"
    assert (await phone.request("answer_card", card_id="x", decision="maybe"))["error"] == "bad_decision"
    assert (await phone.request("answer_card", card_id="nope", decision="approve"))["error"] == "not_found"
    await phone.send_frame(phone.seal({"type": "list_chats"}))  # no id
    await phone.send_frame(phone.seal([1, 2, 3]))
    assert (await phone.request("list_chats"))["ok"] is True


async def test_card_and_chat_pushes_reach_the_phone(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    register_gate("gate-p", conv, tool="git", summary="git push")
    opened = await phone.next_push(lambda m: m.get("type") == "card_opened")
    assert opened["card"]["card_id"] == "gate-p" and opened["card"]["chat_id"] == str(conv)
    changed = await phone.next_push(lambda m: m.get("type") == "chat_changed")
    assert changed["chat"]["status"] == "awaiting_card"
    cards.answer_card("gate-p", "approve", device="desktop")
    closed = await phone.next_push(lambda m: m.get("type") == "card_closed")
    assert closed == {"type": "card_closed", "card_id": "gate-p"}


# Real iPhone, 28 Sep 2026: a Codex command gate and a Claude AskUserQuestion
# gate showed their turn events on the phone but never a card to answer.
CODEX_METHOD = "item/commandExecution/requestApproval"
ASK_QUESTIONS = [{"question": "Hangi motoru kullanalım?", "header": "Motor",
                  "options": [{"label": "Unity", "description": "C#"},
                              {"label": "Godot", "description": "GDScript"}],
                  "multiSelect": False}]


def _open_gates(conv):
    cmd = register_gate("gate-codex", conv, tool=CODEX_METHOD,
                        summary="powershell -Command Get-ChildItem", risk="shell",
                        params={"command": "powershell -Command Get-ChildItem", "itemId": "i1"})
    ask = register_gate("gate-ask", conv, kind="question", tool="AskUserQuestion",
                        params={"questions": ASK_QUESTIONS}, questions=ASK_QUESTIONS,
                        summary=ASK_QUESTIONS[0]["question"])
    return cmd, ask


def _check_phone_cards(found, conv):
    by_id = {c["card_id"]: c for c in found}
    assert set(by_id) == {"gate-codex", "gate-ask"}
    for c in by_id.values():
        assert c["chat_id"] == str(conv)
    assert by_id["gate-codex"]["kind"] == "command" and by_id["gate-codex"]["detail"]
    assert by_id["gate-codex"]["hold_to_confirm"] is True and by_id["gate-ask"]["hold_to_confirm"] is False
    assert by_id["gate-ask"]["kind"] == "question"
    assert by_id["gate-ask"]["choices"] == [{"id": "Unity", "label": "Unity"},
                                            {"id": "Godot", "label": "Godot"}]


async def test_live_gates_reach_a_phone_that_opened_the_chat_first(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    chat_id = next(c["chat_id"] for c in (await phone.request("list_chats"))["result"]["chats"])
    assert chat_id == str(conv)
    await phone.request("open_chat", chat_id=chat_id)
    turn_events.append(conv, "turn_start", provider="codex", model="m", origin="user")
    cmd, ask = _open_gates(conv)
    pushed = [await phone.next_push(lambda m: m.get("type") == "card_opened") for _ in range(2)]
    _check_phone_cards([p["card"] for p in pushed], conv)
    _check_phone_cards((await phone.request("pending_cards"))["result"]["cards"], conv)
    r = await phone.request("answer_card", card_id="gate-codex", decision="approve")
    assert r["ok"] is True and cmd.is_set() and APPROVAL_RESULTS["gate-codex"] is True
    closed = await phone.next_push(lambda m: m.get("type") == "card_closed")
    assert closed["card_id"] == "gate-codex"
    r = await phone.request("answer_card", card_id="gate-ask", decision="choice", choice="Godot")
    assert r["ok"] is True and ask.is_set()
    assert QUESTION_RESULTS["gate-ask"] == {"Hangi motoru kullanalım?": "Godot"}
    closed = await phone.next_push(lambda m: m.get("type") == "card_closed")
    assert closed["card_id"] == "gate-ask"
    assert (await phone.request("pending_cards"))["result"]["cards"] == []


async def test_gates_opened_before_the_phone_connected_are_pending(env):
    conv = make_chat(env.db)
    await enable(env)
    turn_events.append(conv, "turn_start", provider="claude", model="m", origin="user")
    _open_gates(conv)
    phone = await pair_phone(env)
    _check_phone_cards((await phone.request("pending_cards"))["result"]["cards"], conv)
    r = await phone.request("open_chat", chat_id=str(conv))
    kinds = [e["kind"] for e in r["result"]["events"]]
    assert kinds.count("card_opened") == 2



async def test_busy_replies_stay_bounded_behind_a_slow_phone(env, monkeypatch):
    release = asyncio.Event()
    sent = []

    async def slow_send(conn, obj):
        await release.wait()
        sent.append(obj)
        return True

    class PlainChannel:
        def open(self, frame):
            return {"id": frame["c"], "type": "list_chats"}

        def seal(self, obj):
            return obj

    device = session_mod.Device("dev", "phone", b"", "hash", 0, None, None)
    session = session_mod.PhoneSession("conn", device, PlainChannel(), slow_send)
    for _ in range(session.MAX_TASKS):
        assert session.spawn(release.wait())
    monkeypatch.setitem(env.bridge.sessions, "conn", session)
    monkeypatch.setattr(env.bridge, "_touch", lambda device_id: None)
    before = len(asyncio.all_tasks())
    for counter in range(1, 257):
        await env.bridge._on_phone_data("conn", json.dumps({"c": counter, "d": "x"}))
    await asyncio.sleep(0)
    assert len(asyncio.all_tasks()) - before <= 1
    release.set()
    await until(lambda: sent and not session.tasks)
    assert sent == [{"id": 1, "ok": False, "error": "busy"}]
    # Once that reply is out, the next refused request is answered again.
    release.clear()
    for _ in range(session.MAX_TASKS):
        assert session.spawn(release.wait())
    await env.bridge._on_phone_data("conn", json.dumps({"c": 300, "d": "x"}))
    release.set()
    await until(lambda: len(sent) == 2)
    assert sent[1] == {"id": 300, "ok": False, "error": "busy"}
    session.close()


def ring_listeners(conv):
    ring = turn_events.RING._rings.get(conv)
    return len(ring.subs) if ring is not None else 0


async def test_concurrent_opens_of_one_chat_leave_no_listener_after_close(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    turn_events.append(conv, "turn_start", provider="codex", model="m", origin="user")
    replies = await asyncio.gather(*(phone.request("open_chat", chat_id=str(conv)) for _ in range(6)))
    assert all(r["ok"] for r in replies)
    await until(lambda: ring_listeners(conv) == 1)
    assert (await phone.request("close_chat", chat_id=str(conv)))["ok"] is True
    await until(lambda: ring_listeners(conv) == 0)
    turn_events.append(conv, "turn_end", status="done")
    with pytest.raises(asyncio.TimeoutError):
        await phone.next_push(lambda m: m.get("type") == "event", timeout=0.4)


async def test_session_close_drops_every_listener_it_opened(env):
    phone = await pair_phone(env)
    convs = [make_chat(env.db, f"c{i}") for i in range(3)]
    await asyncio.gather(*(phone.request("open_chat", chat_id=str(c)) for c in convs for _ in range(3)))
    await until(lambda: all(ring_listeners(c) == 1 for c in convs))
    for session in list(env.bridge.sessions.values()):
        session.close()
    await until(lambda: all(ring_listeners(c) == 0 for c in convs))


def test_backoff_stays_finite_after_a_long_outage():
    client = RelayClient("ws://127.0.0.1:1", "id", "key", None)
    for attempt in (0, 16, 1024, 10 ** 6):
        assert 0 < client._backoff(attempt) <= client.backoff_cap_s


async def test_reconnect_survives_a_failing_backoff(monkeypatch):
    from remote import relay_client

    def refused(*args, **kwargs):
        raise OSError("refused")

    calls = []

    def broken_backoff(attempt):
        calls.append(attempt)
        raise OverflowError("boom")

    monkeypatch.setattr(relay_client, "connect", refused)
    client = RelayClient("ws://127.0.0.1:1", "id", "key", None)
    client.backoff_cap_s = 0.01
    monkeypatch.setattr(client, "_backoff", broken_backoff)
    client.start()
    try:
        await until(lambda: len(calls) >= 3)
        assert not client._task.done()
    finally:
        await client.stop()


# ── liveness ───────────────────────────────────────────────────────────────

class ScriptedWs:
    """A relay socket that yields `frames`, then (hold=True) stays open and
    silent except for answering pings, or (exc) raises."""

    def __init__(self, frames, exc=None, hold=False):
        self.frames = list(frames)
        self.exc = exc
        self.hold = hold
        self.sent = []
        self.closed = None
        self._wake = asyncio.Event()
        self.close_code = None
        self.close_reason = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        while True:
            if self.frames:
                return self.frames.pop(0)
            if self.exc is not None:
                raise self.exc
            if not self.hold or self.closed is not None:
                raise StopAsyncIteration
            self._wake.clear()
            await self._wake.wait()

    async def send(self, text):
        self.sent.append(text)
        if text == '{"type":"ping"}':
            self.frames.append('{"type":"pong"}')
            self._wake.set()

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)
        self.close_code, self.close_reason = code, reason
        self._wake.set()


WELCOME = json.dumps({"type": "welcome", "phones": [], "pairs": [], "tokens": 0})


def fast_client(monkeypatch, sockets):
    from remote import relay_client

    queue = list(sockets)
    monkeypatch.setattr(relay_client, "connect", lambda *a, **kw: queue.pop(0))
    client = RelayClient("ws://127.0.0.1:1", "id", "key", lambda m: asyncio.sleep(0))
    client.ping_every_s = 0.05
    client.hb_dead_after_s = 0.3
    client.dead_after_s = 60.0
    return client


async def test_backoff_restarts_after_an_abrupt_drop_that_followed_a_welcome(monkeypatch):
    from websockets.exceptions import ConnectionClosed
    from websockets.frames import Close

    drop = ConnectionClosed(Close(1006, ""), None)
    client = fast_client(monkeypatch, [ScriptedWs([WELCOME], exc=drop) for _ in range(3)])
    calls = []

    def backoff(attempt):
        calls.append(attempt)
        return 0.01

    monkeypatch.setattr(client, "_backoff", backoff)
    client.stable_after_s = 0.0
    client.start()
    try:
        await until(lambda: len(calls) >= 3)
    finally:
        await client.stop()
    assert calls[:3] == [0, 0, 0]


async def test_a_relay_that_welcomes_and_drops_at_once_still_backs_off(monkeypatch):
    """Blind audit C1 (4 Nov 2026): a reset on the welcome alone retried such a relay at the
    base delay forever (about one connect a second)."""
    from websockets.exceptions import ConnectionClosed
    from websockets.frames import Close

    drop = ConnectionClosed(Close(1006, ""), None)
    client = fast_client(monkeypatch, [ScriptedWs([WELCOME], exc=drop) for _ in range(4)])
    calls = []

    def backoff(attempt):
        calls.append(attempt)
        return 0.01

    monkeypatch.setattr(client, "_backoff", backoff)
    client.stable_after_s = 60.0
    client.start()
    try:
        await until(lambda: len(calls) >= 3)
    finally:
        await client.stop()
    assert calls[:3] == [0, 1, 2]


async def test_a_room_that_stops_answering_is_closed_counted_from_its_last_answer(monkeypatch):
    """DeepSeek audit (4 Nov 2026): the deadline ran from the next hb, so a Room that died
    right after an answer was noticed a ping interval late (~60 s instead of ~35 s)."""
    import time as _time
    answered = []

    class AnswersOnce(ScriptedWs):
        async def send(self, text):
            await super().send(text)
            if text == '{"type":"hb"}' and not answered:
                answered.append(_time.monotonic())
                self.frames.append('{"type":"hb_ok"}')
                self._wake.set()

    ws = AnswersOnce([WELCOME], hold=True)
    client = fast_client(monkeypatch, [ws, ScriptedWs([], hold=True)])
    client.ping_every_s = 0.25
    client.hb_dead_after_s = 0.3
    client.start()
    try:
        await until(lambda: ws.closed is not None, timeout=3)
        closed_at = _time.monotonic()
        assert ws.closed == (1000, "room_silent")
        # Last proof + deadline + one poll (0.075 s), with slack; the old rule closed ~0.55 s after it.
        assert closed_at - answered[0] < 0.47
    finally:
        await client.stop()


async def test_a_room_silent_close_leaves_its_reason_in_the_status(monkeypatch):
    ws = ScriptedWs([WELCOME], hold=True)
    client = fast_client(monkeypatch, [ws, ScriptedWs([], hold=True)])
    client.start()
    try:
        await until(lambda: ws.closed is not None, timeout=3)
        await until(lambda: client.connects >= 2, timeout=3)
        assert client.last_error == "room_silent"
    finally:
        await client.stop()


async def test_a_silent_room_behind_live_pongs_is_closed(monkeypatch):
    ws = ScriptedWs([WELCOME], hold=True)
    client = fast_client(monkeypatch, [ws, ScriptedWs([WELCOME], hold=True)])
    client.start()
    try:
        await until(lambda: ws.closed is not None, timeout=3)
        assert ws.closed == (1000, "room_silent")
        assert '{"type":"hb"}' in ws.sent
        await until(lambda: client.connects >= 2, timeout=3)
    finally:
        await client.stop()


@pytest.mark.parametrize("reply", ['{"type":"hb_ok"}', '{"type":"error","error":"unknown_type"}'])
async def test_a_room_reply_to_hb_keeps_the_socket_open(monkeypatch, reply):
    handled = []

    class Answering(ScriptedWs):
        async def send(self, text):
            await super().send(text)
            if text == '{"type":"hb"}':
                self.frames.append(reply)
                self._wake.set()

    ws = Answering([WELCOME], hold=True)
    client = fast_client(monkeypatch, [ws])

    async def handler(msg):
        handled.append(msg)

    client._handler = handler
    client.start()
    try:
        await asyncio.sleep(1.0)  # several hb_dead_after_s windows
        assert ws.closed is None
        assert ws.sent.count('{"type":"hb"}') >= 3
    finally:
        await client.stop()
    assert [m["type"] for m in handled] == ["welcome"]


async def test_unknown_type_error_does_not_answer_a_token_op(monkeypatch):
    ws = ScriptedWs([WELCOME], hold=True)
    client = fast_client(monkeypatch, [ws])
    client.start()
    try:
        assert await client.wait_connected(2)
        fut = client.send_token_op({"type": "drop_token", "hash": "x"})
        ws.frames.append('{"type":"error","error":"unknown_type"}')
        ws._wake.set()
        await asyncio.sleep(0.1)
        assert not fut.done()
    finally:
        await client.stop()
