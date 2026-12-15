import { setLang } from '../public/i18n.js';
setLang('tr');

// The v1 phone page shows message text as plain text: a gamachine-file link becomes a file chip.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { messageText } from '../public/net.js';

const ID = '0a1b2c3d-1111-2222-3333-444455556666';
const FILE_LINK = `[📎 rapor.pdf](gamachine-file:${ID})`;
const FILE_WITH_CAPTION = `[📎 rapor.pdf — Q3 özeti](gamachine-file:${ID})`;
const IMAGE_MD = `![ilk ekran](gamachine-file:${ID})`;

test('a sent file link becomes a text chip without exposing the gamachine-file target', () => {
  assert.equal(messageText({ text: FILE_LINK }), '[📎 rapor.pdf]');
  assert.equal(messageText({ text: FILE_WITH_CAPTION }), '[📎 rapor.pdf — Q3 özeti]');
  assert.ok(!messageText({ text: FILE_LINK }).includes('gamachine-file:'));
});

test('a file link without a paperclip icon still gets one and empty labels fall back to dosya', () => {
  assert.equal(messageText({ text: `[arsiv.zip](gamachine-file:${ID})` }), '[📎 arsiv.zip]');
  assert.equal(messageText({ text: `[](gamachine-file:${ID})` }), '[📎 dosya]');
  assert.equal(messageText({ text: `[📎   ](gamachine-file:${ID})` }), '[📎 dosya]');
});

test('images stay image chips and normal links stay unchanged', () => {
  const combined = `bak: ${IMAGE_MD} ve ${FILE_LINK} ayrıca [docs](https://example.com)`;
  assert.equal(
    messageText({ text: combined }),
    'bak: [🖼 ilk ekran] ve [📎 rapor.pdf] ayrıca [docs](https://example.com)',
  );
});

test('a shortened message keeps its file chip', () => {
  assert.ok(messageText({ text: FILE_LINK, truncated: true }).includes('[📎 rapor.pdf]'));
});
