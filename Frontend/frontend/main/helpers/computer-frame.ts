import type { Rect } from './computer-use-live'

/**
 * The light frame around what an agent is using: the whole screen while it has the mouse or the keyboard,
 * one window while it works behind the user's back. Four native strips of flat colour, no page inside.
 * Measured 23 Dec 2026 on a 2560x1440 150 Hz screen (RX 6750 XT), breathing: one transparent full-screen
 * page took 20 % of a core and 20 % of the GPU, four thin pages 42 % of a core, these strips 1 %.
 */
export interface FramePlace {
  kind: 'screen' | 'window'
  /** Outer edge, in DIP. */
  rect: Rect
  /** The window it belongs to: it lies right over that window, so whatever covers the window covers it too. */
  above: number | null
}

export interface Cell extends Rect { color: string }

/** One native strip (computer-frame-window.ts). */
export interface FrameStrip {
  place(rect: Rect): void
  draw(cells: Cell[]): void
  opacity(value: number): void
  show(): void
  hide(): void
  /** Over everything, or right over one window. False when that window is gone. */
  layer(above: number | null): boolean
  close(): void
}

export type Edge = 'top' | 'bottom' | 'left' | 'right'
export const EDGES: readonly Edge[] = ['top', 'bottom', 'left', 'right']

// The "running" teal of the app on the ink of its robots: seen on any wallpaper. Never orange, which waits for the user.
export const LIGHT = '#2CC5B4'
export const INK = '#141826'
/** Windows makes no window thinner than this, whatever it is asked for (measured); the rest of a strip is empty. */
export const STRIP = 64

interface Shape { line: number; bracket: number; reach: number; cut: number; rest: number; swing: number }
const SHAPES: Record<FramePlace['kind'], Shape> = {
  screen: { line: 3, bracket: 7, reach: 72, cut: 0, rest: 0.82, swing: 0.13 },
  window: { line: 2, bracket: 5, reach: 30, cut: 4, rest: 0.72, swing: 0.1 },
}
const INK_WIDTH = 2
/** Around the whole screen the light also falls inwards, fading out before the strip ends. Two rows a step: no bands seen. */
const GLOW = { step: 2, alpha: 0.42, fade: 2.2 }
/** An offset of the ink's width across a 45 degree end. */
const INK_SLANT = 3

const BREATH_MS = 3600
const BREATH_STEP_MS = 100
const STEP_MS = 33
const IN_MS = 200
const OUT_MS = 260
const BEAT_MS = 420
const BEAT_REACH = 20

/** How far outside a window its frame's outer edge lies. */
export const OUTSET = SHAPES.window.line + INK_WIDTH

type Span = [from: number, to: number, color: string]

/** One line of an edge, `d` px in from the outside: brackets with 45 degree ends in both corners, a thin line between. */
function spans(d: number, length: number, shape: Shape, reach: number): Span[] {
  const { line, bracket, cut } = shape
  const start = Math.max(0, cut - d)
  if (d < line) return [[start, length - start, LIGHT]]
  const arm = reach - (d - line)
  const ink = arm + INK_SLANT
  // Past the bracket only the other edge's arm is left in the corner.
  const light = d < bracket ? arm : bracket
  const out: Span[] = [[start, light, LIGHT], [light, ink, INK], [length - ink, length - light, INK], [length - light, length - start, LIGHT]]
  if (d < line + INK_WIDTH) out.push([ink, length - ink, INK])
  return out
}

/** The flat rectangles of one strip, in its own coordinates. */
export function stripCells(kind: FramePlace['kind'], edge: Edge, size: { width: number; height: number }, longer = 0): Cell[] {
  const shape = SHAPES[kind]
  const depth = shape.bracket + INK_WIDTH
  const flat = edge === 'top' || edge === 'bottom'
  const length = flat ? size.width : size.height
  const reach = Math.min(shape.reach + longer, Math.floor(Math.min(size.width, size.height) / 4))
  const rows: { d: number; n: number; spans: Span[] }[] = []
  for (let d = 0; d < depth; d++) {
    // The corners belong to the top and bottom strips.
    const all = spans(d, length, shape, reach)
      .map(([from, to, color]): Span => flat ? [from, to, color] : [Math.max(from, depth), Math.min(to, length - depth), color])
      .filter(([from, to]) => to > from)
    const last = rows[rows.length - 1]
    if (last && JSON.stringify(last.spans) === JSON.stringify(all)) last.n++
    else rows.push({ d, n: 1, spans: all })
  }
  if (kind === 'screen') {
    // Between the brackets it starts at the thin line, under them where they end.
    for (let d = shape.line + INK_WIDTH; d < STRIP; d += GLOW.step) {
      const alpha = Math.round(255 * GLOW.alpha * (1 - d / STRIP) ** GLOW.fade)
      if (alpha < 1) break
      const n = Math.min(GLOW.step, STRIP - d)
      // The corner is cut like a picture frame's: no pixel lies under two strips.
      const from = d < depth ? reach + INK_SLANT : flat ? d : d + n
      if (length > 2 * from) rows.push({ d, n, spans: [[from, length - from, `#${alpha.toString(16).padStart(2, '0')}${LIGHT.slice(1)}`]] })
    }
  }
  return rows.flatMap(({ d, n, spans: list }) => list.map(([from, to, color]): Cell => {
    const across = edge === 'top' || edge === 'left' ? d : STRIP - d - n
    return flat ? { x: from, y: across, width: to - from, height: n, color } : { x: across, y: from, width: n, height: to - from, color }
  }))
}

/** Where a strip lies: its empty part points inwards, so it never spills onto the screen next door. */
export function stripRect(edge: Edge, r: Rect): Rect {
  if (edge === 'top') return { x: r.x, y: r.y, width: r.width, height: STRIP }
  if (edge === 'bottom') return { x: r.x, y: r.y + r.height - STRIP, width: r.width, height: STRIP }
  if (edge === 'left') return { x: r.x, y: r.y, width: STRIP, height: r.height }
  return { x: r.x + r.width - STRIP, y: r.y, width: STRIP, height: r.height }
}

export const samePlace = (a: FramePlace | null, b: FramePlace | null) => a === b || (!!a && !!b && a.kind === b.kind && a.above === b.above
  && a.rect.x === b.rect.x && a.rect.y === b.rect.y && a.rect.width === b.rect.width && a.rect.height === b.rect.height)

export interface FrameDeps {
  strip: () => FrameStrip
  /** The system asks for less motion. */
  calm: () => boolean
  now?: () => number
  setTimeout?: typeof setTimeout
  clearTimeout?: typeof clearTimeout
  log?: (...args: unknown[]) => void
}

/** Fades in where it is put, breathes, answers an action, and fades out before it goes anywhere else. */
export class ComputerFrame {
  /** The app asks for less motion: like the system's wish, the frame then stands still. */
  still = false
  /** The strips just went over everything: what must stay over them (the plate with Stop) goes up again. */
  onCover: (() => void) | null = null
  private strips: FrameStrip[] = []
  private wanted: FramePlace | null = null
  private drawn: FramePlace | null = null
  private closing = false
  private level = 0
  private steppedAt = 0
  private beatAt = -Infinity
  private longer = 0
  private shown = -1
  private timer: ReturnType<typeof setTimeout> | null = null
  private readonly now: () => number
  private readonly later: typeof setTimeout
  private readonly clear: typeof clearTimeout

  constructor(private readonly deps: FrameDeps) {
    this.now = deps.now ?? Date.now
    this.later = deps.setTimeout ?? setTimeout
    this.clear = deps.clearTimeout ?? clearTimeout
  }

  private calm() { return this.still || this.deps.calm() }

  get place(): FramePlace | null { return this.wanted }

  set(place: FramePlace | null) {
    this.closing = false
    if (samePlace(place, this.wanted)) return
    this.wanted = place
    this.wake()
  }

  /** The agent did something: the brackets reach out once. */
  beat() {
    if (!this.wanted || this.calm()) return
    this.beatAt = this.now()
    this.wake()
  }

  /** Windows were raised or lowered since: lie right over ours again. */
  raise() {
    const place = this.drawn
    if (!place || place.above === null || !samePlace(place, this.wanted)) return
    if (!this.strips.every(strip => strip.layer(place.above))) this.set(null)
  }

  /** The work is over: fade out, then leave nothing behind. */
  end() {
    this.wanted = null
    this.closing = true
    this.wake()
  }

  /** At once, without a fade (quit, lock). */
  dispose() {
    if (this.timer) this.clear(this.timer)
    this.timer = null
    for (const strip of this.strips) { try { strip.close() } catch { /* already gone */ } }
    this.strips = []
    this.wanted = this.drawn = null
    this.closing = false
    this.level = 0
    this.shown = -1
  }

  private wake() {
    if (this.timer) this.clear(this.timer)
    this.timer = null
    this.steppedAt = this.now() - STEP_MS
    this.step()
  }

  private step() {
    this.timer = null
    const now = this.now()
    const passed = now - this.steppedAt
    this.steppedAt = now
    try {
      if (this.drawn && !samePlace(this.drawn, this.wanted)) {
        this.level = Math.max(0, this.level - passed / OUT_MS)
        if (this.level === 0) { this.strips.forEach(strip => strip.hide()); this.drawn = null; this.shown = -1 }
      }
      if (!this.drawn && this.wanted) this.put(this.wanted)
      if (this.drawn && samePlace(this.drawn, this.wanted)) this.level = Math.min(1, this.level + passed / IN_MS)
      if (this.drawn) this.paint(this.drawn, now)
    } catch (error) {
      // A frame is a courtesy: whatever goes wrong with it must not touch the run or stay on the screen.
      this.deps.log?.('[cua-live] frame failed', error instanceof Error ? error.message : String(error))
      this.dispose()
      return
    }
    if (!this.drawn && !this.wanted) {
      if (this.closing) this.dispose()
      return
    }
    const moving = !samePlace(this.drawn, this.wanted) || this.level < 1 || now - this.beatAt < BEAT_MS
    if (moving) this.timer = this.later(() => this.step(), STEP_MS)
    else if (!this.calm()) this.timer = this.later(() => this.step(), BREATH_STEP_MS)
  }

  private put(place: FramePlace) {
    while (this.strips.length < EDGES.length) this.strips.push(this.deps.strip())
    this.level = 0
    this.longer = 0
    this.drawn = place
    this.shown = 0
    EDGES.forEach((edge, i) => {
      const strip = this.strips[i]
      strip.opacity(0)
      strip.place(stripRect(edge, place.rect))
      strip.draw(stripCells(place.kind, edge, place.rect))
      strip.show()
    })
    if (!this.strips.every(strip => strip.layer(place.above))) {
      this.strips.forEach(strip => strip.hide())
      this.wanted = this.drawn = null
    } else if (place.above === null) this.onCover?.()
  }

  private paint(place: FramePlace, now: number) {
    const shape = SHAPES[place.kind]
    const since = now - this.beatAt
    const beat = since < BEAT_MS ? Math.sin(Math.PI * Math.sqrt(since / BEAT_MS)) : 0
    const longer = Math.round(BEAT_REACH * beat)
    if (longer !== this.longer) {
      this.longer = longer
      EDGES.forEach((edge, i) => this.strips[i].draw(stripCells(place.kind, edge, place.rect, longer)))
    }
    const breath = this.calm() ? 0 : Math.sin(2 * Math.PI * now / BREATH_MS) * shape.swing
    const resting = shape.rest + breath
    const eased = 1 - (1 - this.level) ** 2
    const value = Math.round(eased * (resting + (1 - resting) * beat) * 200) / 200
    if (value === this.shown) return
    this.shown = value
    this.strips.forEach(strip => strip.opacity(value))
  }
}
