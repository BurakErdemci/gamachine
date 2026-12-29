import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { QueuedMessages } from '../renderer/components/home/QueuedMessages'
import { AnimatedChatInput, ComposerDraftContext } from '../renderer/components/ui/animated-ai-chat'
import { aktifDilAyarla } from '../renderer/lib/i18n'

vi.mock('@monaco-editor/react', () => ({
  default: () => null, DiffEditor: () => null, Editor: () => null,
  loader: { config: () => {}, init: () => Promise.resolve({}) },
}))

const src = 'data:image/png;base64,AA=='
const draft = 'Please review this screenshot'

beforeEach(() => aktifDilAyarla('en'))
afterEach(() => {
  cleanup()
  aktifDilAyarla('tr')
})

function composer() {
  const send = vi.fn()
  const stop = vi.fn()
  const drafts = new Map([['new', { text: draft, attachments: [
    { type: 'image' as const, name: 'scene.png', data: src },
  ] }]])
  const view = render(
    <ComposerDraftContext.Provider value={drafts}>
      <AnimatedChatInput value="" setValue={vi.fn()} onSendMessage={send} isLoading onStop={stop} />
    </ComposerDraftContext.Provider>,
  )
  return { ...view, send, stop, drafts }
}

describe('picture thumbnails', () => {
  it('enlarges composer pictures and keeps the draft, attachment and caret on scoped Escape', () => {
    const { stop, drafts } = composer()
    const box = screen.getByRole('textbox') as HTMLTextAreaElement
    box.focus()
    box.setSelectionRange(7, 13)
    const opener = screen.getByRole('button', { name: 'Enlarge image: scene.png' })
    fireEvent.click(opener)
    const dialog = screen.getByRole('dialog', { name: 'scene.png' })
    expect(within(dialog).getByRole('img').getAttribute('src')).toBe(src)
    expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Close' }))

    // Even if another element gained focus, Escape belongs to the open lightbox.
    box.focus()
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(opener)
    expect(stop).not.toHaveBeenCalled()
    expect(box.value).toBe(draft)
    expect([box.selectionStart, box.selectionEnd]).toEqual([7, 13])
    expect(drafts.get('new')?.attachments[0].data).toBe(src)
    expect(opener.isConnected).toBe(true)
  })

  it('traps Tab and Shift+Tab inside an enlarged picture, including when focus starts outside', () => {
    composer()
    const outside = screen.getByRole('textbox')
    const opener = screen.getByRole('button', { name: 'Enlarge image: scene.png' })
    fireEvent.click(opener)
    const close = within(screen.getByRole('dialog')).getByRole('button', { name: 'Close' })
    for (const shiftKey of [false, true]) {
      expect(fireEvent.keyDown(close, { key: 'Tab', shiftKey })).toBe(false)
      expect(document.activeElement).toBe(close)
      outside.focus()
      expect(fireEvent.keyDown(outside, { key: 'Tab', shiftKey })).toBe(false)
      expect(document.activeElement).toBe(close)
    }
    fireEvent.keyDown(close, { key: 'Escape' })
    expect(document.activeElement).toBe(opener)
  })

  it('enlarges a picture from a sent user message and returns focus on close', () => {
    const noop = vi.fn()
    const view = render(<ChatPanel
      messages={[{ id: 1, role: 'user', content: 'Look', images: [src], smells: [], timestamp: 't' }]}
      activeConvId={7} user={null} loading={false} lang="en" thinkingLevel="auto" workspacePath="/ws"
      handleExportToUnity={noop} pendingGenFiles={null} setPendingGenFiles={noop}
      pendingFix={null} setPendingFix={noop} openedFilePath={null} setCode={noop}
      refreshFileTree={noop} openFile={noop} sendMessage={noop} messagesEndRef={React.createRef<HTMLDivElement>()}
      ipc={{ invoke: noop }} showToast={noop} diffFile={null} setDiffFile={noop}
      pendingDelete={null} setPendingDelete={noop} pendingCommand={null} setPendingCommand={noop}
      onApproveCommand={async () => null} pendingQuestion={null} setPendingQuestion={noop}
      onAnswerQuestion={async () => {}} deleteFile={async () => false} setIsTerminalOpen={noop}
      apiBase="" mcpGate={null} mcpWorkspaceMismatch={false} mcpOpenWorkspacePath={null} onMcpResolved={noop}
    />)
    const opener = screen.getByRole('button', { name: 'Enlarge image: Image 1' })
    fireEvent.click(opener)
    const dialog = screen.getByRole('dialog', { name: 'Image 1' })
    expect(view.container.contains(dialog)).toBe(false)
    expect(within(dialog).getByRole('img').getAttribute('src')).toBe(src)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(document.activeElement).toBe(opener)
  })

  it('uses native button activation on Enter without sending the composer', () => {
    const { send } = composer()
    const opener = screen.getByRole('button', { name: 'Enlarge image: scene.png' }) as HTMLButtonElement
    expect(opener.type).toBe('button')
    opener.focus()
    // jsdom does not perform the browser's default key activation; dispatch that click explicitly.
    expect(fireEvent.keyDown(opener, { key: 'Enter' })).toBe(true)
    fireEvent.click(opener, { detail: 0 })
    expect(screen.getByRole('dialog', { name: 'scene.png' })).toBeTruthy()
    expect(send).not.toHaveBeenCalled()
  })

  it('removes the attachment without opening its lightbox', async () => {
    const { container } = composer()
    const remove = container.querySelector<HTMLButtonElement>('.composer-att-x')!
    fireEvent.click(remove)
    await waitFor(() => expect(container.querySelector('.composer-att')).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole<HTMLTextAreaElement>('textbox').value).toBe(draft)
  })

  it('enlarges queue pictures without removing the message and restores focus on backdrop close', () => {
    const remove = vi.fn()
    render(<QueuedMessages items={[{ client_id: 'one', state: 'waiting', id: 1, text: 'queued', images: [src] }]} onRemove={remove} />)
    const opener = screen.getByRole('button', { name: 'Enlarge image: Image 1' })
    fireEvent.click(opener)
    const dialog = screen.getByRole('dialog', { name: 'Image 1' })
    expect(within(dialog).getByRole('img').getAttribute('src')).toBe(src)
    fireEvent.click(dialog)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(opener)
    expect(remove).not.toHaveBeenCalled()
  })
})
