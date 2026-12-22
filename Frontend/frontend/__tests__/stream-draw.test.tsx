/** Streamed text is drawn in steps, never lost or reordered, and any other event draws at once. */
import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

vi.mock('axios', () => {
  const get = vi.fn(async () => ({ data: [] }));
  const post = vi.fn(async () => ({ data: { id: 1 } }));
  const http = { get, post, delete: vi.fn(), put: vi.fn() };
  return { default: http, ...http };
});

import { useChat } from '../renderer/hooks/home/useChat';
import { streamDraw } from '../renderer/lib/streamDraw';

const enc = (ev: object) => new TextEncoder().encode(`data: ${JSON.stringify(ev)}\n\n`);
let feed: ReadableStreamDefaultController<Uint8Array>;

beforeEach(() => {
  streamDraw.everyMs = 40;
  vi.stubGlobal('fetch', vi.fn((url: string) => String(url).endsWith('/chat-stream')
    ? Promise.resolve(new Response(new ReadableStream({ start: c => { feed = c; } })))
    : new Promise(() => {})));
});
afterEach(() => { streamDraw.everyMs = 0; cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

const settle = () => act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); });

const startTurn = async () => {
  let draws = 0;
  const hook = renderHook(() => {
    draws++;
    return useChat('http://127.0.0.1:1', { id: 1, name: 'b', sessionToken: 't' } as any,
      { provider_type: 'subscription', model_name: 'claude-opus-5' } as any, null, () => {}, () => {}, n => n);
  });
  await act(async () => { await hook.result.current.selectConversation({ id: 1, title: 'a', created_at: '', updated_at: '' }); });
  await act(async () => { void hook.result.current.sendMessage('q', '', 'en', 'balanced' as any, 'auto', () => {}, () => {}); });
  await vi.waitFor(() => expect(feed).toBeTruthy());
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
  await act(async () => { vi.advanceTimersByTime(100); });
  return { hook, draws: () => draws, answer: () => hook.result.current.messages.at(-1)?.content };
};

it('draws the first piece at once and the ones right after it together', async () => {
  const { draws, answer } = await startTurn();
  await act(async () => { feed.enqueue(enc({ type: 'text', content: 'a' })); });
  await settle();
  expect(answer()).toBe('a');
  const before = draws();
  for (const content of 'bcdefg') { feed.enqueue(enc({ type: 'text', content })); await settle(); }
  expect(answer()).toBe('a');
  expect(draws()).toBe(before);
  await act(async () => { vi.advanceTimersByTime(40); });
  expect(answer()).toBe('abcdefg');
  expect(draws()).toBe(before + 1);
});

it('draws waiting pieces with the next event that is not text', async () => {
  const { hook, answer } = await startTurn();
  for (const content of 'abc') { feed.enqueue(enc({ type: 'text', content })); await settle(); }
  feed.enqueue(enc({ type: 'tool_call', tool: 'read_file', arguments: {}, tool_id: 't1' }));
  await settle();
  expect(answer()).toBe('abc');
  expect(hook.result.current.messages.at(-1)?.tool_calls).toHaveLength(1);
  feed.enqueue(enc({ type: 'text', content: 'd' }));
  feed.enqueue(enc({ type: 'done', stop_reason: 'complete' }));
  feed.close();
  await settle();
  expect(answer()).toBe('abcd');
});
