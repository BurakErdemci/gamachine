/**
 * Following a turn this renderer did not start (docs/remote-control-web.md):
 * the web remote's turn runs on the desktop backend and streams to the
 * browser only; every other renderer of the chat gets `turn_live` frames on
 * `/wake-stream-all` and reads the turn from the ring
 * (`GET /conversations/{id}/turn-events`). A renderer running the turn itself
 * ignores the frames.
 *
 * Harness: the real `useChat` with hand-fed SSE streams, as in
 * `remote-message.test.tsx`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, renderHook, act } from '@testing-library/react'

vi.mock('axios', () => {
  const post = vi.fn()
  const get = vi.fn()
  const del = vi.fn()
  const put = vi.fn()
  return { default: { post, get, delete: del, put }, post, get }
})

import axios from 'axios'
import { useChat } from '../renderer/hooks/home/useChat'

const mockedAxios = axios as unknown as {
  post: ReturnType<typeof vi.fn>; get: ReturnType<typeof vi.fn>
}

const API = 'http://127.0.0.1:8000'
const USER = { id: 1, name: 'b', sessionToken: 'tok' } as any
const CONFIG = { provider_type: 'subscription', model_name: 'claude-opus-5' } as any

const enc = (ev: object) => new TextEncoder().encode(`data: ${JSON.stringify(ev)}\n\n`)

const makeStream = () => {
  const queue: Array<{ done: boolean; value?: Uint8Array }> = []
  let waiter: ((v: any) => void) | null = null
  let failer: ((e: any) => void) | null = null
  const deliver = (item: { done: boolean; value?: Uint8Array }) => {
    if (waiter) { const w = waiter; waiter = null; failer = null; w(item) } else queue.push(item)
  }
  return {
    push: (ev: object) => deliver({ done: false, value: enc(ev) }),
    close: () => deliver({ done: true }),
    fail: (err: Error) => { if (failer) { const f = failer; waiter = null; failer = null; f(err) } },
    response: {
      ok: true,
      body: {
        getReader: () => ({
          read: () => queue.length
            ? Promise.resolve(queue.shift())
            : new Promise((res, rej) => { waiter = res; failer = rej }),
        }),
      },
    },
  }
}

type Turn = { turnId: string; convId: number; message: string; stream: ReturnType<typeof makeStream> }
let turns: Turn[]
let stops: number[]
/** One wake stream per hook instance (= per window); each gets every frame. */
let disconnect: () => void
let wakeStreams: Array<(frame: object) => void>

const installFetch = () => {
  turns = []
  stops = []
  wakeStreams = []
  vi.stubGlobal('fetch', vi.fn((url: string, init?: any) => {
    const u = String(url)
    if (u.endsWith('/chat-stream')) {
      const body = JSON.parse(init.body)
      const stream = makeStream()
      turns.push({ turnId: body.turn_id, convId: body.conversation_id, message: body.message, stream })
      init.signal?.addEventListener('abort', () => {
        const e = new Error('aborted'); (e as any).name = 'AbortError'; stream.fail(e)
      })
      return Promise.resolve(stream.response)
    }
    if (u.includes('/wake-stream-all')) {
      let waiter: ((v: any) => void) | null = null
      const frames: Uint8Array[] = []
      disconnect = () => { waiter!({ done: true }) }
      wakeStreams.push((frame: object) => {
        const bytes = enc(frame)
        if (waiter) { const w = waiter; waiter = null; w({ done: false, value: bytes }) } else frames.push(bytes)
      })
      return Promise.resolve({
        ok: true,
        body: {
          getReader: () => ({
            read: () => frames.length
              ? Promise.resolve({ done: false, value: frames.shift() })
              : new Promise(res => { waiter = res }),
          }),
        },
      })
    }
    const stop = u.match(/\/chat-stop\/(\d+)$/)
    if (stop) stops.push(Number(stop[1]))
    if (u.endsWith('/queue')) {
      const { client_id } = JSON.parse(init.body)
      return Promise.resolve({ ok: true, json: async () => ({ client_id, id: 12, state: 'waiting' }) })
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) })
  }))
}

const hook = () => renderHook(() => useChat(API, USER, CONFIG, '/ws', vi.fn(), vi.fn(), (n: string) => n))
const flush = async () => { await act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve() }) }
const open = async (result: any, id: number) => {
  await act(async () => { await result.current.selectConversation({ id } as any) })
}
const send = (result: any, text: string) => {
  act(() => {
    void result.current.sendMessage(text, '', 'tr', 'auto', 'medium', vi.fn(), vi.fn(),
      undefined, false, undefined, 'user', undefined)
  })
}

// The backend's side: stored messages and the turn-event ring per chat.
let stored: Record<number, any[]>
let ring: Record<number, any[]>
const turnEventReads = () => mockedAxios.get.mock.calls.filter(c => String(c[0]).includes('/turn-events'))
/** Records a ring event and sends its id-only frame to every renderer stream. */
const emit = async (convId: number, kind: string, data: Record<string, unknown> = {}) => {
  const events = (ring[convId] ??= [])
  const seq = events.length + 1
  events.push({ ...data, seq, kind, ts: 0 })
  wakeStreams.forEach(push => push({ type: 'turn_live', conversation_id: convId, kind, seq, turn_id: data.turn_id }))
  await flush()
}

beforeEach(() => {
  installFetch()
  stored = {}
  ring = {}
  try { localStorage.clear() } catch { /* none */ }
  mockedAxios.post.mockReset().mockResolvedValue({ data: {} })
  mockedAxios.get.mockReset().mockImplementation(async (url: string) => {
    const u = String(url)
    if (u.includes('/context-usage')) return { data: { percent: 1, should_compact: false, message_count: 0 } }
    const events = u.match(/\/conversations\/(\d+)\/turn-events\?since=(\d+)$/)
    if (events) {
      const all = ring[Number(events[1])] ?? []
      const since = Number(events[2])
      return {
        data: {
          conversation_id: Number(events[1]), epoch: 'e1', gap: false,
          events: all.filter(e => e.seq > since), last_seq: all.length,
        },
      }
    }
    const messages = u.match(/\/conversations\/(\d+)\/messages$/)
    if (messages) return { data: stored[Number(messages[1])] ?? [] }
    return { data: [] }
  })
})

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const USER_ROW = { id: 11, role: 'user', content: 'from the browser', smells: [], timestamp: 't1' }
const REPLY_ROW = { id: 12, role: 'assistant', content: 'Hello world', smells: [], timestamp: 't2' }

describe('turn_live · a renderer that did not start the turn', () => {
  it('shows a late task result once without starting another turn', async () => {
    const { result } = hook()
    stored[5] = [USER_ROW, REPLY_ROW]
    await open(result, 5)
    await flush()
    await emit(5, 'tool_result', { standalone: true, name: 'Subagent', success: true, summary: 'built scene' })
    wakeStreams.forEach(push => push({ type: 'turn_live', conversation_id: 5, kind: 'tool_result', seq: 1 }))
    await flush()
    expect(result.current.messages.flatMap(m => m.tool_calls ?? [])).toEqual([
      { tool: 'Subagent', success: true, summary: 'built scene' },
    ])
    expect(result.current.loading).toBe(false)
    expect(turns).toEqual([])
  })

  it('shows the user message, the streamed text, then the stored messages', async () => {
    const { result } = hook()
    await open(result, 5)
    await flush()
    expect(result.current.messages).toEqual([])

    // The browser's turn: its user message is stored before turn_start.
    stored[5] = [USER_ROW]
    await emit(5, 'turn_start', { provider: 'claude', model: 'm', origin: 'user' })
    expect(result.current.messages.map((m: any) => [m.role, m.content])).toEqual([
      ['user', 'from the browser'], ['assistant', ''],
    ])
    expect(result.current.loading).toBe(true)

    await emit(5, 'text', { content: 'Hello' })
    await emit(5, 'tool_call', { name: 'Read', summary: 'a.ts' })
    await emit(5, 'text', { content: ' world' })
    expect(result.current.messages[1]).toMatchObject({ role: 'assistant', content: 'Hello world' })
    expect(result.current.loading).toBe(true)

    stored[5] = [USER_ROW, REPLY_ROW]
    await emit(5, 'turn_end', { status: 'done' })
    expect(result.current.messages).toStrictEqual([
      USER_ROW,
      { ...REPLY_ROW, tool_calls: [{ id: expect.any(String), tool: 'Read', args: undefined, summary: 'a.ts' }] },
    ])
    expect(result.current.loading).toBe(false)
    // Nothing here opened /chat-stream: the turn was never this renderer's.
    expect(turns).toEqual([])
  })

  it('follows a chat in the background; a message typed meanwhile waits for the turn end', async () => {
    const { result } = hook()
    await open(result, 1)
    await flush()

    stored[5] = [USER_ROW]
    await emit(5, 'turn_start')
    await emit(5, 'text', { content: 'Hel' })
    expect(result.current.convStatus[5]).toBe('running')

    await open(result, 5)
    expect(result.current.messages.map((m: any) => m.content)).toEqual(['from the browser', 'Hel'])
    send(result, 'typed here')
    await flush()
    expect(turns).toEqual([])
    expect(result.current.queue.map((q: any) => q.text)).toEqual(['typed here'])

    stored[5] = [USER_ROW, REPLY_ROW]
    await emit(5, 'turn_end', { status: 'done' })
    expect(turns).toEqual([])
    expect(fetch).toHaveBeenCalledWith(API + '/conversations/5/queue', expect.objectContaining({ method: 'POST' }))
    stored[5].push({ ...USER_ROW, id: 15, content: 'typed here' })
    wakeStreams[0]({ type: 'queue_changed', conversation_id: 5 })
    await emit(5, 'turn_start', { turn_id: 'next' })
    expect(result.current.queue).toEqual([])
    expect(result.current.messages.slice(-2).map(m => m.content)).toEqual(['typed here', ''])
  })

  it('Stop on a followed turn goes through /chat-stop and clears the loading flag', async () => {
    const { result } = hook()
    await open(result, 5)
    stored[5] = [USER_ROW]
    await emit(5, 'turn_start')
    expect(result.current.loading).toBe(true)

    await act(async () => { await result.current.stopMessage() })
    expect(stops).toEqual([5])
    expect(result.current.loading).toBe(false)

    stored[5] = [USER_ROW, { ...REPLY_ROW, content: 'Hel' }]
    await emit(5, 'turn_end', { status: 'stopped' })
    expect(result.current.messages).toEqual(stored[5])
    expect(result.current.loading).toBe(false)
  })
})

describe('turn_live · a read or a store that comes late', () => {
  const sleep = async (ms: number) => { await act(async () => { await new Promise(r => setTimeout(r, ms)) }) }

  it('a failed turn-events read is retried and the chat stops loading', async () => {
    const { result } = hook()
    await open(result, 5)
    stored[5] = [USER_ROW]
    await emit(5, 'turn_start')
    expect(result.current.loading).toBe(true)

    const base = mockedAxios.get.getMockImplementation() as any
    let failed = false
    mockedAxios.get.mockImplementation(async (url: string) => {
      if (!failed && String(url).includes('/turn-events')) { failed = true; throw new Error('relay dropped') }
      return base(url)
    })
    await emit(5, 'text', { content: 'Hello world' })
    expect(failed).toBe(true)
    expect(result.current.messages.map((m: any) => m.content)).toEqual(['from the browser', ''])

    await sleep(700)
    expect(result.current.messages.map((m: any) => m.content)).toEqual(['from the browser', 'Hello world'])
    stored[5] = [USER_ROW, REPLY_ROW]
    await emit(5, 'turn_end', { status: 'done' })
    expect(result.current.loading).toBe(false)
    expect(result.current.messages).toEqual([USER_ROW, REPLY_ROW])
  })

  it('a reply stored after turn_end still appears, once', async () => {
    const { result } = hook()
    await open(result, 5)
    stored[5] = [USER_ROW]
    await emit(5, 'turn_start')
    await emit(5, 'text', { content: 'Hello world' })

    // The reads at turn end come back without the reply; it lands 1.5 s later.
    const gets = mockedAxios.get.getMockImplementation() as any
    const landAt = Date.now() + 1500
    mockedAxios.get.mockImplementation(async (url: string) => {
      if (String(url).endsWith('/messages') && Date.now() < landAt) return { data: [USER_ROW] }
      return gets(url)
    })
    stored[5] = [USER_ROW, REPLY_ROW]
    await emit(5, 'turn_end', { status: 'done' })

    await sleep(1250)
    expect(result.current.loading).toBe(false)
    expect(result.current.messages.map((m: any) => m.content)).toEqual(['from the browser', 'Hello world'])

    await sleep(2500)
    expect(result.current.messages).toEqual([USER_ROW, REPLY_ROW])
  })
})

describe('turn_live · the renderer running the turn itself', () => {
  it('ignores the frames of its own turn', async () => {
    const { result } = hook()
    await open(result, 5)
    send(result, 'typed here')
    await flush()
    expect(turns).toHaveLength(1)

    const turn_id = turns[0].turnId
    expect(turn_id).toBeTruthy()
    mockedAxios.get.mockClear() // opening the chat checks for an already running turn
    await emit(5, 'turn_start', { turn_id })
    await emit(5, 'text', { turn_id, content: 'Hi' })
    turns[0].stream.push({ type: 'text', content: 'Hi' })
    await flush()
    await emit(5, 'turn_end', { status: 'done', turn_id })
    expect(turnEventReads()).toEqual([])
    expect(result.current.messages.map((m: any) => [m.role, m.content])).toEqual([
      ['user', 'typed here'], ['assistant', 'Hi'],
    ])

    turns[0].stream.push({ type: 'done', stop_reason: 'complete' })
    turns[0].stream.close()
    await flush()
    expect(result.current.loading).toBe(false)
    expect(turnEventReads()).toEqual([])
  })
})

describe('a window request overlapping a followed turn', () => {
  const question = { ...USER_ROW, id: 19, content: 'mine' }
  const answer = { ...REPLY_ROW, id: 20, content: 'helper result answer' }
  const begin = async (accepted = true) => {
    const { result } = hook()
    stored[5] = [REPLY_ROW]
    await open(result, 5)
    send(result, question.content)
    await flush()
    expect(turns).toHaveLength(1)
    if (accepted) stored[5] = [REPLY_ROW, question]
    await emit(5, 'turn_start', { turn_id: 'other', origin: 'background' })
    await emit(5, 'text', { turn_id: 'other', content: answer.content })
    return result
  }
  const finishOther = async () => {
    stored[5] = [...stored[5], answer]
    await emit(5, 'turn_end', { turn_id: 'other', status: 'done', final_message_id: answer.id })
  }
  const writeOwn = async () => {
    turns[0].stream.push({ type: 'turn_meta', turn_id: turns[0].turnId, provider: 'claude', model: 'm' })
    turns[0].stream.push({ type: 'text', content: 'MY REPLY' })
    // A non-piece frame draws the accumulated stream without waiting for a timer.
    turns[0].stream.push({ type: 'status', detail: 'writing' })
    await flush()
  }
  const closeOwn = async () => {
    turns[0].stream.push({ type: 'done', stop_reason: 'complete' })
    turns[0].stream.close()
    await flush()
  }

  it.each([['W1', false], ['W2', true]] as const)('%s keeps the local request across the foreign end', async (_, accepted) => {
    const result = await begin(accepted)
    await finishOther()
    const afterEnd = result.current
    await writeOwn()
    expect.soft([afterEnd.loading, afterEnd.messages.map(m => m.content)]).toEqual([
      true, [REPLY_ROW.content, answer.content, question.content, ''],
    ])
    expect.soft([result.current.loading, result.current.messages.map(m => m.content)]).toEqual([
      true, [REPLY_ROW.content, answer.content, question.content, 'MY REPLY'],
    ])
    await closeOwn()
    expect(result.current.loading).toBe(false)
    expect(result.current.messages.at(-1)?.content).toBe('MY REPLY')
  })

  it('handles an entire foreign turn and our start in a single ring read', async () => {
    const { result } = hook()
    await open(result, 5)
    send(result, 'mine')
    await flush()
    stored[5] = [question, answer]
    ring[5] = [
      { seq: 1, kind: 'turn_start', turn_id: 'other' },
      { seq: 2, kind: 'turn_end', turn_id: 'other', status: 'done', final_message_id: answer.id },
      { seq: 3, kind: 'turn_start', turn_id: turns[0].turnId },
    ]
    wakeStreams[0]({ type: 'turn_live', conversation_id: 5, turn_id: 'other', kind: 'turn_end', seq: 2 })
    await flush()
    await writeOwn()
    expect(result.current.messages.map(m => m.content)).toEqual([answer.content, 'mine', 'MY REPLY'])
    await closeOwn()
    expect(result.current.loading).toBe(false)
  })

  it('retains our terminal answer when the previous end history read returns after EOF', async () => {
    const result = await begin()
    const base = mockedAxios.get.getMockImplementation() as any
    let release!: () => void
    mockedAxios.get.mockImplementation((url: string) => url.endsWith('/messages')
      ? new Promise(resolve => { release = () => resolve({ data: stored[5] }) })
      : base(url))
    await finishOther()
    await writeOwn()
    await closeOwn()
    expect(result.current.loading).toBe(false)
    release()
    await flush()
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, answer.content, 'mine', 'MY REPLY'])
    expect(result.current.loading).toBe(false)
  })

  it('keeps the foreign picture outside our live rows across the final read', async () => {
    const result = await begin()
    const picture = { ...answer, id: 20, content: 'image' }
    wakeStreams[0]({ type: 'chat_file', conversation_id: 5, message: picture })
    await flush()
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, 'image', answer.content, 'mine', ''])
    stored[5] = [...stored[5], picture, { ...answer, id: 21 }]
    await emit(5, 'turn_end', { turn_id: 'other', status: 'done', final_message_id: 21 })
    await writeOwn()
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, 'image', answer.content, 'mine', 'MY REPLY'])
    await closeOwn()
  })

  it('adopts the foreign final row even when the ring already names our active turn', async () => {
    const result = await begin()
    await writeOwn()
    const turn_id = turns[0].turnId
    const base = mockedAxios.get.getMockImplementation() as any
    mockedAxios.get.mockImplementation(async (url: string) => {
      const res = await base(url)
      if (url.includes('?since=')) res.data.active = { seq: 4, turn_id, text: 'MY REPLY' }
      return res
    })
    await finishOther()
    expect(result.current.messages.map(m => m.content)).toEqual([
      REPLY_ROW.content, answer.content, question.content, 'MY REPLY',
    ])
    expect(result.current.messages[1].id).toBe(answer.id)
    expect(result.current.loading).toBe(true)
    await closeOwn()
    expect(result.current.loading).toBe(false)
  })

  it('keeps our streamed answer ahead of the next autonomous turn while our reader closes', async () => {
    const { result } = hook()
    await open(result, 5)
    send(result, question.content)
    await flush()
    const turn_id = turns[0].turnId
    await emit(5, 'turn_start', { turn_id })
    await writeOwn()
    stored[5] = [question, { ...answer, content: 'MY REPLY' }]
    await emit(5, 'turn_end', { turn_id, status: 'done', final_message_id: answer.id })
    await emit(5, 'turn_start', { turn_id: 'next', origin: 'agent' })
    turns[0].stream.push({ type: 'response', content: 'MY REPLY!' })
    await flush()
    await closeOwn()
    await emit(5, 'text', { turn_id: 'next', content: 'next answer' })
    await emit(5, 'tool_call', { turn_id: 'next', name: 'Read' })
    expect(result.current.loading).toBe(true)
    expect(result.current.messages.map(m => m.content)).toEqual(['mine', 'MY REPLY!', 'next answer'])
    stored[5] = [question, { ...answer, content: 'MY REPLY!' }, { ...answer, id: 21, content: 'next answer' }]
    await emit(5, 'turn_end', { turn_id: 'next', status: 'done', final_message_id: 21 })
    expect(result.current.messages.map(m => m.content)).toEqual(['mine', 'MY REPLY!', 'next answer'])
    expect(result.current.loading).toBe(false)
  })

  it('adopts our stored answer once if our wake frames are missing before the next start', async () => {
    const { result } = hook()
    await open(result, 5)
    send(result, question.content)
    await flush()
    await writeOwn()
    stored[5] = [question, { ...answer, content: 'MY REPLY' }]
    await emit(5, 'turn_start', { turn_id: 'next', origin: 'agent' })
    turns[0].stream.push({ type: 'response', content: 'MY REPLY!' })
    await flush()
    expect(result.current.messages.map(m => m.content)).toEqual(['mine', 'MY REPLY!', ''])
    await closeOwn()
    expect(result.current.loading).toBe(true)
    await emit(5, 'turn_end', { turn_id: 'next', status: 'stopped', final_message_id: null })
    expect(result.current.loading).toBe(false)
  })

  it('pairs the named answer when the delayed ring read includes both terminals after EOF', async () => {
    const result = await begin()
    await writeOwn()
    await closeOwn()
    stored[5] = [...stored[5], answer, { ...answer, id: 21, content: 'MY REPLY' }]
    ring[5].push(
      { seq: 3, kind: 'turn_end', turn_id: 'other', status: 'done', final_message_id: 20 },
      { seq: 4, kind: 'turn_start', turn_id: turns[0].turnId },
      { seq: 5, kind: 'turn_end', turn_id: turns[0].turnId, status: 'done', final_message_id: 21 },
    )
    wakeStreams[0]({ type: 'turn_live', conversation_id: 5, turn_id: 'other', kind: 'turn_end', seq: 3 })
    await flush()
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, answer.content, 'mine', 'MY REPLY'])
    expect(result.current.loading).toBe(false)
  })

  it('places our rows by stored order when a delayed question has a lower id than the answer before it', async () => {
    const result = await begin()
    await finishOther()
    await writeOwn()
    // The question was accepted first and opened its turn after the other answer.
    stored[5] = [REPLY_ROW, answer, question]
    await emit(5, 'turn_start', { turn_id: 'next', origin: 'agent' })
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, answer.content, 'mine', 'MY REPLY', ''])
    await closeOwn()
  })

  it('stops the running foreign turn without aborting the waiting request', async () => {
    const result = await begin()
    await act(async () => { await result.current.stopMessage() })
    expect(stops).toEqual([5])
    expect(result.current.loading).toBe(true)
    expect(result.current.messages.find(m => m.content === answer.content)?.stopped).toBe(true)
    expect(result.current.messages.at(-1)?.stopped).toBeFalsy()
    stored[5] = [...stored[5], answer]
    await emit(5, 'turn_end', { turn_id: 'other', status: 'stopped', final_message_id: answer.id })
    await writeOwn()
    expect(result.current.messages.at(-1)?.content).toBe('MY REPLY')
    await closeOwn()
    expect(result.current.loading).toBe(false)
  })

  it('stops our turn when its start overtakes the preceding end notification', async () => {
    const result = await begin()
    await emit(5, 'turn_start', { turn_id: turns[0].turnId })
    await writeOwn()
    await act(async () => { await result.current.stopMessage() })
    expect(stops).toEqual([5])
    expect(result.current.messages.at(-1)).toMatchObject({ content: 'MY REPLY', stopped: true })
    await finishOther()
    expect(result.current.messages.at(-1)).toMatchObject({ content: 'MY REPLY', stopped: true })
    expect(result.current.loading).toBe(false)
  })

  it('preserves both live bubbles across a switch and a background end', async () => {
    const result = await begin()
    await open(result, 6)
    expect(result.current.messages).toEqual([])
    await open(result, 5)
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, answer.content, 'mine', ''])
    await open(result, 6)
    await finishOther()
    await writeOwn()
    expect(result.current.convStatus[5]).toBe('running')
    expect(result.current.loading).toBe(false)
    await open(result, 5)
    expect(result.current.messages.map(m => m.content)).toEqual([REPLY_ROW.content, answer.content, 'mine', 'MY REPLY'])
    await closeOwn()
  })

  it('follows a server queue turn ahead of the waiting request, even for repeated questions', async () => {
    const result = await begin()
    send(result, 'mine')
    await flush()
    expect(result.current.queue).toHaveLength(1)
    const post = vi.mocked(fetch).mock.calls.find(([url]) => String(url).endsWith('/queue'))!
    const { turn_id } = JSON.parse(String(post[1]?.body))
    await finishOther()
    stored[5] = [...stored[5], { ...question, id: 21 }]
    wakeStreams[0]({ type: 'queue_changed', conversation_id: 5 })
    await emit(5, 'turn_start', { turn_id, origin: 'user' })
    await emit(5, 'text', { turn_id, content: 'queued reply' })
    stored[5] = [...stored[5], { ...answer, id: 22, content: 'queued reply' }]
    await emit(5, 'turn_end', { turn_id, status: 'done', final_message_id: 22 })
    await writeOwn()
    expect(result.current.queue).toEqual([])
    expect(turns).toHaveLength(1)
    expect(result.current.messages.map(m => m.content)).toEqual([
      REPLY_ROW.content, answer.content, 'mine', 'queued reply', 'mine', 'MY REPLY',
    ])
    expect(result.current.loading).toBe(true)
    await closeOwn()
  })

  it('splits a foreign injection in place before our pending question', async () => {
    const result = await begin()
    send(result, 'note')
    await flush()
    await emit(5, 'user_injected', { turn_id: 'other', row_ids: [12], text: 'note' })
    await emit(5, 'text', { turn_id: 'other', content: 'continued' })
    await emit(5, 'tool_call', { turn_id: 'other', name: 'Read' })
    expect(result.current.queue).toEqual([])
    expect(result.current.messages.map(m => m.content)).toEqual([
      REPLY_ROW.content, answer.content, 'note', 'continued', 'mine', '',
    ])
    stored[5] = [...stored[5], answer, { ...question, id: 21, content: 'note' }, { ...answer, id: 22, content: 'continued' }]
    await emit(5, 'turn_end', { turn_id: 'other', status: 'done', final_message_id: 22 })
    await writeOwn()
    expect(result.current.messages.map(m => m.content)).toEqual([
      REPLY_ROW.content, answer.content, 'note', 'continued', 'mine', 'MY REPLY',
    ])
    await closeOwn()
  })
})

describe('autonomous turns across stream boundaries', () => {
  const picture = { ...REPLY_ROW, content: 'image' }
  const final = { ...REPLY_ROW, id: 13, content: 'x'.repeat(2776) }
  const showImage = async () => {
    stored[5] = [USER_ROW, picture]
    wakeStreams.forEach(push => push({ type: 'chat_file', conversation_id: 5, message: picture }))
    await flush()
  }

  it('follows an agent start while the earlier local stream still owns loading, twice in order', async () => {
    const { result } = hook()
    await open(result, 5)
    send(result, USER_ROW.content)
    await flush()
    expect(result.current.loading).toBe(true)
    stored[5] = [USER_ROW]
    await emit(5, 'turn_start', { turn_id: 'a', origin: 'agent' })
    turns[0].stream.push({ type: 'done', stop_reason: 'complete' })
    turns[0].stream.close()
    await flush()
    await emit(5, 'tool_call', { turn_id: 'a', name: 'show_image' })
    await showImage()
    await emit(5, 'tool_result', { turn_id: 'a', name: 'show_image', success: true })
    await emit(5, 'text', { turn_id: 'a', content: final.content })
    expect(result.current.messages.map(m => m.content)).toEqual([USER_ROW.content, 'image', final.content])
    expect(result.current.loading).toBe(true)
    stored[5] = [USER_ROW, picture, final]
    await emit(5, 'turn_end', { turn_id: 'a', status: 'done', final_message_id: final.id })
    await emit(5, 'tool_result', { standalone: true, name: 'Subagent', summary: 'finished', success: true })
    await emit(5, 'turn_start', { turn_id: 'b', origin: 'agent' })
    await emit(5, 'text', { turn_id: 'b', content: 'next' })
    stored[5] = [...stored[5], { ...final, id: 14, content: 'next' }]
    await emit(5, 'turn_end', { turn_id: 'b', status: 'done', final_message_id: 14 })
    expect(result.current.messages.map(m => m.content || m.tool_calls?.[0].summary))
      .toEqual([USER_ROW.content, 'image', final.content, 'finished', 'next'])
    expect(result.current.loading).toBe(false)
  })

  it('keeps the text when the first end read sees only the picture and adopts the named row once', async () => {
    const { result } = hook()
    stored[5] = [USER_ROW]
    await open(result, 5)
    await emit(5, 'turn_start', { turn_id: 'a' })
    await showImage()
    await emit(5, 'text', { turn_id: 'a', content: final.content })
    await emit(5, 'turn_end', { turn_id: 'a', status: 'done', final_message_id: final.id })
    expect(result.current.messages.map(m => m.content)).toEqual([USER_ROW.content, 'image', final.content])
    stored[5] = [USER_ROW, picture, final]
    wakeStreams.forEach(push => push({ type: 'turn_live', conversation_id: 5, kind: 'turn_end', seq: 3, turn_id: 'a' }))
    await flush()
    expect(result.current.messages.map(m => m.id)).toEqual([11, 12, 13])
    expect(result.current.loading).toBe(false)
  })

  it('opens mid-turn without waiting for another signal and reconciles an evicted start', async () => {
    stored[5] = [USER_ROW, picture]
    ring[5] = [{ seq: 1, kind: 'turn_start', turn_id: 'a' }, { seq: 2, kind: 'text', turn_id: 'a', content: 'one' }]
    const { result } = hook()
    await open(result, 5)
    await flush()
    expect(result.current.messages.map(m => m.content)).toEqual([USER_ROW.content, 'image', 'one'])
    const base = mockedAxios.get.getMockImplementation() as (url: string) => Promise<unknown>
    mockedAxios.get.mockImplementation(async (url: string) => url.includes('?since=') ? { data: {
      gap: true, epoch: 'e1', last_seq: 505,
      active: { seq: 1, turn_id: 'a', text: 'one two three' },
      events: [{ seq: 505, kind: 'text', turn_id: 'a', content: ' three' }],
    } } : base(url))
    wakeStreams.forEach(push => push({ type: 'turn_live', conversation_id: 5, seq: 505, kind: 'text', turn_id: 'a' }))
    await flush()
    expect(result.current.messages.map(m => m.content)).toEqual([USER_ROW.content, 'image', 'one two three'])
    expect(result.current.loading).toBe(true)
  })

  it('recovers a missing start and a lost end on reconnect, including a chat with no placeholder', async () => {
    vi.useFakeTimers()
    try {
      stored[5] = [USER_ROW]
      const { result } = hook()
      await open(result, 5)
      await emit(5, 'text', { turn_id: 'a', content: 'partial' })
      expect(result.current.messages.at(-1)?.content).toBe('partial')
      disconnect()
      await flush()
      stored[5] = [USER_ROW, picture, final]
      ring[5].push({ seq: 2, turn_id: 'a', kind: 'turn_end', status: 'done', final_message_id: 13 })
      await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
      expect(result.current.loading).toBe(false)
      expect(result.current.messages.map(m => m.id)).toEqual([11, 12, 13])
      disconnect()
      await flush()
      stored[5] = [...stored[5], { ...final, id: 14, content: 'missed' }]
      ring[5].push({ seq: 3, turn_id: 'b', kind: 'turn_end', status: 'done', final_message_id: 14 })
      await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
      expect(result.current.messages.map(m => m.id)).toEqual([11, 12, 13, 14])
    } finally { vi.useRealTimers() }
  })
})

it('keeps the existing bubble and tools on reconnect while the same turn is still running', async () => {
  vi.useFakeTimers()
  try {
    stored[5] = [USER_ROW]
    const { result } = hook()
    await open(result, 5)
    const start = { seq: 1, kind: 'turn_start', turn_id: 'active' }
    await emit(5, 'turn_start', start)
    await emit(5, 'text', { turn_id: 'active', content: 'before' })
    await emit(5, 'tool_call', { turn_id: 'active', name: 'Read' })
    const id = result.current.messages.at(-1)!.id
    disconnect()
    await flush()
    const base = mockedAxios.get.getMockImplementation() as any
    mockedAxios.get.mockImplementation(async (url: string) => {
      const res = await base(url)
      if (url.includes('?since=')) res.data.active = start
      return res
    })
    ring[5].push({ seq: 4, kind: 'text', turn_id: 'active', content: ' after' })
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    expect(result.current.messages.at(-1)).toMatchObject({ id, content: 'before after', tool_calls: [{ tool: 'Read' }] })
    expect(result.current.loading).toBe(true)
  } finally { vi.useRealTimers() }
})

it('does not spend a failed start read, or advance to a last_seq that was not returned', async () => {
  const { result } = hook()
  await open(result, 5)
  stored[5] = [USER_ROW]
  const base = mockedAxios.get.getMockImplementation() as any
  let fail = true
  mockedAxios.get.mockImplementation(async (url: string) => {
    if (fail && url.endsWith('/messages')) {
      fail = false
      throw new Error('interrupted')
    }
    const res = await base(url)
    if (url.includes('?since=')) res.data.last_seq = 10
    return res
  })
  await emit(5, 'turn_start', { turn_id: 'a' })
  await emit(5, 'text', { turn_id: 'a', content: 'first' })
  await emit(5, 'text', { turn_id: 'a', content: ' second' })
  expect(result.current.messages.map(m => m.content)).toEqual([USER_ROW.content, 'first second'])
})
