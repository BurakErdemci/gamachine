import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ComputerFrame, EDGES, INK, LIGHT, STRIP, stripCells, stripRect, type Cell, type FramePlace, type FrameStrip } from '../main/helpers/computer-frame'

const WINDOW: FramePlace = { kind: 'window', rect: { x: 100, y: 100, width: 800, height: 600 }, above: 9 }
const SCREEN: FramePlace = { kind: 'screen', rect: { x: 0, y: 0, width: 2560, height: 1440 }, above: null }

function fixture(calm = false) {
  const strips: (Record<keyof FrameStrip, ReturnType<typeof vi.fn>> & { alpha: number; on: boolean; gone: boolean })[] = []
  const state = { calm, alive: true, fail: false }
  const frame = new ComputerFrame({
    calm: () => state.calm,
    strip: () => {
      if (state.fail) throw new Error('no window')
      const s: any = { alpha: 0, on: false, gone: false }
      Object.assign(s, {
        place: vi.fn(), draw: vi.fn(), opacity: vi.fn((v: number) => { s.alpha = v }), show: vi.fn(() => { s.on = true }), hide: vi.fn(() => { s.on = false }),
        layer: vi.fn(() => state.alive), close: vi.fn(() => { s.on = false; s.gone = true }),
      })
      strips.push(s)
      return s
    },
  })
  return { frame, strips, state, lit: () => strips.filter(s => s.on && s.alpha > 0 && !s.gone).length }
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe('the drawing', () => {
  const painted = (kind: FramePlace['kind'], w: number, h: number) => {
    const grid = new Map<string, string>()
    for (const edge of EDGES) {
      const at = stripRect(edge, { x: 0, y: 0, width: w, height: h })
      for (const c of stripCells(kind, edge, { width: w, height: h })) {
        for (let y = c.y; y < c.y + c.height; y++) for (let x = c.x; x < c.x + c.width; x++) {
          const key = `${at.x + x},${at.y + y}`
          // No pixel twice: overlapping strips would show as a darker spot while they are half transparent.
          expect(grid.has(key)).toBe(false)
          grid.set(key, c.color)
        }
      }
    }
    return grid
  }
  it.each(['screen', 'window'] as const)('%s: closed, symmetric, on the edge only and never orange', kind => {
    const [w, h] = [240, 200]
    const grid = painted(kind, w, h)
    for (let x = 6; x < w - 6; x++) for (const y of [0, h - 1]) expect(grid.get(`${x},${y}`)).toBe(LIGHT)
    for (let y = 6; y < h - 6; y++) for (const x of [0, w - 1]) expect(grid.get(`${x},${y}`)).toBe(LIGHT)
    for (const [key, color] of grid) {
      const [x, y] = key.split(',').map(Number)
      expect(grid.get(`${w - 1 - x},${y}`)).toBe(color)
      expect(grid.get(`${x},${h - 1 - y}`)).toBe(color)
      const depth = Math.min(x, y, w - 1 - x, h - 1 - y)
      if (depth < 9 && [LIGHT, INK].includes(color)) continue
      // Around the whole screen the light falls inwards too: the same teal, weaker with every step.
      expect(kind).toBe('screen')
      expect(color.slice(3)).toBe(LIGHT.slice(1))
      expect(depth).toBeLessThan(STRIP)
      if (depth > 12) expect(parseInt(color.slice(1, 3), 16)).toBeLessThan(parseInt(grid.get(`${x < w / 2 ? 9 : w - 10},${h / 2}`)!.slice(1, 3), 16))
    }
  }, 30_000)
  it('keeps every strip inside the rectangle, its empty part inwards', () => {
    for (const edge of EDGES) {
      const r = stripRect(edge, SCREEN.rect)
      expect(r.x >= 0 && r.y >= 0 && r.x + r.width <= 2560 && r.y + r.height <= 1440).toBe(true)
      expect(Math.min(r.width, r.height)).toBe(STRIP)
      expect(stripCells('screen', edge, SCREEN.rect).every((c: Cell) => c.x >= 0 && c.y >= 0 && c.x + c.width <= r.width && c.y + c.height <= r.height)).toBe(true)
    }
  })
})

describe('coming and going', () => {
  it('is fully there within 250 ms and gone, with nothing left behind, within 400 ms of the end', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(250)
    expect(f.lit()).toBe(4)
    expect(f.strips[0].alpha).toBeGreaterThan(0.5)
    f.frame.end()
    vi.advanceTimersByTime(400)
    expect(f.strips.every(s => s.gone)).toBe(true)
    expect(vi.getTimerCount()).toBe(0)
  })
  it('stays lit through the same place set again and again', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(300)
    for (let i = 0; i < 20; i++) { f.frame.set({ ...WINDOW, rect: { ...WINDOW.rect } }); vi.advanceTimersByTime(500); expect(f.strips[0].alpha).toBeGreaterThan(0.5) }
    expect(f.strips).toHaveLength(4)
    expect(f.strips[0].hide).not.toHaveBeenCalled()
    f.frame.dispose()
  })
  it('tells once, after its strips are up, that it covers the screen; never for a window', () => {
    const f = fixture()
    f.frame.onCover = vi.fn(() => { expect(f.strips.every(s => s.layer.mock.calls.at(-1)?.[0] === null)).toBe(true) })
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(300)
    expect(f.frame.onCover).not.toHaveBeenCalled()
    f.frame.set(SCREEN)
    vi.advanceTimersByTime(1000)
    expect(f.frame.onCover).toHaveBeenCalledTimes(1)
    f.frame.dispose()
  })
  it('fades out before it appears elsewhere, with the same four strips', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(300)
    const places = f.strips[0].place.mock.calls.length
    f.frame.set(SCREEN)
    vi.advanceTimersByTime(100)
    expect(f.strips[0].place).toHaveBeenCalledTimes(places)
    vi.advanceTimersByTime(600)
    expect(f.strips[0].place).toHaveBeenLastCalledWith({ x: 0, y: 0, width: 2560, height: STRIP })
    expect(f.strips[0].layer).toHaveBeenLastCalledWith(null)
    expect(f.lit()).toBe(4)
    expect(f.strips).toHaveLength(4)
    f.frame.dispose()
  })
  it('a run that starts while the last one fades keeps the frame', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(300)
    f.frame.end()
    vi.advanceTimersByTime(100)
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(400)
    expect(f.lit()).toBe(4)
    expect(f.strips).toHaveLength(4)
    f.frame.dispose()
  })
  it('goes away when its window is closed', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(300)
    f.state.alive = false
    f.frame.raise()
    vi.advanceTimersByTime(400)
    expect(f.lit()).toBe(0)
    f.frame.dispose()
  })
  it('a strip that cannot be made takes the others with it and throws nothing', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(300)
    f.strips[2].opacity.mockImplementation(() => { throw new Error('destroyed') })
    expect(() => vi.advanceTimersByTime(3000)).not.toThrow()
    expect(f.strips.every(s => s.gone)).toBe(true)
    f.state.fail = true
    expect(() => { f.frame.set(SCREEN); vi.advanceTimersByTime(500) }).not.toThrow()
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('motion', () => {
  it('breathes in ten small steps a second and answers an action with longer brackets', () => {
    const f = fixture()
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(400)
    f.strips[0].opacity.mockClear()
    f.strips[0].draw.mockClear()
    vi.advanceTimersByTime(3600)
    const values = f.strips[0].opacity.mock.calls.map(c => c[0])
    expect(values.length).toBeLessThanOrEqual(37)
    expect(Math.max(...values) - Math.min(...values)).toBeLessThan(0.25)
    values.reduce((a, b) => { expect(Math.abs(a - b)).toBeLessThan(0.05); return b })
    expect(f.strips[0].draw).not.toHaveBeenCalled()
    f.frame.beat()
    vi.advanceTimersByTime(600)
    expect(f.strips[0].draw.mock.calls.length).toBeGreaterThan(3)
    expect(f.strips[0].draw.mock.lastCall![0]).toEqual(stripCells('window', 'top', WINDOW.rect))
    f.frame.dispose()
  })
  it.each(['the system', 'the app'])('stands still when %s asks for less motion', who => {
    const f = fixture(who === 'the system')
    if (who === 'the app') f.frame.still = true
    f.frame.set(WINDOW)
    vi.advanceTimersByTime(400)
    f.frame.beat()
    f.strips[0].opacity.mockClear()
    f.strips[0].draw.mockClear()
    vi.advanceTimersByTime(10_000)
    expect(f.strips[0].opacity).not.toHaveBeenCalled()
    expect(f.strips[0].draw).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
    f.frame.dispose()
  })
})
