import React, { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import axios from 'axios'
import { AnimatedChatInput, ComposerDraftContext, type ComposerDraft } from '../renderer/components/ui/animated-ai-chat'
import { LangContext, ceviriUygula, tr, en, type Lang } from '../renderer/lib/i18n'
import { useChat } from '../renderer/hooks/home/useChat'
import type { PhoneChatSizeError } from '../renderer/lib/chatRequest'

vi.mock('axios', () => {
  const post = vi.fn()
  const get = vi.fn()
  const del = vi.fn()
  const put = vi.fn()
  return { default: { post, get, delete: del, put }, post, get }
})

const mockedAxios = axios as unknown as { post: ReturnType<typeof vi.fn>; get: ReturnType<typeof vi.fn> }

afterEach(() => {
  cleanup()
  delete (window as any).ipc
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function Host({ onSendMessage, onTakeBack }: Pick<React.ComponentProps<typeof AnimatedChatInput>, 'onSendMessage' | 'onTakeBack'>) {
  const [value, setValue] = useState('')
  return <AnimatedChatInput value={value} setValue={setValue} onSendMessage={onSendMessage} isLoading={false} onTakeBack={onTakeBack} />
}

function makeSizedFile(name: string, size: number, type = 'application/octet-stream'): File {
  const f = new File(['x'], name, { type })
  Object.defineProperty(f, 'size', { value: size })
  return f
}

describe('composer user file attachments', () => {
  it('allows any file type in the hidden file picker', () => {
    const { container } = render(<Host onSendMessage={vi.fn()} />)
    const input = container.querySelector('input[type="file"]') as HTMLInputElement
    expect(input).not.toBeNull()
    expect(input.getAttribute('accept')).toBeNull()
  })

  it('keeps path for non-image files on desktop and sends in files field without altering text', () => {
    ;(window as any).ipc = { pathForFile: (f: File) => `C:\\docs\\${f.name}` }
    const onSendMessage = vi.fn()
    const { container } = render(<Host onSendMessage={onSendMessage} />)
    const box = screen.getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'review spec' } })

    const input = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['# spec'], 'spec.md', { type: 'text/markdown' })
    fireEvent.change(input, { target: { files: [file] } })

    expect(container.querySelectorAll('.composer-att')).toHaveLength(1)
    fireEvent.keyDown(box, { key: 'Enter' })

    expect(onSendMessage).toHaveBeenCalledTimes(1)
    expect(onSendMessage.mock.calls[0][0]).toBe('review spec')
    expect(onSendMessage.mock.calls[0][0]).not.toContain('[File Attached:')
    expect(onSendMessage.mock.calls[0][3]).toEqual([{ name: 'spec.md', path: 'C:\\docs\\spec.md' }])
  })

  it('reads non-image files as data-URI when no path is available (phone/browser)', async () => {
    const onSendMessage = vi.fn()
    const { container } = render(<Host onSendMessage={onSendMessage} />)
    const box = screen.getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'from phone' } })

    fireEvent.drop(box, {
      dataTransfer: {
        getData: () => '',
        files: [new File(['hello data'], 'note.txt', { type: 'text/plain' })],
      },
    })

    expect(container.querySelectorAll('.composer-att')).toHaveLength(1)
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30))
    })

    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage).toHaveBeenCalledTimes(1)
    expect(onSendMessage.mock.calls[0][0]).toBe('from phone')
    expect(onSendMessage.mock.calls[0][3]).toHaveLength(1)
    expect(onSendMessage.mock.calls[0][3][0].name).toBe('note.txt')
    expect(onSendMessage.mock.calls[0][3][0].data).toMatch(/^data:text\/plain;base64,/)
  })

  it('handles paste of non-image files like drop', () => {
    ;(window as any).ipc = { pathForFile: (f: File) => `C:\\clip\\${f.name}` }
    const onSendMessage = vi.fn()
    const { container } = render(<Host onSendMessage={onSendMessage} />)
    const box = screen.getByRole('textbox') as HTMLTextAreaElement
    const file = new File(['abc'], 'pasted.json', { type: 'application/json' })

    fireEvent.paste(box, {
      clipboardData: {
        items: [{ kind: 'file', type: 'application/json', getAsFile: () => file }],
        files: [file],
      },
    })

    expect(container.querySelectorAll('.composer-att')).toHaveLength(1)
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage).toHaveBeenCalledTimes(1)
    expect(onSendMessage.mock.calls[0][3]).toEqual([{ name: 'pasted.json', path: 'C:\\clip\\pasted.json' }])
  })

  it('preserves native paste of text and attaches only the image file from a mixed clipboard', async () => {
    const onSendMessage = vi.fn()
    const { container } = render(<Host onSendMessage={onSendMessage} />)
    const box = screen.getByRole('textbox')
    const image = new File(['image'], 'table.png', { type: 'image/png' })
    const asString = vi.fn()
    const defaultAllowed = fireEvent.paste(box, { clipboardData: {
      getData: (kind: string) => kind === 'text/plain' ? 'A\tB' : '',
      items: [
        { kind: 'string', type: 'text/plain', getAsFile: asString },
        { kind: 'string', type: 'image/png', getAsFile: asString },
        { kind: 'file', type: 'image/png', getAsFile: () => image },
      ],
      files: [image],
    } })
    expect(defaultAllowed).toBe(true)
    expect(asString).not.toHaveBeenCalled()
    // jsdom does not perform the browser's default text insertion.
    fireEvent.change(box, { target: { value: 'A\tB' } })
    await waitFor(() => expect(container.querySelector('.composer-att img')?.getAttribute('src')).toMatch(/^data:image\/png/))
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage).toHaveBeenCalledWith('A\tB', ['data:image/png;base64,aW1hZ2U='], [], undefined)
  })

  it.each(['text/plain', 'image/png'])('blocks sending until the %s browser read finishes', async type => {
    let finish!: () => void
    const data = `data:${type};base64,eA==`
    vi.stubGlobal('FileReader', class {
      onload: ((event: any) => void) | null = null
      result: string | null = null
      readAsDataURL() {
        finish = () => {
          this.result = data
          this.onload?.({ target: this })
        }
      }
    })
    const onSendMessage = vi.fn()
    const { container } = render(<Host onSendMessage={onSendMessage} />)
    const box = screen.getByRole('textbox')
    fireEvent.change(box, { target: { value: 'keep this' } })
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(['x'], 'pending', { type })] },
    })
    const send = container.querySelector<HTMLButtonElement>('button[data-guide="composer-send"]')!
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage).not.toHaveBeenCalled()
    expect(send.disabled).toBe(true)
    expect((box as HTMLTextAreaElement).value).toBe('keep this')

    await act(async () => finish())
    expect(send.disabled).toBe(false)
    fireEvent.click(send)
    if (type === 'image/png') expect(onSendMessage.mock.calls[0][1]).toEqual([data])
    else expect(onSendMessage.mock.calls[0][3]).toEqual([{ name: 'pending', data }])
  })

  it('keeps a restored queued file visible and blocks an eleven-file send until one is removed', async () => {
    ;(window as any).ipc = { pathForFile: (f: File) => `C:\\docs\\${f.name}` }
    const onSendMessage = vi.fn()
    const queued = { client_id: '1', message: 'queued text', files: [{ name: 'queued.txt', path: 'C:\\docs\\queued.txt' }] }
    const onTakeBack = vi.fn(async () => [queued])
    const { container } = render(<Host onSendMessage={onSendMessage} onTakeBack={onTakeBack} />)
    const input = container.querySelector('input[type="file"]')!
    fireEvent.change(input, { target: { files: Array.from({ length: 10 }, (_, i) => new File(['x'], `${i}.txt`)) } })
    const box = screen.getByRole('textbox')
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    expect(onTakeBack).toHaveBeenCalledTimes(1)
    expect((box as HTMLTextAreaElement).value).toBe('queued text')
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage).not.toHaveBeenCalled()
    expect(container.querySelector('[data-file-error-note]')).not.toBeNull()
    expect(screen.getByText('queued.txt')).toBeDefined()

    fireEvent.click(container.querySelectorAll('.composer-att-x')[1])
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage.mock.calls[0][3]).toHaveLength(10)
    expect(onSendMessage.mock.calls[0][3]).toContainEqual(queued.files[0])
  })

  it('caps files at 10 per message and shows error in TR and EN', () => {
    const many = Array.from({ length: 12 }, (_, i) => new File(['x'], `f${i}.txt`, { type: 'text/plain' }))
    for (const lang of ['tr', 'en'] as Lang[]) {
      cleanup()
      ;(window as any).ipc = { pathForFile: (f: File) => `C:\\d\\${f.name}` }
      const onSendMessage = vi.fn()
      const { container } = render(
        <LangContext.Provider value={{ lang, setLang: () => {}, t: (k, v) => ceviriUygula(lang, k, v) }}>
          <Host onSendMessage={onSendMessage} />
        </LangContext.Provider>
      )
      const box = screen.getByRole('textbox')
      fireEvent.drop(box, { dataTransfer: { getData: () => '', files: many } })
      expect(container.querySelectorAll('.composer-att')).toHaveLength(10)
      const note = container.querySelector('[data-file-error-note]')
      expect(note).not.toBeNull()
      expect(note!.className).toContain('is-error')
      expect(note!.textContent).toBe(lang === 'tr' ? tr['composer.fileLimit'] : en['composer.fileLimit'])
      fireEvent.keyDown(box, { key: 'Enter' })
      expect(onSendMessage.mock.calls[0][3]).toHaveLength(10)
    }
  })

  it('rejects files over 30 MB on desktop with composer error note', () => {
    for (const lang of ['tr', 'en'] as Lang[]) {
      cleanup()
      ;(window as any).ipc = { pathForFile: (f: File) => `C:\\d\\${f.name}` }
      const onSendMessage = vi.fn()
      const { container } = render(
        <LangContext.Provider value={{ lang, setLang: () => {}, t: (k, v) => ceviriUygula(lang, k, v) }}>
          <Host onSendMessage={onSendMessage} />
        </LangContext.Provider>
      )
      const box = screen.getByRole('textbox')
      const oversized = makeSizedFile('huge.bin', 30 * 1024 * 1024 + 1)
      fireEvent.drop(box, { dataTransfer: { getData: () => '', files: [oversized] } })
      expect(container.querySelectorAll('.composer-att')).toHaveLength(0)
      const note = container.querySelector('[data-file-error-note]')
      expect(note).not.toBeNull()
      expect(note!.textContent).toBe(lang === 'tr' ? tr['composer.fileTooLarge'] : en['composer.fileTooLarge'])
    }
  })

  it('limits phone web remote files to 20 MB total raw bytes to stay under 32 MiB upload cap', () => {
    vi.stubGlobal('location', { protocol: 'https:', hostname: 'remote.example.com' })
    const onSendMessage = vi.fn()
    const { container } = render(
      <LangContext.Provider value={{ lang: 'en', setLang: () => {}, t: (k, v) => ceviriUygula('en', k, v) }}>
        <Host onSendMessage={onSendMessage} />
      </LangContext.Provider>
    )
    const box = screen.getByRole('textbox')
    const ok12 = makeSizedFile('part1.bin', 12 * 1024 * 1024)
    const extra10 = makeSizedFile('part2.bin', 10 * 1024 * 1024)
    fireEvent.drop(box, { dataTransfer: { getData: () => '', files: [ok12, extra10] } })
    expect(container.querySelectorAll('.composer-att')).toHaveLength(1)
    const note = container.querySelector('[data-file-error-note]')
    expect(note).not.toBeNull()
    expect(note!.textContent).toBe(en['composer.filePhoneLimit'])
  })

  it('keeps sidebar drag as [File Attached: path] without placing it into files', () => {
    const onSendMessage = vi.fn()
    render(<Host onSendMessage={onSendMessage} />)
    const box = screen.getByRole('textbox')
    fireEvent.change(box, { target: { value: 'check' } })
    fireEvent.drop(box, {
      dataTransfer: {
        getData: (t: string) =>
          t === 'application/x-gamachine-file'
            ? JSON.stringify({ path: 'Assets/Player.cs', name: 'Player.cs', isDirectory: false })
            : '',
        files: [],
      },
    })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onSendMessage).toHaveBeenCalledTimes(1)
    expect(onSendMessage.mock.calls[0][0]).toBe('check\n\n[File Attached: Assets/Player.cs]')
    expect(onSendMessage.mock.calls[0][3]).toBeUndefined()
  })

  it('includes files in POST /chat-stream JSON body via useChat.sendMessage', async () => {
    mockedAxios.get.mockResolvedValue({ data: { conversations: [], messages: [] } })
    mockedAxios.post.mockResolvedValue({ data: { id: 42 } })

    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
      if (String(url).endsWith('/chat-stream')) {
        const chunk = new TextEncoder().encode('data: {"type":"done","stop_reason":"complete"}\n\n')
        let readOnce = false
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                if (!readOnce) {
                  readOnce = true
                  return { done: false, value: chunk }
                }
                return { done: true }
              },
            }),
          },
        }
      }
      return { ok: true, body: { getReader: () => ({ read: async () => ({ done: true }) }) } }
    })
    vi.stubGlobal('fetch', fetchMock)

    const { result } = renderHook(() =>
      useChat('http://127.0.0.1:59999', { id: 1, name: 'u', sessionToken: 'tok' } as any,
        { provider_type: 'anthropic', model_name: 'claude-sonnet-4-6' } as any, '/ws', vi.fn(), vi.fn(), (s) => s)
    )

    const files = [{ name: 'doc.txt', data: 'data:text/plain;base64,aGk=' }]
    await act(async () => {
      await result.current.sendMessage(
        'see attached', '', 'en', 'auto', 'medium', vi.fn(), vi.fn(),
        undefined, false, undefined, 'user', 42, undefined, undefined, undefined, files,
      )
    })

    const chatCall = fetchMock.mock.calls.find(c => String(c[0]).endsWith('/chat-stream'))
    expect(chatCall).toBeDefined()
    const body = JSON.parse((chatCall![1] as RequestInit).body as string)
    expect(body.files).toEqual(files)
    expect(body.message).toBe('see attached')
  })

  it('uses the container path for a picked file and keeps byte-backed attachments', async () => {
    const hostPath = 'C:\\Game\\Assets\\level.json'
    const containerPath = '/workspace/Assets/level.json'
    const invoke = vi.fn(async (channel: string, path: string) =>
      channel === 'backend-workspace-path' && path === hostPath ? containerPath : null)
    ;(window as any).ipc = { invoke }
    const fetchMock = await sendWithChatHook({ files: [
      { name: 'level.json', path: hostPath },
      { name: 'notes.txt', data: 'data:text/plain;base64,eA==' },
    ] })
    const body = chatBody(fetchMock)
    expect(invoke).toHaveBeenCalledWith('backend-workspace-path', hostPath)
    expect(body.files).toEqual([
      { name: 'level.json', path: containerPath },
      { name: 'notes.txt', data: 'data:text/plain;base64,eA==' },
    ])
  })

  it('counts file data, image data and videos together against the phone request budget', async () => {
    vi.stubGlobal('location', { protocol: 'https:', hostname: 'remote.example.com' })
    const files = [{ name: 'file.bin', data: `data:application/octet-stream;base64,${'A'.repeat(20 * 1024 * 1024)}` }]
    const images = [`data:image/png;base64,${'A'.repeat(11 * 1024 * 1024)}`]
    const videos = [{ kind: 'url', url: `https://example.test/${'x'.repeat(1024 * 1024)}`, name: 'video' }]
    const withinBudget = await sendWithChatHook({ files, images })
    expect(chatBody(withinBudget).images).toHaveLength(1)
    const exceeded = await sendWithChatHook({ files, images, videos })
    expect(chatBody(exceeded)).toBeUndefined()
  })

  it.each([16, -16, 512])('keeps the editable phone draft when the full request exceeds the limit (partial body margin %i)', async (margin) => {
    vi.stubGlobal('location', { protocol: 'https:', hostname: 'remote.example.com' })
    mockedAxios.get.mockResolvedValue({ data: { conversations: [], messages: [] } })
    const fetchMock = vi.fn(async () => ({ ok: true, body: null }))
    vi.stubGlobal('fetch', fetchMock)
    const text = 'review this photo and file'
    const file = { name: 'note.bin', data: 'data:application/octet-stream;base64,' + 'A'.repeat(24 * 1024 * 1024) }
    const prefix = 'data:image/png;base64,'
    const baseBytes = new Blob([JSON.stringify({ message: text, images: [prefix], videos: [], files: [file] })]).size
    const image = prefix + 'A'.repeat(Math.floor((32 * 1024 * 1024 - baseBytes - margin) / 4) * 4)
    const drafts = new Map<string, ComposerDraft>([['42', { text, attachments: [
      { ...file, type: 'file', size: 18 * 1024 * 1024 },
      { name: 'photo.png', data: image, type: 'image' },
    ] }]])
    const send = vi.fn()
    function PhoneComposer() {
      const chat = useChat('http://127.0.0.1:59999', { id: 1, name: 'u', sessionToken: 'tok' } as any,
        { provider_type: 'anthropic', model_name: 'claude-sonnet-4-6' } as any, '/ws', vi.fn(), vi.fn(), name => name)
      return <LangContext.Provider value={{ lang: 'en', setLang: () => {}, t: (key, params) => ceviriUygula('en', key, params) }}>
        <ComposerDraftContext.Provider value={drafts}>
          <AnimatedChatInput value={chat.chatInput} setValue={chat.setChatInput} currentChatId={42} isLoading={false}
            onSendMessage={(message, images, videos, files) => new Promise<void | false | PhoneChatSizeError>(resolve => {
              send()
              void chat.sendMessage(message, 'x'.repeat(1024), 'en', 'auto', 'medium', vi.fn(), vi.fn(),
                images, false, videos, 'user', 42, undefined, undefined, undefined, files, resolve)
                .then(() => resolve(false))
            })} />
        </ComposerDraftContext.Provider>
      </LangContext.Provider>
    }

    const { container } = render(<PhoneComposer />)
    const box = screen.getByRole('textbox') as HTMLTextAreaElement
    const button = container.querySelector<HTMLButtonElement>('[data-send-button]')!
    await act(async () => fireEvent.click(button))
    expect(box.value).toBe(text)
    expect(drafts.get('42')?.attachments.map(attachment => attachment.name)).toEqual(['note.bin', 'photo.png'])
    expect(chatBody(fetchMock)).toBeUndefined()
    expect(send).toHaveBeenCalledTimes(margin === 512 ? 1 : 0)
    expect(container.querySelector('[data-file-error-note]')?.textContent).toMatch(/files.+32 MB/i)

    fireEvent.click(container.querySelector<HTMLButtonElement>('.composer-att-x')!)
    await act(async () => fireEvent.click(button))
    expect(chatBody(fetchMock)).toMatchObject({ message: text, images: [image] })
    expect(box.value).toBe('')
    expect(drafts.has('42')).toBe(false)
  })
})

function chatBody(fetchMock: ReturnType<typeof vi.fn>) {
  const call = fetchMock.mock.calls.find(c => String(c[0]).endsWith('/chat-stream'))
  return call ? JSON.parse((call[1] as RequestInit).body as string) : undefined
}

async function sendWithChatHook({ files, images, videos }: {
  files: Parameters<ReturnType<typeof useChat>['sendMessage']>[15], images?: string[], videos?: unknown[],
}) {
  mockedAxios.get.mockResolvedValue({ data: { conversations: [], messages: [] } })
  const fetchMock = vi.fn(async () => ({ ok: true, body: null }))
  vi.stubGlobal('fetch', fetchMock)
  const { result, unmount } = renderHook(() =>
    useChat('http://127.0.0.1:59999', { id: 1, name: 'u', sessionToken: 'tok' } as any,
      { provider_type: 'anthropic', model_name: 'claude-sonnet-4-6' } as any, '/ws', vi.fn(), vi.fn(), name => name))
  await act(async () => {
    await result.current.sendMessage('inspect', '', 'en', 'auto', 'medium', vi.fn(), vi.fn(),
      images, false, videos, 'user', 42, undefined, undefined, undefined, files)
  })
  unmount()
  return fetchMock
}
