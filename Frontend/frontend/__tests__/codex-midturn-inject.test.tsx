import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, renderHook, act } from '@testing-library/react'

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

const mockedAxios = axios as unknown as {
  post: ReturnType<typeof vi.fn>; get: ReturnType<typeof vi.fn>
}

const API = 'http://127.0.0.1:8000'
const USER = { id: 1, name: 'b', sessionToken: 'tok' } as any
const CODEX = { provider_type: 'subscription', model_name: 'gpt-6-luna' } as any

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

type Turn = { message: string; origin: string; stream: ReturnType<typeof makeStream> }
let turns: Turn[]
let stops: number[]
let posts: any[]
let state: 'started' | 'waiting'

beforeEach(() => {
  turns = []
  stops = []
  posts = []
  state = 'waiting'
  vi.stubGlobal('fetch', vi.fn((url: string, init?: any) => {
    const u = String(url)
    if (u.endsWith('/chat-stream')) {
      const body = JSON.parse(init.body)
      const stream = makeStream()
      turns.push({ message: body.message, origin: body.origin, stream })
      init.signal?.addEventListener('abort', () => {
        const e = new Error('aborted'); (e as any).name = 'AbortError'; stream.fail(e)
      })
      return Promise.resolve(stream.response)
    }
    if (u.includes('/wake-stream-all')) {
      return Promise.resolve({
        ok: true, body: { getReader: () => ({ read: () => new Promise(() => {}) }) },
      })
    }
    if (u.endsWith('/conversations/1/queue')) {
      const body = JSON.parse(init.body)
      posts.push(body)
      return Promise.resolve({ ok: true, json: async () => ({ id: 44, client_id: body.client_id, state }) })
    }
    const stop = u.match(/\/chat-stop\/(\d+)$/)
    if (stop) stops.push(Number(stop[1]))
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) })
  }))
  mockedAxios.post.mockReset().mockResolvedValue({ data: {} })
  mockedAxios.get.mockReset().mockImplementation(async (url: string) => {
    if (String(url).includes('/context-usage')) return { data: { percent: 1, should_compact: false, message_count: 0 } }
    return { data: [] }
  })
})

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const hook = () => renderHook(() => useChat(API, USER, CODEX, '/ws', vi.fn(), vi.fn(), (n: string) => n))
const flush = async () => { await act(async () => { for (let i = 0; i < 15; i++) await Promise.resolve() }) }
const send = (result: any, text: string, when: 'now' | 'next' = 'next') => {
  act(() => {
    void result.current.sendMessage(text, '', 'tr', 'auto', 'medium', vi.fn(), vi.fn(),
      undefined, false, undefined, 'user', undefined, text, undefined, undefined, undefined, undefined, when)
  })
}
const open = async (result: any, id: number) => {
  await act(async () => { await result.current.selectConversation({ id } as any) })
}
const finish = async (i: number) => {
  turns[i].stream.push({ type: 'done', stop_reason: 'complete' })
  turns[i].stream.close()
  await flush()
}
const userTurns = () => turns.filter(t => t.origin === 'user').map(t => t.message)

describe('mid-turn send on a Codex chat', () => {
  it.each(['next', 'now'] as const)('posts %s exactly once without a renderer Stop', async when => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    await flush()
    send(result, 'also check the lights', when)
    await flush()
    expect(posts).toEqual([expect.objectContaining({ when, message: 'also check the lights', client_id: expect.any(String) })])
    expect(stops).toEqual([])
    expect(result.current.loading).toBe(true)
    expect(result.current.queue).toMatchObject([{ id: 44, text: 'also check the lights', state: 'waiting' }])
    await finish(0)
    expect(userTurns()).toEqual(['first'])
  })

  it('a race with turn end starts a server turn and never submits a second copy', async () => {
    const { result } = hook()
    await open(result, 1)
    send(result, 'first')
    await flush()
    state = 'started'
    const calls = mockedAxios.get.mock.calls.length
    send(result, 'second')
    await flush()
    expect(result.current.queue).toEqual([])
    expect(mockedAxios.get.mock.calls.slice(calls).some(([url]) => url.includes('/turn-events'))).toBe(true)
    await finish(0)
    expect(userTurns()).toEqual(['first'])
    expect(posts.map(p => p.message)).toEqual(['second'])
    expect(stops).toEqual([])
  })
})
