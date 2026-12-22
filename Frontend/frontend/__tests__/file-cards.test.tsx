import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import axios from 'axios'
import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { useChat } from '../renderer/hooks/home/useChat'
import { useFileSystem } from '../renderer/hooks/home/useFileSystem'
import { useMCPApproval } from '../renderer/hooks/home/useMCPApproval'
import { decisionsOf, resetDecisionsForTests } from '../renderer/lib/decisions'
import { cevir } from '../renderer/lib/i18n'

const ipc = vi.hoisted(() => {
  const client = { invoke: vi.fn() }
  Object.defineProperty(window, 'ipc', { configurable: true, value: client })
  return client
})
const noop = () => {}
const user = { id: 1, name: 'Local', sessionToken: 'token' }
const cfg = { provider_type: 'openai', api_key: '', model_name: 'fixture', thinking_level: 'off' } as const
const adapter = axios.defaults.adapter
let chat: ReturnType<typeof useChat>, fs: ReturnType<typeof useFileSystem>, mcp: ReturnType<typeof useMCPApproval>
let pending: Record<string, unknown>, events: object[]
const respond = vi.fn()
const button = (key: Parameters<typeof cevir>[0]) => screen.getByRole('button', { name: cevir(key) })
const click = async (key: Parameters<typeof cevir>[0]) => { await act(async () => { fireEvent.click(button(key)) }) }
const open = async (id: number) => { await act(async () => { await chat.selectConversation({ id } as any) }) }
const poll = async () => { await act(async () => { await mcp.poll() }) }
const writes = () => ipc.invoke.mock.calls.filter(([channel]) => channel === 'write-file').map(([, path]) => path)
const send = async (names: string[] = [], paths: string[] = []) => {
  const content = names.map(n => '```csharp\npublic class ' + n + ' {}\n```').join('\n') || 'Files'
  events = [{ type: 'text', content }, ...paths.map(path => ({ type: 'pending_delete', path })), { type: 'done' }]
  await act(async () => { await chat.sendMessage('files', '', 'tr', 'auto', 'off', fs.setPendingGenFiles, fs.setPendingDelete) })
  return chat.messages.at(-1)!.id
}

function App() {
  fs = useFileSystem('', null, noop)
  chat = useChat('/fixture', user, cfg, '/ws', noop, noop, name => name)
  mcp = useMCPApproval({
    API: '/fixture', enabled: false, workspacePath: '/ws', screenConvId: chat.activeConvId,
    setPendingGenFiles: fs.setPendingGenFiles, setPendingDelete: fs.setPendingDelete,
    setPendingCommand: chat.setPendingCommand, setPendingFix: chat.setPendingFix,
  })
  return <div className="stage">
    <ChatPanel {...({} as any)} messages={chat.messages} activeConvId={chat.activeConvId} user={user}
      loading={chat.loading} lang="tr" thinkingLevel="off" workspacePath="/ws" messagesEndRef={React.createRef()}
      ipc={ipc} showToast={noop} setDiffFile={noop} refreshFileTree={noop} openFile={noop}
      pendingGenFiles={fs.pendingGenFiles} setPendingGenFiles={fs.setPendingGenFiles}
      pendingDelete={fs.pendingDelete} setPendingDelete={fs.setPendingDelete} deleteFile={fs.deleteFile}
      apiBase="/fixture" mcpGate={mcp.activeGate} onMcpResolved={mcp.resolveActiveGate} />
    <div className="composer"><textarea /></div>
  </div>
}

beforeEach(async () => {
  resetDecisionsForTests()
  pending = {}
  ipc.invoke.mockReset().mockResolvedValue({ success: true })
  respond.mockReset().mockImplementation(async () => Response.json({ status: 'ok' }))
  axios.defaults.adapter = async config => ({ config, status: 200, statusText: 'OK', headers: {},
    data: config.url?.endsWith('/mcp-pending') ? { pending } : [] })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/chat-stream')) return new Response(events.map(e => 'data: ' + JSON.stringify(e) + '\n\n').join(''))
    if (url.includes('/mcp-approval-respond/')) return respond()
    return new Response('{}', { status: 404 })
  }))
  render(<App />)
  await act(async () => { await fs.selectWorkspace('/ws') })
  await open(10)
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); axios.defaults.adapter = adapter })

it('hands focus to the line and gives identical queued deletes separate keys', async () => {
  const id = await send([], ['A.cs', 'A.cs'])
  const first = document.querySelector<HTMLElement>('[data-card]')!
  button('deleteApproval.yes').focus()
  await click('deleteApproval.yes')
  expect(document.activeElement).toBe(screen.getByTestId('decision-line'))
  const second = document.querySelector<HTMLElement>('[data-card]')!
  expect(second.dataset.card).not.toBe(first.dataset.card)
  await click('deleteApproval.cancel')
  expect(decisionsOf(id).map(d => [d.key, d.verdict])).toEqual([[first.dataset.card, 'approved'], [second.dataset.card, 'rejected']])
})

it('keeps the selected file, counter and writes across a switch and a queued create', async () => {
  const id = await send(['A', 'B', 'C', 'D'])
  await click('approval.apply')
  await click('approval.skip')
  fireEvent.click(screen.getByText('D.cs'))
  await open(11)
  await open(10)
  expect(document.querySelector('[data-active="true"] .approval-file-name')?.textContent).toBe('D.cs')
  expect(screen.getByTestId('create-approval').textContent).toContain('2 ' + cevir('approval.pending'))
  await send(['Next'])
  await click('approval.approveAll')
  expect(writes()).toEqual(['A.cs', 'C.cs', 'D.cs'])
  expect(decisionsOf(id).map(d => d.what)).toEqual(['A.cs, C.cs, D.cs'])
  expect(screen.getByTestId('create-approval').textContent).toContain('Next.cs')
})

it('records the written file when the last file is skipped', async () => {
  const id = await send(['A', 'B'])
  await click('approval.apply')
  await click('approval.skip')
  expect(decisionsOf(id).map(d => d.what)).toEqual([cevir('card.nameCreateOne', { ad: 'A.cs' })])
})

it.each(['delete', 'write'])('settles a parked %s without consuming either neighbour', async kind => {
  const deleting = kind === 'delete'
  const id = await (deleting ? send([], ['A.cs', 'B.cs']) : send(['A']))
  let finish!: (v: unknown) => void
  ipc.invoke.mockImplementation(async channel => channel === kind + '-file'
    ? new Promise(resolve => { finish = resolve }) : { success: true })
  await click(deleting ? 'deleteApproval.yes' : 'approval.apply')
  await open(11)
  await (deleting ? send([], ['Other.cs']) : send(['Other']))
  await act(async () => { finish({ success: true }) })
  expect(document.querySelector('.approval')?.textContent).toContain('Other.cs')
  await open(10)
  expect(decisionsOf(id).map(d => d.verdict)).toEqual(['approved'])
  expect(screen.getByTestId('decision-line').textContent).toContain('A.cs')
  if (deleting) expect(fs.pendingDelete?.path).toBe('B.cs')
  else expect(fs.pendingGenFiles).toBeNull()
})

it('keeps a late failure and retries only unsuccessful writes', async () => {
  await send(['A', 'B'])
  await click('approval.apply')
  let finish!: (v: unknown) => void
  ipc.invoke.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await click('approval.apply')
  await open(11)
  await act(async () => { finish({ success: false }) })
  await open(10)
  expect(document.querySelector('[data-file-state="failed"]')?.textContent).toContain('B.cs')
  await click('approval.approveAll')
  expect(writes()).toEqual(['A.cs', 'B.cs', 'B.cs'])
})

it('drops a deleted chat even when an old delete completes later', async () => {
  const id = await send([], ['A.cs'])
  let finish!: (v: unknown) => void
  ipc.invoke.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await click('deleteApproval.yes')
  await open(11)
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  await act(async () => { await chat.deleteConversation({ stopPropagation: noop } as any, 10) })
  await act(async () => { finish({ success: true }) })
  expect(decisionsOf(id)).toEqual([])
  expect(chat.convStatus[10]).toBeUndefined()
})

const gate = { tool: 'write_file', params: { path: 'Gate.cs', content: 'x' }, conversation_id: 10, workspace_path: '/ws' }
it.each(['approval.apply', 'approval.approveAll', 'approval.skip'] as const)(
  'keeps a late MCP failure for %s and replaces it on delivery', async action => {
    const id = await send()
    pending = { g1: gate }
    await poll()
    let finish!: (r: Response) => void
    respond.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await click(action)
    await open(11)
    await send(['Other'])
    await act(async () => { finish(new Response('{}', { status: 503 })) })
    expect(decisionsOf(id).map(d => [d.key, d.verdict])).toEqual([['g1', 'undelivered']])
    expect(fs.pendingGenFiles?.files[0].name).toBe('Other.cs')
    await open(10)
    await poll()
    respond.mockRejectedValueOnce(new Error('offline'))
    await click('approval.apply')
    expect(decisionsOf(id).map(d => d.verdict)).toEqual(['unsure'])
    await poll()
    await click('approval.apply')
    expect(decisionsOf(id).map(d => d.verdict)).toEqual(['approved'])
    await poll()
    await click('approval.skip')
    expect(decisionsOf(id).map(d => d.verdict)).toEqual(['approved'])
  })

it('hands focus to the next waiting create card itself, then the composer', async () => {
  await send(['One'])
  await send(['Two'])
  button('approval.cancel').focus()
  await click('approval.cancel')
  const next = screen.getByTestId('create-approval')
  expect(next.textContent).toContain('Two.cs')
  expect(document.activeElement).toBe(next)
  button('approval.cancel').focus()
  await click('approval.cancel')
  expect(document.activeElement).toBe(document.querySelector('.composer textarea'))
})

it('withdraws a queued MCP delete by gate id while a local delete is first', async () => {
  await send([], ['Local.cs'])
  pending = { bridge: { ...gate, tool: 'delete_file' } }
  await poll()
  pending = {}
  await poll()
  expect(fs.pendingDelete?.path).toBe('Local.cs')
  await click('deleteApproval.cancel')
  expect(fs.pendingDelete).toBeNull()
})

it('keeps the original MCP answer through a round trip before delivery', async () => {
  const id = await send()
  pending = { g2: gate }
  await poll()
  let finish!: (response: Response) => void
  respond.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await click('approval.apply')
  await open(11)
  await open(10)
  await poll()
  await act(async () => { finish(Response.json({ status: 'ok' })) })
  expect(decisionsOf(id).map(d => d.key)).toEqual(['g2'])
  expect(screen.getByTestId('decision-line').dataset.decision).toBe('g2')
  expect(screen.queryByTestId('create-approval')).toBeNull()
})

it('discards an outstanding MCP reply when the owner is deleted', async () => {
  const id = await send()
  pending = { g3: gate }
  await poll()
  let finish!: (response: Response) => void
  respond.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await click('approval.apply')
  await open(11)
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  await act(async () => { await chat.deleteConversation({ stopPropagation: noop } as any, 10) })
  await act(async () => { finish(Response.json({ status: 'ok' })) })
  expect(decisionsOf(id)).toEqual([])
})

const block = (name: string) => '```csharp\npublic class ' + name + ' {}\n```'
const meta = { type: 'turn_meta', provider: 'api-openai' }
const dispatch = () => chat.sendMessage('files', '', 'tr', 'auto', 'off', fs.setPendingGenFiles, fs.setPendingDelete)

async function apiAnswer(content: string) {
  let stream!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({ start(controller) { stream = controller } })
  const push = (event: object) => stream.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(event) + '\n\n'))
  vi.mocked(fetch).mockResolvedValueOnce(new Response(body))
  push(meta)
  push({ type: 'response', content })
  let sending!: Promise<void>
  await act(async () => {
    sending = dispatch()
    await vi.waitFor(() => expect(ipc.invoke).toHaveBeenCalledWith('read-file', 'First.cs', '/ws'))
  })
  const id = screen.getByTestId('create-approval').closest<HTMLElement>('[data-card]')!.dataset.card
  const finish = async (replacement?: string) => act(async () => {
    if (replacement) push({ type: 'response', content: replacement })
    push({ type: 'done' })
    stream.close()
    await sending
  })
  return { id, finish }
}

it.each(['approval.apply', 'approval.cancel', 'approval.close'] as const)(
  'does not reopen an API answer on done after %s', async action => {
    const { finish } = await apiAnswer(block('First'))
    if (action === 'approval.close') await click('approval.skip')
    await click(action)
    await finish()
    expect(screen.queryByTestId('create-approval')).toBeNull()
    expect(writes()).toEqual(action === 'approval.apply' ? ['First.cs'] : [])
    expect(decisionsOf(chat.messages.at(-1)!.id)).toHaveLength(action === 'approval.apply' ? 1 : 0)
  })

it('updates the same untouched API card when the answer changes', async () => {
  const { id, finish } = await apiAnswer(block('First') + '\n' + block('Second'))
  fireEvent.click(screen.getByText('Second.cs'))
  await finish(block('Final'))
  expect(screen.getByTestId('create-approval').textContent).toContain('Final.cs')
  expect(screen.getByTestId('create-approval').closest<HTMLElement>('[data-card]')!.dataset.card).toBe(id)
  await click('approval.apply')
  expect(writes()).toEqual(['Final.cs'])
  expect(fs.pendingGenFiles).toBeNull()
})

it.each(['busy', 'partial'])('keeps the original files of a %s API card through done', async state => {
  const { finish } = await apiAnswer(block('First') + '\n' + block('Second'))
  let resolve!: (result: unknown) => void
  if (state === 'busy') ipc.invoke.mockImplementationOnce(() => new Promise(r => { resolve = r }))
  await click('approval.apply')
  await finish(block('Final'))
  if (state === 'busy') await act(async () => { resolve({ success: true }) })
  expect(screen.getByTestId('create-approval').textContent).toContain('Second.cs')
  await click('approval.apply')
  expect(writes()).toEqual(['First.cs', 'Second.cs'])
  expect(fs.pendingGenFiles).toBeNull()
})

async function compactWith(rows: typeof chat.messages) {
  const base = axios.defaults.adapter as import('axios').AxiosAdapter
  axios.defaults.adapter = async config => {
    const res = await base(config)
    if (config.url?.endsWith('/compact')) res.data = { status: 'success', summary: 'Summary' }
    if (config.url?.endsWith('/messages')) res.data = rows
    return res
  }
  await act(async () => { await chat.compactConversation() })
}

it.each(['trimmed', 'repeated'])('pairs a waiting card and its decision with the first %s answer', async kind => {
  const content = block('First') + (kind === 'trimmed' ? '\n' : '')
  events = [{ type: 'text', content }, { type: 'done' }]
  await act(async () => { await dispatch() })
  const first = chat.messages.at(-1)!
  expect(first.content).toBe(content)
  const key = screen.getByTestId('create-approval').closest<HTMLElement>('[data-card]')!.dataset.card
  await send(kind === 'repeated' ? ['First'] : [])
  const second = chat.messages.at(-1)!
  await compactWith([{ ...first, id: 501, content: content.trimEnd() }, { ...second, id: 502 }])
  expect(chat.messages.map(m => m.id)).toEqual([501, 502])
  expect.soft(fs.pendingGenFiles?.messageId).toBe(501)
  await click('approval.apply')
  expect(decisionsOf(501).map(d => d.key)).toEqual([key])
  expect(decisionsOf(502)).toEqual([])
  expect(screen.getByTestId('decision-line').textContent).toContain('First.cs')
  if (kind === 'repeated') expect(fs.pendingGenFiles?.messageId).toBe(502)
})

it.each(['create', 'delete'])('keeps a waiting %s through compaction before a local and a bridge card', async kind => {
  const creating = kind === 'create'
  const local = (name: string) => creating ? send([name]) : send([], [name + '.cs'])
  const first = await local('First')
  const card = () => screen.getByTestId(creating ? 'create-approval' : 'delete-approval')
  const accept = () => click(creating ? 'approval.apply' : 'deleteApproval.yes')
  const key = card().closest<HTMLElement>('[data-card]')!.dataset.card
  const row = { ...chat.messages.at(-1)!, id: 501, content: 'Summary' }
  await compactWith([row])
  expect(chat.messages.map(m => m.id)).toEqual([501])
  expect(card().textContent).toContain('First.cs')
  const second = await local('Second')
  pending = { bridge: { ...gate, tool: creating ? 'write_file' : 'delete_file' } }
  await poll()
  expect(card().closest<HTMLElement>('[data-card]')!.dataset.card).toBe(key)
  await accept()
  expect(decisionsOf(first)).toEqual([])
  expect(decisionsOf(501).map(d => d.key)).toEqual([key])
  expect(screen.getByTestId('decision-line').textContent).toContain('First.cs')
  expect(card().textContent).toContain('Second.cs')
  await accept()
  expect(decisionsOf(second)).toHaveLength(1)
  expect(card().textContent).toContain('Gate.cs')
  await accept()
  expect(respond).toHaveBeenCalledTimes(1)
  expect(document.querySelector('[data-card]')).toBeNull()
})

it('offers a read completed after Stop only if the chat still exists', async () => {
  for (const deleted of [true, false]) {
    await open(deleted ? 11 : 10)
    let release!: (result: unknown) => void
    ipc.invoke.mockImplementation(async channel => channel === 'read-file'
      ? new Promise(r => { release = r }) : { success: true })
    events = [meta, { type: 'response', content: block('Late') }, { type: 'done' }]
    let sending!: Promise<void>
    await act(async () => {
      sending = dispatch()
      await vi.waitFor(() => expect(release).toBeDefined())
    })
    await act(async () => { await chat.stopMessage() })
    if (deleted) {
      vi.spyOn(window, 'confirm').mockReturnValue(true)
      await act(async () => { await chat.deleteConversation({ stopPropagation: noop } as any, 11) })
    }
    await act(async () => { release({ success: true }); await sending })
    if (deleted) {
      expect(chat.convStatus[11]).toBeUndefined()
      expect(fs.pendingGenFiles).toBeNull()
    } else {
      expect(screen.getByTestId('create-approval').textContent).toContain('Late.cs')
      await click('approval.apply')
      expect(writes()).toEqual(['Late.cs'])
    }
  }
})
