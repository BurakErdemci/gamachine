// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AnswerBody } from '../renderer/components/home/AnswerBody'
import { LiveWorkContext, useLiveWork, WorkPane } from '../renderer/components/home/LiveWork'
import { createLiveWork, goingOn, hostOf, liveWork, MOST_PICTURES, MOST_RECORDS, useKeepComputerPicture } from '../renderer/lib/liveWork'

const PIC = 'data:image/jpeg;base64,AAAA'
const nav = (id: string, more = {}) => ({ id, tool: 'mcp__gamachineBrowser__browser_navigate', success: true, at: 0, ...more })
const msg = (tool_calls: any[], content = '') => ({ id: 5, role: 'assistant', content, smells: [], timestamp: '', tool_calls }) as any

let on: Record<string, ((raw: any) => void)[]>
let calls: any[]
const send = (channel: string, raw: any) => act(() => { on[channel]?.forEach(f => f(raw)) })
const live = (conversationId: number, more = {}) => send('browser-live', { active: true, conversationId, activeTabId: 9, tabs: [{ id: 1, agent: true, url: 'https://www.docs.example/a', title: 'Doc A' }], ...more })
const picture = (conversationId: number, more = {}) => send('browser-card-frame', { conversationId, url: 'https://www.docs.example/a', title: 'Doc A', frame: PIC, width: 640, height: 400, ...more })

const props = { reveal: vi.fn(), onStop: vi.fn(async () => {}), onStopHelper: vi.fn(async () => {}) }
const Chat = ({ m, live: running = true, chat = 4, side = null as any, helpers = [] as any[] }) => {
  const api = useLiveWork({ chat, user: 1, answer: m, helpers, side, ...props })
  return <LiveWorkContext.Provider value={api}>
    <AnswerBody msg={m} text={m.content} live={running} card={false} now decisions={[]} workspacePath={null} onExportToUnity={() => {}} onOpenFile={() => {}} />
    <WorkPane api={api} />
  </LiveWorkContext.Provider>
}
const cards = () => screen.queryAllByTestId('live-work')

describe('live work in the chat', () => {
  beforeEach(() => {
    on = {}; calls = []; liveWork.clear(); localStorage.clear(); Object.values(props).forEach(f => f.mockClear());
    (window as any).ipc = {
      on: (c: string, f: any) => { (on[c] ||= []).push(f); return () => { on[c] = on[c].filter(x => x !== f) } },
      invoke: vi.fn(async (channel: string, req: any) => { calls.push([channel, req]); return req.op === 'halt' ? { halted: true } : null }),
    }
  })
  afterEach(() => { cleanup(); delete (window as any).ipc })

  it('one card per answer, however often the agent goes back, and a picture only of its own chat', () => {
    render(<Chat m={msg([nav('a'), nav('b', { at: 9 })], 'Some text more')} />)
    expect(cards()).toHaveLength(0)
    live(8); picture(8)
    expect(cards()).toHaveLength(0)
    live(4); picture(4)
    expect(cards()).toHaveLength(1)
    expect(cards()[0].textContent).toContain('Doc A')
    expect(cards()[0].textContent).toContain('docs.example')
    expect(cards()[0].querySelector('img')?.getAttribute('src')).toBe(PIC)
  })

  it('without the desktop app there is no card and nothing is asked for', () => {
    delete (window as any).ipc
    render(<Chat m={msg([nav('a')])} />)
    expect(cards()).toHaveLength(0)
  })

  it('is one line while the panel shows the same page, and a card while the panel shows a tab of the user', () => {
    const view = render(<Chat m={msg([nav('a')])} side="tarayici" />)
    // The tab opens blank, and with it the panel, before there is a page.
    live(4, { activeTabId: 1, tabs: [{ id: 1, agent: true, url: '', title: '' }] })
    expect(cards()).toHaveLength(0)
    live(4, { activeTabId: 1 }); picture(4)
    expect(cards()[0].dataset.line).toBeDefined()
    expect(calls.some(([, r]) => r.op === 'card-watch' && r.visible)).toBe(false)
    live(4, { activeTabId: 9 })
    expect(cards()[0].dataset.line).toBeUndefined()
    view.unmount()
    expect(calls.filter(([, r]) => r.op === 'card-watch').at(-1)[1].visible).toBe(false)
  })

  it('keeps the last picture of a page, drops it on a sign-in page and when the browser is cleared', () => {
    const m = msg([nav('a')])
    const view = render(<Chat m={m} />)
    live(4); picture(4)
    picture(4, { frame: null, private: true, title: 'Sign in' })
    expect(cards()[0].querySelector('img')).toBeNull()
    picture(4)
    view.rerender(<Chat m={m} live={false} />)
    expect(cards()[0].querySelector('img')).not.toBeNull()
    expect(screen.queryByText('Durdur')).toBeNull()
    // The user goes elsewhere in the same tab afterwards: that is not what the agent did.
    picture(4, { url: 'https://bank.example/', frame: 'data:image/jpeg;base64,BBBB' })
    expect(cards()[0].querySelector('img')?.getAttribute('src')).toBe(PIC)
    send('browser-card-frame', { forget: 'all' })
    expect(cards()[0].querySelector('img')).toBeNull()
    expect(cards()[0].dataset.line).toBeDefined()
    send('browser-card-frame', { forget: { conversationId: 4 } })
    expect(cards()).toHaveLength(0)
  })

  it('stops asking for pictures when the card scrolls out of view, and asks again when it is back', () => {
    let see: any
    vi.stubGlobal('IntersectionObserver', class { constructor(f: any) { see = (v: boolean) => act(() => f([{ isIntersecting: v }])) } observe() {} disconnect() {} })
    const watch = () => calls.filter(([, r]) => r.op === 'card-watch').map(([, r]) => r.visible)
    render(<Chat m={msg([nav('a')])} />)
    live(4)
    expect(watch()).toEqual([])
    see(true); see(false); see(true)
    expect(watch()).toEqual([true, false, true])
    vi.unstubAllGlobals()
  })

  it('Stop ends the page and the turn; a click opens the panel on the agent tab', async () => {
    render(<Chat m={msg([nav('a')])} />)
    live(4); picture(4)
    await act(async () => { fireEvent.click(screen.getByText('Durdur')) })
    expect(calls).toContainEqual(['browser-live', { op: 'halt', conversationId: 4 }])
    expect(props.onStop).toHaveBeenCalledTimes(1)
    fireEvent.click(document.querySelector('.work-stage')!)
    expect(calls).toContainEqual(['browser-live', { op: 'select', conversationId: 4, tabId: 1 }])
    expect(props.reveal).toHaveBeenCalledWith('tarayici', true)
  })

  it('names the helper, stops only that helper, and shows its page to watch', async () => {
    const helper = { agent_id: '3', chat_id: 70, name: 'belgeci', status: 'running' }
    render(<Chat m={msg([{ id: 'g', tool: 'agent_start', success: true, at: 0 }])} helpers={[helper]} side="tarayici" />)
    live(70); picture(70)
    expect(cards()[0].textContent).toContain('belgeci')
    await act(async () => { fireEvent.click(screen.getByText('Durdur')) })
    expect(props.onStopHelper).toHaveBeenCalledWith('3')
    expect(props.onStop).not.toHaveBeenCalled()
    fireEvent.click(document.querySelector('.work-stage')!)
    expect(screen.getByTestId('live-work-pane').querySelector('img')).not.toBeNull()
    expect(cards()[0].dataset.line).toBeDefined()
  })

  it('leaves no picture of the desktop behind, only the app and the time', () => {
    const m = msg([{ id: 'c', tool: 'mcp__gamachineComputer__computer_click', success: true, at: 0 }])
    const view = render(<Chat m={m} />)
    send('computer-use-live', { active: true, conversationId: 4, target: { app_name: 'Unity' }, last: { tool: 'computer_click' }, frame: null })
    expect(calls).toContainEqual(['computer-use-live', { op: 'card-visible', visible: true }])
    const id = [...liveWork.all().keys()][0]
    act(() => liveWork.change(id, { frame: { src: PIC, w: 480, h: 300, at: 1 } }))
    expect(cards()[0].querySelector('img')).not.toBeNull()
    view.rerender(<Chat m={m} live={false} />)
    expect(liveWork.get(id)?.frame).toBeNull()
    expect(cards()[0].textContent).toContain('Unity')
    expect(calls.at(-1)).toEqual(['computer-use-live', { op: 'card-visible', visible: false }])
  })

  // The shapes as the providers send them on: codex_session.py (item/started of an mcpToolCall) and agy_session.py
  // (step_update of a tool; useChat gives it an id), and a turn followed from outside, which brings only the summary.
  const doing = (conversationId: number, agentOp?: string) => live(conversationId, agentOp ? { agentOp } : {})
  it.each([
    ['Codex', { id: 'item_1', tool: 'mcpToolCall', args: { server: 'unityai', tool: 'browser_navigate', arguments: '{"url": "https://www.docs.example/a"}' }, summary: 'unityai · browser_navigate', at: 0 }],
    ['agy', { id: 'c1', tool: 'call_mcp_tool', args: { ServerName: 'gamachineBrowser', ToolName: 'browser_navigate', Arguments: { url: 'https://www.docs.example/a' } }, at: 0 }],
    ['a followed Codex turn', { id: 'c2', tool: 'mcpToolCall', summary: 'unityai · browser_navigate' }],
  ])('%s has a card at its own step', (_who, step) => {
    render(<Chat m={msg([step])} />)
    live(4); picture(4)
    expect(cards()).toHaveLength(1)
    expect(cards()[0].querySelector('img')).not.toBeNull()
    expect([...liveWork.all().values()][0].anchor).toBe(step.id)
  })

  it('has a card from what main reports alone, when no step says it is the browser', () => {
    const nameless = { id: 'x', tool: 'call_mcp_tool', at: 0 }
    const view = render(<Chat m={msg([nameless])} />)
    // The page is there from an earlier turn: that alone is no work.
    doing(4)
    expect(cards()).toHaveLength(0)
    doing(4, 'click'); picture(4)
    expect(cards()).toHaveLength(1)
    expect(cards()[0].textContent).toContain('Tıklıyor')
    doing(4)
    expect(cards()[0].dataset.going).toBeDefined()
    view.rerender(<Chat m={msg([nameless, { id: 'r', tool: 'Read', at: 0 }])} />)
    expect(cards()[0].dataset.going).toBeUndefined()
    // One card, also when the name comes after all.
    view.rerender(<Chat m={msg([nameless, nav('late')])} />)
    doing(4, 'scroll')
    expect(cards()).toHaveLength(1)
  })

  it.each([[false, false], [false, true], [true, false], [true, true]])(
    'ends browser work when its tab disappears (named step: %s, user tab remains: %s)',
    (named, remaining) => {
      const steps = named ? [nav('step', { success: undefined })] : []
      const view = render(<Chat m={msg(steps)} />)
      live(4, { agentOp: 'click' })
      expect(liveWork.signalOf('browser', 4)?.busy).toBe(true)
      const tabs = remaining ? [{ id: 9, agent: false, url: 'https://mail.example/inbox', title: 'Mail' }] : []
      live(4, { active: remaining, activeTabId: remaining ? 9 : null, tabs })
      expect(liveWork.signalOf('browser', 4)?.busy ?? false).toBe(false)
      expect(liveWork.newest('browser', 4)?.going).toBe(false)
      view.rerender(<Chat m={{ ...msg([], 'A plain answer'), id: 6 }} />)
      expect([...liveWork.all().values()].some(work => work.answer === 6)).toBe(false)
      expect(cards().some(card => card.textContent?.includes('Mail'))).toBe(false)
    },
  )

  it('has a card with no step at all, at the end of the answer, and keeps it when the stored answer takes over', () => {
    const streamed = { ...msg([], 'Looking.'), id: 1.7e12 }
    const view = render(<Chat m={streamed} />)
    for (let i = 0; i < 2; i++) send('computer-use-live', { active: true, conversationId: 4, target: { app_name: 'Unity' }, last: { tool: 'computer_click', at: 1 }, frame: null })
    expect(cards()[0].textContent).toContain('Unity')
    view.rerender(<Chat m={{ ...streamed, id: 31 }} live={false} />)
    expect(cards()).toHaveLength(1)
  })

  it('shows the work of a helper whose steps are not named', () => {
    const helper = { agent_id: '3', chat_id: 70, name: 'belgeci', status: 'running', progress: { phase: 'running_tool', step: { tool: 'mcpToolCall' } } }
    render(<Chat m={msg([{ id: 'g', tool: 'agent_start', success: true, at: 0 }])} helpers={[helper]} />)
    doing(70, 'navigate'); picture(70)
    expect(cards()[0].textContent).toContain('belgeci')
    expect(cards()[0].dataset.going).toBeDefined()
  })

  it('ends the stretch of a chat that is left: no time runs on, and no picture of the desktop stays', () => {
    const m = msg([{ id: 'c', tool: 'mcp__gamachineComputer__computer_click', at: 0 }])
    const view = render(<Chat m={m} />)
    send('computer-use-live', { active: true, conversationId: 4, target: { app_name: 'Unity' }, last: { tool: 'computer_click', at: 1 }, frame: null })
    const id = [...liveWork.all().keys()][0]
    act(() => liveWork.change(id, { frame: { src: PIC, w: 480, h: 300, at: 1 } }))
    view.rerender(<Chat m={{ ...msg([]), id: 6 }} chat={5} live={false} />)
    expect(liveWork.get(id)).toMatchObject({ going: false, frame: null })
  })

  it('a desktop picture that is decoded after the end does not come back', () => {
    const made: any[] = []
    vi.stubGlobal('Image', class { onload: any; naturalWidth = 480; naturalHeight = 300; src = ''; constructor() { made.push(this) } })
    const m = msg([{ id: 'c', tool: 'mcp__gamachineComputer__computer_click', at: 0 }])
    const view = render(<Chat m={m} />)
    send('computer-use-live', { active: true, conversationId: 4, target: { app_name: 'Unity' }, last: { tool: 'computer_click', at: 1 }, frame: PIC })
    view.rerender(<Chat m={m} live={false} />)
    act(() => { made.forEach(i => i.onload?.()) })
    expect(liveWork.get('computer:c')!.frame).toBeNull()
    vi.unstubAllGlobals()
  })

  it('Stop names the chat of its card, and says when main refused', async () => {
    (window as any).ipc.invoke = vi.fn(async (channel: string, req: any) => { calls.push([channel, req]); return req.op === 'halt' ? { halted: false, error: 'no' } : null })
    render(<Chat m={msg([{ id: 'c', tool: 'mcp__gamachineComputer__computer_click', at: 0 }])} />)
    send('computer-use-live', { active: true, conversationId: 4, target: { app_name: 'Unity' }, last: { tool: 'computer_click', at: 1 }, frame: null })
    await act(async () => { fireEvent.click(screen.getByText('Durdur')) })
    expect(calls).toContainEqual(['computer-use-live', { op: 'halt', conversationId: 4 }])
    cleanup(); liveWork.clear()
    render(<Chat m={msg([nav('a')])} />)
    live(4); picture(4)
    await act(async () => { fireEvent.click(screen.getByText('Durdur')) })
    expect(screen.queryByText('Durmadı, yeniden dene')).not.toBeNull()
  })

  it('a new picture does not draw the page that holds the chat again', () => {
    let drawn = 0
    const still = msg([nav('a')])
    const Page = () => { drawn++; const api = useLiveWork({ chat: 4, user: 1, answer: still, helpers: none, side: null, ...props }); return <LiveWorkContext.Provider value={api}><p>chat</p></LiveWorkContext.Provider> }
    const none: any[] = []
    render(<Page />)
    act(() => liveWork.begin({ id: 'browser:a', surface: 'browser', source: 4, helper: null, anchor: 'a' }))
    live(4); picture(4)
    const before = drawn
    for (let i = 0; i < 10; i++) picture(4, { frame: PIC + i })
    expect(liveWork.get('browser:a')!.frame!.src).toBe(PIC + 9)
    expect(drawn).toBe(before)
  })
})

describe('the record behind the cards', () => {
  it('keeps a bounded number of records, and never drops one that is seen or at work', () => {
    const work = createLiveWork(() => 0)
    for (let i = 0; i < MOST_RECORDS + 60; i++) {
      work.begin({ id: `b${i}`, surface: 'browser', source: i, helper: null, anchor: 'x' })
      if (i === 0) work.see('b0', true)
      if (i !== 1) work.change(`b${i}`, { going: false })
    }
    expect(work.all().size).toBe(MOST_RECORDS)
    expect([work.get('b0'), work.get('b1')].every(Boolean)).toBe(true)
    expect(work.get('b2')).toBeUndefined()
  })

  it('forgets both activity signals when a chat is deleted, even without a card', () => {
    const store = createLiveWork()
    const changed = vi.fn()
    store.subscribe(changed)
    store.signal('browser', 4, 'click', true)
    store.signal('computer', 4, 'press', true)
    store.signal('browser', 7, 'scroll', true)
    changed.mockClear()
    store.picture({ forget: { conversationId: 4 } })
    expect(store.signalOf('browser', 4)).toBeUndefined()
    expect(store.signalOf('computer', 4)).toBeUndefined()
    expect(store.signalOf('browser', 7)?.busy).toBe(true)
    expect(changed).toHaveBeenCalled()
  })

  it('drops the pictures of a removed site, and those of the desktop when they are no longer kept', () => {
    liveWork.clear()
    for (const [id, surface] of [['b', 'browser'], ['c', 'computer']] as const) {
      liveWork.begin({ id, surface, source: 4, helper: null, anchor: 'x' })
      liveWork.change(id, { going: false, url: surface === 'browser' ? 'https://sub.docs.example/a' : '', frame: { src: PIC, w: 1, h: 1, at: 1 } })
    }
    liveWork.picture({ forget: { site: 'other.example' } })
    expect(liveWork.get('b')!.frame).not.toBeNull()
    liveWork.picture({ forget: { site: 'docs.example' } })
    expect(liveWork.get('b')!.frame).toBeNull()
    const { result } = renderHook(() => useKeepComputerPicture())
    act(() => result.current[1](true))
    expect(liveWork.get('c')!.frame).not.toBeNull()
    act(() => result.current[1](false))
    expect(liveWork.get('c')!.frame).toBeNull()
  })

  it('keeps a bounded number of pictures and adds up the time worked', () => {
    let now = 0
    const work = createLiveWork(() => now)
    for (let i = 0; i < MOST_PICTURES + 5; i++) {
      work.begin({ id: `b${i}`, surface: 'browser', source: i, helper: null, anchor: 'x' })
      work.picture({ conversationId: i, url: 'https://a.example/', title: '', frame: PIC, width: 1, height: 1 })
      now += 1000
      work.change(`b${i}`, { going: false })
    }
    work.begin({ id: 'last', surface: 'browser', source: 999, helper: null, anchor: 'x' })
    work.picture({ conversationId: 999, url: 'https://a.example/', title: '', frame: PIC, width: 1, height: 1 })
    expect([...work.all().values()].filter(w => w.frame).length).toBe(MOST_PICTURES + 1)
    expect(work.get('b0')?.workedMs).toBe(1000)
  })

  it('is at work until another tool or a long text follows', () => {
    expect(goingOn([nav('a')] as any, 100, 'browser')).toBe(true)
    expect(goingOn([nav('a')] as any, 900, 'browser')).toBe(false)
    expect(goingOn([nav('a'), { id: 'r', tool: 'Read' }] as any, 0, 'browser')).toBe(false)
    expect(hostOf('https://www.unity.com/x')).toBe('unity.com')
  })
})
