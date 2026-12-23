/** The robots in the chat: one body for each agent, in the phase its words name, gone home when the work is over. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { HelperWatch } from '../renderer/components/home/HelperWatch'
import { HelperResultCard } from '../renderer/components/home/HelperResultCard'
import { LeadLine, useLeadStand, type LeadEnd } from '../renderer/components/home/LeadLine'
import { nowPhase, nowText } from '../renderer/components/home/NowLine'
import { Robot, NameSeat } from '../renderer/components/robot/Robot'
import { stillRobot, COLOURS } from '../renderer/components/robot/robotArt'
import { HABITS, POSES, reach } from '../renderer/components/robot/poses'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import type { Cast } from '../renderer/lib/robotPhase'
import { cevir } from '../renderer/lib/i18n'
import { playsByHand } from '../renderer/lib/playtest'

const CASTS = Object.keys(COLOURS) as Cast[]
const helper = (n: number, over: Partial<Helper> = {}): Helper => ({
  agent_id: String(n), chat_id: 40 + n, name: `h${n}`, model_name: 'gpt-6-luna', provider_type: 'subscription', status: 'running',
  progress: { phase: 'thinking', steps_done: 0, elapsed_s: 30 }, pictures: [], ...over,
})
const doing = (h: Partial<Helper['progress'] & object>) => ({ progress: { steps_done: 0, elapsed_s: 30, ...h } as Helper['progress'] })

/** An animation engine that finishes when told to: `done()` ends everything that runs. */
let running: { finish: () => void }[] = []
const done = async () => { const now = running; running = []; now.forEach(a => a.finish()); await act(async () => {}) }
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
  Element.prototype.animate = vi.fn(function () {
    let finish = () => {}
    const a: any = { cancel: vi.fn(), playState: 'running', finished: new Promise<void>(r => { finish = () => { a.playState = 'finished'; r(); a.onfinish?.() } }) }
    running.push({ finish: () => finish() })
    return a
  }) as any
  Element.prototype.getAnimations = () => []
})
afterEach(() => { cleanup(); running = []; vi.useRealTimers(); delete (Element.prototype as any).animate; delete (Element.prototype as any).getAnimations })
const pass = async (ms: number) => { await act(async () => { vi.advanceTimersByTime(ms) }) }
const phaseOf = (el: Element | null | undefined) => el?.querySelector('.rb')?.getAttribute('data-phase')

describe('the drawing', () => {
  it('every robot is its own and shows one look, one mouth and at most one thing at a time', () => {
    expect(new Set(CASTS.map(c => stillRobot(c))).size).toBe(CASTS.length)
    for (const cast of CASTS) for (const full of [false, true]) {
      const { container, unmount, rerender } = render(<Robot cast={cast} phase="write" full={full} no={2} />)
      const el = container.querySelector<HTMLElement>('.rb')!
      expect([el.dataset.eyes, el.dataset.mouth, el.dataset.held]).toEqual(['busy', 'small', 'keys'])
      expect(el.getAttribute('aria-hidden')).toBe('true')
      expect(el.querySelector('text')?.textContent).toBe('2')
      rerender(<Robot cast={cast} phase="write" full={full} />)
      expect(container.querySelector('.rb')).toBe(el)
      expect(el.querySelector<SVGGElement>('.rb-no')!.style.display).toBe('none')
      expect(el.querySelectorAll('[id]')).toHaveLength(0)
      unmount()
    }
  })
  it('orange belongs to what waits for the user: no robot is that colour', () => {
    expect(JSON.stringify(COLOURS).toUpperCase()).not.toContain('FF6B3D')
  })
  it('every phase has a pose and something to do, and an arm reaches where it is sent', () => {
    expect(Object.keys(HABITS).sort()).toEqual(Object.keys(POSES).sort())
    const [shoulder, elbow] = reach(214, 470)
    const rad = Math.PI / 180
    const x = 206 - 46 * Math.sin(shoulder * rad) - 58 * Math.sin((shoulder + elbow) * rad)
    const y = 402 + 46 * Math.cos(shoulder * rad) + 58 * Math.cos((shoulder + elbow) * rad)
    expect([Math.round(x), Math.round(y)]).toEqual([214, 470])
  })
})

describe('who moves', () => {
  /** Everybody is on the screen. */
  class Seen { constructor(private tell: (e: any[]) => void) {} observe(target: Element) { this.tell([{ target, isIntersecting: true }]) } unobserve() {} disconnect() {} }
  it('one at a time, and nobody while the window is hidden or once they are gone', async () => {
    vi.resetModules()
    vi.stubGlobal('IntersectionObserver', Seen)
    const { Robot: Fresh } = await import('../renderer/components/robot/Robot')
    const moves: { at: number; ms: number; who: Element }[] = []
    Element.prototype.animate = vi.fn(function (this: Element, _k: any, o: any) { moves.push({ at: performance.now(), ms: o.duration, who: this.closest('.rb')! }); return { cancel() {}, playState: 'running', finished: new Promise(() => {}) } }) as any
    const { unmount } = render(<>{(['write', 'play', 'read', 'think'] as const).map(p => <Fresh key={p} cast="codex" phase={p} />)}</>)
    await pass(20000)
    expect(new Set(moves.map(m => m.who)).size).toBe(4)
    for (const a of moves) for (const b of moves) if (a.who !== b.who) expect(b.at >= a.at + a.ms || a.at >= b.at + b.ms, `${a.at} ${b.at}`).toBe(true)
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await pass(3000)
    const then = moves.length
    await pass(20000)
    expect(moves.length).toBe(then)
    hidden.mockRestore()
    document.dispatchEvent(new Event('visibilitychange'))
    await pass(5000)
    expect(moves.length).toBeGreaterThan(then)
    unmount()
    const last = moves.length
    await pass(10000)
    expect(moves.length).toBe(last)
    expect(vi.getTimerCount()).toBe(0)
    vi.unstubAllGlobals()
  })
})

describe('the helpers', () => {
  it('a step that was over before anybody looked is still seen, and pose and words change together', async () => {
    const view = render(<HelperWatch helpers={[helper(1)]} />)
    const cell = () => screen.getByTestId('crew-cell-1')
    await pass(2500)
    view.rerender(<HelperWatch helpers={[helper(1, doing({ phase: 'thinking', steps_done: 1, last_steps: [{ tool: 'Edit', target: 'Assets/Bell.cs', ok: true }] }))]} />)
    await pass(1)
    expect(phaseOf(cell())).toBe('write')
    expect(within(cell()).getByText(cevir('now.editOne', { ad: 'Bell.cs' }))).toBeTruthy()
    await pass(1800)
    expect(phaseOf(cell())).toBe('write')
    await pass(400)
    expect(phaseOf(cell())).toBe('think')
    await pass(200)
    expect(cell().textContent).toContain(cevir('now.think'))
  })
  it('the name read aloud says which program it is, and pressing it opens its conversation', () => {
    const onOpen = vi.fn()
    render(<HelperWatch helpers={[helper(1), helper(2, { model_name: 'claude-opus-5-6' }), helper(3)]} onOpen={onOpen} />)
    const [a, b] = screen.getAllByRole('button')
    const said = (el: Element) => el.querySelector('.crew-words')!.textContent
    expect(said(a)).toBe(`h1 · Codex 1: ${cevir('now.think')}`)
    expect(said(b)).toBe(`h2 · Claude Code: ${cevir('now.think')}`)
    fireEvent.click(b)
    expect(onOpen.mock.calls[0][0].agent_id).toBe('2')
  })
  it('a program that brings pictures of the game plays it', async () => {
    const run = doing({ phase: 'running_tool', step: { tool: 'mcp__gamachineScript__run_script' } })
    const view = render(<HelperWatch helpers={[helper(1, run)]} />)
    expect(phaseOf(screen.getByTestId('crew-cell-1'))).toBe('run')
    await pass(2000)
    view.rerender(<HelperWatch helpers={[helper(1, { ...run, pictures: [{ path: 'C:\\g\\a.png', kind: 'game' }] })]} />)
    await pass(1000)
    expect(phaseOf(screen.getByTestId('crew-cell-1'))).toBe('play')
  })
  it('one that is done stays until it has left; one that was cleared away or was never seen does not', async () => {
    const onHere = vi.fn()
    const view = render(<HelperWatch helpers={[helper(1), helper(2)]} onHere={onHere} />)
    view.rerender(<HelperWatch helpers={[helper(1, { status: 'done' }), helper(2, { status: 'done', dismissed: true }), helper(3, { status: 'done' })]} onHere={onHere} />)
    await pass(1)
    expect(phaseOf(screen.getByTestId('crew-cell-1'))).toBe('done')
    expect(screen.queryByTestId('crew-cell-2')).toBeNull()
    expect(screen.queryByTestId('crew-cell-3')).toBeNull()
    await pass(1300)
    await done()
    expect(screen.queryByTestId('helper-watch')).toBeNull()
    expect(onHere.mock.calls.at(-1)).toEqual([false])
  })
  it('with less motion everybody is simply there or gone', () => {
    document.documentElement.dataset.motion = 'reduced'
    try {
      const view = render(<HelperWatch helpers={[helper(1)]} />)
      expect(phaseOf(screen.getByTestId('crew-cell-1'))).toBe('think')
      view.rerender(<HelperWatch helpers={[helper(1, { status: 'done' })]} />)
      expect(screen.queryByTestId('crew-cell-1')).toBeNull()
      expect(Element.prototype.animate).not.toHaveBeenCalled()
    } finally { delete document.documentElement.dataset.motion }
  })
})

describe('the chat\'s own robot', () => {
  const Chat: React.FC<{ chat?: number; working?: boolean; crew?: boolean; end?: LeadEnd }> = ({ chat = 1, working = false, crew = false, end = null }) => {
    const { stand, came, home } = useLeadStand(chat, working, crew)
    return <div className="thread-col">
      <NameSeat cast="claude" home away={stand !== null} />
      {stand && <LeadLine key={chat} cast="claude" stand={stand} came={came} phase={stand === 'crew' ? 'wait' : 'think'} text={stand} end={end} onHome={home} />}
    </div>
  }
  const bodies = () => document.querySelectorAll('.rb, .rb-still').length
  it('has one body: at its name, or on the last line, and back at its name when it has arrived', async () => {
    const view = render(<Chat />)
    expect(bodies()).toBe(1)
    view.rerender(<Chat working />)
    expect(bodies()).toBe(1)
    expect(document.querySelector('.rb-still')).toBeNull()
    view.rerender(<Chat end="done" />)
    await pass(1)
    expect(phaseOf(screen.getByTestId('now-line'))).toBe('done')
    expect(screen.getByTestId('now-line').textContent).toBe('')
    expect(bodies()).toBe(1)
    await pass(1300)
    await done()
    expect(screen.queryByTestId('now-line')).toBeNull()
    expect(document.querySelector('[data-lead-home] .rb-still')).toBeTruthy()
  })
  it('waits on the line while its helpers work, and a new turn finds it there', async () => {
    const view = render(<Chat working />)
    view.rerender(<Chat crew />)
    expect(screen.getByTestId('now-line').textContent).not.toBe('')
    await pass(3000)
    expect(phaseOf(screen.getByTestId('now-line'))).toBe('wait')
    const body = document.querySelector('.rb')
    view.rerender(<Chat working />)
    expect(document.querySelector('.rb')).toBe(body)
  })
  it('another chat is opened: nobody waves goodbye', () => {
    const view = render(<Chat working />)
    view.rerender(<Chat chat={2} />)
    expect(screen.queryByTestId('now-line')).toBeNull()
  })
  it('an answer that was cut off says so in its face', async () => {
    const view = render(<Chat working />)
    view.rerender(<Chat end="stop" />)
    await pass(1)
    expect(document.querySelector<HTMLElement>('.rb')!.dataset.eyes).toBe('shut')
  })
})

it('the words and the pose of the last line come from the same facts', () => {
  const at = (now: Parameters<typeof nowText>[1]) => [nowPhase(cevir, now), nowText(cevir, now)]
  const read = { tool: 'Read', args: { file_path: 'Assets/A.cs' } }
  expect(at({ steps: [read] })).toEqual(['read', cevir('now.readOne', { ad: 'A.cs' })])
  expect(at({ steps: [{ ...read, success: true }], activity: { detail: '🔧 Read' } })).toEqual(['think', cevir('now.think')])
  expect(at({ activity: { detail: cevir('activity.writing') }, text: 'a' })[0]).toBe('say')
  expect(at({ waiting: true, steps: [read] })).toEqual(['ask', cevir('now.yours')])
  expect(at({ steps: [{ tool: 'mcp__unityMCP__play_step', args: {} }] })).toEqual(['play', cevir('now.play')])
  expect(at({ activity: { detail: 'Bağlantı yenileniyor…' } })).toEqual(['idle', 'Bağlantı yenileniyor'])
})

it('the agent plays while its own hand steps the game, and waits while a run plays by itself', () => {
  const script = { tool: 'mcp__gamachineScript__run_script', args: { code: 'await tools.play_step({frames:5})' } }
  const progress = (frames: number) => ({ calls: 1, frames, errors: 0, shots: [] })
  expect(playsByHand([{ tool: 'mcp__unityMCP__play_step', args: {} }])).toBe(true)
  expect(playsByHand([{ ...script, progress: progress(217) }])).toBe(true)
  expect(playsByHand([{ ...script, progress: progress(0) }])).toBe(false)
  expect(playsByHand([{ ...script, progress: progress(217), success: true }])).toBe(false)
  expect(playsByHand([{ tool: 'mcp__unityMCP__play_run', args: { action: 'wait' } }])).toBe(false)
})

it('a result is handed over by the one who made it, with the face of how it went', () => {
  const card = (status: string) => <HelperResultCard content={`[SUB-AGENT RESULT] #4 "boss" (gpt-6-luna): ${status}\nx\n\nBitti.`} no={2} />
  const face = () => document.querySelector<HTMLElement>('.note-bot')!.style.backgroundImage
  const { rerender } = render(card('done'))
  const good = face()
  expect(good).toBe(stillRobot('codex', 'glad', 2))
  rerender(card('error'))
  expect(face()).not.toBe(good)
})
