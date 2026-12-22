// Relay connections for the phone: one-shot pairing socket and the long-lived
// session link. No DOM access, so tests can drive it from node.

import * as C from './crypto.js';

export const PROTOCOL = 'gamachine.v1';
export const CLOSE_TOKEN_DROPPED = 4001;
export const CLOSE_PAIR_DONE = 4002;
export const CLOSE_ROOM_RESET = 4006;
export const CLOSE_NO_ROOM = 4008;
export const CLOSE_UNKNOWN_TOKEN = 4009;
// A recreated room refuses every token until the PC registers them again, so
// one 4009 is not proof of removal. Removal is final after this many in a row
// with no frame between, spread over at least UNKNOWN_TOKEN_GRACE_MS: the PC's
// register_tokens can land seconds after the room is recreated, while the
// first retries come about a second apart.
export const UNKNOWN_TOKEN_FINAL = 3;
export const UNKNOWN_TOKEN_GRACE_MS = 30_000;
// The connected PC has not replaced its token list yet, so the token may still
// be valid. Never final; like any other code it restarts the 4009 streak, so a
// streak never spans a PC that had not sent its list yet.
export const CLOSE_TOKENS_PENDING = 4010;
const PAIR_TIMEOUT_MS = 330_000; // pair_secret lives 5 min on the PC
const REQUEST_TIMEOUT_MS = 20_000;
// The bridge cuts replies over ~700 KB of plaintext into parts (docs/remote-control.md,
// "Bridge implementation notes"). Its largest reply (50 messages of up to 100k
// characters plus a 1 MiB event ring) needs ~25 parts; these bounds leave room.
export const MAX_REPLY_PARTS = 64;
export const MAX_REPLY_CHARS = 32 * 1024 * 1024; // sum of the sealed `d` strings
const PART_GAP_MS = 20_000; // an incomplete set fails when no part arrives for this long
// relay/worker/room.js LIMITS.phoneFrameMax: the relay closes a socket that sends more.
export const PHONE_FRAME_MAX = 64 * 1024;
const PING_EVERY_MS = 25_000;
// A hello that gets no hello_ack by then means the Room is not answering.
const HELLO_ACK_TIMEOUT_MS = 15_000;
const BACKOFF_MS = [1000, 2000, 5000, 10_000, 30_000];

export function wsOrigin(loc) {
  return (loc.protocol === 'https:' ? 'wss://' : 'ws://') + loc.host;
}

// Resolves {deviceId, token, vapidPub, privateKey, publicRaw}; rejects with
// Error(code) where code is no_room | pc_offline | rejected | refused | timeout | bad_reply | <PC reason>.
export async function pair({ origin, parsed, deviceName, client, onSas, WS = globalThis.WebSocket }) {
  const phone = await C.generateKeyPair();
  const kStatic = await C.staticSecret(phone.privateKey, parsed.pcPub);
  onSas(await C.computeSas(kStatic, parsed.pairSecret));
  const request = await C.buildPairRequest({ phonePubRaw: phone.publicRaw, deviceName, pairSecret: parsed.pairSecret, client });
  const kPair = await C.derivePairKey(kStatic, parsed.pairSecret);

  return new Promise((resolve, reject) => {
    let settled = false;
    let opened = false;
    let replied = false;
    const ws = new WS(`${origin}/ws/pair/${parsed.pairId}`, [PROTOCOL]);
    const timer = setTimeout(() => finish(new Error('timeout')), PAIR_TIMEOUT_MS);
    function finish(err, value) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { ws.close(); } catch {}
      if (err) reject(err);
      else resolve(value);
    }
    ws.onopen = () => {
      opened = true;
      ws.send(JSON.stringify(request));
    };
    ws.onmessage = async (ev) => {
      if (replied) return;
      let m;
      try { m = JSON.parse(ev.data); } catch { return; }
      if (m.type === 'no_room') return finish(new Error('no_room'));
      if (m.type === 'pc_offline') return finish(new Error('pc_offline'));
      if (m.type === 'pair_reject') return finish(new Error(typeof m.reason === 'string' ? m.reason : 'rejected'));
      if (m.type !== 'pair_ok') return;
      // The relay closes the socket (pair_done) right behind the PC's reply,
      // so the close arrives while pair_ok is still being decrypted: from here
      // the reply decides the outcome, not the close.
      replied = true;
      try {
        const payload = await C.openPairOk(kPair, m);
        finish(null, {
          deviceId: payload.device_id,
          token: payload.token,
          vapidPub: typeof payload.vapid_pub === 'string' ? payload.vapid_pub : null,
          privateKey: phone.privateKey,
          publicRaw: phone.publicRaw,
        });
      } catch {
        finish(new Error('bad_reply'));
      }
    };
    ws.onclose = (ev) => {
      if (replied) return;
      // pair_done with no reply handled: the PC answered with nothing readable.
      const code = ev.code === CLOSE_NO_ROOM ? 'no_room' : ev.code === CLOSE_PAIR_DONE ? 'bad_reply' : opened ? 'rejected' : 'refused';
      finish(new Error(code));
    };
  });
}

function isObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

// Joins the parts of one split reply: every list in `result` is concatenated
// in part order, other fields come from the first part that has them.
export function mergeParts(frames) {
  const failed = frames.find((f) => f.ok === false || !isObject(f.result));
  const { part, parts, ...head } = failed || frames[0];
  if (failed) return head;
  const result = {};
  for (const f of frames) {
    for (const [k, v] of Object.entries(f.result)) {
      if (Array.isArray(v)) result[k] = Array.isArray(result[k]) ? result[k].concat(v) : v.slice();
      else if (!(k in result)) result[k] = v;
    }
  }
  return { ...head, result };
}

// Collects the parts of one reply id. add() answers {} (need more),
// {done: reply} or {error: 'bad_reply' | 'too_large'}.
export class ReplyParts {
  constructor({ maxParts = MAX_REPLY_PARTS, maxChars = MAX_REPLY_CHARS } = {}) {
    this.maxParts = maxParts;
    this.maxChars = maxChars;
    this.got = new Map();
    this.total = null;
    this.chars = 0;
  }

  add(obj, size = 0) {
    const { part, parts } = obj;
    if (!Number.isSafeInteger(part) || !Number.isSafeInteger(parts) || part < 1 || part > parts) return { error: 'bad_reply' };
    if (parts > this.maxParts) return { error: 'too_large' };
    if (this.total === null) this.total = parts;
    else if (parts !== this.total) return { error: 'bad_reply' };
    if (this.got.has(part)) return { error: 'bad_reply' };
    this.chars += size;
    if (this.chars > this.maxChars) return { error: 'too_large' };
    this.got.set(part, obj);
    if (this.got.size < this.total) return {};
    return { done: mergeParts([...this.got.keys()].sort((a, b) => a - b).map((k) => this.got.get(k))) };
  }
}

// Status values passed to onStatus: connecting | ready | pc_offline {lastSeen}
// | removed | hello_rejected {reason}.
export class Link {
  constructor({ origin, device, onStatus, onPush, WS = globalThis.WebSocket, timeouts = {} }) {
    this.origin = origin;
    this.requestTimeoutMs = timeouts.request ?? REQUEST_TIMEOUT_MS;
    this.unknownTokenGraceMs = timeouts.unknownTokenGrace ?? UNKNOWN_TOKEN_GRACE_MS;
    this.partGapMs = timeouts.partGap ?? PART_GAP_MS;
    this.helloAckMs = timeouts.helloAck ?? HELLO_ACK_TIMEOUT_MS;
    this.device = device;
    this.onStatus = onStatus;
    this.onPush = onPush;
    this.WS = WS;
    this.ws = null;
    this.channel = null;
    this.eph = null;
    this.kStatic = null;
    this.stopped = true;
    this.attempt = 0;
    this.unknownTokenCloses = 0;
    this.unknownTokenSince = 0;
    this.seq = 0;
    this.pending = new Map();
    this.inbox = Promise.resolve();
    this.pingTimer = null;
    this.retryTimer = null;
    this.helloTimer = null;
    this.lastPong = 0;
  }

  async start() {
    this.kStatic = await C.staticSecret(this.device.privateKey, this.device.pcPub);
    this.stopped = false;
    this.connect();
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.retryTimer);
    clearTimeout(this.helloTimer);
    if (this.ws) try { this.ws.close(); } catch {}
  }

  get ready() {
    return this.channel !== null;
  }

  connect() {
    if (this.stopped || this.ws) return;
    this.onStatus('connecting');
    const ws = new this.WS(`${this.origin}/ws/phone/${this.device.pairId}`, [PROTOCOL, 'tok.' + this.device.token]);
    this.ws = ws;
    ws.onopen = () => {
      this.lastPong = Date.now();
      this.pingTimer = setInterval(() => this.ping(), PING_EVERY_MS);
      // Bound to this socket: queued behind an older socket's hello, it must not
      // send a second hello on whichever socket is current by then.
      this.inbox = this.inbox.then(() => this.sendHello(ws));
    };
    ws.onmessage = (ev) => {
      // The relay sends nothing on a socket it refuses, so any frame means the
      // token was accepted. The backoff resets here, not on open: a refused
      // socket opens too, and its retries must still back off.
      this.unknownTokenCloses = 0;
      this.attempt = 0;
      let m;
      try { m = JSON.parse(ev.data); } catch { return; }
      // In order: a frame right after hello_ack must see the new channel.
      this.inbox = this.inbox.then(() => this.handle(m)).catch(() => {});
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.dropSession();
      clearInterval(this.pingTimer);
      if (ev.code === CLOSE_UNKNOWN_TOKEN) {
        if (this.unknownTokenCloses === 0) this.unknownTokenSince = Date.now();
        this.unknownTokenCloses += 1;
      } else {
        this.unknownTokenCloses = 0;
      }
      const unknownTokenFinal = this.unknownTokenCloses >= UNKNOWN_TOKEN_FINAL
        && Date.now() - this.unknownTokenSince >= this.unknownTokenGraceMs;
      if (ev.code === CLOSE_TOKEN_DROPPED || ev.code === CLOSE_ROOM_RESET || unknownTokenFinal) {
        this.stopped = true;
        this.onStatus('removed');
        return;
      }
      if (this.stopped) return;
      const delay = BACKOFF_MS[Math.min(this.attempt, BACKOFF_MS.length - 1)];
      this.attempt += 1;
      this.onStatus('connecting');
      this.retryTimer = setTimeout(() => this.connect(), delay);
    };
  }

  // Called when the page becomes visible again: iOS can leave a dead socket
  // behind after backgrounding, so probe it and reconnect if it stays silent.
  wake() {
    if (this.stopped) return;
    if (!this.ws) {
      clearTimeout(this.retryTimer);
      this.attempt = 0;
      this.connect();
      return;
    }
    const sentAt = Date.now();
    this.ping();
    setTimeout(() => {
      if (this.ws && this.lastPong < sentAt) try { this.ws.close(); } catch {}
    }, 5000);
  }

  ping() {
    try { this.ws?.send('{"type":"ping"}'); } catch {}
  }

  dropSession() {
    clearTimeout(this.helloTimer);
    this.channel = null;
    this.eph = null;
    for (const p of this.pending.values()) p.reject(new Error('disconnected'));
    this.pending.clear();
  }

  async sendHello(ws = this.ws) {
    if (!ws || this.ws !== ws) return;
    this.dropSession();
    const eph = await C.generateKeyPair();
    this.eph = eph;
    const hello = await C.buildHello({
      kStatic: this.kStatic,
      deviceId: this.device.deviceId,
      ephPubRaw: eph.publicRaw,
      t: Math.floor(Date.now() / 1000),
    });
    if (this.ws !== ws) return;
    ws.send(JSON.stringify(hello));
    // Pongs come from the relay's edge, so a Room that no longer answers leaves
    // the socket looking healthy; closing it goes through the normal backoff.
    this.helloTimer = setTimeout(() => {
      if (this.ws === ws) try { ws.close(); } catch {}
    }, this.helloAckMs);
  }

  async handle(m) {
    if (m.type === 'pong') {
      this.lastPong = Date.now();
      return;
    }
    if (m.type === 'pc_offline') {
      this.dropSession();
      this.onStatus('pc_offline', { lastSeen: m.last_seen ?? null });
      return;
    }
    if (m.type === 'pc_online') {
      // The PC lost every session when it disconnected; start a fresh one.
      await this.sendHello();
      return;
    }
    if (m.type === 'hello_reject') {
      this.dropSession();
      this.onStatus('hello_rejected', { reason: m.reason ?? 'unknown' });
      return;
    }
    if (m.type === 'hello_ack') {
      const eph = this.eph;
      const ws = this.ws;
      if (!eph || !ws) return;
      let ephPc;
      try {
        ephPc = await C.verifyHelloAck({ kStatic: this.kStatic, ephPhonePubRaw: eph.publicRaw, msg: m });
      } catch {
        return; // forged or stale; the real ack may still come
      }
      const keys = await C.deriveSessionKeys(await C.ecdh(eph.privateKey, ephPc), this.kStatic);
      const channel = await C.Channel.forPhone(keys);
      // A close during the awaits dropped this session; it must not come back as ready.
      if (this.ws !== ws || this.eph !== eph) return;
      this.channel = channel;
      this.eph = null;
      clearTimeout(this.helloTimer);
      this.onStatus('ready');
      return;
    }
    if (typeof m.c === 'number' && typeof m.d === 'string' && this.channel) {
      const obj = await this.channel.open(m);
      if (!isObject(obj)) return;
      // Replies carry `ok`, pushes never do. A reply nobody waits for (timed
      // out, or a part of an abandoned set) is dropped, not taken for a push.
      if ('ok' in obj) this.onReply(obj, m.d.length);
      else this.onPush(obj);
    }
  }

  onReply(obj, size) {
    const p = this.pending.get(obj.id);
    if (!p) return;
    if (obj.part === undefined && obj.parts === undefined) return p.resolve(obj);
    p.parts ??= new ReplyParts();
    const r = p.parts.add(obj, size);
    if (r.error) return p.reject(new Error(r.error));
    if (r.done) return p.resolve(r.done);
    p.arm(this.partGapMs);
  }

  // Resolves with the PC's reply object ({id, ok, result} or {id, ok:false, error}).
  async request(type, params = {}, opts = {}) {
    const channel = this.channel;
    const ws = this.ws;
    if (!channel || !ws) throw new Error('not_ready');
    const id = ++this.seq;
    const rawTimeout = opts?.timeoutMs;
    const timeoutMs = typeof rawTimeout === 'number' && Number.isFinite(rawTimeout) && rawTimeout > 0
      ? Math.min(rawTimeout, 185_000)
      : this.requestTimeoutMs;
    const reply = new Promise((resolve, reject) => {
      let timer = null;
      const entry = {
        parts: null,
        arm: (ms) => {
          clearTimeout(timer);
          timer = setTimeout(() => entry.reject(new Error('timeout')), ms);
        },
        resolve: (v) => { clearTimeout(timer); this.pending.delete(id); resolve(v); },
        reject: (e) => { clearTimeout(timer); this.pending.delete(id); reject(e); },
      };
      entry.arm(timeoutMs);
      this.pending.set(id, entry);
    });
    // Sealing is async; chaining keeps frames on the wire in counter order,
    // otherwise the PC would drop an earlier counter that arrives late.
    this.outbox = (this.outbox ?? Promise.resolve()).then(async () => {
      const frame = await channel.seal({ ...params, id, type });
      if (this.channel !== channel || this.ws !== ws) throw new Error('disconnected');
      // The frame is ASCII (a number and base64url), so length is its byte count.
      // Unsent, its counter is skipped, which the PC accepts (only greater counters count).
      const text = JSON.stringify(frame);
      if (text.length > PHONE_FRAME_MAX) throw new Error('too_large');
      ws.send(text);
    }).catch((err) => {
      this.pending.get(id)?.reject(err);
    });
    return reply;
  }
}
