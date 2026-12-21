import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('axios', () => ({ default: {
  get: vi.fn(), post: vi.fn(), defaults: { headers: { common: {} } },
} }))

import axios from 'axios'
import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { HelperPane } from '../renderer/components/home/HelperPane'
import { useChat } from '../renderer/hooks/home/useChat'
import { useMCPApproval } from '../renderer/hooks/home/useMCPApproval'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import { aktifDilAyarla } from '../renderer/lib/i18n'
import { closeAnsweredCard } from '../renderer/lib/remoteControl'

const API = 'http://test'
const USER = { id: 1, sessionToken: 'token' } as any
const CONFIG = { provider_type: 'subscription', model_name: 'claude-opus-5' } as any
const command = {
  kind: 'command', tool: 'Bash', command: 'echo report > scratch.txt',
  risk_reason: 'shell_unknown', risk_detail: 'output is redirected',
  conversation_id: 40, parent_conversation_id: 12, agent_label: 'builder (Claude)',
}
const question = {
  kind: 'question', tool: 'AskUserQuestion', conversation_id: 41, parent_conversation_id: 12,
  agent_label: 'reviewer (Claude)', questions: [{ question: 'Which output?', options: [
    { label: 'Summary', description: 'Keep only the verdict' }, { label: 'Full' },
  ] }],
}
const helper = {
  agent_id: '41', chat_id: 41, name: 'reviewer', model_name: 'Claude',
  provider_type: 'subscription', status: 'running',
} as Helper

const noop = () => {}
const suggest = (name: string) => name
const showToast = vi.fn()
const openHelper = vi.fn()
const posts = vi.fn()
const host = { get: vi.fn().mockResolvedValue({ data: [] }) }
const threadEnd = React.createRef<HTMLDivElement>()
let pending: Record<string, any>
let current: { chat: ReturnType<typeof useChat>; mcp: ReturnType<typeof useMCPApproval> }

const Harness = ({ own = false, pane = false }: { own?: boolean; pane?: boolean }) => {
  const chat = useChat(API, USER, CONFIG, '/workspace', showToast, noop, suggest)
  const [asking, setAsking] = React.useState<number[]>([])
  const mcp = useMCPApproval({
    API, enabled: false, workspacePath: null,
    setPendingGenFiles: noop, setPendingDelete: noop,
    setPendingCommand: chat.setPendingCommand, setPendingFix: chat.setPendingFix,
    screenConvId: chat.activeConvId, onOwnersChange: chat.setBridgeGates, onHelperAsking: setAsking,
  })
  current = { chat, mcp }
  return <>
    <ChatPanel {...({
      messages: own ? [{ id: 9, role: 'assistant', content: 'Approval required' }] : [],
      activeConvId: chat.activeConvId, user: USER, loading: false, lang: 'en', workspacePath: '/workspace',
      messagesEndRef: threadEnd, showToast, refreshFileTree: noop, setPendingGenFiles: noop, setPendingDelete: noop,
      pendingCommand: own ? { messageId: 9, gateId: 'own', command: 'own command details' } : chat.pendingCommand,
      setPendingCommand: chat.setPendingCommand, setPendingFix: chat.setPendingFix,
      onApproveCommand: chat.approveCommand, onAnswerQuestion: chat.answerQuestion,
      mcpGate: mcp.activeGate, onMcpResolved: mcp.resolveActiveGate, onOpenHelper: openHelper, apiBase: API,
      mcpWorkspaceMismatch: false, mcpOpenWorkspacePath: null,
    } as any)} />
    {pane && <HelperPane API={API} helper={helper} parentId={chat.activeConvId}
      http={host} asking={new Set(asking)} onStop={noop}
      onShowApproval={() => void mcp.poll(helper.chat_id)} />}
  </>
}

const poll = () => act(async () => { await current.mcp.poll() })
const open = (id: number) => act(async () => { await current.chat.selectConversation({ id } as any) })

beforeEach(() => {
  pending = {}
  posts.mockReset()
  openHelper.mockReset()
  aktifDilAyarla('en')
  vi.mocked(axios.get).mockImplementation(async (url: string) =>
    ({ data: url.endsWith('/mcp-pending') ? { pending } : [] }))
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posts(url, JSON.parse(String(init.body)), init.headers)
      const id = url.split('/').at(-1)!
      const exists = id in pending
      delete pending[id]
      return { ok: true, status: 200, json: async () => ({ status: exists ? 'ok' : 'gate_not_found' }) }
    }
    return { ok: false, status: 404 }
  }))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  aktifDilAyarla('tr')
})

describe('desktop helper command and question cards', () => {
  it('marks the parent off-screen and answers both queued cards via their own endpoints', async () => {
    pending = { cmd: command, ask: question }
    render(<Harness />)
    await open(2)
    await poll()
    expect(current.chat.convStatus[12]).toBe('awaiting')
    expect(screen.queryByTestId('command-approval')).toBeNull()
    expect(screen.queryByTestId('question-approval')).toBeNull()

    await open(12)
    await poll()
    expect(screen.getByTestId('command-approval').textContent).toContain(command.command)
    expect(screen.getByTestId('command-approval').textContent).toContain('output is redirected')
    expect(screen.getByTestId('approval-source').textContent).toBe('builder (Claude) asks')
    expect(screen.queryByTestId('question-approval')).toBeNull()
    fireEvent.click(screen.getByTestId('approval-open-helper'))
    expect(openHelper).toHaveBeenCalledWith({ chatId: 40 })
    fireEvent.click(screen.getByRole('button', { name: 'Run Command' }))
    await waitFor(() => expect(screen.queryByTestId('command-approval')).toBeNull())
    expect(posts).toHaveBeenNthCalledWith(1, `${API}/command-approval/cmd`, { approved: true },
      expect.objectContaining({ 'X-Session-Token': 'token' }))

    await poll()
    expect(screen.getByTestId('approval-source').textContent).toBe('reviewer (Claude) asks')
    expect(screen.getByText('Which output?')).toBeTruthy()
    expect(screen.getByText('Keep only the verdict')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Summary/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(screen.queryByTestId('question-approval')).toBeNull())
    expect(posts).toHaveBeenNthCalledWith(2, `${API}/question-answer/ask`,
      { answers: { 'Which output?': 'Summary' } }, expect.objectContaining({ 'X-Session-Token': 'token' }))
    await poll()
    expect(current.chat.convStatus[12]).not.toBe('awaiting')
  })

  it('opens a queued card from the helper pane and removes it when answered elsewhere', async () => {
    pending = { cmd: command, ask: question }
    render(<Harness pane />)
    await open(12)
    await poll()
    expect(screen.getByTestId('command-approval')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show card in main chat' }))
    await screen.findByTestId('question-approval')
    expect(screen.getAllByTestId('question-approval')).toHaveLength(1)
    delete pending.ask
    act(() => { expect(closeAnsweredCard('ask')).toBe(true) })
    expect(screen.queryByTestId('question-approval')).toBeNull()
    await poll()
    expect(screen.queryByRole('button', { name: 'Show card in main chat' })).toBeNull()
    expect(screen.getByTestId('command-approval')).toBeTruthy()
    pending = {}
    await poll()
    expect(screen.queryByTestId('command-approval')).toBeNull()
    expect(posts).not.toHaveBeenCalled()
  })

  it('keeps the normal in-stream card as the sole copy', async () => {
    pending = { own: { kind: 'command', conversation_id: 12, command: 'own command details' } }
    render(<Harness own />)
    await open(12)
    await poll()
    expect(current.mcp.activeGate).toBeNull()
    expect(screen.getAllByTestId('command-approval')).toHaveLength(1)
    expect(screen.getByTestId('command-approval').textContent).toContain('own command details')
  })
})
