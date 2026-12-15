/**
 * Files an agent shares in the chat (its `send_file` tool).
 * The message holds `[📎 name](gamachine-file:<id>)`; MarkdownRenderer routes it
 * to ChatFileCard while keeping `![caption](gamachine-file:<id>)` on ChatFileImage
 * and regular/workspace links untouched.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, act, fireEvent } from '@testing-library/react'

vi.mock('axios', () => {
  const get = vi.fn()
  return { default: { post: vi.fn(), get, delete: vi.fn(), put: vi.fn() }, get }
})

import axios from 'axios'
import { resetChatFilesForTests, formatFileSize } from '../renderer/components/home/ChatFileCard'
import { resetChatImagesForTests } from '../renderer/components/home/ChatFileImage'
import { MarkdownRenderer } from '../renderer/components/home/MarkdownRenderer'
import { aktifDilAyarla } from '../renderer/lib/i18n'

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

describe('ChatFileCard & markdown link routing', () => {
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
    })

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
    expect(screen.getByRole('button', { name: 'Aç: rapor.pdf' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Kaydet: rapor.pdf' })).toBeTruthy()
    expect(mockedAxios.get).toHaveBeenCalledTimes(1)
    expect(mockedAxios.get).toHaveBeenCalledWith(`${API}/chat-files/${ID}/meta`)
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
    const fetchMock = vi.fn(async () => ({
      ok: true,
      status: 200,
      blob: async () => new Blob(['ID3-audio-bytes'], { type: 'audio/mpeg' }),
    }))
    vi.stubGlobal('fetch', fetchMock)

    show(`[📎 big-audio.mp3](gamachine-file:${ID})`)
    await flush()

    fireEvent.click(screen.getByRole('button', { name: 'Kaydet: big-audio.mp3' }))
    await flush()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(`remote://backend/chat-files/${ID}/stream`)
    expect(clickedDownloads).toEqual([{ href: 'blob:file-1', download: 'big-audio.mp3' }])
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

    show(`[📎 gone.pdf](gamachine-file:${ID})`)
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
