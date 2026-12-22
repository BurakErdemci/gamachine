import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import React, { useState } from 'react'
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import axios from 'axios'
import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { useChat } from '../renderer/hooks/home/useChat'
import { useFileSystem } from '../renderer/hooks/home/useFileSystem'
import { addDecision, decisionsOf, resetDecisionsForTests } from '../renderer/lib/decisions'
import { cevir } from '../renderer/lib/i18n'
import { keepLiveFacts } from '../renderer/lib/liveFacts'
import type { AIConfig, Message, ToolCallEntry, UserData } from '../renderer/components/home/types'

const ipc = vi.hoisted(() => {
  const client = { invoke: vi.fn() }
  Object.defineProperty(window, 'ipc', { configurable: true, value: client })
  return client
})

const noop = () => {}
const USER: UserData = { id: 1, name: 'Local', sessionToken: 'token' }
const answer = (id = 1, more: Partial<Message> = {}): Message =>
  ({ id, role: 'assistant', content: 'The answer', smells: [], timestamp: '', ...more })
const decision = { key: 'old-gate', verdict: 'answered' as const, what: 'Preview', at: 10, steps: 0 }
const panel = (props: Partial<React.ComponentProps<typeof ChatPanel>> = {}) => (
  <ChatPanel messages={[answer()]} activeConvId={10} user={USER} loading={false} lang="tr"
    thinkingLevel="auto" workspacePath="/ws" handleExportToUnity={noop} pendingGenFiles={null}
    setPendingGenFiles={noop} pendingFix={null} setPendingFix={noop} openedFilePath={null}
    setCode={noop} refreshFileTree={noop} openFile={noop} sendMessage={noop}
    messagesEndRef={React.createRef()} ipc={ipc} showToast={noop} diffFile={null} setDiffFile={noop}
    pendingDelete={null} setPendingDelete={noop} pendingCommand={null} setPendingCommand={noop}
    onApproveCommand={async () => null} pendingQuestion={null} setPendingQuestion={noop}
    onAnswerQuestion={async () => null} deleteFile={async () => false} setIsTerminalOpen={noop}
    apiBase="/fixture" mcpGate={null} mcpWorkspaceMismatch={false} mcpOpenWorkspacePath={null}
    onMcpResolved={noop} {...props} />
)

const btn = (key: Parameters<typeof cevir>[0]) => screen.getByRole('button', { name: cevir(key) })
const line = () => screen.getByTestId('decision-line')
const settleClick = async (el: HTMLElement) => { await act(async () => { fireEvent.click(el) }) }
const cfg: AIConfig = { provider_type: 'subscription', api_key: '', model_name: 'fixture', thinking_level: 'off' }
let showToast: ReturnType<typeof vi.fn<(message: string, type: string) => void>>
const useFixtureChat = (user: UserData | null = null, api = '') => useChat(api, user, cfg, null, showToast, noop, name => name)
const adapter = axios.defaults.adapter
const response = (data: unknown) => Response.json(data)
const gateReply = (status: string) => vi.stubGlobal('fetch', vi.fn(async () => response({ status })))

beforeEach(() => {
  showToast = vi.fn()
  ipc.invoke.mockReset().mockResolvedValue([])
  resetDecisionsForTests()
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  axios.defaults.adapter = adapter
})

it('keeps a refused local delete available, reports it, and closes only after a successful retry', async () => {
  let accepted = false
  ipc.invoke.mockImplementation(async (channel: string) => channel === 'delete-file'
    ? { success: accepted, error: 'read only' }
    : [])
  const fs = renderHook(() => useFileSystem('', null, showToast))
  await act(async () => { await fs.result.current.selectWorkspace('/ws') })
  function Fixture() {
    const [card, setCard] = useState({ messageId: 1, path: 'Assets/A.cs' })
    return panel({ pendingDelete: card, setPendingDelete: setCard, deleteFile: fs.result.current.deleteFile })
  }
  render(<Fixture />)
  await settleClick(btn('deleteApproval.yes'))
  expect(showToast).toHaveBeenCalledWith(cevir('file.deleteError', { hata: 'read only' }), 'error')
  expect(screen.queryByTestId('decision-line')).toBeNull()
  expect(btn('deleteApproval.yes').getAttribute('aria-disabled')).toBeNull()
  accepted = true
  await settleClick(btn('deleteApproval.yes'))
  expect(line().dataset.verdict).toBe('approved')
  expect(screen.queryByTestId('delete-approval')).toBeNull()
})

it('reports a delete that cannot start without a workspace', async () => {
  const { result } = renderHook(() => useFileSystem('', null, showToast))
  await act(async () => { expect(await result.current.deleteFile('Assets/A.cs')).toBe(false) })
  expect(showToast).toHaveBeenCalledWith(cevir('file.deleteError', { hata: cevir('common.unknown') }), 'error')
  expect(ipc.invoke).not.toHaveBeenCalledWith('delete-file', expect.anything(), expect.anything())
})

it.each([
  ['{"passed":2,"fai', '2 senaryo geçti, sonucun kalanı gelmedi'],
  ['{"passed":2,"failed":1', '2 senaryo geçti, sonucun kalanı gelmedi'],
  ['{"passed":2', 'Kaç senaryonun geçtiği bilgisi gelmedi'],
])('keeps a partial scenario count out of the success headline (%s)', (data, title) => {
  const tool_calls: ToolCallEntry[] = [
    { id: 'step', tool: 'play_step', args: {}, success: true, output: '{"success":true,"data":{"errors":0,"frames_stepped":1}}' },
    { id: 'scenario', tool: 'run_playtest', args: {}, success: true, output: '{"success":true,"data":' + data },
  ]
  render(panel({ messages: [answer(1, { tool_calls })] }))
  const card = screen.getByTestId('playtest-card')
  expect(card.textContent).toContain(title)
  expect(card.textContent).not.toContain(cevir('play.clean'))
  expect(card.hasAttribute('data-bad')).toBe(false)
})

it('carries a decision-only answer across a stored reread and preserves stored facts', async () => {
  const stored = answer(22, { took_ms: 72, thinking: 'stored thinking' })
  axios.defaults.adapter = async config => ({
    config, status: 200, statusText: 'OK', headers: {}, data: config.url?.endsWith('/messages') ? [stored] : [],
  })
  gateReply('ok')
  const { result } = renderHook(() => useFixtureChat(USER, '/fixture'))
  act(() => {
    result.current.setActiveConvId(10)
    result.current.setMessages([answer()])
    addDecision(1, decision)
  })
  await act(async () => { await result.current.fetchMessages(10) })
  expect(result.current.messages[0]).toMatchObject({ id: 22, took_ms: 72, thinking: 'stored thinking' })
  render(panel({ messages: result.current.messages }))
  expect(line().textContent).toContain('Preview')
  expect(screen.getByRole('status').textContent).toBe('')
})

it('reserves exact answer ids before transferring facts between identical answers', () => {
  const earlier = answer(11)
  const later = answer(12)
  addDecision(earlier.id, decision)
  const rows = keepLiveFacts([answer(11, { thinking: 'First turn', took_ms: 420 }), later], [earlier, later])
  expect(rows[0]).toMatchObject({ id: 11, thinking: 'First turn', took_ms: 420 })
  expect(rows[1]).toBe(later)
  expect(decisionsOf(earlier.id)).toEqual([decision])
  expect(decisionsOf(later.id)).toEqual([])
})

it('keeps an unchanged answer without facts out of the text fallback', () => {
  const stored = answer(21)
  const unchanged = answer(12)
  addDecision(11, decision)
  const rows = keepLiveFacts([answer(11, { thinking: 'First turn' }), unchanged], [stored, unchanged])
  expect(rows[0]).toMatchObject({ id: 21, thinking: 'First turn' })
  expect(rows[1]).toBe(unchanged)
  expect(decisionsOf(stored.id)).toEqual([decision])
  expect(decisionsOf(unchanged.id)).toEqual([])
})

it('tracks each running chat from its own start and clears the start when it ends', () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-22T10:00:00Z'))
  function Fixture() {
    const chat = useFixtureChat()
    return <>
      {[10, 20].map(id => <button key={id} onClick={() => {
        chat.setActiveConvId(id)
        chat.setMessages([answer(id)])
        chat.setLoading(true)
      }}>{id}</button>)}
      <button onClick={() => chat.setLoading(false)}>End</button>
      <output data-testid="start">{chat.startedAt}</output>
      {panel({ messages: chat.messages, loading: chat.loading, activeConvId: chat.activeConvId, turnStartedAt: chat.startedAt })}
    </>
  }
  render(<Fixture />)
  fireEvent.click(screen.getByText('10'))
  act(() => { vi.advanceTimersByTime(5000) })
  expect(screen.getByTestId('now-line').textContent).toContain('0:05')
  fireEvent.click(screen.getByText('20'))
  expect(screen.getByTestId('now-line').textContent).toContain('0:00')
  act(() => { vi.advanceTimersByTime(3000) })
  fireEvent.click(screen.getByText('10'))
  expect(screen.getByTestId('now-line').textContent).toContain('0:08')
  fireEvent.click(screen.getByText('End'))
  expect(screen.getByTestId('start').textContent).toBe('')
})

it('carries the first turn start from the new-chat slot to the assigned conversation', async () => {
  const now = vi.spyOn(Date, 'now').mockReturnValue(1797933600000)
  let assign: () => void
  let finish: (response: Response) => void
  const stream = new Promise<Response>(resolve => { finish = resolve })
  axios.defaults.adapter = async config => {
    const creating = config.method === 'post' && config.url === '/fixture/conversations'
    if (creating) await new Promise<void>(resolve => { assign = resolve })
    return { config, data: creating ? { id: 30 } : [], status: 200, statusText: 'OK', headers: {} }
  }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/chat-stream')
    ? stream : Response.json({}, { status: 404 })))
  const { result } = renderHook(() => useFixtureChat(USER, '/fixture'))
  let sending: Promise<void>
  await act(async () => {
    sending = result.current.sendMessage('Start', '', 'tr', 'auto', 'off', noop, noop)
  })
  expect(result.current.activeConvId).toBeNull()
  expect(result.current.startedAt).toBe(1797933600000)
  now.mockReturnValue(1797933605000)
  await act(async () => { assign() })
  expect(result.current.activeConvId).toBe(30)
  expect(result.current.loading).toBe(true)
  expect(result.current.startedAt).toBe(1797933600000)
  await act(async () => {
    finish(new Response('data: {"type":"done"}\n\n'))
    await sending
  })
  expect(result.current.startedAt).toBeNull()
})

it.each([
  ['a recent start', -12_000, 12_000],
  ['a future start', 1000, 0],
  ['a start over a day old', -86_400_001, 0],
  ['a missing timestamp', undefined, 0],
] as const)('uses a plausible clock origin for a followed turn with %s', async (_case, offset, elapsed) => {
  const receivedAt = 1797933600000
  vi.spyOn(Date, 'now').mockReturnValue(receivedAt)
  let wake: ReadableStreamDefaultController<Uint8Array>
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (!url.endsWith('/wake-stream-all')) return response({ status: 'ok' })
    return new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        wake = controller
        options?.signal?.addEventListener('abort', () => controller.close(), { once: true })
      },
    }))
  }))
  const start = { kind: 'turn_start', seq: 1, ts: offset === undefined ? undefined : (receivedAt + offset) / 1000 }
  axios.defaults.adapter = async config => ({
    config, status: 200, statusText: 'OK', headers: {},
    data: config.url?.includes('/turn-events')
      ? { conversation_id: 10, epoch: 'fixture', gap: false, events: [start], last_seq: 1 }
      : [],
  })
  const { result } = renderHook(() => useFixtureChat(USER, '/fixture'))
  await act(async () => {
    await result.current.selectConversation({ id: 10, title: 'Fixture', created_at: '', updated_at: '' })
  })
  await act(async () => {
    wake.enqueue(new TextEncoder().encode('data: {"type":"turn_live","conversation_id":10,"kind":"turn_start","seq":1}\n\n'))
  })
  expect(result.current.loading).toBe(true)
  expect(result.current.startedAt).toBe(receivedAt - elapsed)
})

it('restarts the fallback clock when opening another chat without a start prop', () => {
  vi.useFakeTimers()
  const view = render(panel({ loading: true }))
  act(() => { vi.advanceTimersByTime(4000) })
  view.rerender(panel({ loading: true, activeConvId: 20 }))
  expect(screen.getByTestId('now-line').textContent).toContain('0:00')
})

const QUESTION = { gateId: 'question', messageId: 1, questions: [{ question: 'Which?', options: [{ label: 'Preview' }] }] }
const COMMAND = { gateId: 'command', messageId: 1, command: 'echo local' }

function Gates({ kind, next = false }: { kind: 'question' | 'command'; next?: boolean }) {
  const chat = useFixtureChat()
  return <>
    <button onClick={() => {
      if (kind === 'question' || next) chat.setPendingQuestion(QUESTION)
      if (kind === 'command') chat.setPendingCommand(COMMAND)
    }}>Show card</button>
    {panel({ pendingQuestion: chat.pendingQuestion, pendingCommand: chat.pendingCommand,
      onAnswerQuestion: chat.answerQuestion, onApproveCommand: chat.approveCommand, showToast })}
    <div className="composer"><textarea aria-label="Compose" /></div>
  </>
}

it('keeps an expired answer as undelivered and focuses its replacement without scrolling', async () => {
  gateReply('gate_not_found')
  render(<Gates kind="question" />)
  fireEvent.click(screen.getByText('Show card'))
  fireEvent.click(screen.getByRole('button', { name: 'Preview' }))
  const send = btn('question.send')
  send.focus()
  const focus = vi.spyOn(HTMLElement.prototype, 'focus')
  await settleClick(send)
  expect(line().dataset.verdict).toBe('undelivered')
  expect(line().textContent).toContain('Preview')
  expect(document.activeElement).toBe(line())
  expect(line().tabIndex).toBe(-1)
  expect(focus).toHaveBeenCalledWith({ preventScroll: true })
  expect(showToast).toHaveBeenCalled()
})

it('records a lost command reply as uncertain', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('lost reply') }))
  render(<Gates kind="command" />)
  fireEvent.click(screen.getByText('Show card'))
  await settleClick(screen.getByText('Komutu Çalıştır'))
  expect(line().dataset.verdict).toBe('unsure')
  expect(line().textContent).toContain(COMMAND.command)
  expect(showToast).toHaveBeenCalled()
})

it('hands focus back to the composer when another device closed the card first', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response({ status: 'already_answered', by: 'desktop', decision: 'approve' })))
  render(<Gates kind="command" />)
  fireEvent.click(screen.getByText('Show card'))
  const approve = screen.getByText('Komutu Çalıştır').closest('button')!
  approve.focus()
  await settleClick(approve)
  expect(screen.queryByTestId('decision-line')).toBeNull()
  expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Compose' }))
})

it('hands focus to the next waiting card itself, so a repeated Enter answers nothing', async () => {
  gateReply('already_answered')
  render(<Gates kind="command" next />)
  fireEvent.click(screen.getByText('Show card'))
  const approve = screen.getByText('Komutu Çalıştır').closest('button')!
  approve.focus()
  await settleClick(approve)
  expect(screen.queryByTestId('decision-line')).toBeNull()
  const next = screen.getByRole('button', { name: 'Preview' }).closest('.approval')
  expect(next).not.toBeNull()
  expect(document.activeElement).toBe(next)
})

it('keeps a failed MCP rejection in the chat with the attempted choice and the warning', async () => {
  gateReply('gate_expired')
  function Fixture() {
    const [gate, setGate] = useState({ gateId: 'mcp', tool: 'bash', workspacePath: '/ws' })
    return panel({ pendingCommand: { ...COMMAND, gateId: 'mcp', messageId: -999 }, mcpGate: gate,
      showToast, onMcpResolved: () => setGate(null) })
  }
  render(<Fixture />)
  await settleClick(screen.getByText('İptal'))
  expect(line().dataset.verdict).toBe('undelivered')
  expect(line().textContent).toContain(COMMAND.command)
  expect(showToast).toHaveBeenCalled()
})

it('makes one polite announcement for a new decision while leaving a historical line quiet', async () => {
  gateReply('ok')
  addDecision(1, decision)
  render(<Gates kind="command" />)
  expect(screen.getByRole('status').textContent).toBe('')
  fireEvent.click(screen.getByText('Show card'))
  await settleClick(screen.getByText('Komutu Çalıştır'))
  expect(screen.getAllByRole('status')).toHaveLength(1)
  expect(screen.getByRole('status').getAttribute('aria-live')).toBe('polite')
  expect(screen.getByRole('status').textContent).toBe(`Onaylandı · ${COMMAND.command}`)
  expect(screen.getAllByTestId('decision-line')).toHaveLength(2)
})

it('forgets every decision in a removed chat and its branches, and keeps the other chats', async () => {
  axios.defaults.adapter = async config => ({
    config, status: 200, statusText: 'OK', headers: {},
    data: config.method === 'delete' ? { deleted_ids: [10, 11] } : [],
  })
  const { result } = renderHook(() => useFixtureChat(USER))
  for (const [chat, ids] of [[10, [1, 2]], [11, [3]], [12, [4]]] as const) {
    act(() => {
      result.current.setActiveConvId(chat)
      result.current.setMessages(ids.map(id => answer(id)))
      ids.forEach(id => addDecision(id, decision))
    })
  }
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  await act(async () => { await result.current.deleteConversation({ stopPropagation: noop } as any, 10) })
  expect([1, 2, 3, 4].map(id => decisionsOf(id).length)).toEqual([0, 0, 0, 1])
})

it.each(['bulk', 'one'])('writes only the selected files and names only completed writes (%s)', async mode => {
  const files = ['written.cs', 'skipped.cs', 'pending.cs'].map(name => ({ name, suggestedPath: name, code: name }))
  ipc.invoke.mockImplementation(async (channel: string) => channel === 'write-file' ? { success: true } : [])
  function Fixture() {
    const [card, setCard] = useState({ messageId: 1, files })
    return panel({ pendingGenFiles: card, setPendingGenFiles: setCard })
  }
  render(<Fixture />)
  await settleClick(btn('approval.apply'))
  await settleClick(btn('approval.skip'))
  await settleClick(btn(mode === 'bulk' ? 'approval.approveAll' : 'approval.apply'))
  expect(ipc.invoke.mock.calls.filter(([channel]) => channel === 'write-file').map(([, path]) => path))
    .toEqual(['written.cs', 'pending.cs'])
  expect(line().textContent).toContain('written.cs, pending.cs')
  expect(line().textContent).not.toContain('skipped.cs')
})

it('reads a chat again although an earlier answer has no text at all', () => {
  const live = [answer(900, { content: null as any }), answer(901, { took_ms: 5 })]
  const stored = [answer(1, { content: 'Another answer' }), answer(2)]
  expect(keepLiveFacts(live, stored).map(m => m.took_ms)).toEqual([undefined, 5])
})
