import React from 'react'
import axios from 'axios'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatFileCard, resetChatFilesForTests } from '../renderer/components/home/ChatFileCard'
import { resetChatMediaForTests } from '../renderer/lib/chatMedia'
import { aktifDilAyarla } from '../renderer/lib/i18n'

vi.mock('axios', () => ({ default: { get: vi.fn() } }))

const ID = '00000000-0000-0000-0000-000000000002'
const DESKTOP = 'http://127.0.0.1:46731'
const REMOTE = 'remote://backend'
const FILENAME = 'report.pdf'
const OPEN = 'Open PDF preview: report.pdf'
const UNAVAILABLE = 'No preview for this PDF. Save it to open it.'
const PDF = new Blob(['%PDF-1.7 original file'], { type: 'application/pdf' })
const get = vi.mocked(axios.get)
let base: string

function previewUrl(page: number, width: number) {
  return `${base}/chat-files/${ID}/pdf/${page}?width=${width}${base === REMOTE ? '&max_bytes=480000' : ''}`
}

function jpeg(page: number, width: number) {
  const blob = new Blob(['JPEG'], { type: 'image/jpeg' })
  return Object.assign(blob, { testUrl: `blob:page-${page}-${width}` })
}

function serve({
  info = async () => ({ pages: 4 }),
  page = async (n: number, width: number) => jpeg(n, width),
}: {
  info?: () => Promise<object>
  page?: (n: number, width: number) => Promise<Blob>
} = {}) {
  get.mockImplementation(async (url) => {
    const path = url.slice(`${base}/chat-files/${ID}`.length)
    if (path === '/meta') return { data: { name: FILENAME, mime: 'application/pdf', size: 42 * 1024 * 1024 } }
    if (path === '/pdf') return { data: await info() }
    if (path === '') return { data: PDF }
    const match = /^\/pdf\/(\d+)\?width=(\d+)/.exec(path)
    if (!match) throw new Error(`Unexpected request: ${url}`)
    return { data: await page(Number(match[1]), Number(match[2])) }
  })
}

class Observer {
  static current: Observer | undefined
  target!: Element
  constructor(private callback: IntersectionObserverCallback) { Observer.current = this }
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
  vi.stubGlobal('IntersectionObserver', undefined)
  vi.stubGlobal('ipc', { invoke: async () => base })
  vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) =>
    (blob as Blob & { testUrl?: string }).testUrl ?? 'blob:original')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  serve()
})

afterEach(() => {
  cleanup()
  resetChatMediaForTests()
  resetChatFilesForTests()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.resetAllMocks()
  aktifDilAyarla('tr')
})

function wrapper() {
  return render(<ChatFileCard id={ID} />)
}

async function openPreview() {
  const opener = await screen.findByRole('button', { name: OPEN })
  fireEvent.click(opener)
  return { opener, dialog: screen.getByRole('dialog'), viewer: within(screen.getByRole('dialog')) }
}

describe('send_file PDF previews', () => {
  it('cancels busy PDF info retries when the card unmounts', async () => {
    vi.useFakeTimers()
    const info = vi.fn(async () => ({ error: 'busy' }))
    serve({ info })
    const view = wrapper()
    await act(async () => {})
    expect(info).toHaveBeenCalledTimes(1)
    view.unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(info).toHaveBeenCalledTimes(1)
  })

  it('cancels busy page retries when the dialog closes', async () => {
    vi.useFakeTimers()
    const page = vi.fn(async (n: number, width: number) => {
      if (width === 1600) throw { response: { status: 503 } }
      return jpeg(n, width)
    })
    serve({ page })
    wrapper()
    await act(async () => {})
    fireEvent.click(screen.getByRole('button', { name: OPEN }))
    await act(async () => {})
    expect(page.mock.calls).toEqual([[1, 1000], [1, 1600]])
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(page.mock.calls).toEqual([[1, 1000], [1, 1600]])
  })

  it('waits for intersection, then shows the first page and count in the same media frame', async () => {
    vi.stubGlobal('IntersectionObserver', Observer)
    const { container } = wrapper()
    const frame = () => container.querySelector('.chat-pdf-frame')
    await waitFor(() => expect(Observer.current?.target).toBe(frame()))
    const observer = Observer.current!
    expect(get.mock.calls).toEqual([[`${DESKTOP}/chat-files/${ID}/meta`]])
    expect(screen.getByRole('status', { name: 'Loading preview' }).parentElement).toBe(frame())
    act(() => observer.enter(false))
    expect(get).toHaveBeenCalledTimes(1)
    act(() => observer.enter(true))

    const button = await screen.findByRole('button', { name: OPEN })
    expect(button.parentElement).toBe(observer.target)
    expect(button.querySelector('img')?.getAttribute('src')).toBe('blob:page-1-1000')
    expect(screen.getByText('4 pages')).toBeTruthy()
    expect(screen.getAllByRole('button').map((element) => element.getAttribute('aria-label')))
      .toEqual(['Save: report.pdf', OPEN])
    expect(get.mock.calls.slice(1)).toEqual([
      [`${DESKTOP}/chat-files/${ID}/pdf`],
      [previewUrl(1, 1000), { responseType: 'blob' }],
    ])
  })

  it('loads large remote PDFs inline with the right size limit for both renditions', async () => {
    base = REMOTE
    serve({ info: async () => ({ pages: 1 }) })
    wrapper()
    const { viewer } = await openPreview()
    expect(screen.getByText('1 page')).toBeTruthy()
    expect(get).toHaveBeenCalledWith(previewUrl(1, 800), { responseType: 'blob' })
    expect((await viewer.findByRole('img', { name: 'Page 1' })).getAttribute('src')).toBe('blob:page-1-1200')
    expect(get).toHaveBeenCalledWith(previewUrl(1, 1200), { responseType: 'blob' })
    expect(get).toHaveBeenCalledTimes(4)
  })

  it('pages with buttons and navigation keys, toggles zoom and restores focus on Escape', async () => {
    wrapper()
    const { opener, viewer } = await openPreview()
    const prev = viewer.getByRole('button', { name: 'Previous' }) as HTMLButtonElement
    const next = viewer.getByRole('button', { name: 'Next' }) as HTMLButtonElement
    const close = viewer.getByRole('button', { name: 'Close' })
    expect(document.activeElement).toBe(close)
    expect(prev.disabled).toBe(true)
    expect(next.disabled).toBe(false)
    await viewer.findByRole('img', { name: 'Page 1' })

    fireEvent.click(next)
    await viewer.findByRole('img', { name: 'Page 2' })
    expect(viewer.getByText('2 / 4')).toBeTruthy()
    fireEvent.click(prev)
    await viewer.findByRole('img', { name: 'Page 1' })

    for (const [key, target] of [
      ['ArrowRight', 2], ['PageDown', 3], ['End', 4], ['PageDown', 4],
      ['ArrowLeft', 3], ['PageUp', 2], ['Home', 1], ['ArrowLeft', 1], ['End', 4],
    ] as const) {
      fireEvent.keyDown(document, { key })
      await viewer.findByRole('img', { name: `Page ${target}` })
      expect(viewer.getByText(`${target} / 4`)).toBeTruthy()
    }
    expect(next.disabled).toBe(true)
    expect(prev.disabled).toBe(false)
    const image = viewer.getByRole('img', { name: 'Page 4' })
    fireEvent.click(viewer.getByRole('button', { name: 'Zoom to 200%' }))
    expect(image.parentElement?.classList.contains('is-zoomed')).toBe(true)
    fireEvent.click(viewer.getByRole('button', { name: 'Fit width' }))
    expect(image.parentElement?.classList.contains('is-zoomed')).toBe(false)
    fireEvent.keyDown(close, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(opener)
  })

  it('prefetches only the next page, dims the displayed page while waiting and ignores a late result', async () => {
    let finishSecond!: (value: Blob) => void
    const pending = new Promise<Blob>((resolve) => { finishSecond = resolve })
    serve({ page: async (n, width) => n === 2 ? pending : jpeg(n, width) })
    wrapper()
    const { viewer } = await openPreview()
    const next = viewer.getByRole('button', { name: 'Next' })
    const first = await viewer.findByRole('img', { name: 'Page 1' })
    const pageRequests = () => get.mock.calls.map(([url]) => url).filter((url) => url.includes('?width=1600'))
    await waitFor(() => expect(pageRequests()).toEqual([previewUrl(1, 1600), previewUrl(2, 1600)]))

    fireEvent.click(next)
    expect(first.getAttribute('src')).toBe('blob:page-1-1600')
    expect(first.parentElement?.getAttribute('aria-busy')).toBe('true')
    expect(viewer.getByText('2 / 4')).toBeTruthy()
    expect(pageRequests()).toEqual([previewUrl(1, 1600), previewUrl(2, 1600)])
    fireEvent.click(next)
    await viewer.findByRole('img', { name: 'Page 3' })
    await act(async () => finishSecond(jpeg(2, 1600)))

    expect(viewer.getByRole('img', { name: 'Page 3' }).getAttribute('src')).toBe('blob:page-3-1600')
    expect(viewer.getByText('3 / 4')).toBeTruthy()
    expect(viewer.queryByRole('img', { name: 'Page 2' })).toBeNull()
    expect(pageRequests()).toEqual([1, 2, 3, 4].map((page) => previewUrl(page, 1600)))
  })

  it.each([
    ['encrypted', 'This PDF is password protected. Save it to open it.'],
    ['unreadable', UNAVAILABLE],
    ['timeout', UNAVAILABLE],
  ])('shows a Save-only card for PDF info error %s', async (error, copy) => {
    serve({ info: async () => ({ error }) })
    wrapper()
    expect((await screen.findByRole('alert')).textContent).toBe(copy)
    expect(screen.getAllByRole('button')).toEqual([screen.getByRole('button', { name: 'Save: report.pdf' })])
    expect(get).toHaveBeenCalledTimes(2)
  })

  it.each([403, 404])('falls back to Save when the remote desktop returns HTTP %s for PDF info', async (status) => {
    base = REMOTE
    serve({ info: async () => { throw { response: { status } } } })
    wrapper()
    expect((await screen.findByRole('alert')).textContent).toBe(UNAVAILABLE)
    expect(screen.getAllByRole('button')).toEqual([screen.getByRole('button', { name: 'Save: report.pdf' })])
  })

  it.each([404, 422])('falls back to Save when the first page returns HTTP %s', async (status) => {
    serve({ page: async () => { throw { response: { status } } } })
    wrapper()
    expect((await screen.findByRole('alert')).textContent).toBe(UNAVAILABLE)
    expect(screen.getAllByRole('button')).toEqual([screen.getByRole('button', { name: 'Save: report.pdf' })])
    expect(get).toHaveBeenCalledTimes(3)
  })

  it('keeps the existing missing-file card when metadata returns 404', async () => {
    get.mockRejectedValue({ response: { status: 404 } })
    wrapper()
    expect(await screen.findByText('File not found')).toBeTruthy()
    expect(screen.queryByRole('button')).toBeNull()
    expect(get).toHaveBeenCalledTimes(1)
  })

  it.each(['info', 'page', 'remote page'] as const)('backs off for a busy %s and then offers Retry', async (route) => {
    vi.useFakeTimers()
    if (route === 'remote page') base = REMOTE
    const busy = vi.fn()
    let available = false
    if (route === 'info') {
      serve({ info: async () => {
        busy()
        return available ? { pages: 2 } : { error: 'busy' }
      } })
    } else {
      serve({ info: async () => ({ pages: 2 }), page: async (page, width) => {
        busy()
        if (!available) throw route === 'remote page' ? { code: 'busy' } : { response: { status: 503 } }
        return jpeg(page, width)
      } })
    }
    wrapper()
    await act(async () => {})
    expect(busy).toHaveBeenCalledTimes(1)
    for (const [index, delay] of [1000, 2000, 4000, 8000].entries()) {
      await act(async () => { await vi.advanceTimersByTimeAsync(delay - 1) })
      expect(busy).toHaveBeenCalledTimes(index + 1)
      expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
      expect(screen.getByRole('status', { name: 'Loading preview' })).toBeTruthy()
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    }

    expect(busy).toHaveBeenCalledTimes(5)
    expect(screen.getByRole('alert').textContent).toBe('The PDF preview is busy. Try again.')
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(busy).toHaveBeenCalledTimes(5)
    available = true
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Retry' })) })
    expect(busy).toHaveBeenCalledTimes(6)
    expect(screen.getByRole('button', { name: OPEN })).toBeTruthy()
    expect(screen.getByText('2 pages')).toBeTruthy()
  })

  it.each(['card', 'dialog'])('saves the original PDF from the %s', async (location) => {
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    wrapper()
    await screen.findByRole('button', { name: OPEN })
    const save = location === 'card' ? screen.getByRole('button', { name: 'Save: report.pdf' })
      : (await openPreview()).viewer.getByRole('button', { name: 'Save' })
    fireEvent.click(save)
    await waitFor(() => expect(download).toHaveBeenCalledTimes(1))
    expect(get).toHaveBeenCalledWith(`${DESKTOP}/chat-files/${ID}`, { responseType: 'blob' })
    expect(URL.createObjectURL).toHaveBeenCalledWith(PDF)
    const anchor = download.mock.contexts[0] as HTMLAnchorElement
    expect(anchor.download).toBe(FILENAME)
    expect(anchor.href).toBe('blob:original')
  })
})
