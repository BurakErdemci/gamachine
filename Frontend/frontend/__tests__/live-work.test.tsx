// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AnswerBody } from '../renderer/components/home/AnswerBody'
import { LiveWorkContext, useLiveWork, WorkPane } from '../renderer/components/home/LiveWork'
import { createLiveWork, goingOn, hostOf, liveWork, MOST_PICTURES } from '../renderer/lib/liveWork'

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
    expect(props.reveal).toHaveBeenCalledWith('tarayici', false)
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
})

describe('the record behind the cards', () => {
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
