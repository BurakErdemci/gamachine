import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import * as N from './nodeimpl.mjs';
import * as C from '../public/crypto.js';
import { Link } from '../public/net.js';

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

async function until(fn, ms = 2000) {
  const end = Date.now() + ms;
  while (!fn()) {
    if (Date.now() > end) throw new Error('condition not met');
    await new Promise((r) => setTimeout(r, 5));
  }
}

const links = [];
afterEach(() => {
  for (const l of links.splice(0)) l.stop();
});

async function connectedLink(timeouts) {
  const pc = N.keyPair();
  const phone = await C.generateKeyPair();
  const kStatic = N.ecdh(pc.d, Buffer.from(phone.publicRaw));
  const deviceId = N.enc(crypto.getRandomValues(new Uint8Array(16)));
  const link = new Link({
    origin: 'wss://relay.test',
    device: { pairId: 'p', pcPub: new Uint8Array(pc.pub), deviceId, token: 't', privateKey: phone.privateKey },
    onStatus: () => {},
    onPush: () => {},
    WS: FakeWS,
    timeouts,
  });
  links.push(link);
  await link.start();
  const ws = FakeWS.last;
  await until(() => ws.sent.length === 1);
  const { ack } = N.pcHandleHello(JSON.parse(ws.sent[0]), {
    kStatic, knownDeviceId: deviceId, nowSeconds: Math.floor(Date.now() / 1000),
  });
  ws.deliver(ack);
  await until(() => link.ready);
  return link;
}

test('request with opts.timeoutMs rejects with timeout after ~50ms despite 10_000ms default', { timeout: 1500 }, async () => {
  const link = await connectedLink({ request: 10_000 });
  const t0 = Date.now();
  await assert.rejects(() => link.request('ui_http', {}, { timeoutMs: 50 }), { message: 'timeout' });
  const elapsed = Date.now() - t0;
  assert.ok(elapsed >= 30 && elapsed < 1000, `expected ~50ms timeout, got ${elapsed}ms`);
});

test('request without opts uses timeouts.request', { timeout: 1500 }, async () => {
  const link = await connectedLink({ request: 60 });
  const t0 = Date.now();
  await assert.rejects(() => link.request('ui_http', {}), { message: 'timeout' });
  const elapsed = Date.now() - t0;
  assert.ok(elapsed >= 40 && elapsed < 1000, `expected ~60ms default timeout, got ${elapsed}ms`);
});

test('request with opts.timeoutMs above 185_000 is capped at 185_000', { timeout: 1500 }, async (t) => {
  const link = await connectedLink({ request: 10_000 });
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let settled = false;
  const pending = link.request('ui_http', {}, { timeoutMs: 500_000 }).finally(() => {
    settled = true;
  });
  t.mock.timers.tick(184_999);
  await Promise.resolve();
  assert.equal(settled, false);
  t.mock.timers.tick(1);
  await assert.rejects(() => pending, { message: 'timeout' });
});
