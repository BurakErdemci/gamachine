// The browser's end of the link against the shapes the PC bridge sends (Backend/app/remote/):
// the real Link over a fake socket with a node:crypto PC.

import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import * as N from './nodeimpl.mjs';
import * as C from '../public/crypto.js';
import {
  pair, Link, ReplyParts, mergeParts, PHONE_FRAME_MAX, CLOSE_UNKNOWN_TOKEN, CLOSE_TOKENS_PENDING,
  UNKNOWN_TOKEN_FINAL, UNKNOWN_TOKEN_GRACE_MS,
} from '../public/net.js';
import { readFileSync } from 'node:fs';

class FakeWS {
  static last = null;
  constructor(url, protocols) {
    this.url = url;
    this.protocols = protocols;
    this.sent = [];
    this.closed = false;
    FakeWS.last = this;
    queueMicrotask(() => this.onopen?.());
  }
  send(text) { this.sent.push(text); }
  close() {
    if (this.closed) return;
    this.closed = true;
    this.onclose?.({ code: 1000 });
  }
  deliver(obj) { this.onmessage({ data: JSON.stringify(obj) }); }
}

const tick = () => new Promise((r) => setTimeout(r, 0));
async function until(fn, ms = 2000) {
  const end = Date.now() + ms;
  while (!fn()) {
    if (Date.now() > end) throw new Error('condition not met');
    await new Promise((r) => setTimeout(r, 5));
  }
}

// Every Link keeps a ping interval running; stop them so node can exit.
const links = [];
afterEach(() => {
  for (const l of links.splice(0)) l.stop();
});

// A paired phone whose Link has finished the handshake with a node PC.
async function connected({ timeouts } = {}) {
  const pc = N.keyPair();
  const phone = await C.generateKeyPair();
  const kStatic = N.ecdh(pc.d, Buffer.from(phone.publicRaw));
  const deviceId = N.enc(crypto.getRandomValues(new Uint8Array(16)));
  const pushes = [];
  const statuses = [];
  const link = new Link({
    origin: 'wss://relay.test',
    device: { pairId: 'p', pcPub: new Uint8Array(pc.pub), deviceId, token: 't', privateKey: phone.privateKey },
    onStatus: (s) => statuses.push(s),
    onPush: (m) => pushes.push(m),
    WS: FakeWS,
    timeouts,
  });
  links.push(link);
  await link.start();
  const ws = FakeWS.last;
  await until(() => ws.sent.length === 1);
  const { ack, keys } = N.pcHandleHello(JSON.parse(ws.sent[0]), {
    kStatic, knownDeviceId: deviceId, nowSeconds: Math.floor(Date.now() / 1000),
  });
  ws.deliver(ack);
  await until(() => link.ready);
  let counter = 0;
  const pcSend = (obj) => ws.deliver(N.seal(keys.pcToPhone, N.PC_TO_PHONE, ++counter, JSON.stringify(obj)));
  // The request the phone sent last, decrypted as the PC sees it.
  const lastRequest = () => {
    const frame = JSON.parse(ws.sent[ws.sent.length - 1]);
    return frame.d ? JSON.parse(N.open(keys.phoneToPc, N.PHONE_TO_PC, frame)) : {};
  };
  return { link, ws, pcSend, lastRequest, pushes, statuses };
}

// What Backend/app/remote/session.py split_reply produces for an open_chat reply.
function splitOpenChat(id, parts) {
  return parts.map((piece, i) => ({
    id, ok: true, part: i + 1, parts: parts.length,
    result: { chat_id: '7', gap: false, epoch: 'e1', last_seq: 12, ...piece },
  }));
}

// ---------------------------------------------------------------- split replies

test('split reply: parts in order are joined before the request resolves', async () => {
  const { link, pcSend, lastRequest, pushes } = await connected();
  const reply = link.request('open_chat', { chat_id: '7' });
  await until(() => lastRequest().type === 'open_chat');
  const { id } = lastRequest();
  const frames = splitOpenChat(id, [
    { messages: [{ role: 'user', text: 'a' }, { role: 'assistant', text: 'b' }], events: [] },
    { messages: [{ role: 'user', text: 'c' }], events: [{ type: 'event', kind: 'turn_start', seq: 11 }] },
    { messages: [], events: [{ type: 'event', kind: 'text', seq: 12, text: 'x' }] },
  ]);
  let settled = false;
  reply.then(() => (settled = true));
  pcSend(frames[0]);
  pcSend(frames[1]);
  await tick();
  await tick();
  assert.equal(settled, false, 'not resolved on the first part');
  pcSend(frames[2]);
  const r = await reply;
  assert.equal(r.ok, true);
  assert.equal(r.part, undefined);
  assert.equal(r.parts, undefined);
  assert.deepEqual(r.result.messages.map((m) => m.text), ['a', 'b', 'c']);
  assert.deepEqual(r.result.events.map((e) => e.seq), [11, 12]);
  assert.equal(r.result.chat_id, '7');
  assert.equal(r.result.last_seq, 12);
  assert.deepEqual(pushes, [], 'later parts never reach onPush');
});

test('split reply: parts out of order are joined in part order', () => {
  const frames = splitOpenChat(3, [
    { messages: [{ text: '1' }], events: [] },
    { messages: [{ text: '2' }], events: [] },
    { messages: [{ text: '3' }], events: [{ seq: 1 }] },
  ]);
  const set = new ReplyParts();
  assert.deepEqual(set.add(frames[2], 10), {});
  assert.deepEqual(set.add(frames[0], 10), {});
  const { done } = set.add(frames[1], 10);
  assert.deepEqual(done.result.messages.map((m) => m.text), ['1', '2', '3']);
  assert.deepEqual(done.result.events, [{ seq: 1 }]);
  assert.equal(done.id, 3);
});

test('split reply: a single-frame reply resolves unchanged', async () => {
  const { link, pcSend, lastRequest } = await connected();
  const reply = link.request('list_chats');
  await until(() => lastRequest().type === 'list_chats');
  pcSend({ id: lastRequest().id, ok: true, result: { chats: [{ chat_id: '1' }] } });
  assert.deepEqual((await reply).result, { chats: [{ chat_id: '1' }] });
});

test('split reply: bounds on part count and size, and malformed sets', () => {
  const tooMany = new ReplyParts({ maxParts: 4 });
  assert.deepEqual(tooMany.add({ id: 1, ok: true, part: 1, parts: 5, result: {} }), { error: 'too_large' });

  const tooBig = new ReplyParts({ maxChars: 100 });
  assert.deepEqual(tooBig.add({ id: 1, ok: true, part: 1, parts: 2, result: {} }, 60), {});
  assert.deepEqual(tooBig.add({ id: 1, ok: true, part: 2, parts: 2, result: {} }, 60), { error: 'too_large' });

  const bad = new ReplyParts();
  assert.deepEqual(bad.add({ id: 1, ok: true, part: 0, parts: 2, result: {} }), { error: 'bad_reply' });
  assert.deepEqual(bad.add({ id: 1, ok: true, part: 3, parts: 2, result: {} }), { error: 'bad_reply' });
  assert.deepEqual(bad.add({ id: 1, ok: true, part: '1', parts: 2, result: {} }), { error: 'bad_reply' });
  const dup = new ReplyParts();
  dup.add({ id: 1, ok: true, part: 1, parts: 3, result: {} });
  assert.deepEqual(dup.add({ id: 1, ok: true, part: 1, parts: 3, result: {} }), { error: 'bad_reply' });
  assert.deepEqual(dup.add({ id: 1, ok: true, part: 2, parts: 4, result: {} }), { error: 'bad_reply' }, 'parts must not change');
});

test('split reply: an oversized set rejects the request and its remaining parts are dropped', async () => {
  const { link, pcSend, lastRequest, pushes } = await connected();
  const reply = link.request('open_chat', { chat_id: '7' });
  await until(() => lastRequest().type === 'open_chat');
  const { id } = lastRequest();
  pcSend({ id, ok: true, part: 1, parts: 1000, result: { messages: [] } });
  await assert.rejects(reply, /too_large/);
  pcSend({ id, ok: true, part: 2, parts: 1000, result: { messages: [] } });
  await tick();
  await tick();
  assert.deepEqual(pushes, []);
  assert.equal(link.pending.size, 0);
});

test('split reply: an incomplete set times out once parts stop arriving', async () => {
  const { link, pcSend, lastRequest, pushes } = await connected({ timeouts: { request: 5000, partGap: 60 } });
  const reply = link.request('open_chat', { chat_id: '7' });
  await until(() => lastRequest().type === 'open_chat');
  const { id } = lastRequest();
  const frames = splitOpenChat(id, [{ messages: [] }, { messages: [] }, { messages: [] }]);
  pcSend(frames[0]);
  await new Promise((r) => setTimeout(r, 40));
  pcSend(frames[1]); // re-arms the gap timer
  await new Promise((r) => setTimeout(r, 40));
  assert.equal(link.pending.size, 1, 'each part extends the deadline');
  await assert.rejects(reply, /timeout/);
  pcSend(frames[2]);
  await tick();
  await tick();
  assert.deepEqual(pushes, [], 'a late part is dropped, not shown as a push');
});

test('split reply: an error part wins over the others', () => {
  const merged = mergeParts([
    { id: 1, ok: true, part: 1, parts: 2, result: { messages: [1] } },
    { id: 1, ok: false, part: 2, parts: 2, error: 'internal' },
  ]);
  assert.deepEqual(merged, { id: 1, ok: false, error: 'internal' });
});

test('replies nobody waits for are dropped; pushes still arrive', async () => {
  const { pcSend, pushes } = await connected();
  pcSend({ id: 99, ok: true, result: {} });
  pcSend({ id: null, ok: false, error: 'busy' });
  pcSend({ type: 'card_closed', card_id: 'k' });
  await until(() => pushes.length === 1);
  await tick();
  assert.deepEqual(pushes, [{ type: 'card_closed', card_id: 'k' }]);
});

test('a request whose frame would exceed the relay phone cap is refused before sending', async () => {
  const { link, ws } = await connected();
  const before = ws.sent.length;
  // 3-byte UTF-8 characters: under the 20 000-character bridge limit, over 64 KiB once sealed.
  await assert.rejects(link.request('send_message', { chat_id: '1', text: '日'.repeat(19_000) }), /too_large/);
  assert.equal(ws.sent.length, before, 'nothing reached the socket (the relay would close it)');
  assert.ok(!ws.closed);
  const ok = link.request('send_message', { chat_id: '1', text: 'kısa' });
  await until(() => ws.sent.length === before + 1);
  assert.ok(ws.sent[ws.sent.length - 1].length <= PHONE_FRAME_MAX);
  link.stop();
  await assert.rejects(ok, /disconnected/);
});

test('already_answered from the PC reaches the page with by/at intact', async () => {
  const { link, pcSend, lastRequest } = await connected();
  const reply = link.request('answer_card', { card_id: 'c1', decision: 'approve' });
  await until(() => lastRequest().type === 'answer_card');
  pcSend({ id: lastRequest().id, ok: false, error: 'already_answered', by: 'desktop', at: '2026-09-28T10:00:00Z' });
  const r = await reply;
  assert.deepEqual([r.ok, r.error, r.by, r.at], [false, 'already_answered', 'desktop', '2026-09-28T10:00:00Z']);
});

// ---------------------------------------------------------------- replies over the real Link

test('list_slash_commands over the real Link: a split catalog arrives whole', async () => {
  const { link, pcSend, lastRequest } = await connected();
  const reply = link.request('list_slash_commands', { chat_id: '7' });
  await until(() => lastRequest().type === 'list_slash_commands');
  const req = lastRequest();
  assert.equal(req.chat_id, '7');
  const part = (i, result) => ({ id: req.id, ok: true, part: i, parts: 2, result });
  pcSend(part(2, { commands: ['usage'], skills: [], meta: [{ name: 'usage', description: 'd' }] }));
  pcSend(part(1, { commands: ['compact'], skills: ['review'], meta: [{ name: 'compact' }] }));
  const r = await reply;
  assert.deepEqual([r.result.commands, r.result.skills], [['compact', 'usage'], ['review']]);
});

test('the Link keeps what a refused set_approval_mode reply carries', async () => {
  const { link, pcSend, lastRequest } = await connected();
  const reply = link.request('set_approval_mode', { mode: 'balanced' });
  await until(() => lastRequest().type === 'set_approval_mode');
  const req = lastRequest();
  assert.equal(req.mode, 'balanced');
  pcSend({ id: req.id, ok: false, error: 'agy_step_refused', message: 'ham', params: { pids: '9' } });
  const r = await reply;
  assert.equal(r.ok, false);
  assert.deepEqual([r.error, r.params], ['agy_step_refused', { pids: '9' }]);
});

// ---------------------------------------------------------------- close races

// The relay forwards the PC's reply to the pairing socket and closes it with
// pair_done (worker/room.js CLOSE.pairDone) in the same step, so the page sees
// the close while it is still decrypting pair_ok. Measured on an iPhone: the
// PC had the device, the phone said "Bilgisayar eşleştirmeyi reddetti".
const PAIR_DONE = 4002;

async function pairAgainst(answer) {
  const pc = N.keyPair();
  const pairSecret = crypto.getRandomValues(new Uint8Array(16));
  const parsed = C.parsePairFragment(`${N.enc(crypto.getRandomValues(new Uint8Array(16)))}.${N.enc(pc.pub)}.${N.enc(pairSecret)}`);
  const WS = class {
    constructor() { queueMicrotask(() => this.onopen()); }
    send(text) {
      const side = N.pcHandlePairRequest(JSON.parse(text), { pcD: pc.d, pairSecret: Buffer.from(pairSecret) });
      setTimeout(() => answer(this, side.kPair), 0);
    }
    close() {}
  };
  return pair({ origin: 'wss://relay.test', parsed, deviceName: 'iPhone', onSas: () => {}, WS });
}

const frame = (obj) => ({ data: JSON.stringify(obj) });

test('pairing: pair_ok with the pair_done close right behind it resolves with the device', async () => {
  const device = await pairAgainst((ws, kPair) => {
    ws.onmessage(frame(N.pcPairOk(kPair, { device_id: 'dev1', token: 'tok1', vapid_pub: 'vp' })));
    ws.onclose({ code: PAIR_DONE });
  });
  assert.equal(device.deviceId, 'dev1');
  assert.equal(device.token, 'tok1');
  assert.equal(device.vapidPub, 'vp');
  assert.ok(device.privateKey && device.publicRaw);
});

test('pairing: the reply decides, not the pair_done close after it', async () => {
  await assert.rejects(pairAgainst((ws) => {
    ws.onmessage(frame({ type: 'pair_reject', reason: 'sas_mismatch' }));
    ws.onclose({ code: PAIR_DONE });
  }), { message: 'sas_mismatch' });
  await assert.rejects(pairAgainst((ws) => {
    ws.onmessage(frame(N.pcPairOk(Buffer.alloc(32, 7), { device_id: 'dev1', token: 'tok1' })));
    ws.onclose({ code: PAIR_DONE });
  }), { message: 'bad_reply' }, 'a pair_ok that does not open is bad_reply');
  await assert.rejects(pairAgainst((ws) => {
    ws.onmessage({ data: 'not json' });
    ws.onclose({ code: PAIR_DONE });
  }), { message: 'bad_reply' }, 'the PC answered but nothing readable arrived');
  await assert.rejects(pairAgainst((ws) => ws.onclose({ code: 1006 })), { message: 'rejected' });
});

test('hello_ack still being processed when the socket closes does not report ready', async () => {
  const pc = N.keyPair();
  const phone = await C.generateKeyPair();
  const kStatic = N.ecdh(pc.d, Buffer.from(phone.publicRaw));
  const deviceId = N.enc(crypto.getRandomValues(new Uint8Array(16)));
  const statuses = [];
  const link = new Link({
    origin: 'wss://relay.test',
    device: { pairId: 'p', pcPub: new Uint8Array(pc.pub), deviceId, token: 't', privateKey: phone.privateKey },
    onStatus: (s) => statuses.push(s),
    onPush: () => {},
    WS: FakeWS,
  });
  links.push(link);
  await link.start();
  const ws = FakeWS.last;
  await until(() => ws.sent.length === 1);
  const { ack } = N.pcHandleHello(JSON.parse(ws.sent[0]), { kStatic, knownDeviceId: deviceId, nowSeconds: Math.floor(Date.now() / 1000) });
  // The ack verifies, then the session key agreement starts: drop the token
  // right there, while handle() is between its awaits.
  const subtle = crypto.subtle;
  const deriveBits = subtle.deriveBits;
  subtle.deriveBits = function (...args) {
    subtle.deriveBits = deriveBits;
    ws.onclose({ code: 4001 });
    return deriveBits.apply(this, args);
  };
  try {
    ws.deliver(ack);
    await link.inbox;
  } finally {
    subtle.deriveBits = deriveBits;
  }
  assert.ok(statuses.includes('removed'), 'the close landed mid-handshake');
  assert.equal(statuses.at(-1), 'removed');
  assert.equal(link.ready, false);
});

// ---------------------------------------------------------------- removal by close code

// A Link that has not finished a handshake; each socket opens on its own.
async function unpaired() {
  const pc = N.keyPair();
  const phone = await C.generateKeyPair();
  const statuses = [];
  const link = new Link({
    origin: 'wss://relay.test',
    device: { pairId: 'p', pcPub: new Uint8Array(pc.pub), deviceId: 'd', token: 't', privateKey: phone.privateKey },
    onStatus: (s, info) => statuses.push([s, info]),
    onPush: () => {},
    WS: FakeWS,
  });
  links.push(link);
  await link.start();
  await tick();
  // The relay closes the current socket; wake() reconnects at once instead of after the backoff.
  const closeWith = async (code) => {
    const ws = FakeWS.last;
    ws.closed = true;
    ws.onclose({ code });
    if (!link.stopped) {
      link.wake();
      await tick();
    }
  };
  const removed = () => statuses.some(([s]) => s === 'removed');
  const kStatic = N.ecdh(pc.d, Buffer.from(phone.publicRaw));
  return { link, statuses, closeWith, removed, kStatic };
}

// Date.now moved forward by `advance`; real time still flows underneath.
function shiftedClock(t) {
  const real = Date.now;
  let offset = 0;
  Date.now = () => real() + offset;
  t.after(() => { Date.now = real; });
  return { advance: (ms) => { offset += ms; } };
}

test(`unknown token: ${UNKNOWN_TOKEN_FINAL} closes with 4009 in a row over ${UNKNOWN_TOKEN_GRACE_MS} ms report removed`, async (t) => {
  assert.equal(UNKNOWN_TOKEN_FINAL, 3);
  assert.equal(UNKNOWN_TOKEN_GRACE_MS, 30_000);
  const clock = shiftedClock(t);
  const { link, closeWith, removed } = await unpaired();
  for (let i = 0; i < 5; i++) await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), false, 'a recreated room may not have its tokens registered yet');
  assert.equal(link.stopped, false);
  assert.equal(FakeWS.last.closed, false, 'a new socket is open');
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), true);
  assert.equal(link.stopped, true);
});

test(`unknown token: the grace alone is not enough, ${UNKNOWN_TOKEN_FINAL} closes are`, async (t) => {
  const clock = shiftedClock(t);
  const { link, closeWith, removed } = await unpaired();
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), false);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), true);
  assert.equal(link.stopped, true);
});

test('unknown token: a frame or another close code in between restarts the streak and its clock', async (t) => {
  const clock = shiftedClock(t);
  const { closeWith, removed } = await unpaired();
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  FakeWS.last.deliver({ type: 'pc_offline', last_seen: null });
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), false, 'the relay accepted the token in between');
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  await closeWith(1006);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), false, 'a network close in between');
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), true);
});

test('tokens pending (4010) never removes the phone and restarts the 4009 streak', async (t) => {
  assert.equal(CLOSE_TOKENS_PENDING, 4010);
  const clock = shiftedClock(t);
  const { link, statuses, closeWith, removed } = await unpaired();
  for (let i = 0; i < 10; i++) {
    await closeWith(CLOSE_TOKENS_PENDING);
    clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  }
  assert.equal(removed(), false);
  assert.equal(link.stopped, false);
  assert.equal(statuses.at(-1)[0], 'connecting');

  await closeWith(CLOSE_UNKNOWN_TOKEN);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  await closeWith(CLOSE_TOKENS_PENDING);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), false, 'only 4009s after the PC list is in place count');
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  clock.advance(UNKNOWN_TOKEN_GRACE_MS);
  await closeWith(CLOSE_UNKNOWN_TOKEN);
  assert.equal(removed(), true);
});

test('tokens pending backs off like any retry', async () => {
  const { link } = await unpaired();
  for (let i = 1; i <= 3; i++) {
    const ws = FakeWS.last;
    ws.closed = true;
    ws.onclose({ code: CLOSE_TOKENS_PENDING });
    assert.equal(link.attempt, i);
    clearTimeout(link.retryTimer);
    link.connect();
    await tick();
  }
});

test('unknown token: a recreated room whose tokens arrive after three closes keeps the phone', async () => {
  // The PC's register_tokens lands a few seconds after the room is recreated.
  const { link, statuses, closeWith, removed, kStatic } = await unpaired();
  for (let i = 0; i < UNKNOWN_TOKEN_FINAL; i++) await closeWith(CLOSE_UNKNOWN_TOKEN);
  const ws = FakeWS.last;
  await until(() => ws.sent.length === 1);
  const { ack } = N.pcHandleHello(JSON.parse(ws.sent[0]), {
    kStatic, knownDeviceId: 'd', nowSeconds: Math.floor(Date.now() / 1000),
  });
  ws.deliver(ack);
  await until(() => link.ready);
  assert.equal(removed(), false);
  assert.equal(link.stopped, false);
  assert.equal(link.unknownTokenCloses, 0);
  assert.equal(statuses.at(-1)[0], 'ready');
});

test('a hello queued behind a closed socket is not sent on the next one', async () => {
  // Each socket queues its hello on the inbox when it opens; a quick reconnect
  // used to let an older socket's hello go out on the new one, and that second
  // hello reset a session already acked (relay CI, 1 Oct 2026).
  const { link, closeWith } = await unpaired();
  await until(() => FakeWS.last.sent.length === 1);
  // Hold the inbox, as a slow frame would, while the socket is replaced.
  let release;
  link.inbox = new Promise((r) => { release = r; });
  for (let i = 0; i < 3; i++) await closeWith(1006);
  const ws = FakeWS.last;
  release();
  await until(() => ws.sent.length >= 1);
  await new Promise((r) => setTimeout(r, 200));
  assert.equal(ws.sent.length, 1);
});

test('unknown token: a refused socket that opened does not reset the backoff', async () => {
  const { link } = await unpaired();
  for (let i = 1; i <= 3; i++) {
    const ws = FakeWS.last;
    ws.closed = true;
    ws.onclose({ code: CLOSE_UNKNOWN_TOKEN });
    assert.equal(link.attempt, i, 'the retries back off');
    // Reconnect now instead of after the delay; the new socket opens.
    clearTimeout(link.retryTimer);
    link.connect();
    await tick();
  }
  FakeWS.last.deliver({ type: 'pc_offline', last_seen: null });
  assert.equal(link.attempt, 0, 'a frame resets it');
});

test('token dropped and room reset are final at once; room expired is not', async () => {
  for (const code of [4001, 4006]) {
    const { link, closeWith, removed } = await unpaired();
    await closeWith(code);
    assert.equal(removed(), true, String(code));
    assert.equal(link.stopped, true);
  }
  const { link, statuses, closeWith, removed } = await unpaired();
  for (let i = 0; i < 5; i++) await closeWith(4007);
  assert.equal(removed(), false, 'room_expired: the PC may come back and register the token again');
  assert.equal(link.stopped, false);
  assert.equal(statuses.at(-1)[0], 'connecting');
});

test('a hello that gets only pongs is closed after 15 s and the next attempt follows the backoff', async () => {
  const pc = N.keyPair();
  const phone = await C.generateKeyPair();
  const link = new Link({
    origin: 'wss://relay.test',
    device: { pairId: 'p', pcPub: new Uint8Array(pc.pub), deviceId: 'd', token: 't', privateKey: phone.privateKey },
    onStatus: () => {},
    onPush: () => {},
    WS: FakeWS,
    timeouts: { helloAck: 80 },
  });
  links.push(link);
  assert.equal(new Link({ origin: 'wss://x', device: {}, onStatus: () => {}, onPush: () => {}, WS: FakeWS }).helloAckMs, 15_000);
  await link.start();
  const first = FakeWS.last;
  await until(() => first.sent.length === 1);
  first.deliver({ type: 'pong' });
  await until(() => first.closed, 1000);
  assert.equal(link.ws, null);
  assert.equal(link.attempt, 1, 'the retry went through the backoff path');
  await until(() => FakeWS.last !== first, 3000);
  assert.equal(FakeWS.last.closed, false);
});

test('a hello_ack in time keeps the socket', async () => {
  const { link, ws } = await connected({ timeouts: { helloAck: 80 } });
  await new Promise((r) => setTimeout(r, 250));
  assert.equal(ws.closed, false);
  assert.equal(link.ready, true);
  assert.equal(FakeWS.last, ws);
});

test('hello_reject passes its reason on', async () => {
  const { statuses } = await unpaired();
  FakeWS.last.deliver({ type: 'hello_reject', reason: 'unknown_device' });
  FakeWS.last.deliver({ type: 'hello_reject', reason: 'clock' });
  await until(() => statuses.filter(([s]) => s === 'hello_rejected').length === 2);
  assert.deepEqual(statuses.filter(([s]) => s === 'hello_rejected').map(([, info]) => info.reason), ['unknown_device', 'clock']);
});

// ---------------------------------------------------------------- CI wiring

test('CI runs relay tests after installing the frontend dependencies', () => {
  const workflow = readFileSync(new URL('../../.github/workflows/test.yml', import.meta.url), 'utf8').replaceAll('\r\n', '\n');
  const frontend = workflow.split('\n  frontend:\n')[1]?.split('\n  powershell:\n')[0];
  assert.ok(frontend, 'frontend job is missing');
  assert.match(frontend, /run: npm ci --ignore-scripts[\s\S]*?- name: Relay tests\r?\n        working-directory: relay\r?\n        env:\r?\n          RELAY_IT: '0'\r?\n(?:        #.*\n)*        run: node --test test\/\*\.test\.mjs\n/);
  // CI is on Node 20, whose --test does not expand a quoted glob ("Could not
  // find .../test/*.test.mjs", 1 Oct 2026); the shell has to.
  assert.doesNotMatch(frontend, /node --test ["']/);
});
