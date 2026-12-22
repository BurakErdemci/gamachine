import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { runInNewContext } from 'node:vm';

const origin = 'https://relay.test';
const listeners = new Map();
const self = {
  location: { origin },
  registration: {
    showNotification: (_title, options) => Promise.resolve(options.data.url),
  },
  addEventListener: (type, handler) => listeners.set(type, handler),
};
runInNewContext(readFileSync(new URL('../public/sw.js', import.meta.url), 'utf8'), { self, URL });

test('notification URLs normalize allowed paths and preserve only their hash', async () => {
  const cases = [
    ['/p#chat=12', '/app/#chat=12'],
    ['/p/?old=1#chat=12', '/app/#chat=12'],
    ['/app#chat=3', '/app/#chat=3'],
    [origin + '/app/#chat=4', '/app/#chat=4'],
    ['/p', '/app/'],
    ['/app/', '/app/'],
    ['https://other.test/p#chat=12', '/app/'],
    ['//other.test/app/#chat=12', '/app/'],
    ['/app/other#chat=12', '/app/'],
    ['http://[oops', '/app/'],
    [undefined, '/app/'],
  ];
  for (const [url, expected] of cases) {
    let task;
    listeners.get('push')({
      data: { json: () => ({ url }) },
      waitUntil: (promise) => { task = promise; },
    });
    assert.equal(await task, expected, String(url));
  }
});
