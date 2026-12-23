/** Following the end of the chat at a reading pace (useAutoScroll with `glide`), on a thread with a made-up layout. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import React, { useEffect } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useAutoScroll } from '../renderer/hooks/home/useAutoScroll'
import { FOLLOWED, glideHeight, holdRoom } from '../renderer/lib/motion'

const VIEW = 600
let list = 1000 // height of the list without the kept room
let top = 0
let grown: (() => void)[] = []
let frames: ((t: number) => void)[] = []
let now = 0
const saved = { RO: (globalThis as any).ResizeObserver, raf: globalThis.requestAnimationFrame, caf: globalThis.cancelAnimationFrame }

const Chat: React.FC<{ n: number; chat?: number }> = ({ n, chat = 1 }) => {
  const s = useAutoScroll({ glide: true })
  useEffect(() => { s.repin() }, [chat]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { s.followIfPinned() }, [n]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="thread" data-testid="thread" onScroll={s.onScroll}>
      <div data-testid="list"><p data-testid="card" /><div data-testid="end" ref={s.endRef} /></div>
      <output data-testid="pinned">{String(s.isPinned)}</output>
      <button onClick={() => s.scrollToBottom()}>in</button>
    </div>
  )
}
const room = () => parseFloat(document.querySelector<HTMLElement>('.thread-room')?.style.height || '0')
const total = () => list + room()
const layout = () => {
  const thread = screen.getByTestId('thread')
  Object.defineProperty(thread, 'clientHeight', { get: () => VIEW, configurable: true })
  Object.defineProperty(thread, 'scrollHeight', { get: total, configurable: true })
  Object.defineProperty(thread, 'scrollTop', { get: () => top, set: v => { top = Math.max(0, Math.min(v, total() - VIEW)) }, configurable: true })
  Object.defineProperty(screen.getByTestId('list'), 'offsetHeight', { get: () => list, configurable: true })
}
/** New height, as the browser does it: clamp, then the observers. */
const resize = (to: number) => act(() => { list = to; top = Math.min(top, Math.max(0, total() - VIEW)); grown.forEach(f => f()) })
const frame = () => act(() => { now += 16.7; const run = frames; frames = []; run.forEach(f => f(now)); top = Math.min(top, Math.max(0, total() - VIEW)); fireEvent.scroll(screen.getByTestId('thread')) })
const travel = (n = 200) => { const steps: number[] = []; for (let i = 0; i < n && frames.length; i++) { const before = top; frame(); steps.push(top - before) } return steps }

beforeEach(() => {
  list = 1000; top = 0; grown = []; frames = []; now = 5000
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  ;(Element.prototype as any).animate = () => ({})
  ;(globalThis as any).ResizeObserver = class { constructor(cb: () => void) { grown.push(cb) } observe() {} disconnect() {} }
  globalThis.requestAnimationFrame = (f: any) => frames.push(f)
  globalThis.cancelAnimationFrame = () => { frames = [] }
})
afterEach(() => {
  cleanup(); vi.restoreAllMocks()
  delete (Element.prototype as any).animate
  ;(globalThis as any).ResizeObserver = saved.RO
  globalThis.requestAnimationFrame = saved.raf; globalThis.cancelAnimationFrame = saved.caf
})
const opened = () => {
  const view = render(<Chat n={1} />)
  layout()
  resize(1000)
  expect(top).toBe(400) // an opened chat is at its end at once
  fireEvent.scroll(screen.getByTestId('thread'))
  now += 3000
  return view
}

describe('the chat glides', () => {
  it('a card 310 px high is followed without a step over 12 px, down to the last pixel', () => {
    opened()
    resize(1310)
    expect(top).toBe(400) // nothing in the frame it arrives
    const steps = travel()
    expect(top).toBe(710)
    expect(Math.max(...steps)).toBeLessThanOrEqual(12)
    expect(Math.min(...steps)).toBeGreaterThanOrEqual(0)
    expect(steps.length * 16.7).toBeLessThan(900)
  })

  it('goes with a card that is opening, step for step: its lower edge does not move on screen', () => {
    opened()
    let ended = () => {}
    ;(Element.prototype as any).getAnimations = () => []
    ;(Element.prototype as any).animate = () => { const a: any = {}; ended = () => a.onfinish(); return a }
    glideHeight(screen.getByTestId('card'), 0, 300)
    const below: number[] = []
    for (let h = 2; h <= 300; h += 8) {
      // In a frame: the animation takes its next height, then the frame's callbacks run, then the observers.
      list = 1000 + h
      frame()
      resize(1000 + h)
      below.push(total() - VIEW - top)
    }
    ended()
    travel()
    expect(Math.max(...below)).toBeLessThanOrEqual(2)
    expect(top).toBe(total() - VIEW)
    delete (Element.prototype as any).getAnimations
  })

  it('one turn of the wheel upwards is enough to stay, even close to the end; coming back resumes', () => {
    const view = opened()
    const thread = screen.getByTestId('thread')
    fireEvent.wheel(thread, { deltaY: -20 })
    top = 375; fireEvent.scroll(thread)
    expect(screen.getByTestId('pinned').textContent).toBe('false')
    resize(1400)
    view.rerender(<Chat n={2} />)
    travel()
    expect(top).toBe(375)
    top = 800; fireEvent.scroll(thread)
    expect(screen.getByTestId('pinned').textContent).toBe('true')
    resize(1450); travel()
    expect(top).toBe(850)
  })

  it('a wheel turn stops a glide on its way', () => {
    opened()
    resize(1400)
    for (let i = 0; i < 5; i++) frame()
    const at = top
    fireEvent.wheel(screen.getByTestId('thread'), { deltaY: -100 })
    travel()
    expect(top).toBe(at)
  })

  it('a folding card leaves its room until new text has filled it: the text above does not move', () => {
    opened()
    act(() => { holdRoom(screen.getByTestId('card')) })
    resize(1000); resize(900); resize(760)
    expect([top, room()]).toEqual([400, 240])
    resize(880)
    expect([top, room()]).toEqual([400, 120])
    resize(1060); travel()
    expect(room()).toBe(0)
    expect(top).toBe(460)
  })

  it('room that nothing fills is given back: the last words come down to the end without a jump', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      opened()
      act(() => { holdRoom(screen.getByTestId('card')) })
      resize(760)
      act(() => { vi.advanceTimersByTime(1000) })
      expect([top, room()]).toEqual([400, 240])
      act(() => { vi.advanceTimersByTime(300) })
      const steps = travel()
      expect([top, room()]).toEqual([160, 0])
      expect(Math.max(...steps.map(Math.abs))).toBeLessThanOrEqual(12)
      expect(Math.max(...steps)).toBeLessThanOrEqual(0)
      expect(screen.getByTestId('pinned').textContent).toBe('true')
    } finally { vi.useRealTimers() }
  })

  it('what stands at the end is told as soon as the view is put back', () => {
    opened()
    const seen: number[] = []
    screen.getByTestId('thread').addEventListener(FOLLOWED, () => seen.push(top))
    act(() => { holdRoom(screen.getByTestId('card')) })
    resize(760)
    expect(seen.at(-1)).toBe(400)
  })

  it('another chat opens at its end, without a ride through it', () => {
    const view = opened()
    view.rerender(<Chat n={2} chat={2} />)
    resize(9000)
    expect(top).toBe(8400)
  })

  it('the way down from far above is short', () => {
    opened()
    list = 9000; top = 0; fireEvent.scroll(screen.getByTestId('thread'))
    expect(screen.getByTestId('pinned').textContent).toBe('false')
    fireEvent.click(screen.getByText('in'))
    expect(travel().length * 16.7).toBeLessThan(560)
    expect(top).toBe(8400)
  })
})
