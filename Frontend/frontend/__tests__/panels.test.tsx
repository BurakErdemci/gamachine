import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'

const ipc = vi.hoisted(() => {
  const api = { invoke: vi.fn(async (..._a: any[]) => null as any), on: vi.fn(() => () => {}) }
  ;(globalThis as any).window.ipc = api
  return api
})
vi.mock('@xterm/xterm', () => ({ Terminal: class { loadAddon() {} open() {} write() {} focus() {} dispose() {} onData() {} onSelectionChange() { return { dispose() {} } } } }))
vi.mock('@xterm/addon-fit', () => ({ FitAddon: class { fit() {} } }))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))
const http = vi.hoisted(() => ({ get: vi.fn(async (..._a: any[]) => ({ data: {} as any })) }))
vi.mock('axios', () => ({ default: http }))

const lineCalls = vi.hoisted(() => ({ count: 0 }))
vi.mock('../renderer/lib/pendingChange', async importOriginal => {
  const original = await importOriginal<typeof import('../renderer/lib/pendingChange')>()
  return { ...original, lineDelta: (...args: Parameters<typeof original.lineDelta>) => {
    lineCalls.count++
    return original.lineDelta(...args)
  } }
})

import { GitChanges } from '../renderer/components/home/Desk'
import { Sidebar } from '../renderer/components/home/Sidebar'
import { ChangedFiles, KodPane } from '../renderer/components/home/Workspace'
import { TerminalPanel, newErrors, placeIn } from '../renderer/components/home/TerminalPanel'
import { BrowserStart } from '../renderer/components/home/BrowserStart'
import { chatWork, fileKey } from '../renderer/lib/chatWork'
import { chatDays, findChats } from '../renderer/lib/chatDays'
import { agentPages, localPages, unityDocs, useAnswering, whereOf } from '../renderer/lib/startPage'
import { useReview, type Review } from '../renderer/hooks/home/useReview'
import { translations } from '../renderer/lib/i18n'
import type { Desk } from '../renderer/hooks/home/useDesk'

const tr = translations.tr
const P = 'C:\\Games\\Demo'
const noop = () => {}
Element.prototype.scrollIntoView ??= () => {}
beforeEach(() => { localStorage.clear(); chatWork.keep([]); ipc.invoke.mockReset().mockResolvedValue({}); http.get.mockReset().mockResolvedValue({ data: {} }) })
afterEach(cleanup)

const conv = (id: number, title: string, updated_at = '') => ({ id, title, created_at: updated_at, updated_at })
const side = (more: Partial<React.ComponentProps<typeof Sidebar>> = {}) => (
  <Sidebar isSidebarOpen conversations={[]} activeConvId={null} selectConversation={noop} createNewConversation={noop} deleteConversation={noop}
    editingId={null} setEditingId={noop} tempTitle="" setTempTitle={noop} saveRename={noop} workspacePath={P} closeWorkspace={noop}
    user={{ id: 1, name: 'Burak', sessionToken: 't' }} setShowSettings={noop} handleLogout={noop} {...more} />
)

describe('the chat list', () => {
  it('is cut into days without changing its order, and few old chats share one word', () => {
    const now = new Date(2026, 11, 23, 9)
    const list = [conv(9, 'a', '2026-12-23 08:00:00'), conv(8, 'b', '2026-12-22 23:59:00'), conv(7, 'c', '2026-12-18 10:00:00'), conv(6, 'd', '2026-11-02 10:00:00'), conv(5, 'e', '')]
    expect(chatDays(list, 'tr', now).map(d => [d.word, d.chats.map(c => c.id)])).toEqual([['today', [9]], ['yesterday', [8]], ['week', [7]], ['older', [6, 5]]])
    const many = Array.from({ length: 12 }, (_, i) => conv(i, 'x', `2026-${i < 6 ? '11' : '10'}-0${1 + i % 6} 10:00:00`))
    expect(chatDays(many, 'tr', now).map(d => [d.month, d.chats.length])).toEqual([['Kasım', 6], ['Ekim', 6]])
  })
  it('finds by every word or by the number', () => {
    const list = [conv(21, 'Boss saldırı düzeni'), conv(4, 'Işık ve sis')]
    expect(findChats(list, 'DÜZENİ boss', 'tr').map(c => c.id)).toEqual([21])
    expect(findChats(list, '#4', 'tr').map(c => c.id)).toEqual([4])
    expect(findChats(list, ' ', 'tr')).toHaveLength(2)
  })
  it('opens the search in the place of the heading in a long list only; Esc gives the list back', () => {
    const list = Array.from({ length: 12 }, (_, i) => conv(i + 1, `Sohbet ${i + 1}`))
    const { rerender } = render(side({ conversations: list }))
    fireEvent.click(screen.getByRole('button', { name: tr['sidebar.find'] }))
    const field = screen.getByRole('textbox', { name: tr['sidebar.find'] })
    fireEvent.change(field, { target: { value: 'sohbet 12' } })
    expect(screen.getAllByTestId(/^conv-row-/).map(e => e.dataset.testid)).toEqual(['conv-row-12'])
    fireEvent.change(field, { target: { value: 'yok' } })
    expect(screen.getByRole('status').textContent).toBe(tr['sidebar.findNone'])
    fireEvent.keyDown(field, { key: 'Escape' })
    expect(screen.getAllByTestId(/^conv-row-/)).toHaveLength(12)
    rerender(side({ conversations: list.slice(0, 3) }))
    expect(screen.queryByRole('button', { name: tr['sidebar.find'] })).toBeNull()
  })
  it('says how a chat ended, in its sign and its name, and that it was not seen yet', () => {
    chatWork.turnOver(1, [{ id: 1, role: 'assistant', content: '', smells: [], timestamp: '', tool_calls: [{ tool: 'Edit', id: 'a', success: true, args: { file_path: `${P}\\A.cs`, old_string: 'x', new_string: 'y' } }] }], P, 'done')
    chatWork.turnOver(2, [], P, 'fail')
    const { rerender } = render(side({ conversations: [conv(1, 'Bir'), conv(2, 'İki'), conv(3, 'Üç')], convStatus: { 1: 'unread' } }))
    expect(screen.getByTestId('conv-row-1').getAttribute('aria-label')).toContain('A.cs değişti')
    const sign = screen.getByTestId('conv-status-1')
    expect([sign.dataset.end, sign.dataset.new !== undefined]).toEqual(['files', true])
    expect(screen.getByTestId('conv-status-2').dataset.end).toBe('fail')
    expect(screen.queryByTestId('conv-status-3')).toBeNull()
    rerender(side({ conversations: [conv(1, 'Bir')], convStatus: { 1: 'running' }, chatNow: { 1: { detail: '', step: { tool: 'Edit', args: { file_path: 'Assets/Room.cs' } }, over: false, plays: false, wrote: false } } }))
    expect(screen.getByTestId('conv-sub-1').textContent).toBe('Room.cs düzenliyor')
  })
  it('keeps "New chat" outside the part that scrolls', () => {
    render(side())
    expect(document.querySelector('.side-scroll .new-chat')).toBeNull()
    expect(document.querySelector('.new-chat')).toBeTruthy()
  })
})

const file = (name: string, more = {}) => ({ path: `${P}\\Assets\\${name}`, n: 1, ...more })
const deskOf = (files: any[], now: string[] = []): Desk => ({ files, now: new Set(now.map(x => fileKey(`${P}\\Assets\\${x}`))), shots: [] })
const review = (more: Partial<Review> = {}): Review => ({ change: null, on: false, setOn: vi.fn(), file: null, at: 0, of: 0, step: vi.fn(), unseen: new Set(), look: vi.fn(), begin: vi.fn(), ...more })

describe('the files of this chat', () => {
  const base = { change: null, changed: [], changedTotal: 0, isRepo: false, workspacePath: P, onShowChange: noop, onOpen: vi.fn() }
  it('stand first, newest on top, with what came and went; a press shows the change', () => {
    const r = review({ unseen: new Set([fileKey(`${P}\\Assets\\B.cs`)]) })
    render(<ChangedFiles {...base} desk={deskOf([file('A.cs', { size: { add: 3, del: 1 } }), file('B.cs')], ['B.cs'])} review={r} />)
    const rows = screen.getAllByTestId('desk-file')
    expect(rows.map(x => x.querySelector('.dk-name')!.textContent)).toEqual(['B.cs', 'A.cs'])
    expect(rows[0].textContent).toContain(tr['desk.now'])
    expect(rows[1].textContent).toContain('+3−1')
    expect(rows.map(x => x.dataset.seen !== undefined)).toEqual([false, true])
    fireEvent.click(rows[1])
    expect(r.look).toHaveBeenCalledWith(`${P}\\Assets\\A.cs`)
    fireEvent.click(screen.getByRole('button', { name: 'Kalan 1 dosyaya bak' }))
    expect(r.begin).toHaveBeenCalled()
  })
  it('are not said again in the project\'s own list, which folds by folder when it is long', () => {
    const changed = [...Array.from({ length: 9 }, (_, i) => `Packages/x/f${i}.cs`), 'Assets/A.cs', 'Assets/A.cs.meta'].map(rel => ({ path: `${P}\\${rel.replace(/\//g, '\\')}`, rel, status: 'modified' }))
    render(<ChangedFiles {...base} isRepo changed={changed} changedTotal={11} onAck={noop} desk={deskOf([file('A.cs')])} />)
    const group = screen.getByRole('button', { name: 'Packages/x, 9 dosya' })
    expect(group.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByText('f0.cs')).toBeNull()
    fireEvent.click(group)
    fireEvent.click(screen.getByText('f0.cs'))
    expect(base.onOpen).toHaveBeenCalledWith(`${P}\\Packages\\x\\f0.cs`)
    expect(screen.getAllByText('A.cs')).toHaveLength(1)
  })
})

describe('reading the changes one by one', () => {
  const files = ['A.cs', 'B.cs', 'C.cs'].map(x => file(x))
  const desk = deskOf(files)
  const hook = (props: any) => renderHook((p: any) => useReview({ chat: 1, desk, path: null, code: '', project: P, git: false, on: true, setOn: noop, open: noop, steps: [], ...p }), { initialProps: props })
  it('goes on from the first that was not looked at, in the order of the list, and around', () => {
    const open = vi.fn()
    const { result, rerender } = hook({ open })
    act(() => result.current.begin())
    expect(open).toHaveBeenLastCalledWith(files[2].path)
    rerender({ open, path: files[2].path })
    expect([result.current.at, result.current.of, result.current.unseen.size]).toEqual([1, 3, 2])
    act(() => result.current.step(-1))
    expect(open).toHaveBeenLastCalledWith(files[0].path)
  })
  it('reports every new disk write to the editor', () => {
    const open = vi.fn()
    const { rerender } = hook({ open, path: files[0].path })
    const again = deskOf([{ ...files[0], n: 2 }, files[1], files[2]])
    rerender({ open, path: files[0].path, desk: again })
    expect(open).toHaveBeenCalledWith(files[0].path, true)
    open.mockClear()
    rerender({ open, path: files[0].path, desk: deskOf([{ ...files[0], n: 3 }, files[1], files[2]]) })
    expect(open).toHaveBeenCalledWith(files[0].path, true)
  })
  it('asks git only when the chat itself cannot tell, and shows the difference', async () => {
    ipc.invoke.mockImplementation(async (channel: string) => (channel === 'git-original' ? { content: 'old' } : null))
    const { result } = hook({ path: files[0].path, code: 'new', git: true })
    await waitFor(() => expect(result.current.change).toEqual({ before: 'old', after: 'new', source: 'git' }))
    expect(ipc.invoke).toHaveBeenCalledTimes(1)
  })
})

describe('the head of the Kod tab', () => {
  const pane = (r: Review, more = {}) => render(<KodPane workspacePath={P} openedFilePath={`${P}\\Assets\\A.cs`} isDirty={false} onSave={noop} onCloseFile={noop} diff={null} change={null}
    fileEditor={<i>text</i>} diffEditor={null} review={r} reviewEditor={<i>change</i>} onBack={vi.fn()} {...more} />)
  it('says what, how much, by whom, and the way on; the change and the text swap in place', () => {
    const r = review({ on: true, change: { before: 'a\n', after: 'a\nb\n', source: 'chat' }, file: file('A.cs', { by: { name: 'theatre', cast: 'codex' } }) as any, at: 2, of: 5 })
    pane(r)
    const head = document.querySelector('.ed-head') as HTMLElement
    expect(head.textContent).toContain('A.cs')
    expect(head.textContent).toContain('+1')
    expect(head.textContent).toContain('theatre')
    expect(head.textContent).toContain('2/5')
    expect(screen.getByTestId('kod-change')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: tr['review.next'] }))
    expect(r.step).toHaveBeenCalledWith(1)
    const toggle = screen.getByRole('button', { name: tr['review.change'] })
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    fireEvent.click(toggle)
    expect(r.setOn).toHaveBeenCalledWith(false)
  })
  it('shows a new file as its text, and keeps Save where it was', () => {
    pane(review({ on: true, change: { before: '', after: 'a\nb', source: 'new' } }))
    expect(screen.queryByTestId('kod-change')).toBeNull()
    expect(document.querySelector('.ed-head')!.textContent).toContain(`+2${tr['review.new']}`)
    expect((screen.getByRole('button', { name: tr['ws.save'] }) as HTMLButtonElement).disabled).toBe(true)
  })
  it('draws what it is given while nothing is open', () => {
    pane(review(), { openedFilePath: null, empty: <p>nothing yet</p> })
    expect(screen.getByText('nothing yet')).toBeTruthy()
    expect(document.querySelector('.ed-head')).toBeNull()
  })
})

describe('the strip at the foot', () => {
  const error = { type: 'Error', message: 'NullReferenceException: no\nBoss.Late () (at Assets/Scripts/Boss.cs:88)' }
  const panel = (more = {}) => <TerminalPanel id="t" isOpen={false} onClose={noop} workspacePath={P} apiUrl="http://b" sessionToken="s" unityConnected pulse={0} {...more} />
  it('finds the place an error names, and what is new since somebody looked', () => {
    expect(placeIn(error.message)).toEqual({ file: 'Assets/Scripts/Boss.cs', line: 88 })
    expect(placeIn('Assets\\A.cs(12,4): error CS1002')).toEqual({ file: 'Assets\\A.cs', line: 12 })
    expect(placeIn('nothing')).toBeNull()
    expect(newErrors([error, { type: 'Log', message: 'a' }, { type: 'Error', message: 'b' }], 'a')).toHaveLength(1)
    expect(newErrors([error], null)).toHaveLength(1)
  })
  it('is silent about what stood there before, speaks after a piece of work, and leads to the line', async () => {
    const onProblemClick = vi.fn(), onOpen = vi.fn()
    http.get.mockResolvedValue({ data: { connected: true, logs: [{ type: 'Error', message: 'old' }] } })
    const { rerender } = render(panel({ onProblemClick, onOpen }))
    await waitFor(() => expect(http.get).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('NullReferenceException: no')).toBeNull()
    http.get.mockResolvedValue({ data: { connected: true, logs: [{ type: 'Error', message: 'old' }, error] } })
    rerender(panel({ onProblemClick, onOpen, pulse: 1 }))
    const say = await screen.findByRole('button', { name: 'NullReferenceException: no' })
    expect(within(screen.getByRole('tab', { name: /Konsol/ })).getByLabelText('1 hata')).toBeTruthy()
    fireEvent.click(say)
    expect(onOpen).toHaveBeenCalled()
    rerender(panel({ onProblemClick, onOpen, pulse: 1, isOpen: true }))
    fireEvent.click(await screen.findByRole('button', { name: 'Boss.cs:88' }))
    expect(onProblemClick).toHaveBeenCalledWith({ file: 'Assets/Scripts/Boss.cs', line: 88 })
    await waitFor(() => expect(screen.queryByLabelText('1 hata')).toBeNull())
  })
})

describe('the browser before a page', () => {
  const work = (more: any) => ({ id: 'w', surface: 'browser', source: 1, helper: null, private: false, held: false, url: '', title: '', pages: [], frame: null, ...more })
  it('offers what the agent of this chat opened, never a sign-in page, a query or another chat', () => {
    const all = [
      work({ url: 'https://docs.unity3d.com/Manual/A.html?key=1', title: 'A', pages: ['https://site.com/login', 'https://docs.unity3d.com/Manual/A.html?key=1'] }),
      work({ source: 2, url: 'https://other.com/', title: 'other' }),
      work({ private: true, url: 'https://bank.com/', title: 'bank' }),
      work({ source: 7, helper: { parent_conv: 1 }, url: 'https://itch.io/x', title: 'itch' }),
    ]
    const known = ['https://docs.unity3d.com/Manual/A.html?key=1', 'https://site.com/login', 'https://itch.io/x', 'https://other.com/', 'https://bank.com/'].map(url => ({ url, title: '', favicon: '', visits: 1, lastVisit: 1 }))
    const pages = agentPages(all as any, 1, known)
    expect(pages.map(p => [p.title, p.where])).toEqual([['itch', 'itch.io/x'], ['A', 'docs.unity3d.com/Manual/A.html']])
    // Deleted from the browser's history, or never written there because of what its address carries.
    expect(agentPages(all as any, 1, known.slice(0, 2)).map(p => p.title)).toEqual(['A'])
    expect(whereOf('http://localhost:5173/play?x=1')).toBe('localhost:5173/play')
    expect(localPages([], [{ url: 'http://localhost:5173/a', title: 'a' }, { url: 'http://localhost:5173/b', title: 'b' }, { url: 'https://a.com', title: 'c' }] as any)).toHaveLength(1)
  })
  it('knows the documentation of the project\'s version', () => {
    expect(unityDocs('6000.6.8f1').api).toBe('https://docs.unity3d.com/6000.6/Documentation/ScriptReference/index.html')
    expect(unityDocs(null).manual).toBe('https://docs.unity3d.com/Manual/index.html')
  })
  it('shows a server of the user\'s own only when it answers', async () => {
    const fetched = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: any) => { if (String(url).includes('5173')) return new Response(''); throw new Error('refused') })
    const h = (url: string, title: string) => ({ url, title, favicon: '', visits: 1, lastVisit: 1 })
    const onPick = vi.fn(), onOpen = vi.fn()
    render(<BrowserStart chat={1} history={[h('http://localhost:5173/', 'My game'), h('http://localhost:9/', 'Gone'), h('https://itch.io/', 'itch')]} unityVersion="6000.6.8f1" visible idle onOpen={onOpen} onPick={onPick} />)
    fireEvent.click(await screen.findByRole('button', { name: /My game/ }))
    expect(onPick).toHaveBeenCalledWith('http://localhost:5173/')
    expect(screen.queryByText('Gone')).toBeNull()
    const field = screen.getByRole('combobox')
    fireEvent.change(field, { target: { value: 'tilemap' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onOpen).toHaveBeenCalledWith('tilemap')
    fetched.mockRestore()
  })
})

it('memoizes the line count across unchanged Kod renders', () => {
  const element = () => <KodPane workspacePath={P} openedFilePath={P + '/A.cs'} isDirty={false}
    onSave={noop} onCloseFile={noop} diff={null} change={null} fileEditor={null} diffEditor={null}
    review={review({ on: true, change: { source: 'chat', before: 'a\nb', after: 'a\nc' } })} />
  const h = render(element())
  const initial = lineCalls.count
  for (let i = 0; i < 20; i++) h.rerender(element())
  expect(lineCalls.count).toBe(initial)
})

it('strips bidi controls from the names and titles in the git changes list', () => {
  const files = [{ path: P + '/A.cs', rel: 'As\u202Esets/evil\u202Egnp.cs', status: 'modified' }]
  const opened = vi.fn()
  render(<GitChanges files={files} onOpen={opened} />)
  const row = screen.getByRole('button', { name: /evilgnp.cs/ })
  expect(row.textContent).toContain('Assets')
  expect(row.title).toBe('Assets/evilgnp.cs')
  fireEvent.click(row)
  expect(opened).toHaveBeenCalledWith(files[0].path)
})

it('asks a previously opened local server in a way the browser can answer: no-cors allows only `redirect: follow`', async () => {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => ({}))
  vi.stubGlobal('fetch', fetch)
  try {
    const links = [{ url: 'http://localhost:5173/path', title: 'local', where: '', favicon: '' }]
    renderHook(() => useAnswering(links, true))
    await act(async () => {})
    expect(fetch).toHaveBeenCalledWith('http://localhost:5173', expect.objectContaining({ mode: 'no-cors', credentials: 'omit' }))
    expect(fetch.mock.calls[0][1]).not.toHaveProperty('redirect')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('shows the disk change and forwards both editor actions', () => {
  const load = vi.fn()
  const keep = vi.fn()
  render(<KodPane workspacePath={P} openedFilePath={P + '/A.cs'} isDirty
    onSave={noop} onCloseFile={noop} diff={null} change={null}
    fileEditor={null} diffEditor={null} diskChange={{ load, keep }} />)
  expect(screen.getByRole('status').textContent).toBe(tr['file.diskChanged'])
  fireEvent.click(screen.getByRole('button', { name: tr['file.loadDisk'] }))
  fireEvent.click(screen.getByRole('button', { name: tr['file.keepMine'] }))
  expect(load).toHaveBeenCalledTimes(1)
  expect(keep).toHaveBeenCalledTimes(1)
})
