import type { Rect } from './computer-use-live'

export interface Point { x: number; y: number }

export const HOVER_MS = 80
/** While the agent has the mouse, a long rest on the plate gives it back to click-through. */
export const RESTING_MS = 3000

/**
 * Whether the plate takes the mouse now. It often stands over the very window the agent works in, and the driver
 * asks Windows what lies at a point before it clicks there: a plate that always answered could be pressed by the
 * agent, even its own Stop. So clicks go through until a person's hand is on it. The driver jumps to a point and
 * clicks at once; a hand travels.
 */
export class PlateHover {
  private last: Point | null = null
  private previous: Point | null = null
  private sampledAt = -Infinity
  private movedAt = -Infinity
  private moving = 0
  private userMoved = true
  private open = false

  /** A new input action can leave the pointer over the plate. Require evidence of a hand again. */
  action() {
    this.last = null
    this.previous = null
    this.moving = 0
    this.movedAt = -Infinity
    this.userMoved = false
    this.open = false
  }

  update(point: Point, plate: Rect | null, front: boolean, now: number, dragging = false): boolean {
    if (dragging) {
      this.action()
      return false
    }
    const moved = this.last !== null && (this.last.x !== point.x || this.last.y !== point.y)
    const returned = this.previous?.x === point.x && this.previous.y === point.y
    // Samples outside the plate count too. A jump away and straight back gives no net travel.
    this.moving = moved && !returned ? (now - this.sampledAt <= 2 * HOVER_MS ? this.moving + 1 : 1) : 0
    this.previous = this.last
    this.last = { x: point.x, y: point.y }
    this.sampledAt = now
    const over = !!plate && point.x >= plate.x && point.y >= plate.y
      && point.x < plate.x + plate.width && point.y < plate.y + plate.height
    const continuous = this.moving >= 2
    if (continuous) this.userMoved = true
    if (over && continuous) this.movedAt = now
    if (!over) this.movedAt = -Infinity
    return this.open = over && (front ? (continuous || this.open) && now - this.movedAt <= RESTING_MS : this.userMoved)
  }
}
