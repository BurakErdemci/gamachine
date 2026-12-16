"""A backend joining a team through the relay's existing pair and phone sockets."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from remote import crypto as C
from remote.pairing import APPROVAL_TTL_S, _valid_device_name
from remote.relay_client import CLOSE_ROOM_RESET, PROTOCOL, ReconnectPolicy
from remote.store import normalize_relay_url, ws_origin
from remote.team_link import PROJECT, TIMEOUT_S, TeamError, TeamLink

logger = logging.getLogger(__name__)
CREDENTIALS = "team.credentials"
PHONE_FRAME_MAX = 64 * 1024
TOKEN_DROPPED = 4001
UNKNOWN_TOKEN = 4009
UNKNOWN_TOKEN_GRACE_S = 30.0


def _decode(text: str, size: int) -> bytes:
    raw = C.from_b64u(text)
    if len(raw) != size or C.b64u(raw) != text:
        raise ValueError("bad invite or credential")
    return raw


@dataclass
class Invite:
    origin: str
    pair_id: str
    pc_pub: bytes
    secret: bytes


def parse_invite(link: str) -> Invite:
    if not isinstance(link, str) or len(link) > 1024:
        raise ValueError("bad invite")
    parts = urlsplit(link.strip())
    if parts.path != "/p" or parts.query:
        raise ValueError("bad invite")
    origin = normalize_relay_url(f"{parts.scheme}://{parts.netloc}")
    pair_id, pub, secret = parts.fragment.split(".")
    _decode(pair_id, 16)
    pc_pub = _decode(pub, 65)
    C.load_public(pc_pub)
    return Invite(origin, pair_id, pc_pub, _decode(secret, 16))


def pair_request(invite: Invite, key: C.KeyPair, name: str) -> tuple[dict, str, bytes]:
    if not _valid_device_name(name):
        raise ValueError("bad name")
    shared = key.ecdh(invite.pc_pub)
    request = {"type": "pair_request", "phone_pub": C.b64u(key.public_raw),
               "device_name": name, "mac": C.b64u(C.pair_mac(invite.secret, key.public_raw, name))}
    return request, C.sas(shared, invite.secret)[1], C.pair_key(shared, invite.secret)


def open_pair_ok(msg: dict, key: bytes) -> dict:
    if msg.get("type") != "pair_ok" or msg.get("c") != 1:
        raise ValueError("pairing refused")
    payload = json.loads(C.open_frame(key, C.PC_TO_PHONE, msg))
    _decode(payload["device_id"], 16)
    _decode(payload["token"], 32)
    return payload


def hello(device_id: str, shared: bytes, eph: C.KeyPair, now: int) -> dict:
    tag = C.hmac_sha256(shared, C.hello_tag_input(device_id, eph.public_raw, now))
    return {"type": "hello", "device_id": device_id, "eph_phone_pub": C.b64u(eph.public_raw),
            "t": now, "tag": C.b64u(tag)}


def open_ack(msg: dict, shared: bytes, eph: C.KeyPair) -> C.Channel:
    pub = C.from_b64u(msg.get("eph_pc_pub"))
    expected = C.hmac_sha256(shared, C.hello_ack_tag_input(eph.public_raw, pub))
    if msg.get("type") != "hello_ack" or not C.equal(expected, C.from_b64u(msg.get("tag"))):
        raise ValueError("bad hello_ack")
    return C.Channel.for_phone(*C.session_keys(eph.ecdh(pub), shared))


class PeerClient(ReconnectPolicy):
    def __init__(self, db, origin: str, pair_id: str, key: C.KeyPair, pc_pub: bytes,
                 project: str, name: str):
        self.db = db
        self.origin = origin
        self.pair_id = pair_id
        self.key = key
        self.pc_pub = pc_pub
        self.shared = key.ecdh(pc_pub)
        self.link = TeamLink(db, "peer", project, name, pair_id)
        self._task: asyncio.Task | None = None
        self._stable_since: float | None = None

    def _connect(self, role: str, *extra):
        return connect(f"{ws_origin(self.origin)}/ws/{role}/{self.pair_id}",
                       origin=self.origin, subprotocols=[PROTOCOL, *extra],
                       open_timeout=self.open_timeout_s, ping_interval=None, compression=None)

    @classmethod
    async def join(cls, db, url: str, project: str, name: str) -> tuple[PeerClient, str]:
        invite = parse_invite(url)
        key = C.KeyPair.generate()
        request, sas, pair_key = pair_request(invite, key, name)
        peer = cls(db, invite.origin, invite.pair_id, key, invite.pc_pub, project, name)
        peer.link.state = "connecting"
        sent = asyncio.get_running_loop().create_future()
        peer._task = asyncio.create_task(peer._pair(request, pair_key, sent))
        try:
            await sent
        except BaseException:
            await peer.stop()
            raise
        return peer, sas

    async def _pair(self, request: dict, pair_key: bytes, sent: asyncio.Future) -> None:
        try:
            async with self._connect("pair") as ws:
                await ws.send(C.compact_json(request))
                sent.set_result(True)
                raw = await asyncio.wait_for(ws.recv(), APPROVAL_TTL_S + TIMEOUT_S)
                payload = open_pair_ok(json.loads(raw), pair_key)
            self.device_id = payload["device_id"]
            self.token = payload["token"]
            data = {"origin": self.origin, "pair_id": self.pair_id, "pc_pub": C.b64u(self.pc_pub),
                    "static_d": C.b64u(self.key.d), "token": self.token, "device_id": self.device_id,
                    "name": self.link.name}
            encrypted = self.db._encrypt_api_key(C.compact_json(data))
            self.db.set_setting(PROJECT, self.link.project)
            self.db.set_setting(CREDENTIALS, encrypted)
        except Exception as exc:
            logger.info("[team] pairing ended: %s", type(exc).__name__)
            if not sent.done():
                sent.set_exception(TeamError("offline"))
            self.link.close()
            return
        self.link.activate()
        await self._run()

    @classmethod
    def restore(cls, db) -> PeerClient | None:
        saved = db.get_setting(CREDENTIALS)
        if not saved or not saved.startswith("enc:"):
            return None
        try:
            data = json.loads(db._decrypt_api_key(saved))
            _decode(data["pair_id"], 16)
            _decode(data["device_id"], 16)
            _decode(data["token"], 32)
            peer = cls(db, normalize_relay_url(data["origin"]), data["pair_id"],
                       C.KeyPair.from_d(_decode(data["static_d"], 32)), _decode(data["pc_pub"], 65),
                       db.get_setting(PROJECT), data["name"])
            peer.device_id = data["device_id"]
            peer.token = data["token"]
        except (KeyError, ValueError, TypeError):
            logger.warning("[team] could not restore peer credentials")
            return None
        peer.link.activate()
        peer._task = asyncio.create_task(peer._run())
        return peer

    def _forget(self) -> None:
        self.link.close()
        self.db.set_setting(CREDENTIALS, "")
        self.db.set_setting(PROJECT, "")

    async def stop(self, forget: bool = False) -> None:
        self.link.close()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if forget:
            self._forget()

    async def _run(self) -> None:
        attempt = unknown = 0
        unknown_since = 0.0
        while True:
            delay = None
            self._stable_since = None
            try:
                async with self._connect("phone", "tok." + self.token) as ws:
                    await self._session(ws)
            except InvalidStatus as exc:
                _, delay = self._refused(exc)
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else None
                # As in the browser, allow a rejoining hub time to refresh
                # a stale token list before treating unknown_token as final.
                if code == UNKNOWN_TOKEN and self._stable_since is None:
                    if not unknown:
                        unknown_since = time.monotonic()
                    unknown += 1
                else:
                    unknown = 0
                expired = unknown >= 3 and time.monotonic() - unknown_since >= UNKNOWN_TOKEN_GRACE_S
                if code in (TOKEN_DROPPED, CLOSE_ROOM_RESET) or expired:
                    self._forget()
                    return
            except Exception as exc:
                logger.info("[team] session ended: %s", type(exc).__name__)
            finally:
                self.link.disconnect()
            if self._stable_since is not None and time.monotonic() - self._stable_since >= self.stable_after_s:
                attempt = 0
            if delay is None:
                delay = self._backoff(attempt)
                attempt += 1
            await asyncio.sleep(delay)

    async def _session(self, ws) -> None:
        offline = False
        while True:
            if offline:
                while (await self._next(ws)).get("type") != "pc_online":
                    pass
                offline = False
            eph = C.KeyPair.generate()
            await ws.send(C.compact_json(hello(self.device_id, self.shared, eph, int(time.time()))))
            msg = json.loads(await asyncio.wait_for(ws.recv(), TIMEOUT_S))
            if msg.get("type") == "pc_online":
                continue
            if msg.get("type") == "pc_offline":
                self.link.disconnect()
                offline = True
                continue
            channel = open_ack(msg, self.shared, eph)
            offline = await self._connected(ws, channel)

    async def _next(self, ws) -> dict:
        try:
            raw = await asyncio.wait_for(ws.recv(), self.ping_every_s)
        except asyncio.TimeoutError:
            await ws.send('{"type":"ping"}')
            raw = await asyncio.wait_for(ws.recv(), self.dead_after_s - self.ping_every_s)
        return json.loads(raw)

    async def _connected(self, ws, channel: C.Channel) -> bool:
        """Run until a relay control frame requires a fresh hello."""
        lock = asyncio.Lock()

        async def send(obj: dict) -> bool:
            async with lock:
                text = C.compact_json(channel.seal(obj))
                if len(text) > PHONE_FRAME_MAX:
                    if "re" not in obj:
                        raise TeamError("too_large")
                    text = C.compact_json(channel.seal({"re": obj["re"], "ok": False, "error": "too_large"}))
                try:
                    await ws.send(text)
                    return True
                except ConnectionClosed:
                    return False

        async def read():
            try:
                while True:
                    msg = await self._next(ws)
                    if msg.get("type") in ("pc_offline", "pc_online"):
                        return msg["type"] == "pc_offline"
                    await self.link.receive(channel.open(msg))
            finally:
                self.link.disconnect()

        self.link.attach(send)
        reader = asyncio.create_task(read())
        try:
            await self.link.hello()
            self._stable_since = time.monotonic()
            return await reader
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
