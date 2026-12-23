import type { Rect } from './computer-use-live'

export interface Point { x: number; y: number }

/** Often enough that a hand never meets a plate that does not answer yet. */
export const HOVER_MS = 80
/** While the agent has the mouse, a pointer that rests on the plate this long is taken to be the agent's again. */
export const RESTING_MS = 3000

/**
 * Whether the plate takes the mouse now. It stands over the user's screen and often over the very window the
 * agent works in, so it lets every click through until a person's hand is on it: the driver asks Windows what lies
 * at a point before it clicks there, and with the real mouse it clicks there itself. Without this it could press
 * the plate, even its own Stop. In the background the pointer is the user's, so being there is enough. With the
 * agent at the mouse the pointer has to travel over the plate: the driver jumps to a point and clicks at once.
 */
export class PlateHover {
  private last: Point | null = null
  private movedAt = -Infinity
  private open = false

  update(point: Point, plate: Rect | null, front: boolean, now: number): boolean {
    const over = !!plate && point.x >= plate.x && point.y >= plate.y && point.x < plate.x + plate.width && point.y < plate.y + plate.height
    if (!over) {
      this.last = null
      this.movedAt = -Infinity
      return this.open = false
    }
    const travelled = !!this.last && (this.last.x !== point.x || this.last.y !== point.y)
    this.last = { x: point.x, y: point.y }
    if (travelled) this.movedAt = now
    return this.open = !front || (travelled || this.open) && now - this.movedAt <= RESTING_MS
  }
}
