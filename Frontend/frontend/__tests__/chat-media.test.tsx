import React from 'react'
import axios from 'axios'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatFileCard, resetChatFilesForTests } from '../renderer/components/home/ChatFileCard'
import { ChatFileImage } from '../renderer/components/home/ChatFileImage'
import { MarkdownRenderer } from '../renderer/components/home/MarkdownRenderer'
import { resetChatMediaForTests } from '../renderer/lib/chatMedia'
import { aktifDilAyarla } from '../renderer/lib/i18n'

vi.mock('axios', () => ({ default: { get: vi.fn() } }))

const ID = '00000000-0000-0000-0000-000000000001'
const MIB = 1024 * 1024
const REMOTE = 'remote://backend'
const DESKTOP = 'http://127.0.0.1:46731'
const get = vi.mocked(axios.get)
const fetchStream = vi.fn()
const revoke = vi.fn()
let base: string
let serial: number

function serve(mime: string, name: string, size: number | null = 128, blobSize = 128, inlineOk?: boolean) {
  const blob = new Blob(['bytes'], { type: mime })
  Object.defineProperty(blob, 'size', { value: blobSize })
  get.mockImplementation(async (url) => {
    if (url.endsWith('/meta')) {
      return { data: { name, mime, size, ...(inlineOk === undefined ? {} : { inline_ok: inlineOk }) } }
    }
    return { data: blob }
  })
  fetchStream.mockResolvedValue({ ok: true, blob: async () => blob })
}

class Observer {
  static current: Observer | undefined
  constructor(private callback: IntersectionObserverCallback) {
    Observer.current = this
  }
  target!: Element
  observe(target: Element) { this.target = target }
  disconnect = vi.fn()
  enter(isIntersecting: boolean) {
    this.callback([{ isIntersecting, target: this.target } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver)
  }
}

beforeEach(() => {
  aktifDilAyarla('en')
  base = DESKTOP
  Observer.current = undefined
  serial = 0
  vi.stubGlobal('IntersectionObserver', undefined)
  vi.stubGlobal('fetch', fetchStream)
  vi.stubGlobal('ipc', { invoke: async () => base })
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:media-${++serial}`)
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(revoke)
  serve('video/mp4', 'clip.mp4')
})

afterEach(() => {
  cleanup()
  resetChatMediaForTests()
  resetChatFilesForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.clearAllMocks()
  aktifDilAyarla('tr')
})

describe('send_file inline media', () => {
  it('loads desktop video at intersection and keeps the playing element when Markdown changes', async () => {
    vi.stubGlobal('IntersectionObserver', Observer)
    const link = `[clip.mp4](gamachine-file:${ID})`
    const view = render(<MarkdownRenderer content={link} streaming />)
    await screen.findByRole('status', { name: 'Loading preview' })
    expect(get).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(Observer.current?.target).toBe(view.container.querySelector('.chat-file-media')))
    const observer = Observer.current!
    act(() => observer.enter(false))
    expect(get).toHaveBeenCalledTimes(1)
    act(() => observer.enter(true))
    const video = await screen.findByLabelText('clip.mp4') as HTMLVideoElement
    expect(video.tagName).toBe('VIDEO')
    expect(video.controls).toBe(true)
    expect(video.playsInline).toBe(true)
    expect(video.preload).toBe('metadata')
    expect(video.autoplay || video.loop).toBe(false)
    expect(get).toHaveBeenCalledWith(`${DESKTOP}/chat-files/${ID}`, { responseType: 'blob' })
    expect(screen.queryByRole('button', { name: 'Open: clip.mp4' })).toBeNull()
    video.currentTime = 1
    view.rerender(<MarkdownRenderer content={link + '\n\nThe turn is still running.'} streaming onOpenFile={() => {}} />)
    expect(screen.getByLabelText('clip.mp4')).toBe(video)
    expect(video.currentTime).toBe(1)
    expect(video.getAttribute('src')).toBe('blob:media-1')
  })

  it('loads remotely at the 8 MiB threshold through the streaming route', async () => {
    base = REMOTE
    serve('video/mp4', 'clip.mp4', 8 * MIB)
    render(<ChatFileCard id={ID} />)
    await screen.findByLabelText('clip.mp4')
    expect(fetchStream).toHaveBeenCalledExactlyOnceWith(`${REMOTE}/chat-files/${ID}/stream`, { signal: expect.any(AbortSignal) })
    expect(get).toHaveBeenCalledTimes(1)
  })

  it.each([8 * MIB + 1, null])('waits for a click on remote when size is %s', async (size) => {
    base = REMOTE
    serve('video/mp4', 'clip.mp4', size)
    render(<ChatFileCard id={ID} />)
    const load = await screen.findByRole('button', { name: /Load video/ })
    if (size) expect(load.textContent).toContain('8.0 MB')
    expect(fetchStream).not.toHaveBeenCalled()
    fireEvent.click(load)
    await screen.findByLabelText('clip.mp4')
    expect(fetchStream).toHaveBeenCalledExactlyOnceWith(`${REMOTE}/chat-files/${ID}/stream`, { signal: expect.any(AbortSignal) })
  })

  it.each([
    [404, 'File not found'],
    [500, 'Could not download file'],
  ])('offers Open to retry after a stream HTTP %s', async (status, copy) => {
    base = REMOTE
    fetchStream.mockResolvedValueOnce({ ok: false, status })
    render(<ChatFileCard id={ID} />)
    expect((await screen.findByRole('alert')).textContent).toBe(copy)
    fireEvent.click(screen.getByRole('button', { name: 'Open: clip.mp4' }))
    await screen.findByLabelText('clip.mp4')
    expect(fetchStream).toHaveBeenCalledTimes(2)
  })

  it('replaces an undecodable video with the fallback and still saves its bytes', async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(<ChatFileCard id={ID} />)
    fireEvent.error(await screen.findByLabelText('clip.mp4'))
    expect(screen.queryByLabelText('clip.mp4')).toBeNull()
    expect(screen.getByRole('alert').textContent).toBe('This video can’t play here. Save it to watch.')
    fireEvent.click(screen.getByRole('button', { name: 'Save: clip.mp4' }))
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1))
    expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe('clip.mp4')
    expect(get).toHaveBeenCalledTimes(2)
  })

  it('shares one pending fetch across cards and remounts, then reuses its URL', async () => {
    base = REMOTE
    let complete!: (blob: Blob) => void
    const bytes = new Promise<Blob>((resolve) => { complete = resolve })
    fetchStream.mockResolvedValue({ ok: true, blob: () => bytes })
    const first = render(<><ChatFileCard id={ID} /><ChatFileCard id={ID} /></>)
    await waitFor(() => expect(fetchStream).toHaveBeenCalledTimes(1))
    first.rerender(<><ChatFileCard id={ID} /></>)
    const next = render(<ChatFileCard id={ID} />)
    first.unmount()
    await act(async () => complete(new Blob(['clip'], { type: 'video/mp4' })))
    expect(screen.getByLabelText('clip.mp4').getAttribute('src')).toBe('blob:media-1')
    next.unmount()
    render(<ChatFileCard id={ID} />)
    expect(screen.getByLabelText('clip.mp4').getAttribute('src')).toBe('blob:media-1')
    expect(fetchStream).toHaveBeenCalledTimes(1)
    expect(revoke).not.toHaveBeenCalled()
  })

  it('remounts a user-loaded remote card without a placeholder, click or fetch', async () => {
    base = REMOTE
    serve('video/mp4', 'clip.mp4', 9 * MIB)
    const first = render(<ChatFileCard id={ID} />)
    fireEvent.click(await screen.findByRole('button', { name: /Load video/ }))
    const original = await screen.findByLabelText('clip.mp4')
    first.unmount()

    render(<ChatFileCard id={ID} />)
    expect(screen.getByLabelText('clip.mp4').getAttribute('src')).toBe(original.getAttribute('src'))
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByRole('button', { name: /Load video/ })).toBeNull()
    expect(fetchStream).toHaveBeenCalledTimes(1)
  })

  it('loads independent bytes and URLs for a resized tool image and an original with the same ID', async () => {
    base = REMOTE
    const resized = new Blob(['rendition'], { type: 'image/jpeg' })
    const original = new Blob(['original'], { type: 'image/png' })
    get.mockImplementation(async (url) => url.endsWith('/meta')
      ? { data: { name: 'original.png', mime: 'image/png', size: original.size, inline_ok: true } }
      : { data: resized })
    fetchStream.mockResolvedValue({ ok: true, blob: async () => original })
    const view = render(<ChatFileImage src={`gamachine-file:${ID}`} alt="Resized" />)
    const preview = await screen.findByRole('img', { name: 'Resized' })
    view.rerender(<><ChatFileImage src={`gamachine-file:${ID}`} alt="Resized" /><ChatFileCard id={ID} /></>)

    const full = await screen.findByRole('img', { name: 'original.png' })
    expect(full.getAttribute('src')).not.toBe(preview.getAttribute('src'))
    expect(URL.createObjectURL).toHaveBeenNthCalledWith(1, resized)
    expect(URL.createObjectURL).toHaveBeenNthCalledWith(2, original)
    expect(get).toHaveBeenCalledWith(`${REMOTE}/chat-files/${ID}?max_bytes=480000`, { responseType: 'blob' })
    expect(fetchStream).toHaveBeenCalledTimes(1)
  })

  it('trims by bytes across images and videos, oldest unused first, and releases pinned entries safely', async () => {
    serve('video/mp4', 'clip.mp4', 30 * MIB, 30 * MIB)
    const pinned = render(<ChatFileCard id="pinned-01" />)
    await screen.findByLabelText('clip.mp4')
    for (const id of ['video-02', 'video-03', 'video-04']) {
      const card = render(<ChatFileCard id={id} />)
      await waitFor(() => expect(card.container.querySelector('video')).toBeTruthy())
      card.unmount()
    }
    expect(revoke).not.toHaveBeenCalled()
    serve('image/png', 'still.png', 30 * MIB, 30 * MIB, true)
    const image = render(<ChatFileCard id="image-05" />)
    await screen.findByRole('button', { name: 'Enlarge image: still.png' })
    expect(revoke.mock.calls).toEqual([['blob:media-2']])
    expect(pinned.container.querySelector('video')?.getAttribute('src')).toBe('blob:media-1')

    // If every URL is mounted, the first one released is the only safe eviction.
    image.unmount()
    const cards = render(<>{[1, 2, 3, 4].map(n => <ChatFileCard id={`new-image-${n}`} key={n} />)}</>)
    await waitFor(() => expect(cards.container.querySelectorAll('img')).toHaveLength(4))
    expect(revoke.mock.calls.map(([url]) => url)).toEqual([
      'blob:media-2', 'blob:media-3', 'blob:media-4', 'blob:media-5',
    ])
    pinned.unmount()
    expect(revoke.mock.calls.at(-1)).toEqual(['blob:media-1'])
  })

  it.each(['png', 'jpeg', 'gif', 'webp'])('opens a %s in the lightbox and restores focus', async (type) => {
    const name = `still.${type}`
    serve(`image/${type}`, name, 128, 128, true)
    render(<ChatFileCard id={ID} />)
    const opener = await screen.findByRole('button', { name: `Enlarge image: ${name}` })
    fireEvent.click(opener)
    expect(screen.getByRole('dialog').querySelector('img')?.getAttribute('src')).toBe('blob:media-1')
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(document.activeElement).toBe(opener)
  })

  it('streams large remote pictures only after the load button is pressed', async () => {
    base = REMOTE
    serve('image/webp', 'still.webp', 13 * MIB, 128, true)
    render(<ChatFileCard id={ID} />)
    const load = await screen.findByRole('button', { name: /Load image/ })
    expect(load.querySelector('small')?.textContent).toBe('13 MB')
    expect(fetchStream).not.toHaveBeenCalled()
    fireEvent.click(load)
    await screen.findByRole('button', { name: 'Enlarge image: still.webp' })
    expect(fetchStream).toHaveBeenCalledExactlyOnceWith(`${REMOTE}/chat-files/${ID}/stream`, { signal: expect.any(AbortSignal) })
  })

  it.each([false, undefined])('keeps pictures download-only when inline_ok is %s', async (allowed) => {
    serve('image/png', 'still.png', 128, 128, allowed)
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const { container } = render(<ChatFileCard id={ID} />)
    await screen.findByText('128 B')
    expect(get).toHaveBeenCalledTimes(1)
    expect(container.querySelector('img, .chat-file-media')).toBeNull()
    expect(screen.getAllByRole('button')).toEqual([screen.getByRole('button', { name: 'Save: still.png' })])
    fireEvent.click(screen.getByRole('button', { name: 'Save: still.png' }))
    await waitFor(() => expect(download).toHaveBeenCalledTimes(1))
    expect(get).toHaveBeenNthCalledWith(2, `${DESKTOP}/chat-files/${ID}`, { responseType: 'blob' })
  })

  it('keeps SVG download-only', async () => {
    serve('image/svg+xml', 'vector.svg')
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const { container } = render(<ChatFileCard id={ID} />)
    await screen.findByText('128 B')
    expect(get).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('button', { name: 'Open: vector.svg' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save: vector.svg' }))
    await waitFor(() => expect(download).toHaveBeenCalledTimes(1))
    expect(container.querySelector('img, video, .chat-file-media')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
