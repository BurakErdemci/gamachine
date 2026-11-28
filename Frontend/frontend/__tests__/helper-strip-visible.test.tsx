/**
 * The helpers strip must show whenever the open chat has a helper. Root cause: it was a child of
 * ChatPanel's `.thread-col`, so it vanished with ChatPanel (which draws nothing for a chat without
 * messages and no running turn, ChatPanel.tsx isChatEmpty) and, once its list was opened, scrolled
 * away with the thread (`.crew.is-expanded` was position: static). It now sits in home.tsx's
 * threadWrap, above the scroller, independent of ChatPanel.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import { readFileSync } from 'fs'
import { join } from 'path'

import { ChatPanel, isChatEmpty } from '../renderer/components/home/ChatPanel'
import { HelperStrip } from '../renderer/components/home/HelperStrip'
import type { Helper } from '../renderer/hooks/home/useHelpers'

afterEach(cleanup)

const helper: Helper = {
  agent_id: 'hammer-v2', chat_id: 176, name: 'HAMMER-V2', model_name: 'gpt-6.2-sol', provider_type: 'subscription',
  effort: 'medium', status: 'running', last_result: null, progress: null,
}

const panel = (messages: any[]) => render(<ChatPanel {...({
  messages, activeConvId: 7, user: { id: 1, name: 'b', sessionToken: 't' }, loading: false, lang: 'en',
  thinkingLevel: 'auto', workspacePath: '/ws', handleExportToUnity: vi.fn(),
  pendingGenFiles: null, setPendingGenFiles: vi.fn(), pendingFix: null, setPendingFix: vi.fn(),
  openedFilePath: null, setCode: vi.fn(), refreshFileTree: vi.fn(),
  openFile: vi.fn(), sendMessage: vi.fn(), messagesEndRef: React.createRef<HTMLDivElement>(),
  ipc: { invoke: vi.fn() }, showToast: vi.fn(), diffFile: null, setDiffFile: vi.fn(),
  pendingDelete: null, setPendingDelete: vi.fn(), pendingCommand: null, setPendingCommand: vi.fn(),
  onApproveCommand: vi.fn(), pendingQuestion: null, setPendingQuestion: vi.fn(),
  onAnswerQuestion: vi.fn(), deleteFile: vi.fn(), setIsTerminalOpen: vi.fn(), apiBase: 'http://x',
  mcpGate: null, mcpWorkspaceMismatch: false, mcpOpenWorkspacePath: null, onMcpResolved: vi.fn(),
  activity: null, helpers: [helper],
} as any)} />)

describe('helper strip placement', () => {
  it('ChatPanel draws nothing for an empty chat, so the strip cannot live inside it', () => {
    expect(isChatEmpty(7, 0, false, false)).toBe(true)
    const { container } = panel([])
    expect(container.innerHTML).toBe('')
  })

  it('ChatPanel no longer carries the strip; home draws it in the thread wrap above the scroller', () => {
    const home = readFileSync(join(__dirname, '../renderer/pages/home.tsx'), 'utf8')
    const wrap = home.slice(home.indexOf('const threadWrap'))
    expect(wrap.slice(0, wrap.indexOf('className="thread custom-scrollbar"'))).toContain('{helperStrip}')
    expect(home).not.toMatch(/helperStrip:/)
    const chat = readFileSync(join(__dirname, '../renderer/components/home/ChatPanel.tsx'), 'utf8')
    expect(chat).not.toContain('helperStrip')
  })

  it('the strip shows for one helper and stays while its list is opened', () => {
    render(<HelperStrip helpers={[helper]} fetchedAt={Date.now()} openAgentId="hammer-v2"
      onOpen={vi.fn()} onStop={vi.fn()} onStopAll={vi.fn()} />)
    expect(screen.getByTestId('helper-strip')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /all|Tümü/i }))
    expect(screen.getByTestId('helper-strip')).toBeTruthy()
    expect(screen.getByTestId('helper-list')).toBeTruthy()
  })

  it('the stylesheet pins the strip outside the scroller, not as a sticky thread child', () => {
    const css = readFileSync(join(__dirname, '../renderer/styles/gm/thread.css'), 'utf8')
    expect(css).toMatch(/\.thread-wrap > \.crew \{[^}]*flex: none/)
    expect(css).not.toContain('.thread-col > .crew')
  })
})
