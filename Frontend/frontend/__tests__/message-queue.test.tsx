import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, fireEvent, cleanup, renderHook, act } from '@testing-library/react'

vi.mock('axios', () => {
  const post = vi.fn()
  const get = vi.fn()
  const del = vi.fn()
  const put = vi.fn()
  return { default: { post, get, delete: del, put }, post, get }
})

vi.mock('../renderer/hooks/home/useVoiceInput', () => ({
  useVoiceInput: () => ({
    state: 'idle', elapsedMs: 0, error: null, partialText: '',
    start: vi.fn(), stop: vi.fn(), cancel: vi.fn(), clearError: vi.fn(),
  }),
  formatElapsed: () => '00:00',
}))

import axios from 'axios'
import { useChat } from '../renderer/hooks/home/useChat'
import { useTurnQueue, type QueuedView } from '../renderer/hooks/home/useTurnQueue'
import { AnimatedChatInput } from '../renderer/components/ui/animated-ai-chat'
import { cevir } from '../renderer/lib/i18n'

const mockedAxios = axios as unknown as {
  post: ReturnType<typeof vi.fn>; get: ReturnType<typeof vi.fn>
}

const API = 'http://127.0.0.1:8000'
const USER = { id: 1, name: 'b', sessionToken: 'tok' } as any
// `subscription` keeps the `done` branch away from `parseGeneratedFiles`.
const CONFIG = { provider_type: 'subscription', model_name: 'claude-opus-5' } as any
const AGY = { provider_type: 'subscription', model_name: 'agy-gemini-3-pro' } as any

const enc = (ev: object) => new TextEncoder().encode(`data: ${JSON.stringify(ev)}\n\n`)

/** One SSE stream whose frames the test pushes by hand. */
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

type Turn = { convId: number; message: string; origin: string; stream: ReturnType<typeof makeStream> }
let turns: Turn[]
let stops: number[]
let fetchMock: ReturnType<typeof vi.fn>
let pushWake: (frame: object) => void
let inputs: any[]

const installFetch = () => {
  turns = []
  stops = []
  inputs = []
  let wakeWaiter: ((v: any) => void) | null = null
  const wakeFrames: Uint8Array[] = []
  pushWake = (frame: object) => {
    const bytes = enc(frame)
    if (wakeWaiter) { const w = wakeWaiter; wakeWaiter = null; w({ done: false, value: bytes }) }
    else wakeFrames.push(bytes)
  }
  fetchMock = vi.fn((url: string, init?: any) => {
    const u = String(url)
    if (u.endsWith('/chat-stream')) {
      const body = JSON.parse(init.body)
      const stream = makeStream()
      turns.push({ convId: body.conversation_id, message: body.message, origin: body.origin, stream })
      init.signal?.addEventListener('abort', () => {
        const e = new Error('aborted'); (e as any).name = 'AbortError'; stream.fail(e)
      })
      return Promise.resolve(stream.response)
    }
    if (u.includes('/wake-stream-all')) {
      return Promise.resolve({
        ok: true,
        body: {
          getReader: () => ({
            read: () => wakeFrames.length
              ? Promise.resolve({ done: false, value: wakeFrames.shift() })
              : new Promise(res => { wakeWaiter = res }),
          }),
        },
      })
    }
    if (u.endsWith('/queue')) {
      const item = JSON.parse(init.body)
      const id = inputs.push(item)
      return Promise.resolve({ ok: true, json: async () => ({ id, client_id: item.client_id, state: 'waiting' }) })
    }
    const stop = u.match(/\/chat-stop\/(\d+)$/)
    if (stop) stops.push(Number(stop[1]))
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) })
  })
  vi.stubGlobal('fetch', fetchMock)
}

const hook = (config: any = CONFIG) => renderHook(() => useChat(API, USER, config, '/ws', vi.fn(), vi.fn(), (n: string) => n))

/** Lets pending promise callbacks (fetch resolution, reader reads) run. */
const flush = async () => { await act(async () => { for (let i = 0; i < 15; i++) await Promise.resolve() }) }

const send = (result: any, text: string, draft?: string) => {
  act(() => {
    void result.current.sendMessage(text, '', 'tr', 'auto', 'medium', vi.fn(), vi.fn(),
      undefined, false, undefined, 'user', undefined, draft)
  })
}

/** Ends turn `i` cleanly. */
const finish = async (i: number) => {
  turns[i].stream.push({ type: 'done', stop_reason: 'complete' })
  turns[i].stream.close()
  await flush()
}

const userTurns = () => turns.filter(t => t.origin === 'user').map(t => t.message)

const open = async (result: any, id: number) => {
  await act(async () => { await result.current.selectConversation({ id } as any) })
}

beforeEach(() => {
  installFetch()
  mockedAxios.post.mockReset().mockResolvedValue({ data: {} })
  mockedAxios.get.mockReset().mockImplementation(async (url: string) => {
    if (String(url).includes('/context-usage')) return { data: { percent: 1, should_compact: false, message_count: 0 } }
    return { data: [] }
  })
})

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it.each(['settle', 'consume', 'withdraw'])('keeps another client’s row across %s during a queue read', async action => {
  const remote = { id: 2, client_id: 'remote', text: 'remote', state: 'waiting' } as const
  const local = { id: 1, client_id: 'local', text: 'local', state: 'waiting' } as const
  let state: { queue: QueuedView[] } = { queue: [] }
  let resolve!: (response: unknown) => void
  mockedAxios.get.mockReturnValueOnce(new Promise(r => { resolve = r }))
    .mockResolvedValueOnce({ data: [remote] })
  if (action === 'withdraw') vi.mocked(axios.delete).mockResolvedValueOnce({ data: { item: local } })
  const { result } = renderHook(() => useTurnQueue(API, undefined, () => state,
    (_, change) => { state = change(state) }, vi.fn()))
  const queue = result.current
  queue.begin(1, action === 'settle' ? { ...local, state: 'posting' } : local)
  const read = queue.refresh(1)
  if (action === 'settle') queue.settle(1, 'local', { id: 1, state: 'started' })
  if (action === 'consume') queue.consume(1, [1], ['local'])
  if (action === 'withdraw') await queue.withdraw(1, local)
  resolve({ data: [local, remote] })
  await read
  expect(state.queue.map(row => row.client_id)).toEqual(['remote'])
})

describe('message queue · enqueue', () => {
  it('a send while the chat runs is queued, not sent, and does not stop the turn', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    await flush()
    act(() => { result.current.setChatInput('second') })
    send(result, 'second (files inlined)', 'second')
    await flush()

    expect(turns.length).toBe(1)
    expect(stops).toEqual([])
    expect(result.current.loading).toBe(true)
    expect(inputs).toMatchObject([{ message: 'second (files inlined)', conversation_id: 1 }])
    expect(result.current.queue.map(q => q.text)).toEqual(['second'])
  })

  it.each([CONFIG, AGY])('sends every attachment type on %o', async config => {
    const { result } = hook(config)
    await open(result, 1)
    send(result, 'first')
    const videos = [{ kind: 'url', url: 'https://example.invalid/clip' }]
    const files = [{ name: 'text.txt', data: 'data:text/plain;base64,YQ==' }]
    await act(async () => result.current.sendMessage('note', 'edited', 'tr', 'auto', 'high',
      vi.fn(), vi.fn(), ['picture'], true, videos, 'user', undefined, 'note', undefined, undefined, files))
    expect(inputs).toMatchObject([{ images: ['picture'], videos, files, editor_code: 'edited', effort_level: 'high' }])
    expect(stops).toEqual([])
    await finish(0)
    expect(userTurns()).toEqual(['first'])
  })

  it('leaves ordered inputs on the server when a background conversation finishes', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    send(result, 'second')
    send(result, 'third')
    await flush()
    await open(result, 2)
    act(() => result.current.setChatInput('draft in B'))
    await finish(0)
    expect(inputs.map(i => [i.conversation_id, i.message])).toEqual([[1, 'second'], [1, 'third']])
    expect(result.current.chatInput).toBe('draft in B')
    expect(result.current.queue).toEqual([])
    expect(result.current.loading).toBe(false)
    expect(userTurns()).toEqual(['first'])
  })

  it('Stop asks the server to stop exactly once and leaves all waiting messages in place', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    send(result, 'second')
    await flush()
    await act(async () => result.current.stopMessage())
    expect(stops).toEqual([1])
    expect(inputs).toHaveLength(1)
    expect(result.current.queue.map(i => i.text)).toEqual(['second'])
    expect(userTurns()).toEqual(['first'])
  })
})

describe('message queue · turn ownership', () => {
  // Codex queueaudit, 28 Sep 2026: the ownership token was the assistant
  // message id (`Date.now() + 1`), so the stopped turn's cleanup cleared the
  // replacement turn started in the same millisecond.
  it('a stopped turn cannot clear a replacement turn created in the same millisecond', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(123456)
    try {
      const { result } = hook()
      await open(result, 1)
      send(result, 'first')
      await flush()
      act(() => { void result.current.stopMessage() })
      send(result, 'queued')
      expect(userTurns()).toEqual(['first', 'queued'])
      await flush()
      expect(result.current.loading).toBe(true)

      await finish(1)
      expect(result.current.loading).toBe(false)
    } finally {
      clock.mockRestore()
    }
  })

  // Codex queueaudit, 28 Sep 2026: both turns got id `Date.now() + 1`, so the
  // replacement's text was written into the stopped turn's bubble as well.
  it('two turns started in one millisecond get distinct ids and keep their own text', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(654321)
    try {
      const { result } = hook()
      await open(result, 1)
      send(result, 'first')
      await flush()
      turns[0].stream.push({ type: 'text', content: 'old answer' })
      await flush()
      act(() => { void result.current.stopMessage() })
      send(result, 'queued')
      await flush()
      turns[1].stream.push({ type: 'text', content: 'new answer' })
      await flush()

      const ids = result.current.messages.map((m: any) => m.id)
      expect(new Set(ids).size).toBe(ids.length)
      expect(result.current.messages.filter((m: any) => m.role === 'assistant')
        .map((m: any) => m.content)).toEqual(['old answer', 'new answer'])
    } finally {
      clock.mockRestore()
    }
  })
})

describe('message queue · wake turns and busy chats', () => {
  it('a wake frame at turn end does not overtake a queued user message', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    await flush()
    send(result, 'second')
    await flush()

    await finish(0)
    act(() => { pushWake({ type: 'wake', conversation_id: 1, count: 1, notices: ['n'], text: 'wake text' }) })
    await flush()

    expect(turns.map(t => [t.origin, t.message])).toEqual([['user', 'first']])
    expect(inputs.map(i => i.message)).toEqual(['second'])
  })

  it('a wake frame while a server row still waits after a failure does not start a turn', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    await flush()
    send(result, 'second')
    await flush()
    turns[0].stream.push({ type: 'error', message: 'boom' })
    turns[0].stream.close()
    await flush()

    act(() => { pushWake({ type: 'wake', conversation_id: 1, count: 1, notices: ['n'], text: 'wake text' }) })
    await flush()

    expect(turns.map(t => t.origin)).toEqual(['user'])
    expect(result.current.queue.length).toBe(1)
  })

  it('a wake still runs when the queue is empty', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    await flush()
    await finish(0)
    act(() => { pushWake({ type: 'wake', conversation_id: 1, count: 1, notices: ['n'], text: 'wake text' }) })
    await flush()
    expect(turns.map(t => [t.origin, t.message])).toEqual([['user', 'first'], ['wake', 'wake text']])
  })

})

describe('message queue · composer', () => {
  const mount = (isLoading: boolean) => {
    const onSendMessage = vi.fn()
    const onStop = vi.fn()
    render(
      <AnimatedChatInput
        value="" setValue={vi.fn()} onSendMessage={onSendMessage} onStop={onStop}
        isLoading={isLoading} api="http://127.0.0.1:1"
      />,
    )
    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    return { onSendMessage, onStop, textarea }
  }

  it('Enter while the chat runs hands the message on and keeps Stop available', () => {
    const { onSendMessage, textarea } = mount(true)
    expect(screen.getByText(cevir('composer.stop'))).toBeTruthy()
    expect(document.querySelector('[data-send-button]')).toBeNull()

    fireEvent.change(textarea, { target: { value: 'later please' } })
    expect(screen.getByText(cevir('composer.stop'))).toBeTruthy()
    expect(document.querySelector('[data-send-button]')).not.toBeNull()

    fireEvent.keyDown(textarea, { key: 'Enter' })
    expect(onSendMessage).toHaveBeenCalledWith('later please', [], [], undefined)
    expect(textarea.value).toBe('')
  })

  it('Esc while the chat runs is Stop', () => {
    const { onStop, textarea } = mount(true)
    fireEvent.keyDown(textarea, { key: 'Escape' })
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('a held Esc (repeated keydown) is one Stop', () => {
    const { onStop, textarea } = mount(true)
    fireEvent.keyDown(textarea, { key: 'Escape' })
    fireEvent.keyDown(textarea, { key: 'Escape', repeat: true })
    fireEvent.keyDown(textarea, { key: 'Escape', repeat: true })
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('Esc with nothing running stops nothing', () => {
    const { onStop, textarea } = mount(false)
    fireEvent.keyDown(textarea, { key: 'Escape' })
    expect(onStop).not.toHaveBeenCalled()
  })

  it('draws no tray during a turn', () => {
    mount(true)
    expect(document.querySelector('[data-message-queue]')).toBeNull()
  })
})
