import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import axios from 'axios'
import { AnimatedChatInput } from '../renderer/components/ui/animated-ai-chat'
import { QueuedMessages } from '../renderer/components/home/QueuedMessages'
import { useChat } from '../renderer/hooks/home/useChat'
import { isRemotePage } from '../renderer/lib/remote/transport'

vi.mock('axios', () => ({ default: { get: vi.fn(), delete: vi.fn() } }))
vi.mock('../renderer/lib/remote/transport', async importActual => ({
  ...await importActual<typeof import('../renderer/lib/remote/transport')>(), isRemotePage: vi.fn(),
}))
let recording = false
vi.mock('../renderer/hooks/home/useVoiceInput', () => ({
  useVoiceInput: () => ({ state: recording ? 'recording' : 'idle', cancel: vi.fn(), clearError: vi.fn() }),
  formatElapsed: () => '00:00',
}))

const user = { id: 1, sessionToken: 'test' } as any
const config = { provider_type: 'subscription', model_name: 'claude-opus-5' } as any
const toast = vi.fn()
const command = vi.fn(() => true)
const noop = () => {}
let chat: ReturnType<typeof useChat>
let rows: any[], posts: any[], requests: string[], history: any[], events: any[]
let respond: (body: any) => Promise<any>
let wake: (event: any) => void, stream: (event: any) => void
let disconnect: () => void
function Window() {
  chat = useChat('/api', user, config, '', toast, noop, name => name)
  const send = (text: string, images?: string[], videos?: any[], files?: any[], source?: 'now') => {
    const dispatch = (ready?: () => void) => chat.sendMessage(text, 'buffer', 'en', 'auto', 'high',
      noop, noop, images, true, videos, 'user', undefined, text, undefined, undefined, files, ready, source)
    return new Promise<void | false>(resolve => { void dispatch(resolve).then(() => resolve(false)) })
  }
  return <>
    <QueuedMessages items={chat.queue} onRemove={chat.deleteQueued} />
    <AnimatedChatInput value={chat.chatInput} setValue={chat.setChatInput} isLoading={chat.loading}
      currentChatId={chat.activeConvId} onStop={chat.stopMessage} onSendMessage={send}
      onCommand={command} onTakeBack={chat.takeBackQueued} />
  </>
}
const box = () => screen.getByRole<HTMLTextAreaElement>('textbox')
const type = (value: string) => fireEvent.change(box(), { target: { value } })
const key = (key: string, extra = {}) => act(async () => { fireEvent.keyDown(box(), { key, ...extra }) })
const send = async (text: string, extra = {}) => { type(text); await key('Enter', extra) }
const open = (id: number) => act(async () => { await chat.selectConversation({ id } as any) })
const changed = () => act(async () => wake({ type: 'queue_changed', conversation_id: 1 }))
const live = () => act(async () => wake({ type: 'turn_live', conversation_id: 1, turn_id: 'external' }))
const row = (id: number, text: string, extra = {}) => ({
  id, text, message: text, client_id: 'id-' + id, state: 'waiting', kind: 'message', ...extra,
})

beforeEach(async () => {
  recording = false
  toast.mockClear()
  command.mockClear()
  vi.mocked(isRemotePage).mockReturnValue(false)
  rows = []; posts = []; requests = []; history = []; events = []
  vi.mocked(axios.get).mockImplementation(async (url: string) => {
    requests.push('GET ' + url)
    if (url.endsWith('/1/queue')) return { data: { items: rows } }
    if (url.includes('turn-events')) return { data: { epoch: 'ring', events } }
    if (url.endsWith('/messages')) return { data: history }
    return { data: [] }
  })
  vi.mocked(axios.delete).mockImplementation(async (url: string) => {
    requests.push('DELETE ' + url)
    const items = rows.filter(i => i.state === 'waiting' && (url.endsWith('/queue') || url.endsWith('/' + i.id)))
    rows = rows.filter(i => !items.includes(i))
    return { data: url.endsWith('/queue') ? { items } : { item: items[0] } }
  })
  respond = async body => {
    const item = row(posts.length, body.message, body)
    rows.push(item)
    return { ok: true, json: async () => item }
  }
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: any) => {
    requests.push('POST ' + url)
    if (url.endsWith('/queue')) {
      const body = JSON.parse(init.body)
      posts.push(body)
      return respond(body)
    }
    return { ok: true, body: new ReadableStream({ start(controller) {
      const emit = (ev: object) => controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(ev) + '\n\n'))
      if (url.endsWith('/wake-stream-all')) {
        wake = emit
        disconnect = () => controller.close()
      } else if (url.endsWith('/chat-stream')) stream = emit
    } }) }
  }))
  render(<Window />)
  await open(1)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers() })

it('posts Enter once with the complete request without stopping our stream', async () => {
  await send('start')
  await send('second')
  expect(posts).toEqual([expect.objectContaining({
    client_id: expect.any(String), message: 'second', kind: 'message', when: 'next',
    language: 'en', editor_code: 'buffer', generation_mode: 'auto', effort_level: 'high',
    ultracode: true, conversation_id: 1, user_id: 1,
  })])
  expect(requests.filter(s => /chat-(stop|stream)/.test(s))).toEqual(['POST /api/chat-stream'])
  expect(screen.getByTestId('queued-message').classList.contains('is-queued')).toBe(true)
})

it('keeps Stop available for the open request after the followed turn finishes', async () => {
  await send('mine')
  events = [{ seq: 1, kind: 'turn_start', turn_id: 'external' }]
  await live()
  history = [{ id: 45, role: 'assistant', content: 'external reply', timestamp: 'now', smells: [] }]
  events.push({ seq: 2, kind: 'turn_end', turn_id: 'external', status: 'done', final_message_id: 45 })
  await live()
  const stop = document.querySelector<HTMLButtonElement>('[data-stop-button]')
  expect(stop).toBeTruthy()
  await act(async () => { fireEvent.click(stop!) })
  expect(requests.filter(r => r.includes('chat-stop'))).toEqual(['POST /api/chat-stop/1'])
  expect(chat.messages.at(-1)).toMatchObject({ role: 'assistant', stopped: true })
  expect(document.querySelector('[data-stop-button]')).toBeNull()
})

it('follows an autonomous turn and splits its live answer in event order', async () => {
  events = [{ seq: 1, kind: 'turn_start', turn_id: 'external' }, { seq: 2, kind: 'text', content: 'before' }]
  await live()
  await send('my note')
  expect(posts).toHaveLength(1)
  events.push({ seq: 3, kind: 'user_injected', row_ids: [1], client_ids: [posts[0].client_id], text: 'my note' },
    { seq: 4, kind: 'text', content: 'after' })
  await live()
  expect(chat.messages.map(m => m.content)).toEqual(['before', 'my note', 'after'])
  expect(chat.queue).toHaveLength(0)
})

it('never claims delivery during a hanging POST and restores a refused draft before new typing', async () => {
  await send('start')
  let fail!: () => void
  respond = () => new Promise(resolve => { fail = () => resolve({ ok: false, status: 503 }) })
  await send('retry me')
  expect(screen.getByTestId('queued-message').textContent).toContain('retry me')
  expect(screen.getByTestId('queued-tag').textContent).not.toMatch(/sent|read|iletildi|okunacak/i)
  type('newer')
  await act(async () => fail())
  expect(toast).toHaveBeenCalledWith(expect.any(String), 'error')
  expect(box().value).toBe('retry me\n\nnewer')
  expect(chat.queue).toHaveLength(0)
})

it('withdraws all waiting rows atomically with pictures and files, leaving a claim alone', async () => {
  await send('start')
  const picture = 'data:image/png;base64,AA=='
  const file = { name: 'source.txt', data: 'data:text/plain;base64,YQ==' }
  rows = [row(1, 'one', { images: [picture] }), row(2, 'taken', { state: 'handed' }), row(3, 'three', { files: [file] })]
  await changed()
  await key('ArrowUp')
  expect(box().value).toBe('one\n\nthree')
  expect(chat.queue.map(i => i.id)).toEqual([2])
  expect(requests.filter(r => r.startsWith('DELETE'))).toEqual(['DELETE /api/conversations/1/queue'])
  await key('Enter')
  expect(posts[0]).toMatchObject({ images: [picture], files: [file] })
})

it('keeps a claimed bubble on 409 and restores nothing after losing the race', async () => {
  await send('start')
  await send('taken')
  rows[0].state = 'handed'
  vi.mocked(axios.delete).mockRejectedValueOnce({ response: { status: 409, data: { code: 'claimed' } } })
  await act(async () => { fireEvent.click(screen.getByTestId('queued-remove')) })
  await key('ArrowUp')
  expect(box().value).toBe('')
  expect(screen.getByTestId('queued-message').textContent).toContain('taken')
  expect(toast).not.toHaveBeenCalled()
})

it('Esc leaves the next question on the server and follows its new turn', async () => {
  await send('start')
  await send('waiting')
  await key('Escape')
  expect(requests.filter(r => r.includes('chat-stop'))).toEqual(['POST /api/chat-stop/1'])
  expect(chat.queue).toHaveLength(1)
  history = [{ id: 45, role: 'user', content: 'waiting', timestamp: 'now', smells: [] }]
  rows = []
  await changed()
  events = [{ seq: 1, kind: 'turn_start', turn_id: 'external', origin: 'user' }]
  await live()
  expect(chat.messages.map(m => m.content)).toEqual(['waiting', ''])
  expect(requests.filter(r => r.endsWith('chat-stream'))).toHaveLength(1)
})

it.each(['ctrlKey', 'metaKey'])('requests now once on %s + Enter', async modifier => {
  await send('start')
  await send('priority', { [modifier]: true })
  expect(posts.map(r => r.when)).toEqual(['now'])
  expect(requests.some(s => s.includes('chat-stop'))).toBe(false)
})

it('draws each injected message with its own attachments after the list has already emptied', async () => {
  await send('start')
  const items = [
    { id: 7, client_id: 'a', text: 'same', images: ['data:image/png;base64,YQ=='], files: [{ name: 'a.txt', path: '/a.txt' }] },
    { id: 8, client_id: 'b', text: 'same', images: ['data:image/png;base64,Yg=='], files: [{ name: 'b.txt', data: 'data:text/plain;base64,Yg==' }] },
  ]
  rows = items.map(item => ({ ...item, state: 'handed' }))
  await changed()
  expect(chat.queue.map(q => q.id)).toEqual([7, 8])
  rows = []
  await changed()
  expect(chat.queue).toHaveLength(0)
  await act(async () => {
    stream({ type: 'text', content: 'before' })
    stream({ type: 'user_injected', row_ids: [7, 8], client_ids: ['a', 'b'], text: 'same\n\nsame', items })
    stream({ type: 'text', content: 'after' })
  })
  expect(chat.messages.map(m => m.content)).toEqual(['start', 'before', 'same', 'same', 'after'])
  expect(chat.messages.slice(2, 4)).toMatchObject(items.map(({ text, images, files }) => ({
    role: 'user', content: text, images, files,
  })))
})

it('runs window commands immediately and queues CLI commands unchanged', async () => {
  await send('start')
  const local = ['/guide topic', '/rehber', '/effort high', '/status', '/model']
  for (const cmd of local) await send(cmd)
  const deferred = ['/compact', '!echo hello', '/fast', '/unknown  argument', '/rehberlik']
  for (const cmd of deferred) await send(cmd, { ctrlKey: true })
  expect(command.mock.calls).toEqual(local.map(cmd => [cmd]))
  expect(posts.map(r => [r.message, r.kind, r.when])).toEqual(deferred.map(cmd => [cmd, 'command', 'next']))
  expect(box().value).toBe('')
})

it('refreshes on return and reconnect without polling', async () => {
  vi.useFakeTimers()
  await send('start')
  await send('first')
  await open(2)
  expect(chat.queue).toEqual([])
  rows = [row(8, 'from another device')]
  await open(1)
  expect(chat.queue.map(q => q.id)).toEqual([8])
  requests = []
  await act(async () => { await vi.advanceTimersByTimeAsync(125000) })
  expect(requests.filter(r => r.endsWith('/queue'))).toEqual([])
  rows = [row(9, 'while offline')]
  await act(async () => disconnect())
  await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  expect(chat.queue.map(q => q.id)).toEqual([9])
})

it('routes phone composer input to the same endpoint', async () => {
  vi.mocked(isRemotePage).mockReturnValue(true)
  await send('start')
  await send('from phone')
  expect(posts.map(r => r.message)).toEqual(['from phone'])
})

it('matches identical texts by row id on the ordered stream', async () => {
  await send('start')
  await send('same')
  await send('same')
  expect(posts).toHaveLength(2)
  expect(posts[0].client_id).not.toBe(posts[1].client_id)
  await act(async () => {
    stream({ type: 'text', content: 'before' })
    stream({ type: 'user_injected', row_ids: [2], client_ids: [posts[1].client_id], text: 'same' })
    stream({ type: 'text', content: 'after' })
  })
  expect(chat.messages.map(m => m.content)).toEqual(['start', 'before', 'same', 'after'])
  expect(chat.queue.map(q => q.id)).toEqual([1])
})

it('leaves IME, multiline navigation, open menus and dictation in control', async () => {
  await send('start')
  await send('line\n2', { isComposing: true })
  await key('Enter', { keyCode: 229 })
  await key('Enter', { shiftKey: true })
  await key('ArrowUp')
  type('/')
  await key('ArrowUp')
  await key('Escape')
  recording = true
  type('dictating')
  await key('Enter')
  type('')
  await key('ArrowUp')
  expect(posts).toEqual([])
  expect(requests.some(r => r.startsWith('DELETE') || r.includes('chat-stop'))).toBe(false)
})

it('restores before a draft typed during withdrawal, retaining all six videos until the user chooses', async () => {
  await send('start')
  const videos = Array.from({ length: 6 }, (_, i) => ({ kind: 'url', name: i + '.mp4', url: 'clip-' + i }))
  const items = [row(1, 'earlier', { videos: videos.slice(0, 3) }), row(2, 'later', { videos: videos.slice(3) })]
  rows = items
  await changed()
  let finish!: () => void
  vi.mocked(axios.delete).mockImplementationOnce(() => new Promise(resolve => {
    finish = () => resolve({ data: { items } })
  }))
  await key('ArrowUp')
  type('new draft')
  await act(async () => finish())
  expect(box().value).toBe('earlier\n\nlater\n\nnew draft')
  expect(document.querySelectorAll('.composer-att-x')).toHaveLength(6)
  await key('Enter')
  expect(posts).toHaveLength(0)
  fireEvent.click(document.querySelector('.composer-att-x')!)
  await key('Enter')
  expect(posts[0].videos).toEqual(videos.slice(1))
})

it('puts an immediate rejection back once, with attachments, and keeps it in its original chat', async () => {
  await send('start')
  const file = { name: 'backup.txt', data: 'data:text/plain;base64,YQ==' }
  rows = [row(3, 'restore', { files: [file] })]
  await changed()
  await key('ArrowUp')
  respond = async () => ({ ok: false })
  await key('Enter')
  expect(box().value).toBe('restore')
  await open(2)
  expect(box().value).toBe('')
  type('other chat')
  await open(1)
  expect(box().value).toBe('restore')
  expect(screen.getByText('backup.txt')).toBeTruthy()
  expect(posts).toHaveLength(1)
})

it('can send a second message while the first POST has not answered', async () => {
  await send('start')
  let answer!: () => void
  const normal = respond
  respond = body => body.message === 'first' ? new Promise(resolve => {
    answer = () => resolve({ ok: true, json: async () => row(41, 'first', body) })
  }) : normal(body)
  await send('first')
  await send('second')
  expect(chat.queue.map(i => i.state)).toEqual(['posting', 'waiting'])
  await act(async () => answer())
  expect(chat.queue.map(i => [i.text, i.state])).toEqual([['first', 'waiting'], ['second', 'waiting']])
  expect(posts.map(i => i.message)).toEqual(['first', 'second'])
})
