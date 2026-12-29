import React from 'react'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import axios from 'axios'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { HelperRoom } from '../renderer/components/home/HelperRoom'
import { McpApprovalCards } from '../renderer/components/home/McpApprovalCards'
import { useChat } from '../renderer/hooks/home/useChat'
import { useMCPApproval, type McpActiveGate } from '../renderer/hooks/home/useMCPApproval'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import { addBrowserChips, takeBrowserChips } from '../renderer/lib/browserNotes'
import { resetCrewLogsForTests } from '../renderer/lib/crewLog'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }))

const API = 'http://test'
const chatId = 7
const user = { id: 1, name: 'user', sessionToken: 'test' }
const helper = {
  agent_id: '1', chat_id: 41, name: 'helper', model_name: 'gpt-6-luna',
  provider_type: 'subscription', effort: 'high', status: 'running', progress: null, pictures: [],
} as Helper
const messages = [
  { id: 1, role: 'user', content: 'start', smells: [], timestamp: '' },
  { id: 2, role: 'assistant', content: 'working', smells: [], timestamp: '' },
]
const panel = (over: Partial<React.ComponentProps<typeof ChatPanel>> = {}) => <ChatPanel {...({
  messages, activeConvId: chatId, user, loading: false, lang: 'tr', thinkingLevel: 'auto', workspacePath: '/ws',
  handleExportToUnity: vi.fn(), pendingGenFiles: null, setPendingGenFiles: vi.fn(), pendingFix: null, setPendingFix: vi.fn(),
  openedFilePath: null, setCode: vi.fn(), refreshFileTree: vi.fn(), openFile: vi.fn(), sendMessage: vi.fn(),
  messagesEndRef: React.createRef<HTMLDivElement>(), ipc: { invoke: vi.fn() }, showToast: vi.fn(), diffFile: null,
  setDiffFile: vi.fn(), pendingDelete: null, setPendingDelete: vi.fn(), pendingCommand: null, setPendingCommand: vi.fn(),
  onApproveCommand: vi.fn(), pendingQuestion: null, setPendingQuestion: vi.fn(), onAnswerQuestion: vi.fn(), deleteFile: vi.fn(),
  setIsTerminalOpen: vi.fn(), apiBase: API, mcpGate: null, mcpWorkspaceMismatch: false, mcpOpenWorkspacePath: '/ws',
  onMcpResolved: vi.fn(), activity: null, helpers: [helper], askingHelpers: new Set([helper.chat_id]),
  crew: {
    fetchedAt: Date.now(), onStop: vi.fn(), onStopAll: vi.fn(), onClear: vi.fn(), onBringCard: vi.fn(),
    opened: null, onClosed: vi.fn(), onTalk: vi.fn(), onRobots: vi.fn(),
  },
  ...over,
} as React.ComponentProps<typeof ChatPanel>)} />

const gate = (gateId: string, helperCard: McpActiveGate['helperCard']): McpActiveGate => ({
  gateId, tool: 'bash', workspacePath: '/ws', conversationId: chatId,
  helper: { chatId: helper.chat_id, label: 'helper (GPT)', parentId: chatId }, helperCard,
})
const questions = [
  { question: 'Which colour?', multiSelect: true, options: [{ label: 'Red' }, { label: 'Blue' }] },
  { question: 'Which finish?', options: [{ label: 'Matte' }] },
]
const paintGate = (id: string) => gate(id, { kind: 'question', questions })
const chatCard = () => within(screen.getByTestId('thread-col'))
const crewCard = () => within(screen.getByTestId('crew-card'))
const openCrew = () => fireEvent.click(document.querySelector('.crew-bot')!)
const closeCrew = () => fireEvent.keyDown(screen.getByTestId('crew-screen'), { key: 'Escape' })

let app: HTMLDivElement
const fetchMock = vi.fn()
beforeEach(() => {
  app = document.createElement('div')
  app.className = 'app'
  document.body.append(app)
  resetCrewLogsForTests()
  localStorage.clear()
  vi.mocked(axios.get).mockReset().mockResolvedValue({ data: [] })
  fetchMock.mockReset().mockImplementation(async (url: string, init?: RequestInit) => ({
    ok: true, status: 200, json: async () => url.endsWith('/queue')
      ? { id: 31, client_id: JSON.parse(String(init?.body)).client_id, state: 'waiting' }
      : { status: 'ok' },
    ...(url.endsWith('/chat-stream') || url.includes('/wake-stream')
      ? { body: { getReader: () => ({ read: () => new Promise(() => {}) }) } } : {}),
  }))
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  cleanup()
  app.remove()
  takeBrowserChips(chatId)
  vi.unstubAllGlobals()
})

const chatRequests = () => fetchMock.mock.calls.filter(([url]) => url.endsWith('/chat-stream'))
const addNote = () => addBrowserChips(chatId, [
  { key: 'n1', type: 'note', note: { id: 'n1', kind: 'area', comment: 'composer-only note' }, url: 'http://page', title: 'Page', tabId: 1 },
])
const mountChat = async () => {
  const hook = renderHook(() => useChat(API, user, { provider_type: 'api' } as Parameters<typeof useChat>[2], '/ws', vi.fn(), vi.fn(), n => n))
  await act(async () => { await hook.result.current.selectConversation({ id: chatId, title: 'Chat', created_at: '', updated_at: '' }) })
  const send = (words: string, _images?: unknown, _videos?: unknown, _files?: unknown, source?: 'crew') => {
    const dispatch = (onDispatch?: () => void) => hook.result.current.sendMessage(
      words, '', 'tr', 'balanced', 'medium', vi.fn(), vi.fn(), undefined, false, undefined,
      'user', undefined, words, undefined, undefined, undefined, onDispatch, undefined, source,
    )
    if (source !== 'crew') return dispatch()
    return new Promise<void | false>(resolve => {
      void dispatch(() => resolve()).then(() => resolve(false), () => resolve(false))
    })
  }
  render(panel({ sendMessage: send }))
  return { hook, send }
}
const crewSend = async (text: string) => {
  if (!screen.queryByTestId('crew-screen')) openCrew()
  // Words written while a helper stands in front go to that helper.
  fireEvent.click(document.querySelector('.cs-place[data-id="lead"] button')!)
  const field = within(screen.getByTestId('crew-screen')).getByRole('textbox')
  await act(async () => {
    fireEvent.change(field, { target: { value: text } })
    fireEvent.keyDown(field, { key: 'Enter' })
  })
}
const draft = 'half typed composer draft'

it('P1a keeps unsent composer text when the crew sends in an idle chat', async () => {
  const { hook } = await mountChat()
  act(() => hook.result.current.setChatInput(draft))
  await crewSend('Please slow down')
  expect(JSON.parse(chatRequests()[0][1].body).message).toContain('Please slow down')
  expect(hook.result.current.chatInput).toBe(draft)
})

it('P1b keeps unsent composer text and chips when the crew message queues', async () => {
  const { hook, send } = await mountChat()
  await act(async () => { void send('Start the turn') })
  act(() => hook.result.current.setChatInput(draft))
  addNote()
  await crewSend('Ask for a second pass')
  expect(hook.result.current.queue).toHaveLength(1)
  expect(hook.result.current.queue[0].text).toContain('Ask for a second pass')
  expect(hook.result.current.chatInput).toBe(draft)
  const queued = fetchMock.mock.calls.filter(([url]) => url.endsWith('/queue'))
  expect(queued).toHaveLength(1)
  const body = JSON.parse(queued[0][1].body)
  expect(body.message).toContain('Ask for a second pass')
  expect(body.message).not.toContain('composer-only note')
  expect(hook.result.current.queue[0]).toMatchObject({ id: 31, client_id: body.client_id, state: 'waiting' })
  expect(takeBrowserChips(chatId)).toHaveLength(1)
})

it('P1c leaves the browser note with the composer and keeps it out of the crew request', async () => {
  await mountChat()
  addNote()
  await crewSend('Please slow down')
  expect(JSON.parse(chatRequests()[0][1].body).message).not.toContain('composer-only note')
  expect(takeBrowserChips(chatId)).toHaveLength(1)
})

it('a failed crew send restores the crew field and keeps the composer draft and note', async () => {
  const { hook } = await mountChat()
  fetchMock.mockRejectedValueOnce(new Error('offline'))
  act(() => hook.result.current.setChatInput(draft))
  addNote()
  await crewSend('Please retry this')
  const field = within(screen.getByTestId('crew-screen')).getByRole('textbox') as HTMLTextAreaElement
  expect(field.value).toBe('Please retry this')
  expect(hook.result.current.chatInput).toBe(draft)
  expect(takeBrowserChips(chatId)).toHaveLength(1)
})

it('a composer send still clears its draft and sends its browser note', async () => {
  const { hook, send } = await mountChat()
  act(() => hook.result.current.setChatInput(draft))
  addNote()
  await act(async () => { void send(draft) })
  expect(JSON.parse(chatRequests()[0][1].body).message).toContain('composer-only note')
  expect(hook.result.current.chatInput).toBe('')
  expect(takeBrowserChips(chatId)).toHaveLength(0)
})

it('P7 suppresses a second decision from chat while the crew approval is in flight and after it settles', async () => {
  let finish!: (result: null) => void
  const onApproveCommand = vi.fn(() => new Promise<null>(resolve => { finish = resolve }))
  const showToast = vi.fn()
  render(panel({ mcpGate: gate('crew-command', { kind: 'command', command: 'ls' }), onApproveCommand, showToast }))
  openCrew()
  fireEvent.click(crewCard().getByRole('button', { name: 'Komutu Çalıştır' }))
  const reject = chatCard().getByText('İptal')
  const lockedDuringFlight = [reject, crewCard().getByText('İptal')]
    .map(button => button.closest('fieldset')?.hasAttribute('disabled'))
  closeCrew()
  expect(screen.queryByTestId('crew-screen')).toBeNull()
  // Dispatch the event directly to exercise the decision guard even through the fieldset lock.
  await act(async () => { fireEvent.click(reject) })
  expect(onApproveCommand.mock.calls).toEqual([['crew-command', true]])
  expect(showToast).toHaveBeenCalledWith(expect.any(String), 'warning')
  expect(lockedDuringFlight).toEqual([true, true])
  await act(async () => { finish(null) })
  expect(reject.closest('fieldset')?.hasAttribute('disabled')).toBe(true)
  await act(async () => { fireEvent.click(reject) })
  expect(onApproveCommand).toHaveBeenCalledTimes(1)
})

it('P8 shares question text, picks and skip state between crew, chat and the helper room', async () => {
  const mcpGate = paintGate('crew-question')
  const view = render(panel({ mcpGate }))
  openCrew()
  const custom = crewCard().getAllByTestId<HTMLInputElement>('question-custom')[0]
  fireEvent.change(custom, { target: { value: 'Gold with a long note' } })
  fireEvent.click(crewCard().getByText('Red'))
  fireEvent.click(crewCard().getAllByTestId('question-skip')[1])
  closeCrew()
  expect(chatCard().getAllByTestId<HTMLInputElement>('question-custom')[0].value).toBe('Gold with a long note')
  expect(chatCard().getByText('Red').closest('button')?.getAttribute('aria-pressed')).toBe('true')
  expect(chatCard().getByTestId<HTMLButtonElement>('question-send').disabled).toBe(false)

  const approval = <McpApprovalCards gate={mcpGate} workspaceMismatch={false} openWorkspacePath="/ws"
    onResolved={vi.fn()} apiBase={API} sessionToken="test" showToast={vi.fn()} refreshFileTree={vi.fn()}
    pendingGenFiles={null} setPendingGenFiles={vi.fn()} pendingDelete={null} setPendingDelete={vi.fn()}
    pendingCommand={null} setPendingCommand={vi.fn()} pendingFix={null} setPendingFix={vi.fn()} />
  const room = <HelperRoom helper={helper} parentId={chatId} parentTitle="Chat" parentWaits={false}
    approval={approval} onAskApproval={vi.fn()} onBack={vi.fn()} onWrite={vi.fn()} onStop={vi.fn()} />
  view.rerender(<>{panel({ mcpGate })}{room}</>)
  const roomField = within(screen.getByTestId('helper-room')).getAllByTestId<HTMLInputElement>('question-custom')[0]
  expect(roomField.value).toBe('Gold with a long note')
  fireEvent.change(roomField, { target: { value: 'Edited in the helper room' } })
  expect(chatCard().getAllByTestId<HTMLInputElement>('question-custom')[0].value).toBe('Edited in the helper room')
})

it('a new question starts unlocked and empty while the previous reply is still pending', async () => {
  let finish!: (result: null) => void
  const onAnswerQuestion = vi.fn(() => new Promise<null>(resolve => { finish = resolve }))
  const view = render(panel({ mcpGate: paintGate('paint-first'), onAnswerQuestion }))
  fireEvent.change(chatCard().getAllByTestId('question-custom')[0], { target: { value: 'Gold' } })
  fireEvent.click(chatCard().getAllByTestId('question-skip')[1])
  fireEvent.click(chatCard().getByTestId('question-send'))
  expect(onAnswerQuestion.mock.calls).toEqual([['paint-first', { 'Which colour?': 'Gold' }]])

  view.rerender(panel({ mcpGate: paintGate('paint-next'), onAnswerQuestion }))
  await act(async () => { finish(null) })
  const input = chatCard().getAllByTestId<HTMLInputElement>('question-custom')[0]
  expect(input.closest('fieldset')?.hasAttribute('disabled')).toBe(false)
  expect(input.value).toBe('')
  expect(chatCard().getByTestId<HTMLButtonElement>('question-send').disabled).toBe(true)
})

it('keeps a polled draft during navigation and retires its state before the backend reuses the id', async () => {
  const pending = { repeated: {
    kind: 'question', tool: 'AskUserQuestion', conversation_id: helper.chat_id,
    parent_conversation_id: chatId, agent_label: 'helper', questions,
  } }
  vi.mocked(axios.get).mockResolvedValue({ data: { pending } })
  let finish!: (result: null) => void
  const onAnswerQuestion = vi.fn(() => new Promise<null>(resolve => { finish = resolve }))
  const setters = {
    setPendingGenFiles: vi.fn(), setPendingDelete: vi.fn(), setPendingCommand: vi.fn(), setPendingFix: vi.fn(),
  }
  const Page = ({ id }: { id: number }) => {
    const mcp = useMCPApproval({ API, enabled: true, workspacePath: '/ws', screenConvId: id, ...setters })
    return <>
      {panel({ activeConvId: id, mcpGate: mcp.activeGate, onMcpResolved: mcp.resolveActiveGate, onAnswerQuestion })}
      <button onClick={() => void mcp.poll()}>Poll now</button>
    </>
  }
  const custom = () => chatCard().getAllByTestId<HTMLInputElement>('question-custom')[0]
  const view = render(<Page id={chatId} />)
  await act(async () => {})
  fireEvent.change(custom(), { target: { value: 'Gold' } })
  fireEvent.click(chatCard().getAllByTestId('question-skip')[1])

  view.rerender(<Page id={8} />)
  await act(async () => {})
  expect(chatCard().queryAllByTestId('question-custom')).toHaveLength(0)
  view.rerender(<Page id={chatId} />)
  await act(async () => {})
  expect(custom().value).toBe('Gold')
  fireEvent.click(chatCard().getByTestId('question-send'))

  vi.mocked(axios.get).mockResolvedValue({ data: { pending: {} } })
  await act(async () => { fireEvent.click(screen.getByText('Poll now')) })
  expect(chatCard().queryAllByTestId('question-custom')).toHaveLength(0)
  vi.mocked(axios.get).mockResolvedValue({ data: { pending } })
  await act(async () => { fireEvent.click(screen.getByText('Poll now')) })
  await act(async () => { finish(null) })

  expect(custom().value).toBe('')
  expect(custom().closest('fieldset')?.hasAttribute('disabled')).toBe(false)
  expect(chatCard().getByTestId<HTMLButtonElement>('question-send').disabled).toBe(true)

  // A successful delivery retires its presentation immediately, even when
  // the next poll already has a new request with the same id.
  onAnswerQuestion.mockResolvedValueOnce(null)
  fireEvent.change(custom(), { target: { value: 'Blue' } })
  fireEvent.click(chatCard().getAllByTestId('question-skip')[1])
  await act(async () => { fireEvent.click(chatCard().getByTestId('question-send')) })
  expect(chatCard().queryAllByTestId('question-custom')).toHaveLength(0)
  await act(async () => { fireEvent.click(screen.getByText('Poll now')) })
  expect(custom().value).toBe('')
  expect(custom().closest('fieldset')?.hasAttribute('disabled')).toBe(false)
})