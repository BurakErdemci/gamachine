/**
 * Files an agent shares in the chat (its `send_file` tool).
 * The message holds `[📎 name](gamachine-file:<id>)`; MarkdownRenderer routes it
 * to ChatFileCard while keeping `![caption](gamachine-file:<id>)` on ChatFileImage
 * and regular/workspace links untouched.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, act, fireEvent, waitFor } from '@testing-library/react'

vi.mock('axios', () => {
  const get = vi.fn()
  return { default: { post: vi.fn(), get, delete: vi.fn(), put: vi.fn() }, get }
})

import axios from 'axios'
import { resetChatFilesForTests, formatFileSize } from '../renderer/components/home/ChatFileCard'
import { resetChatImagesForTests } from '../renderer/components/home/ChatFileImage'
import { MarkdownRenderer } from '../renderer/components/home/MarkdownRenderer'
import { aktifDilAyarla } from '../renderer/lib/i18n'
import { createRemoteFetch } from '../renderer/lib/remote/httpShim'
import { RemoteTransport, toBase64 } from '../renderer/lib/remote/transport'

const mockedAxios = axios as unknown as { get: ReturnType<typeof vi.fn> }

const API = 'http://127.0.0.1:9999'
const ID = '1a2b3c4d-1111-2222-3333-444455556666'
const flush = async () => { await act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve() }) }

let backend: string
let createdUrls: string[]
let clickedDownloads: Array<{ href: string; download: string }>

beforeEach(() => {
  aktifDilAyarla('tr')
  resetChatFilesForTests()
  resetChatImagesForTests()
  backend = API
  createdUrls = []
  clickedDownloads = []
  ;(window as any).ipc = { invoke: vi.fn(async () => backend) }
  URL.createObjectURL = vi.fn(() => {
    const u = `blob:file-${createdUrls.length + 1}`
    createdUrls.push(u)
    return u
  }) as any
  URL.revokeObjectURL = vi.fn() as any
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    clickedDownloads.push({ href: this.getAttribute('href') || '', download: this.getAttribute('download') || '' })
  })
  mockedAxios.get.mockReset()
})

afterEach(() => {
  cleanup()
  aktifDilAyarla('tr')
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  delete (window as any).ipc
})

const show = (content: string, onOpenFile?: (p: string) => void) =>
  render(<MarkdownRenderer content={content} onOpenFile={onOpenFile} />)

async function openFile(name: string, mime: string, blob: Blob) {
  mockedAxios.get
    .mockResolvedValueOnce({ data: { id: ID, name, mime, size: blob.size, kind: 'file' } })
    .mockResolvedValueOnce({ data: blob })
  show(`[📎 ${name}](gamachine-file:${ID})`)
  await flush()
  fireEvent.click(screen.getByRole('button', { name: `Aç: ${name}` }))
  await flush()
}

describe('ChatFileCard & markdown link routing', () => {
  it.each(['Save', 'Open'])('does not complete a remote %s after the card unmounts', async (action) => {
    aktifDilAyarla('en')
    backend = 'remote://backend'
    mockedAxios.get.mockResolvedValueOnce({ data: { name: 'archive.zip', mime: 'application/zip' } })
    let resolve!: (response: Response) => void
    const pending = new Promise<Response>((done) => { resolve = done })
    const fetchMock = vi.fn((_url: string, _options: { signal: AbortSignal }) => pending)
    vi.stubGlobal('fetch', fetchMock)
    const view = show('[archive.zip](gamachine-file:' + ID + ')')
    await flush()
    fireEvent.click(screen.getByRole('button', { name: action + ': archive.zip' }))
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const signal = fetchMock.mock.calls[0][1].signal
    view.unmount()
    expect(signal.aborted).toBe(true)
    resolve(new Response('archive', { headers: { 'content-type': 'application/zip' } }))
    await flush()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(clickedDownloads).toEqual([])
  })

  it.each(['label', 'metadata'])('strips all bidi controls from the %s filename', async (source) => {
    const marked = 'invoice\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069.txt'
    if (source === 'metadata') {
      mockedAxios.get.mockResolvedValueOnce({
        data: { id: ID, name: marked, mime: 'text/plain', size: 4, kind: 'file' },
      })
    } else {
      mockedAxios.get.mockRejectedValueOnce(new Error('Metadata unavailable'))
    }
    show(`[📎 ${source === 'label' ? marked : 'fallback.txt'}](gamachine-file:${ID})`)
    await flush()

    expect(screen.getByTitle('invoice.txt')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Aç: invoice.txt' })).toBeTruthy()
  })

  it('opens matching audio in a player and releases the URL on close', async () => {
    const frame = new Uint8Array(417)
    frame.set([0xff, 0xfb, 0x90, 0x64])
    await openFile('song.MP3', 'audio/mpeg', new Blob([frame], { type: 'audio/mpeg' }))
    expect(document.querySelector('[data-file-category="audio"] audio[controls]')?.getAttribute('src')).toBe('blob:file-1')
    expect(clickedDownloads).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Aç: song.MP3' }))
    expect(document.querySelector('audio')).toBeNull()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:file-1')
  })

  it.each(['desktop', 'phone'])('downloads an untyped response without playing it on %s', async (transport) => {
    const blob = new Blob(['plain text'])
    if (transport === 'phone') {
      backend = 'remote://backend'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, blob: async () => blob }))
    }

    await openFile('song.mp3', 'audio/mpeg', blob)

    expect(document.querySelector('audio')).toBeNull()
    expect(clickedDownloads).toEqual([{ href: 'blob:file-1', download: 'song.mp3' }])
    expect(URL.createObjectURL).toHaveBeenCalledWith(blob)
  })

  it.each([
    ['notes.txt', 'audio/mpeg'],
    ['song.mp3', 'text/plain'],
    ['song.wav', 'audio/mpeg'],
  ])('does not present %s as audio when its type is %s', async (name, mime) => {
    const blob = Object.assign(new Blob(['ID3 notes'], { type: mime }), { text: async () => 'ID3 notes' })
    await openFile(name, mime, blob)
    expect(document.querySelector('[data-file-category="audio"], audio')).toBeNull()
    if (name === 'song.wav') expect(clickedDownloads[0]?.download).toBe(name)
    else expect(screen.getByRole('dialog').textContent).toContain('ID3 notes')
  })

  it('renders a file card for a gamachine-file link outside <p> and displays meta info', async () => {
    mockedAxios.get.mockResolvedValueOnce({
      data: {
        id: ID,
        name: 'rapor.pdf',
        caption: 'Q3 özeti',
        mime: 'application/pdf',
        size: 2_500_000,
        kind: 'file',
      },
    }).mockResolvedValueOnce({ data: { pages: 1 } })
      .mockResolvedValueOnce({ data: new Blob(['jpeg'], { type: 'image/jpeg' }) })

    show(`[📎 rapor.pdf — Q3 özeti](gamachine-file:${ID})`)
    await flush()

    const card = document.querySelector(`[data-chat-file-card="${ID}"]`)
    expect(card).toBeTruthy()
    expect(document.querySelector('p [data-chat-file-card]')).toBeNull()
    expect(card?.getAttribute('data-file-category')).toBe('text')
    expect(screen.getByText('rapor.pdf')).toBeTruthy()
    expect(screen.getByText('PDF')).toBeTruthy()
    expect(screen.getByText('2.4 MB')).toBeTruthy()
    expect(screen.getByText(/Q3 özeti/)).toBeTruthy()
    expect(await screen.findByRole('button', { name: 'PDF önizlemesini aç: rapor.pdf' })).toBeTruthy()
    expect(screen.getByText('1 sayfa')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Aç: rapor.pdf' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Kaydet: rapor.pdf' })).toBeTruthy()
    expect(mockedAxios.get).toHaveBeenCalledTimes(3)
    expect(mockedAxios.get).toHaveBeenNthCalledWith(1, `${API}/chat-files/${ID}/meta`)
  })

  it('keeps an emphasized file card outside the paragraph element', async () => {
    mockedAxios.get.mockResolvedValueOnce({ data: { name: 'report.pdf' } })
    show(`See **[report](gamachine-file:${ID})** here.`)
    await flush()
    expect(document.querySelector('strong [data-chat-file-card]')).toBeTruthy()
    expect(document.querySelector('p [data-chat-file-card]')).toBeNull()
  })

  it('uses English button labels when UI language is English', async () => {
    aktifDilAyarla('en')
    mockedAxios.get.mockResolvedValueOnce({
      data: { id: ID, name: 'build.zip', caption: '', mime: 'application/zip', size: 1024, kind: 'file' },
    })

    show(`[📎 build.zip](gamachine-file:${ID})`)
    await flush()

    expect(screen.getByRole('button', { name: 'Open: build.zip' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Save: build.zip' })).toBeTruthy()
    expect(document.querySelector(`[data-chat-file-card="${ID}"]`)?.getAttribute('data-file-category')).toBe('archive')
  })

  it('downloads via desktop axios blob when clicking Kaydet', async () => {
    mockedAxios.get
      .mockResolvedValueOnce({
        data: { id: ID, name: 'archive.zip', caption: '', mime: 'application/zip', size: 512, kind: 'file' },
      })
      .mockResolvedValueOnce({
        data: new Blob(['PK\x03\x04zip'], { type: 'application/zip' }),
      })

    show(`[📎 archive.zip](gamachine-file:${ID})`)
    await flush()

    fireEvent.click(screen.getByRole('button', { name: 'Kaydet: archive.zip' }))
    await flush()

    expect(mockedAxios.get).toHaveBeenCalledWith(`${API}/chat-files/${ID}`, { responseType: 'blob' })
    expect(clickedDownloads).toEqual([{ href: 'blob:file-1', download: 'archive.zip' }])
  })

  it('streams via /stream fetch on the phone web remote so large files never fail too_large', async () => {
    backend = 'remote://backend'
    mockedAxios.get.mockResolvedValueOnce({
      data: { id: ID, name: 'big-audio.mp3', caption: '', mime: 'audio/mpeg', size: 12_000_000, kind: 'file' },
    })
    const request = vi.fn(async () => ({
      ok: true, result: { stream_id: 'file', status: 200, content_type: 'audio/mpeg' },
    }))
    const transport = new RemoteTransport({ request })
    transport.handleStatus('ready')
    const fetchMock = vi.fn(createRemoteFetch(transport, vi.fn()))
    vi.stubGlobal('fetch', fetchMock)

    show(`[📎 big-audio.mp3](gamachine-file:${ID})`)
    await flush()

    fireEvent.click(screen.getByRole('button', { name: 'Kaydet: big-audio.mp3' }))
    await flush()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(`remote://backend/chat-files/${ID}/stream`, { signal: expect.any(AbortSignal) })
    expect(request).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledWith('ui_stream_open', { method: 'GET', path: `/chat-files/${ID}/stream` })
    expect(clickedDownloads).toEqual([])
    const chunk = toBase64(new Uint8Array(64 * 1024).fill(42))
    await act(async () => {
      for (let seq = 0; seq < 17; seq++) {
        transport.handlePush({ type: 'ui_stream_chunk', stream_id: 'file', seq, data_b64: chunk })
      }
      transport.handlePush({ type: 'ui_stream_end', stream_id: 'file' })
    })
    await waitFor(() => expect(clickedDownloads).toHaveLength(1))
    expect(URL.createObjectURL).toHaveBeenCalledWith(expect.objectContaining({ size: 17 * 64 * 1024 }))
    expect(clickedDownloads).toEqual([{ href: 'blob:file-1', download: 'big-audio.mp3' }])
  })

  it.each([
    ['small.txt', 1_048_576, true],
    ['large.txt', 1_048_577, false],
    ['spoofed.pdf', 42, false],
    ['bundle.zip', 42, false],
    ['wrong.HTML', 42, false],
    ['wrong.htm', 42, false],
  ] as const)('enforces the preview limit and active extensions for %s', async (name, size, preview) => {
    const text = vi.fn(async () => 'preview')
    const blob = Object.assign(new Blob([new Uint8Array(size)], { type: 'text/plain' }), { text })
    await openFile(name, 'text/plain', blob)
    expect(Boolean(screen.queryByRole('dialog'))).toBe(preview)
    expect(text).toHaveBeenCalledTimes(preview ? 1 : 0)
    expect(clickedDownloads.map(x => x.download)).toEqual(preview ? [] : [name])
  })

  it('never executes or previews HTML inline — Aç triggers safe download instead', async () => {
    mockedAxios.get
      .mockResolvedValueOnce({
        data: { id: ID, name: 'page.html', caption: '', mime: 'text/html', size: 128, kind: 'file' },
      })
      .mockResolvedValueOnce({
        data: new Blob(['<script>window.__xss=1</script>'], { type: 'text/html' }),
      })

    show(`[📎 page.html](gamachine-file:${ID})`)
    await flush()

    fireEvent.click(screen.getByRole('button', { name: 'Aç: page.html' }))
    await flush()

    expect(document.querySelector('iframe')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect((window as any).__xss).toBeUndefined()
    expect(clickedDownloads).toEqual([{ href: 'blob:file-1', download: 'page.html' }])
  })

  it('opens plain text files in a safe escaped preview modal and closes on Escape', async () => {
    const txtBlob = new Blob(['<b>not html</b>\nline 2'], { type: 'text/plain' })
    // jsdom Blob may lack .text() in some versions; ensure it works cleanly
    if (typeof (txtBlob as any).text !== 'function') {
      ;(txtBlob as any).text = async () => '<b>not html</b>\nline 2'
    }
    mockedAxios.get
      .mockResolvedValueOnce({
        data: { id: ID, name: 'readme.txt', caption: '', mime: 'text/plain', size: 22, kind: 'file' },
      })
      .mockResolvedValueOnce({ data: txtBlob })

    show(`[📎 readme.txt](gamachine-file:${ID})`)
    await flush()

    fireEvent.click(screen.getByRole('button', { name: 'Aç: readme.txt' }))
    await flush()

    const dialog = screen.getByRole('dialog')
    expect(dialog.querySelector('pre')?.textContent).toBe('<b>not html</b>\nline 2')
    expect(dialog.querySelector('b')).toBeNull()

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('shows a quiet missing state on 404 without broken action buttons', async () => {
    mockedAxios.get.mockRejectedValueOnce({ response: { status: 404 } })

    show(`[📎 go\u202ene\u2069.pdf](gamachine-file:${ID})`)
    await flush()

    expect(screen.getByText('gone.pdf')).toBeTruthy()
    expect(screen.getByText('Dosya bulunamadı')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Kaydet/ })).toBeNull()
  })

  it('keeps image path (ChatFileImage) and normal/local links completely unchanged', async () => {
    const onOpenFile = vi.fn()
    mockedAxios.get.mockResolvedValueOnce({
      data: new Blob(['png'], { type: 'image/png' }),
    })

    show(`![ekran](gamachine-file:${ID})\n\n[docs](https://example.com) · [script](Assets/Player.cs)`, onOpenFile)
    await flush()

    // Image rendered as <img>, not as ChatFileCard
    expect(screen.getByRole('img').getAttribute('alt')).toBe('ekran')
    expect(document.querySelector('[data-chat-file-card]')).toBeNull()

    // External link stays <a href="https://...">
    const ext = screen.getByRole('link', { name: 'docs' })
    expect(ext.getAttribute('href')).toBe('https://example.com')

    // Local link calls onOpenFile
    const local = screen.getByRole('link', { name: 'script' })
    fireEvent.click(local)
    expect(onOpenFile).toHaveBeenCalledWith('Assets/Player.cs')
  })

  it('formats file sizes cleanly', () => {
    expect(formatFileSize(0)).toBe('0 B')
    expect(formatFileSize(512)).toBe('512 B')
    expect(formatFileSize(1536)).toBe('1.5 KB')
    expect(formatFileSize(15 * 1024)).toBe('15 KB')
    expect(formatFileSize(2.5 * 1024 * 1024)).toBe('2.5 MB')
  })
})
