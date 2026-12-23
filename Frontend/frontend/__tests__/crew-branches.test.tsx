import React from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { Sidebar } from '../renderer/components/home/Sidebar'
import { CREW_FOLD_MS } from '../renderer/components/home/CrewBranches'
import { HelperRoom } from '../renderer/components/home/HelperRoom'
import { CrewStore } from '../renderer/lib/crewTree'
import type { Helper } from '../renderer/hooks/home/useHelpers'

afterEach(() => { cleanup(); localStorage.clear(); vi.useRealTimers() })
const noop = () => {}
const h = (id: number, over: Partial<Helper> = {}): Helper => ({ agent_id: String(id), chat_id: 1000 + id, parent_conv: 1, name: `helper-${id}`, model_name: 'gpt-6-luna', provider_type: 'subscription', status: 'running', progress: { phase: 'thinking', idle_s: 0 }, ...over })
const CONVS = [{ id: 1, title: 'Alpha', parent_id: null }, { id: 2, title: 'Beta', parent_id: null }, { id: 3, title: 'Alpha branch', parent_id: 1 }] as any
const bar = (over: Record<string, unknown>) => <Sidebar {...({
  isSidebarOpen: true, conversations: CONVS, activeConvId: 1, convStatus: {}, selectConversation: noop, createNewConversation: noop, deleteConversation: noop,
  editingId: null, setEditingId: noop, tempTitle: '', setTempTitle: noop, saveRename: noop, user: { id: 1, name: 'B' }, setShowSettings: noop, handleLogout: noop,
  workspacePath: 'C:/p', closeWorkspace: noop, ...over } as any)} />
const crewOf = (...lists: [number, Helper[]][]) => { const s = new CrewStore(); lists.forEach(([c, l]) => s.put(c, l)); return s }
const line = (chat: number) => screen.queryByTestId(`crew-${chat}-line`)

describe('branches in the chat list', () => {
  it('the open chat shows its helpers by itself and stays an active task while they work', () => {
    const crew = crewOf([1, [h(1), h(2)]])
    render(bar({ crew, crewWorking: crew.working() }))
    const row = screen.getByTestId('conv-row-1')
    expect(row.className).toContain('chat-quest')
    expect(screen.getByTestId('conv-sub-1').textContent).toBe('Yardımcıları bekliyor')
    expect(row.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByTestId('branch-1').getAttribute('aria-label')).toBe('helper-1, Düşünüyor')
    expect(screen.getByTestId('branch-1').getAttribute('aria-level')).toBe('2')
  })
  it('a chat that is not open keeps a line while they work and only a number afterwards', () => {
    const crew = crewOf([2, [h(5, { parent_conv: 2 })]])
    render(bar({ crew, crewWorking: crew.working() }))
    expect(line(2)!.textContent).toContain('1 yardımcı çalışıyor')
    act(() => crew.put(2, [h(5, { parent_conv: 2, status: 'done' })]))
    expect(line(2)).toBeNull()
    fireEvent.click(document.querySelector('[data-testid="conv-row-2"] .br-chip')!)
    expect(screen.getByTestId('branch-5')).toBeTruthy()
  })
  it('a folded group says who waits for the user, and the choice is there after a restart', () => {
    const crew = crewOf([1, [h(1), h(2)]])
    const { unmount } = render(bar({ crew, crewAsking: new Set([1002]) }))
    fireEvent.click(line(1)!)
    expect(screen.queryByTestId('branch-1')).toBeNull()
    expect(line(1)!.textContent).toBe('helper-2 seni bekliyor')
    unmount()
    render(bar({ crew: crewOf([1, [h(1)]]) }))
    expect(screen.queryByTestId('branch-1')).toBeNull()
    expect(line(1)).toBeTruthy()
  })
  it('folds to one quiet line once everybody is done, and not while one of them is on screen', () => {
    vi.useFakeTimers()
    const crew = crewOf([1, [h(1), h(2)]])
    const { rerender } = render(bar({ crew, openHelperId: '1' }))
    act(() => crew.put(1, [h(1, { status: 'done' }), h(2, { status: 'done' })]))
    act(() => { vi.advanceTimersByTime(CREW_FOLD_MS * 2) })
    expect(screen.getByTestId('branch-1').getAttribute('aria-current')).toBe('page')
    expect(screen.getByTestId('conv-row-1').getAttribute('aria-current')).toBeNull()
    expect(screen.getByTestId('conv-row-1').className).toContain('is-parent')
    rerender(bar({ crew, openHelperId: null }))
    act(() => { vi.advanceTimersByTime(CREW_FOLD_MS + 10) })
    expect(line(1)!.textContent).toContain('2 yardımcı bitti')
    expect(screen.queryByTestId('branch-1')).toBeNull()
  })
  it('the helpers of a chat branch hang under the row of its family', () => {
    render(bar({ crew: crewOf([1, [h(1)]], [3, [h(8, { parent_conv: 3 })]]) }))
    expect(screen.getByTestId('branch-1')).toBeTruthy()
    expect(screen.getByTestId('branch-8')).toBeTruthy()
  })
  it('a tick redraws the row it is about and leaves the other rows alone', () => {
    const crew = crewOf([1, [h(1), h(2)]])
    render(bar({ crew }))
    const [a, b] = [screen.getByTestId('branch-1'), screen.getByTestId('branch-2')]
    const seen: Element[] = []
    const watch = new MutationObserver(noop); watch.observe(document.querySelector('.side-scroll')!, { subtree: true, childList: true, characterData: true, attributes: true })
    act(() => crew.put(1, [h(1), h(2, { progress: { phase: 'writing' } })]))
    watch.takeRecords().forEach(r => seen.push(r.target as Element))
    expect(b.textContent).toContain('Yazıyor')
    expect(seen.length).toBeGreaterThan(0)
    expect(seen.every(el => !a.contains(el) && !screen.getByTestId('conv-row-2').contains(el))).toBe(true)
  })
  it('arrow keys walk the tree, Enter opens, Escape leaves an open branch', () => {
    const onOpenBranch = vi.fn(); const selectConversation = vi.fn()
    render(bar({ crew: crewOf([1, [h(1), h(2)]]), onOpenBranch, selectConversation, openHelperId: '2' }))
    const key = (k: string) => fireEvent.keyDown(document.activeElement!, { key: k })
    expect(document.querySelectorAll('[role="treeitem"][tabindex="0"]')).toHaveLength(1)
    screen.getByTestId('conv-row-1').focus()
    key('ArrowRight'); expect(document.activeElement).toBe(screen.getByTestId('branch-1'))
    key('Enter'); expect(onOpenBranch.mock.calls[0][0].agent_id).toBe('1')
    key('ArrowDown'); key('Escape')
    expect(selectConversation.mock.calls[0][0].id).toBe(1)
    expect(document.activeElement).toBe(screen.getByTestId('conv-row-1'))
    key('ArrowLeft'); expect(screen.queryByTestId('branch-1')).toBeNull()
    key('End'); expect(document.activeElement).toBe(screen.getByTestId('conv-row-2'))
    expect(document.querySelectorAll('[role="treeitem"][tabindex="0"]')).toHaveLength(1)
  })
})

describe('the conversation of a helper in the middle', () => {
  const room = (helper: Helper, over: Record<string, unknown> = {}) => <HelperRoom {...({ helper, parentId: 1, parentTitle: 'Alpha', parentWaits: false, onAskApproval: noop, onBack: noop, onWrite: noop, onStop: noop, ...over } as any)} />
  it('leads back by button and Escape, stops a running helper and explains when it reads your message', () => {
    const onBack = vi.fn(); const onStop = vi.fn(); const onWrite = vi.fn()
    render(room(h(1), { onBack, onStop, onWrite }))
    fireEvent.click(screen.getByTestId('helper-room-back')); fireEvent.keyDown(screen.getByTestId('helper-room'), { key: 'Escape' })
    expect(onBack).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByTestId('helper-room-stop')); expect(onStop).toHaveBeenCalledWith('1')
    fireEvent.click(screen.getByTestId('helper-room-write')); expect(onWrite).toHaveBeenCalled()
    expect(screen.getByText(/Elindeki işi bitirince okur/)).toBeTruthy()
    expect(screen.getByRole('textbox')).toBeTruthy()
  })
  it('a finished helper offers to continue from its last turn', () => {
    render(room(h(1, { status: 'done', progress: null })))
    expect(screen.getByText(/Kaldığı yerden devam eder/)).toBeTruthy()
    expect(screen.getByRole('textbox')).toBeTruthy()
    expect(screen.queryByTestId('helper-room-stop')).toBeNull()
  })
  it('asks for its card when another one is in hand, and shows it in place', () => {
    const onAskApproval = vi.fn()
    const { rerender } = render(room(h(1), { asking: new Set([1001]), onAskApproval }))
    expect(onAskApproval).toHaveBeenCalledTimes(1)
    rerender(room(h(1), { asking: new Set([1001]), onAskApproval, approval: <b>the card</b> }))
    expect(screen.getByText('the card')).toBeTruthy()
    expect(onAskApproval).toHaveBeenCalledTimes(1)
  })
})
