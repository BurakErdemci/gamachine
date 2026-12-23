import { describe, expect, it } from 'vitest'
import { HOVER_MS, PlateHover } from '../main/helpers/computer-plate-hover'

const plate = { x: 100, y: 10, width: 620, height: 64 }
function samples(hover: PlateHover) {
  let now = 0
  return (x: number, front = true, dragging = false, wait = HOVER_MS) =>
    hover.update({ x, y: 30 }, plate, front, now += wait, dragging)
}

describe('plate click-through', () => {
  it('accepts two consecutive changes from outside even if the hand then rests on Stop', () => {
    const sample = samples(new PlateHover())
    expect([sample(30), sample(80), sample(690), sample(690)]).toEqual([false, false, true, true])
  })

  it('never arms for separate jumps on the plate, even across missed samples', () => {
    const sample = samples(new PlateHover())
    expect([sample(150), sample(240), sample(240), sample(320), sample(540, true, false, 1000)])
      .toEqual([false, false, false, false, false])
  })

  it('stays click-through after foreground expires until it sees the user travel', () => {
    const hover = new PlateHover()
    const sample = samples(hover)
    sample(550, false)
    hover.action()
    expect([sample(550), sample(550, false), sample(560, false), sample(570, false), sample(570, false)])
      .toEqual([false, false, false, true, true])
  })

  it('discards consecutive changes during a drag and starts fresh when it finishes', () => {
    const sample = samples(new PlateHover())
    expect([sample(30), sample(80, true, true), sample(180, true, true), sample(580, true, true),
      sample(590), sample(600), sample(610)]).toEqual([false, false, false, false, false, false, true])
  })
})
