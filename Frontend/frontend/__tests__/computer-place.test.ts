import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { framePlace, look, NOTHING_SEEN, platePlace, plateRect, screenOf, type Screen, type Seen } from '../main/helpers/computer-place'
import { PlateHover } from '../main/helpers/computer-plate-hover'
import { capturesWithout } from '../main/helpers/computer-frame-window'

const box = (x: number, y: number, width: number, height: number) => ({ x, y, width, height })
const LEFT: Screen = { id: 1, bounds: box(-1920, 0, 1920, 1080), workArea: box(-1920, 0, 1920, 1032) }
const RIGHT: Screen = { id: 2, bounds: box(0, 0, 2560, 1440), workArea: box(0, 0, 2560, 1392) }
const BOTH = [LEFT, RIGHT]
const same = (r: any) => r
const row = (window_id: number, pid: number, z_index: number, b: ReturnType<typeof box>, over = {}) =>
  ({ window_id, pid, z_index, bounds: b, is_on_screen: true, minimized: false, app_name: 'app.exe', ...over })
const seen = (over: Partial<Seen>): Seen => ({ ...NOTHING_SEEN, windowId: 9, rect: box(100, 100, 800, 600), ...over })

it('defines the shared integer guard once across placement and live activity', () => {
  const sources = ['computer-place.ts', 'computer-use-live.ts']
    .map(file => readFileSync(resolve('main/helpers', file), 'utf8'))
  expect(sources.join('\n').match(/\bconst isInt\b/g)).toHaveLength(1)
})

describe('look: what the listed windows say', () => {
  it('finds the named window and gives its place in DIP', () => {
    const rows = [row(8, 5, 3, box(0, 0, 10, 10)), row(9, 5, 1, box(200, 200, 1600, 1200))]
    expect(look(rows, { pid: 5, window_id: 9 }, 1, BOTH, r => box(r.x / 2, r.y / 2, r.width / 2, r.height / 2)))
      .toEqual({ rect: box(100, 100, 800, 600), windowId: 9, full: [] })
  })
  it('takes the front window of the app when the agent named none', () => {
    const rows = [row(8, 5, 1, box(0, 0, 50, 50)), row(9, 5, 4, box(10, 10, 60, 60)), row(7, 6, 9, box(0, 0, 90, 90))]
    expect(look(rows, { pid: 5, window_id: null }, 1, BOTH, same).windowId).toBe(9)
  })
  it.each([
    ['minimized', { minimized: true }], ['off screen', { is_on_screen: false }],
  ])('has no place for a window that is %s', (_name, over) => {
    expect(look([row(9, 5, 1, box(-31993, -32000, 146, 28), over)], { pid: 5, window_id: 9 }, 1, BOTH, same).rect).toBeNull()
  })
  it('never frames another window under the named id once its process is gone', () => {
    expect(look([row(9, 77, 1, box(0, 0, 50, 50))], { pid: 5, window_id: 9 }, 1, BOTH, same).rect).toBeNull()
  })
  it('knows a screen that a game fills, and not one with a maximized window, the desktop or our own strips', () => {
    const full = (rows: any[]) => look(rows, null, 1, BOTH, same).full
    expect(full([row(3, 6, 9, RIGHT.bounds)])).toEqual([2])
    expect(full([row(3, 6, 9, RIGHT.workArea)])).toEqual([])
    expect(full([row(3, 6, 0, box(-1920, 0, 4480, 1440), { app_name: 'explorer.exe' })])).toEqual([])
    expect(full([row(3, 1, 9, RIGHT.bounds)])).toEqual([])
    // Something lies over the game: it is not what the user looks at.
    expect(full([row(3, 6, 1, RIGHT.bounds), row(4, 7, 2, box(5, 5, 300, 300))])).toEqual([])
  })
})

it('keeps the frame when visible bounds match a screen with no reserved area', () => {
  const screen = { ...RIGHT, workArea: RIGHT.bounds }
  for (const bounds of [screen.bounds, box(-8, -8, 2576, 1456)]) {
    const measured = look([row(9, 5, 1, bounds)], { pid: 5, window_id: 9 }, 1, [screen], same)
    expect(measured.full).toEqual([])
    expect(framePlace(measured, false, [screen], screen)?.kind).toBe('window')
  }
})

describe('framePlace', () => {
  it('belongs to the window while the agent works in the background, right over it', () => {
    expect(framePlace(seen({}), false, BOTH, LEFT)).toEqual({ kind: 'window', rect: box(96, 96, 808, 608), above: 9 })
  })
  it('takes the whole screen the window is on once the agent has the mouse', () => {
    expect(framePlace(seen({ rect: box(-1700, 100, 800, 600) }), true, BOTH, RIGHT)).toEqual({ kind: 'screen', rect: LEFT.bounds, above: null })
  })
  it('falls back to the known screen when a front window is not listed, and to nothing in the background', () => {
    expect(framePlace(NOTHING_SEEN, true, BOTH, RIGHT)).toEqual({ kind: 'screen', rect: RIGHT.bounds, above: null })
    expect(framePlace(NOTHING_SEEN, false, BOTH, RIGHT)).toBeNull()
  })
  it('lies on the edge of a maximized window, clear of the taskbar and of the screen next door', () => {
    expect(framePlace(seen({ rect: RIGHT.workArea }), false, BOTH, null)!.rect).toEqual(RIGHT.workArea)
    expect(framePlace(seen({ rect: box(0, 200, 500, 500) }), false, BOTH, null)!.rect).toEqual(box(0, 196, 504, 508))
  })
  it('goes around a window that lies over two screens', () => {
    expect(framePlace(seen({ rect: box(-200, 200, 500, 500) }), false, BOTH, null)!.rect).toEqual(box(-204, 196, 508, 508))
  })
  it('stays off a screen that a full-screen window fills', () => {
    for (const front of [true, false]) expect(framePlace(seen({ full: [2] }), front, BOTH, null)).toBeNull()
    expect(framePlace(seen({ full: [1] }), false, BOTH, null)).not.toBeNull()
  })
})

describe('platePlace', () => {
  const spot = (s: Screen) => plateRect(s, { dx: 0, dy: 10 }, { width: 560, height: 60 })
  const at = (s: Partial<Seen>, own: any = null, screens = BOTH) => {
    const p = platePlace(seen(s), screens, RIGHT, own, spot)
    return [p.screen.id, p.form]
  }
  it('stands on the screen of the work, at the top centre', () => {
    expect(at({ rect: box(-1700, 100, 800, 600) })).toEqual([1, 'full'])
    expect(spot(LEFT)).toEqual(box(-1240, 10, 560, 60))
  })
  it('leaves a screen with a full-screen game for the other, and is small when there is no other', () => {
    expect(at({ full: [2] })).toEqual([1, 'full'])
    expect(at({ full: [1, 2] })).toEqual([2, 'small'])
    expect(at({ full: [2] }, null, [RIGHT])).toEqual([2, 'small'])
  })
  it('is small over the app’s own window in front, and whole beside it', () => {
    expect(at({}, RIGHT.workArea)).toEqual([2, 'small'])
    expect(at({}, box(-1900, 0, 900, 700))).toEqual([2, 'full'])
  })
  it('keeps a dragged plate at the same distance on every screen, always whole on it', () => {
    const size = { width: 560, height: 60 }
    expect(plateRect(LEFT, { dx: 300, dy: 40 }, size)).toEqual(box(-940, 40, 560, 60))
    expect(plateRect(LEFT, { dx: 1200, dy: 5000 }, size)).toEqual(box(-560, 972, 560, 60))
  })
})

it('screenOf picks the screen with the larger share, null off every screen', () => {
  expect(screenOf(box(-100, 0, 300, 300), BOTH)!.id).toBe(2)
  expect(screenOf(box(9000, 0, 10, 10), BOTH)).toBeNull()
})

it('protects its windows only where that leaves them out of a picture instead of black in it', () => {
  expect(['34.5.8', '35.3.0', '35.4.0', '36.2.0', '36.2.1', '41.0.0'].map(v => capturesWithout('win32', v))).toEqual([false, false, true, false, true, true])
  expect(capturesWithout('darwin', '34.5.8')).toBe(true)
})

describe('PlateHover: whose hand is on the plate', () => {
  const plate = box(100, 10, 620, 64)
  const run = (front: boolean, points: [number, number][], step = 80) => {
    const hover = new PlateHover()
    return points.map(([x, y], i) => hover.update({ x, y }, plate, front, 1000 + i * step))
  }
  it('answers the user at once while the agent works in the background, and lets go when they leave', () => {
    expect(run(false, [[50, 50], [200, 30], [200, 30], [200, 100]])).toEqual([false, true, true, false])
  })
  it('lets a click of the agent’s real mouse through, again and again at the same point', () => {
    expect(run(true, [[50, 500], [200, 30], [200, 30], [200, 30], [900, 500], [200, 30], [200, 30]])).toEqual(Array(7).fill(false))
  })
  it('answers a hand that travels over it while the agent has the mouse, until it has rested a while', () => {
    expect(run(true, [[90, 30], [120, 30], [180, 32], [240, 35], [240, 35]])).toEqual([false, false, true, true, true])
    const hover = new PlateHover()
    expect(hover.update({ x: 40, y: 30 }, plate, true, 0)).toBe(false)
    expect(hover.update({ x: 80, y: 30 }, plate, true, 80)).toBe(false)
    expect(hover.update({ x: 120, y: 30 }, plate, true, 160)).toBe(true)
    expect(hover.update({ x: 120, y: 30 }, plate, true, 240)).toBe(true)
    expect(hover.update({ x: 120, y: 30 }, plate, true, 3200)).toBe(false)
  })
})
