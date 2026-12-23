import { OUTSET, type FramePlace } from './computer-frame'
import type { Rect } from './computer-use-live'

/** Where the frame and the plate belong, worked out from what the driver lists. Pure: no windows, no clock. */
export interface Screen { id: number; bounds: Rect; workArea: Rect }

/** What one look at the open windows says. */
export interface Seen {
  /** The window the agent works in, in DIP; null when it is closed, minimized or unknown. */
  rect: Rect | null
  windowId: number | null
  /** Screens whose front window covers them whole, taskbar included: a game, a film, a slide show. */
  full: number[]
}
export const NOTHING_SEEN: Seen = { rect: null, windowId: null, full: [] }

export const isInt = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value)
const isNum = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

const area = (a: Rect, b: Rect) => Math.max(0, Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x))
  * Math.max(0, Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y))
const covers = (a: Rect, b: Rect) => a.x <= b.x + 1 && a.y <= b.y + 1
  && a.x + a.width >= b.x + b.width - 1 && a.y + a.height >= b.y + b.height - 1
export const sameRect = (a: Rect | null, b: Rect | null) => a === b || (!!a && !!b
  && a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height)

/** The screen most of a rectangle is on. */
export function screenOf(rect: Rect, screens: Screen[]): Screen | null {
  let best: Screen | null = null
  let most = 0
  for (const screen of screens) {
    const shared = area(rect, screen.bounds)
    if (shared > most) { most = shared; best = screen }
  }
  return best
}

/** Front first: the driver counts z_index up towards the user (measured on Windows; platform/macos.py the same). */
export const frontFirst = (a: any, b: any) => (isNum(b?.z_index) ? b.z_index : -Infinity) - (isNum(a?.z_index) ? a.z_index : -Infinity) || 0

const isOpen = (row: any) => row && isInt(row.window_id) && row.is_on_screen !== false && row.minimized !== true
const rectOf = (row: any): Rect | null => {
  const b = row?.bounds
  return b && isNum(b.x) && isNum(b.y) && isNum(b.width) && isNum(b.height) && b.width > 1 && b.height > 1
    ? { x: b.x, y: b.y, width: b.width, height: b.height } : null
}

export function look(rows: any[], target: { pid: number; window_id: number | null } | null, own: number, screens: Screen[], toDip: (rect: Rect) => Rect): Seen {
  const open = rows.filter(isOpen).sort(frontFirst)
  const row = target && (open.find(r => r.window_id === target.window_id && r.pid === target.pid)
    ?? (target.window_id === null ? open.find(r => r.pid === target.pid && rectOf(r)) : undefined))
  const raw = rectOf(row)
  const rects = open.filter(r => r.pid !== own).map(r => ({ row: r, rect: rectOf(r) }))
    // The desktop itself fills every screen and is nobody's full-screen window.
    .filter((r): r is { row: any; rect: Rect } => !!r.rect && !/^(explorer|TextInputHost)\.exe$/i.test(String(r.row.app_name ?? '')))
    .map(r => toDip(r.rect))
  const full = screens.filter(screen => {
    const front = rects.find(rect => area(rect, screen.bounds) > 0)
    // The driver supplies visible bounds, which can equal the work area for either a game or
    // a maximized window. A screen with no reserved area gives us no way to tell them apart.
    return !!front && !covers(screen.workArea, screen.bounds)
      && covers(front, screen.bounds) && covers(screen.bounds, front)
  }).map(screen => screen.id)
  return { rect: raw ? toDip(raw) : null, windowId: raw ? row.window_id : null, full }
}

/**
 * The whole screen when the agent took the mouse or the keyboard, else the one window it works in. Nothing on
 * a screen that a full-screen window fills.
 */
export function framePlace(seen: Seen, front: boolean, screens: Screen[], fallback: Screen | null): FramePlace | null {
  const screen = (seen.rect && screenOf(seen.rect, screens)) ?? fallback
  if (!screen || seen.full.includes(screen.id)) return null
  if (front) return { kind: 'screen', rect: screen.bounds, above: null }
  if (!seen.rect || seen.windowId === null) return null
  const { x, y, width, height } = seen.rect
  // A maximized window has no room outside: there the frame lies on its edge, clear of the taskbar.
  const room = covers(screen.workArea, seen.rect) ? screen.workArea : screen.bounds
  const inside = screens.some(s => s.id !== screen.id && area(seen.rect!, s.bounds) > 0) ? null : room
  const out = { x: x - OUTSET, y: y - OUTSET, width: width + 2 * OUTSET, height: height + 2 * OUTSET }
  if (!inside) return { kind: 'window', rect: out, above: seen.windowId }
  const left = Math.max(out.x, inside.x), top = Math.max(out.y, inside.y)
  return {
    kind: 'window', above: seen.windowId,
    rect: { x: left, y: top, width: Math.min(out.x + out.width, inside.x + inside.width) - left, height: Math.min(out.y + out.height, inside.y + inside.height) - top },
  }
}

export type PlateForm = 'full' | 'small'
export interface PlatePlace { screen: Screen; form: PlateForm }

/**
 * The plate stands on the screen of the work. It leaves a screen with a full-screen window for another one;
 * with no other it stays, small and still. It is small over Gamachine's own window too, which already shows
 * the work and its Stop.
 */
export function platePlace(seen: Seen, screens: Screen[], fallback: Screen, ownFront: Rect | null, spot: (screen: Screen) => Rect): PlatePlace {
  const home = (seen.rect && screenOf(seen.rect, screens)) ?? fallback
  const free = seen.full.includes(home.id) ? screens.find(s => !seen.full.includes(s.id)) : home
  const screen = free ?? home
  const small = !free || (ownFront !== null && area(ownFront, spot(screen)) > 0)
  return { screen, form: small ? 'small' : 'full' }
}

/** How far the user dragged the plate from the top centre of a screen; the same on every screen. */
export interface PlateOffset { dx: number; dy: number }

export function plateRect(screen: Screen, offset: PlateOffset, size: { width: number; height: number }): Rect {
  const { x, y, width, height } = screen.workArea
  const keep = (value: number, from: number, to: number) => Math.round(Math.max(from, Math.min(value, Math.max(from, to))))
  return {
    x: keep(x + width / 2 + offset.dx - size.width / 2, x, x + width - size.width),
    y: keep(y + offset.dy, y, y + height - size.height), ...size,
  }
}
