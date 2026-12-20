import React from 'react'
import { act, cleanup, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import axios from 'axios'
import { useChat } from '../renderer/hooks/home/useChat'
import { QueuedMessages } from '../renderer/components/home/QueuedMessages'
import { MessageQueue } from '../renderer/components/ui/message-queue'
import { cevir } from '../renderer/lib/i18n'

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
type Submission = { queue_id: string; client_id: string; message: string }
type Channel = ReturnType<typeof channel>
const owner = { id: 1, sessionToken: 'owner' } as any
const turns: (Channel & Submission)[] = []
const wakes: Channel[] = []
const submissions: Submission[] = []
let history: object[], rows: object[], ring: object[]
let pending: string[] | undefined
let inject: () => Promise<{ status: string }>
const consumed = ({ queue_id, client_id }: Submission) =>
  ({ type: 'queued_consumed', conversation_id: 1, queue_id, client_id })
const returned = (item: Submission) => ({ ...consumed(item), type: 'queued_returned' })

beforeEach(() => {
  submissions.length = turns.length = wakes.length = 0
  history = []; rows = []; ring = []
  pending = undefined
  inject = async () => ({ status: 'injected' })
  vi.mocked(axios.get).mockImplementation(async (url: string) => {
    if (url.includes('queue_only=true')) return { data: { queue_events: history,
      queue_pending: pending ?? submissions.map(item => item.client_id) } }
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
    if (url.includes('/chat-inject/')) {
      submissions.push(JSON.parse(init.body))
      return { ok: true, json: inject }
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
  // A normal idle provider holds no attempts beyond its turn unless the
  // scenario explicitly models a background session.
  pending ??= []
  turn.push({ type: 'done', stop_reason: 'complete' })
  turn.close()
  await flush()
}

it('ignores old output, tool steps, display echoes and final answers until the exact receipt', async () => {
  const { chat, send } = await open()
  await send('note')
  const id = consumed(submissions[0])
  for (const frame of [
    { type: 'text', content: 'still writing' }, { type: 'tool_result', tool: 'Read' },
    { type: 'thinking', text: '...' }, { type: 'user_injected', client_id: id.client_id, text: 'note' },
    { ...id, conversation_id: 2 }, { ...id, queue_id: 'different' }, { ...id, client_id: 'different' },
    { type: 'response', content: 'old answer' },
  ]) turns[0].push(frame)
  await flush()
  expect(chat().queue[0].state).toBe('sent')
  expect(chat().messages.map(m => m.content)).not.toContain('note')
  turns[0].push(id)
  turns[0].push(id)
  turns[0].push({ type: 'text', content: 'next' })
  await flush()
  expect(chat().queue).toEqual([])
  expect(chat().messages.map(m => m.content)).toEqual(['original', 'old answer', 'note', 'next'])
})

it('keeps the tag in both views past turn end across a provider switch while delivery is pending', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  const { chat, send, rerender } = await open()
  let confirm!: (body: { status: string }) => void
  inject = () => new Promise(resolve => { confirm = resolve })
  await send('old note')
  pending = [submissions[0].client_id]
  await finish()
  act(() => vi.advanceTimersByTime(119000))
  rerender('agy-gemini-3-pro')
  await send('other question')
  confirm({ status: 'injected' })
  turns[1].push({ type: 'text', content: 'new answer' })
  await flush()
  const [q] = chat().queue
  expect(q).toMatchObject({ state: 'sent', turnEnded: true })
  render(<QueuedMessages items={[{ source: 'local', id: q.id, key: 'one', text: q.text,
    sent: q.state === 'sent', turnEnded: q.turnEnded }]} onRemove={vi.fn()} />)
  render(<MessageQueue items={[q]} paused={false} onDelete={vi.fn()} onEdit={vi.fn()}
    onResume={vi.fn()} onSendNow={vi.fn()} onEditTake={vi.fn()} />)
  expect(screen.getAllByText(cevir('queue.sent'), { exact: false })).toHaveLength(2)
  wakes[0].push(returned(submissions[0]))
  await flush()
  expect(chat().queue[0].state).toBeUndefined()
  expect(chat().messages.map(m => m.content)).not.toContain('old note')
})

it('a backend restart loses the ledger and restores the submitted draft on reconnect without resending', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const { chat, send } = await open()
  await send('recover')
  expect(submissions[0].queue_id).toBeTruthy()
  wakes[0].close()
  await flush()
  pending = []
  await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
  await flush()
  expect(wakes).toHaveLength(2)
  expect(chat().queue[0]).toMatchObject({ queueId: submissions[0].queue_id, draft: 'recover', state: undefined })
  expect(chat().queuePaused).toBe(true)
  await finish()
  expect(turns).toHaveLength(1)
  expect(chat().messages.map(m => m.content)).not.toContain('recover')
})

it('a turn ending with no decision and no pending provider returns only the missing attempt', async () => {
  const { chat, send } = await open()
  await send('same')
  await send('same')
  pending = []
  history = [consumed(submissions[1])]
  await finish()
  expect(chat().queue.map(q => [q.queueId, q.state])).toEqual([[submissions[0].queue_id, undefined]])
  expect(chat().queuePaused).toBe(true)
  expect(turns).toHaveLength(1)
})

it('a missing decision expires even if another provider starts a long turn', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  const { chat, send, rerender } = await open()
  await send('recover')
  pending = [submissions[0].client_id]
  await finish()
  rerender('agy-gemini-3-pro')
  await send('next')
  pending = []
  act(() => vi.advanceTimersByTime(121000))
  await flush()
  expect(chat().queue[0]).toMatchObject({ queueId: submissions[0].queue_id, draft: 'recover', state: undefined })
  await finish(turns[1])
  expect(turns).toHaveLength(2)
})

it('a lost POST cannot strand a draft when the original connection also hangs', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  const { chat, send } = await open()
  inject = async () => { throw new Error('lost response') }
  await send('unknown delivery')
  expect(chat().queue[0].state).toBe('sent')
  pending = []
  act(() => vi.advanceTimersByTime(120000))
  await flush()
  expect(chat().queue[0]).toMatchObject({ queueId: submissions[0].queue_id, state: undefined })
  expect(chat().queuePaused).toBe(true)
  await finish()
  expect(turns).toHaveLength(1)
})

it('rechecks an outstanding attempt after Stop until the provider confirms it', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  const { chat, send } = await open()
  await send('note')
  await act(async () => { await chat().stopMessage() })
  act(() => vi.advanceTimersByTime(121000))
  await flush()
  expect(chat().queue[0].state).toBe('sent')
  history = [consumed(submissions[0])]
  pending = []
  act(() => vi.advanceTimersByTime(121000))
  await flush()
  expect(chat().queue).toEqual([])
  act(() => { chat().resumeQueue() })
  await flush()
  expect(turns).toHaveLength(1)
})

it('honours a late matching receipt even after a missing attempt was restored', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  const { chat, send } = await open()
  await send('note')
  pending = [submissions[0].client_id]
  await finish()
  pending = []
  act(() => vi.advanceTimersByTime(121000))
  await flush()
  expect(chat().queue[0].state).toBeUndefined()
  wakes[0].push({ ...consumed(submissions[0]), client_id: 'other' })
  await flush()
  expect(chat().queue).toHaveLength(1)
  wakes[0].push(consumed(submissions[0]))
  await flush()
  expect(chat().queue).toEqual([])
  act(() => { chat().resumeQueue() })
  await flush()
  expect(turns).toHaveLength(1)
})

it('an API opening keeps its queued tag until its own receipt', async () => {
  const { chat, send } = await open(true, 'gpt-6-sol', 'openai')
  await send('queued API request')
  const id = chat().queue[0].queueId
  expect(id).toBeTruthy()
  await finish()
  await waitFor(() => expect(turns).toHaveLength(2))
  expect(submissions).toEqual([])
  expect(turns[1].queue_id).toBe(id)
  expect(turns[1].client_id).toBeTruthy()
  turns[1].push({ type: 'text', content: 'answer' })
  await flush()
  expect(chat().queue[0].state).toBe('sent')
  turns[1].push(consumed(turns[1]))
  await flush()
  expect(chat().queue).toEqual([])
  expect(chat().messages.map(m => m.content).slice(-2)).toEqual(['queued API request', 'answer'])
})

it('returns a duplicate without losing it, retries with a fresh attempt and ignores stale receipts', async () => {
  const { chat, send } = await open()
  await send('same')
  await send('same')
  const [a, b] = submissions
  expect(a.queue_id).toBeTruthy()
  expect(a.queue_id).not.toBe(b.queue_id)
  turns[0].push(returned(a))
  turns[0].push(consumed(b))
  await flush()
  expect(chat().queue.map(q => [q.queueId, q.state])).toEqual([[a.queue_id, undefined]])
  await act(async () => { await chat().sendQueuedNow(chat().queue[0].id) })
  const retry = submissions[2]
  expect(retry.queue_id).toBe(a.queue_id)
  expect(retry.client_id).not.toBe(a.client_id)
  wakes[0].push(returned(a))
  wakes[0].push(consumed(a))
  await flush()
  expect(chat().queue[0].state).toBe('sent')
  turns[0].push(consumed(retry))
  await flush()
  expect(chat().queue).toEqual([])
  expect(chat().messages.filter(m => m.content === 'same')).toHaveLength(2)
})

it('checks an early return against pending attempts before resending', async () => {
  const { chat, send } = await open()
  await send('steer me')
  pending = [submissions[0].client_id]
  turns[0].push(returned(submissions[0]))
  await finish()
  expect(turns).toHaveLength(1)
  expect(chat().queue[0].state).toBe('sent')
  wakes[0].push(consumed(submissions[0]))
  await flush()
  expect(chat().queue).toEqual([])
})

it('drains once when a mid-turn refusal arrives after its turn ended', async () => {
  const { chat, send } = await open()
  await send('later')
  pending = [submissions[0].client_id]
  await finish()
  expect(turns).toHaveLength(1)
  pending = []
  wakes[0].push(returned(submissions[0]))
  await flush()
  expect(turns).toHaveLength(2)
  expect(turns[1].queue_id).toBe(submissions[0].queue_id)
  turns[1].push(consumed(turns[1]))
  await flush()
  expect(chat().queue).toEqual([])
})

it('an old receipt on a newer stream never splits its assistant bubble', async () => {
  const { chat, send } = await open()
  await send('previous note')
  pending = [submissions[0].client_id]
  await finish()
  await send('next question')
  turns[1].push({ type: 'text', content: 'one' })
  turns[1].push(consumed(submissions[0]))
  turns[1].push({ type: 'text', content: 'two' })
  await flush()
  expect(chat().queue).toEqual([])
  expect(chat().messages.map(m => m.content).slice(-2)).toEqual(['next question', 'onetwo'])
})

it('replays the decision when POST succeeds after the turn ended', async () => {
  const { chat, send } = await open()
  let confirm!: (body: { status: string }) => void
  inject = () => new Promise(resolve => { confirm = resolve })
  await send('late response')
  await finish()
  expect(chat().queue[0].state).toBe('sent')
  history = [consumed(submissions[0])]
  confirm({ status: 'injected' })
  await flush()
  expect(chat().queue).toEqual([])
  expect(turns).toHaveLength(1)
})

it('a faster wake copy cannot put an earlier tool card after the injected row', async () => {
  const { chat, send } = await open()
  turns[0].push({ type: 'text', content: 'before' })
  await send('note')
  const receipt = consumed(submissions[0])
  wakes[0].push(receipt)
  await flush()
  expect(chat().queue).toEqual([])
  turns[0].push({ type: 'tool_call', tool: 'Read', summary: 'read', arguments: {} })
  turns[0].push(receipt)
  turns[0].push({ type: 'user_injected', client_id: receipt.client_id, text: 'note' })
  turns[0].push({ type: 'text', content: 'after' })
  await flush()
  expect(chat().messages.map(m => m.content)).toEqual(['original', 'before', 'note', 'after'])
  expect(chat().messages[1].tool_calls).toHaveLength(1)
})

it('a lost injection response cannot resubmit the message, even if Stop wins the race', async () => {
  const { chat, send } = await open()
  inject = async () => { throw new Error('disconnected') }
  await send('pending')
  await act(async () => { await chat().stopMessage() })
  expect(turns).toHaveLength(1)
  expect(chat().queue[0]).toMatchObject({ state: 'sent', turnEnded: true })
  wakes[0].push(consumed(submissions[0]))
  await flush()
  expect(chat().queue).toEqual([])
  expect(turns).toHaveLength(1)
})

it('reconnect replays provider ids alongside earlier followed-turn output', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const { chat, send } = await open(false)
  ring = [{ seq: 1, kind: 'turn_start', provider: 'claude' }]
  wakes[0].push({ type: 'turn_live', conversation_id: 1, kind: 'turn_start', seq: 1 })
  await flush()
  wakes[0].close()
  await flush()
  await send('unread')
  await send('read')
  ring = [{ seq: 2, kind: 'text', content: 'older output' }]
  history = [consumed(submissions[1])]
  await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
  await flush()
  expect(wakes).toHaveLength(2)
  expect(chat().messages.map(m => m.content)).toContain('older output')
  expect(chat().queue.map(q => [q.text, q.state])).toEqual([['unread', 'sent']])
})

it('compaction uses recorded ids even with identical rows and a disconnected turn', async () => {
  const { chat, send } = await open()
  await send('same')
  await send('same')
  turns[0].close()
  await flush()
  rows = [{ id: 22, role: 'user', content: 'same' }]
  history = [consumed(submissions[1])]
  await act(async () => { await chat().compactConversation() })
  expect(chat().messages).toEqual(rows)
  expect(chat().queue.map(q => q.clientId)).toEqual([submissions[0].client_id])
})

it('keeps a mail note received before the queued opening receipt', async () => {
  const { chat, send } = await open(true, 'cursor-auto')
  inject = async () => ({ status: 'not_running' })
  await send('queued text')
  await finish()
  turns[1].push({ type: 'wake_message', content: 'MAIL NOTE + queued text' })
  turns[1].push(consumed(turns[1]))
  await flush()
  expect(chat().messages.map(m => m.content)).toContain('MAIL NOTE + queued text')
})

it('a one-shot turn carries the queued id and waits for provider handoff or explicit refusal', async () => {
  const { chat, send } = await open(true, 'cursor-auto')
  inject = async () => ({ status: 'not_running' })
  await send('next turn')
  await finish()
  expect(turns[1].queue_id).toBeTruthy()
  expect(turns[1].queue_id).toBe(submissions[0].queue_id)
  expect(turns[1].client_id).not.toBe(submissions[0].client_id)
  expect(chat().queue[0].state).toBe('sent')
  turns[1].push(returned(turns[1]))
  await finish(turns[1])
  expect(turns).toHaveLength(2)
  expect(chat().queue[0].state).toBeUndefined()
  act(() => { chat().resumeQueue() })
  await flush()
  turns[2].push(consumed(turns[2]))
  await flush()
  expect(chat().queue).toEqual([])
  expect(chat().messages.filter(m => m.content === 'next turn')).toHaveLength(1)
})
