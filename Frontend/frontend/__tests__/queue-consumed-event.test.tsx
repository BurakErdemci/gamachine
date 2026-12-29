import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import axios from 'axios'
import { useChat } from '../renderer/hooks/home/useChat'
vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
vi.mock('../renderer/hooks/home/useVoiceInput', () => ({
  useVoiceInput: () => ({ state: 'idle', start: vi.fn(), stop: vi.fn(), cancel: vi.fn(), clearError: vi.fn() }),
  formatElapsed: () => '',
}))

function channel() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({ start(c) { controller = c } })
  return {
    response: { ok: true, body },
    push: (data: object) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(data)}\n\n`)),
    close: () => controller.close(),
  }
}
type Submission = { id: number; client_id: string; message: string; text: string; state: string }
type Channel = ReturnType<typeof channel>
const owner = { id: 1, sessionToken: 'owner' } as any
const turns: (Channel & Submission)[] = []
const wakes: Channel[] = []
const submissions: Submission[] = []
let rows: object[], ring: object[], waiting: Submission[]
let reply: (row: Submission) => Promise<Submission>
const changed = () => wakes.at(-1)!.push({ type: 'queue_changed', conversation_id: 1 })
const injected = (...items: Submission[]) => ({
  type: 'user_injected', row_ids: items.map(i => i.id), client_ids: items.map(i => i.client_id),
  text: items.map(i => i.message).join('\n'),
})

beforeEach(() => {
  submissions.length = turns.length = wakes.length = 0
  waiting = []; rows = []; ring = []
  reply = async item => item
  vi.mocked(axios.get).mockImplementation(async (url: string) => {
    if (url.endsWith('/queue')) return { data: { items: waiting } }
    if (url.includes('/turn-events')) return { data: { events: ring, epoch: 'one', last_seq: ring.length } }
    if (url.includes('/messages')) return { data: rows }
    if (url.includes('/context-usage')) return { data: { percent: 2, message_count: rows.length } }
    return { data: [] }
  })
  vi.mocked(axios.post).mockResolvedValue({ data: { status: 'success', summary: 'short' } })
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: any) => {
    if (url.includes('/wake-stream-all')) {
      const wake = channel()
      wakes.push(wake)
      return wake.response
    }
    if (url.endsWith('/chat-stream')) {
      const turn = { ...channel(), ...JSON.parse(init.body) }
      turns.push(turn)
      return turn.response
    }
    if (url.endsWith('/queue')) {
      const request = JSON.parse(init.body)
      const item = { ...request, text: request.message, state: 'waiting', id: submissions.length + 1 }
      submissions.push(item)
      waiting.push(item)
      return { ok: true, json: () => reply(item) }
    }
    return { ok: true, json: async () => ({}) }
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers() })

async function flush() {
  await act(async () => { for (let n = 0; n < 24; n++) await Promise.resolve() })
}
async function open(start = true, model = 'claude-opus-5', provider = 'subscription') {
  const hook = renderHook((name: string) => useChat('http://localhost', owner,
    { provider_type: provider, model_name: name } as any, '', vi.fn(), vi.fn(), (n: string) => n),
    { initialProps: model })
  await act(async () => { await hook.result.current.selectConversation({ id: 1 } as any) })
  const send = async (text: string) => {
    act(() => { void hook.result.current.sendMessage(text, '', 'en', 'auto', 'high', vi.fn(), vi.fn()) })
    await flush()
  }
  if (start) await send('original')
  return { ...hook, send, chat: () => hook.result.current }
}
async function finish(turn = turns[0]) {
  turn.push({ type: 'done', stop_reason: 'complete' })
  turn.close()
  await flush()
}

it('ignores tools, old responses, uncorrelated echoes and frames for another chat', async () => {
  const { chat, send } = await open()
  await send('note')
  const event = injected(submissions[0])
  for (const frame of [
    { type: 'text', content: 'still writing' }, { type: 'tool_result', tool: 'Read' },
    { type: 'thinking', text: '...' }, { type: 'user_injected', text: 'note' },
    { ...event, conversation_id: 2 }, { type: 'response', content: 'old answer' },
  ]) turns[0].push(frame)
  await flush()
  expect(chat().queue).toMatchObject([{ text: 'note', state: 'waiting' }])
  turns[0].push(event)
  turns[0].push({ type: 'text', content: 'next' })
  await flush()
  expect(chat().messages.map(m => m.content)).toEqual(['original', 'old answer', 'note', 'next'])
  expect(chat().queue).toEqual([])
})

it('keeps a faster wake update from moving a tool into the wrong answer', async () => {
  const { chat, send } = await open()
  await send('question')
  waiting = []
  changed()
  await flush()
  turns[0].push({ type: 'tool_call', tool: 'Read', summary: 'file' })
  turns[0].push(injected(submissions[0]))
  turns[0].push({ type: 'text', content: 'answer' })
  await flush()
  expect(chat().messages[1].tool_calls?.[0].tool).toBe('Read')
  expect(chat().messages.slice(-2).map(m => m.content)).toEqual(['question', 'answer'])
  expect(chat().messages.at(-1)?.tool_calls).toEqual([])
})

it('splits a batch once, in row order, and leaves unrelated rows dim', async () => {
  const { chat, send } = await open()
  await send('one')
  await send('/compact')
  await send('three')
  turns[0].push(injected(submissions[0], submissions[2]))
  await flush()
  expect(chat().messages.map(m => m.content)).toEqual(['original', 'one', 'three', ''])
  expect(chat().queue.map(i => i.id)).toEqual([2])
})

it.each(['consume', 'stop', 'lost reply'])('reconciles a POST racing a list update and %s without resubmitting', async action => {
  const { chat, send } = await open()
  let resolve!: (value: Submission) => void
  let reject!: (reason: Error) => void
  reply = () => new Promise((done, fail) => { resolve = done; reject = fail })
  await send('note')
  changed()
  await flush()
  expect(chat().queue).toHaveLength(1)
  expect(chat().queue[0].state).toBe('waiting')
  if (action === 'consume') turns[0].push(injected(submissions[0]))
  if (action === 'stop') await act(async () => chat().stopMessage())
  await flush()
  if (action === 'lost reply') reject(new Error('offline'))
  else resolve(submissions[0])
  await flush()
  expect(chat().queue.map(i => i.text)).toEqual(action === 'consume' ? [] : ['note'])
  if (action === 'consume') expect(chat().messages.map(m => m.content)).toEqual(['original', 'note', ''])
  expect(submissions).toHaveLength(1)
  expect(turns).toHaveLength(1)
})

it.each(['api', 'subscription'])('does not drain a %s turn on completion, compaction or a model change', async provider => {
  const { chat, send, rerender } = await open(true, 'model', provider)
  await send('same')
  await send('same')
  await finish()
  rerender('another')
  await act(async () => chat().compactConversation())
  expect(chat().queue.map(i => i.id)).toEqual([1, 2])
  waiting = [submissions[1]]
  changed()
  await flush()
  expect(chat().queue.map(i => i.id)).toEqual([2])
  expect(turns).toHaveLength(1)
  expect(submissions).toHaveLength(2)
})
