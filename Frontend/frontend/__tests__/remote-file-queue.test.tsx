import React from 'react'
import axios from 'axios'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatFileCard, resetChatFilesForTests } from '../renderer/components/home/ChatFileCard'
import { queueRemoteFile, REMOTE_FILE_HIDDEN } from '../renderer/lib/remoteFileQueue'
import { resetChatMediaForTests } from '../renderer/lib/chatMedia'
import { aktifDilAyarla } from '../renderer/lib/i18n'
import { createRemoteFetch } from '../renderer/lib/remote/httpShim'
import { RemoteTransport, toBase64 } from '../renderer/lib/remote/transport'

vi.mock('axios', () => ({ default: { get: vi.fn() } }))

const BASE = 'remote://backend'
const filePath = (id: string) => `/chat-files/${id}/stream`
const fileIds = ['one', 'two', 'three', 'four', 'five']
const flush = () => act(async () => {})

class Visibility {
  static observers = new Map<string, Visibility>()
  constructor(private callback: IntersectionObserverCallback) {}
  observe(target: Element) {
    const id = target.closest('[data-chat-file-card]')!.getAttribute('data-chat-file-card')!
    Visibility.observers.set(id, this)
  }
  disconnect() {}
  show(isIntersecting: boolean) {
    this.callback([{ isIntersecting } as IntersectionObserverEntry], this as unknown as IntersectionObserver)
  }
}

function setup({ large = '', refusals = 0 } = {}) {
  const open = new Map<string, string>()
  const attempts: string[] = []
  let peakFiles = 0
  let nextStream = 0
  const request = vi.fn(async (type: string, params?: Record<string, unknown>) => {
    if (type === 'ui_stream_close') {
      open.delete(String(params?.stream_id))
      return { ok: true }
    }
    if (type !== 'ui_stream_open') throw new Error(`Unexpected RPC: ${type}`)
    const path = String(params?.path)
    const file = path.startsWith('/chat-files/')
    if (file) {
      attempts.push(path.split('/')[2])
      if (refusals > 0) {
        refusals -= 1
        return { ok: false, error: 'too_many_streams' }
      }
    }
    if (open.size === 4) return { ok: false, error: 'too_many_streams' }
    const streamId = String(++nextStream).padStart(16, '0')
    open.set(streamId, path)
    const fileCount = [...open.values()].filter((value) => value.startsWith('/chat-files/')).length
    peakFiles = Math.max(peakFiles, fileCount)
    return { ok: true, result: { stream_id: streamId, status: 200, content_type: file ? 'video/mp4' : 'text/event-stream' } }
  })
  const transport = new RemoteTransport({ request })
  transport.handleStatus('ready')
  const fetch = createRemoteFetch(transport, vi.fn())
  vi.stubGlobal('fetch', fetch)
  vi.mocked(axios.get).mockImplementation(async (url: string) => {
    const id = url.split('/').at(-2)!
    return { data: { name: `${id}.mp4`, mime: 'video/mp4', size: id === large ? 9 * 1024 * 1024 : 128 } }
  })
  const streamId = (path: string) => {
    const entry = [...open].find(([, value]) => value === path)
    if (!entry) throw new Error(`No stream open for ${path}`)
    return entry[0]
  }
  const push = (path: string, chunk: string, seq = 0) => {
    transport.handlePush({
      type: 'ui_stream_chunk', stream_id: streamId(path), seq,
      data_b64: toBase64(new TextEncoder().encode(chunk)),
    })
  }
  const finish = (id: string, error?: string, seq = 0) => act(async () => {
    const path = filePath(id)
    const stream = streamId(path)
    if (!error) push(path, id, seq)
    open.delete(stream)
    transport.handlePush({ type: 'ui_stream_end', stream_id: stream, error })
  })
  return { attempts, fetch, finish, open, peakFiles: () => peakFiles, push, request }
}

const cards = (ids = fileIds) => ids.map((id) => <ChatFileCard key={id} id={id} />)

beforeEach(() => {
  aktifDilAyarla('en')
  vi.stubGlobal('ipc', { invoke: async () => BASE })
  vi.stubGlobal('IntersectionObserver', undefined)
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clip')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
})

afterEach(async () => {
  cleanup()
  await flush()
  Visibility.observers.clear()
  resetChatMediaForTests()
  resetChatFilesForTests()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  aktifDilAyarla('tr')
})

describe('remote file queue', () => {
  it('loads five visible files in order while wake and both chats continue streaming', async () => {
    const remote = setup()
    const wake = await remote.fetch(BASE + '/wake-stream-all')
    const chat = await remote.fetch(BASE + '/chat-stream', { method: 'POST' })
    const reader = chat.body!.getReader()
    render(<>{cards()}</>)
    await flush()
    expect(remote.attempts).toEqual(['one'])
    expect(screen.getAllByRole('status', { name: 'Loading preview' })).toHaveLength(5)

    // A new chat stream can open while a file is already being read.
    const side = await remote.fetch(BASE + '/side-chat-stream', { method: 'POST' })
    const sideReader = side.body!.getReader()
    remote.push('/side-chat-stream', 'side starts')
    expect(new TextDecoder().decode((await sideReader.read()).value)).toBe('side starts')
    for (const [index, id] of fileIds.entries()) {
      expect(remote.attempts).toEqual(fileIds.slice(0, index + 1))
      remote.push('/chat-stream', `turn-${index}`, index)
      expect(new TextDecoder().decode((await reader.read()).value)).toBe(`turn-${index}`)
      await remote.finish(id)
      expect(screen.getByLabelText(`${id}.mp4`)).toBeTruthy()
    }
    expect(remote.peakFiles()).toBe(1)
    expect([...remote.open.values()]).toEqual(['/wake-stream-all', '/chat-stream', '/side-chat-stream'])
    expect(remote.request.mock.calls.filter(([type]) => type === 'ui_stream_close')).toHaveLength(0)
    expect(screen.queryByRole('alert')).toBeNull()
    await reader.cancel()
    await sideReader.cancel()
    await wake.body!.cancel()
  })

  it('lets a clicked preview and then Save overtake automatic loads, in click order', async () => {
    const remote = setup({ large: 'five' })
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(<>{cards()}</>)
    await flush()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Load video/ })) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Save: four.mp4' })) })
    expect(remote.attempts).toEqual(['one'])
    await remote.finish('one')
    expect(remote.attempts).toEqual(['one', 'five'])
    await remote.finish('five')
    expect(remote.attempts).toEqual(['one', 'five', 'four'])
    await remote.finish('four')
    expect(download).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('four.mp4')).toBeTruthy()
    expect(remote.attempts).toEqual(['one', 'five', 'four', 'two'])
    await remote.finish('two')
    await remote.finish('three')
    expect(remote.peakFiles()).toBe(1)
  })

  it('drops hidden and unmounted waiting cards, and requeues a card on reentry', async () => {
    const remote = setup()
    vi.stubGlobal('IntersectionObserver', Visibility)
    const view = render(<>{cards(['one', 'two', 'three', 'four'])}</>)
    await flush()
    await act(async () => {
      for (const observer of Visibility.observers.values()) observer.show(true)
    })
    await act(async () => { Visibility.observers.get('two')!.show(false) })
    view.rerender(<>{cards(['one', 'two', 'four'])}</>)
    await remote.finish('one')
    expect(remote.attempts).toEqual(['one', 'four'])
    await remote.finish('four')
    expect(remote.attempts).toEqual(['one', 'four'])
    await act(async () => { Visibility.observers.get('two')!.show(true) })
    expect(remote.attempts).toEqual(['one', 'four', 'two'])
    await remote.finish('two')
    expect(screen.getByLabelText('two.mp4')).toBeTruthy()
  })

  it.each(['error', 'unmount'] as const)('releases the active stream on %s', async (outcome) => {
    const remote = setup()
    const view = render(<>{cards(['one', 'two'])}</>)
    await flush()
    if (outcome === 'error') {
      await remote.finish('one', 'internal')
      expect(screen.getByRole('alert').textContent).toBe('Could not download file')
    } else {
      view.rerender(<>{cards(['two'])}</>)
      await flush()
      expect(remote.request).toHaveBeenCalledWith('ui_stream_close', { stream_id: '0000000000000001' })
    }
    expect(remote.attempts).toEqual(['one', 'two'])
    await remote.finish('two')
    expect(screen.getByLabelText('two.mp4')).toBeTruthy()
    expect(remote.peakFiles()).toBe(1)
  })

  it('closes a silent stream at 45 seconds and lets the next file and a retry load', async () => {
    vi.useFakeTimers()
    const remote = setup()
    render(<>{cards(['one', 'two'])}</>)
    await flush()
    await act(async () => { await vi.advanceTimersByTimeAsync(44_999) })
    expect(remote.attempts).toEqual(['one'])
    expect(screen.queryByRole('alert')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })

    expect(remote.request).toHaveBeenCalledWith('ui_stream_close', { stream_id: '0000000000000001' })
    expect(remote.attempts).toEqual(['one', 'two'])
    expect(screen.getByRole('alert').textContent).toBe('Could not download file')
    await remote.finish('two')
    expect(screen.getByLabelText('two.mp4')).toBeTruthy()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open: one.mp4' })) })
    await remote.finish('one')
    expect(screen.getByLabelText('one.mp4')).toBeTruthy()
  })

  it('gives a moving stream more than 60 seconds and starts the next deadline at its turn', async () => {
    vi.useFakeTimers()
    const remote = setup()
    render(<>{cards(['one', 'two'])}</>)
    await flush()
    for (let seq = 0; seq < 2; seq += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(40_000)
        remote.push(filePath('one'), 'progress', seq)
      })
      expect(remote.attempts).toEqual(['one'])
      expect(screen.queryByRole('alert')).toBeNull()
    }

    await remote.finish('one', undefined, 2)
    expect(remote.attempts).toEqual(['one', 'two'])
    expect(screen.getByLabelText('one.mp4')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(44_999) })
    await remote.finish('two')
    expect(screen.getByLabelText('two.mp4')).toBeTruthy()
    expect(remote.request.mock.calls.filter(([type]) => type === 'ui_stream_close')).toHaveLength(0)
  })

  it('rechecks visibility at the start of a queued turn', async () => {
    const signal = new AbortController().signal
    const request = { signal, priority: () => undefined, onStart: vi.fn(), canStart: () => true }
    let finish!: (blob: Blob) => void
    const first = queueRemoteFile(() => new Promise((resolve) => { finish = resolve }), request)
    let visible = true
    const load = vi.fn(async () => new Blob())
    const second = queueRemoteFile(load, { ...request, canStart: () => visible })
    const hidden = expect(second).rejects.toBe(REMOTE_FILE_HIDDEN)
    visible = false
    finish(new Blob())
    await first
    await hidden
    expect(load).not.toHaveBeenCalled()
  })

  it('waits after too_many_streams while other files can load, and shows the retried file', async () => {
    vi.useFakeTimers()
    const remote = setup({ refusals: 1 })
    render(<>{cards(['one', 'two'])}</>)
    await flush()
    expect(remote.attempts).toEqual(['one', 'two'])
    await remote.finish('two')
    expect(screen.getByRole('status', { name: 'Loading preview' })).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(999) })
    expect(remote.attempts).toEqual(['one', 'two'])
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(remote.attempts).toEqual(['one', 'two', 'one'])
    await remote.finish('one')
    expect(screen.getByLabelText('one.mp4')).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('offers Open after four exponentially spaced stream retries are exhausted', async () => {
    vi.useFakeTimers()
    const remote = setup({ refusals: 5 })
    render(<ChatFileCard id="one" />)
    await flush()
    for (const [index, delay] of [1000, 2000, 4000, 8000].entries()) {
      await act(async () => { await vi.advanceTimersByTimeAsync(delay - 1) })
      expect(remote.attempts).toHaveLength(index + 1)
      expect(screen.queryByRole('alert')).toBeNull()
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    }
    expect(remote.attempts).toHaveLength(5)
    expect(screen.getByRole('alert').textContent).toBe('Could not download file')
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open: one.mp4' })) })
    await remote.finish('one')
    expect(screen.getByLabelText('one.mp4')).toBeTruthy()
  })
})
