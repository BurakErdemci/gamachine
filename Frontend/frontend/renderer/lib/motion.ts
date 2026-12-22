/**
 * How the chat moves. One speed for everything that shifts text somebody may be reading: at most about
 * 11 px in a 60 Hz frame. Above that the eye loses its line; a card arriving moved the thread 310 px in
 * one frame before (22 Dec 2026).
 */
export const GLIDE_PX_PER_MS = 0.68;
const RAMP_IN_MS = 60;
const RAMP_OUT_MS = 140;

/** True when nothing should travel: the system asks for less motion, the app does, or there is no animation engine. */
export function calm(): boolean {
  if (typeof document === 'undefined' || typeof Element.prototype.animate !== 'function') return true;
  return document.documentElement.dataset.motion === 'reduced'
    || !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

/** Duration and easing of a move of `px`: a short start, an even run at the reading speed, a soft stop. */
export function glideTiming(px: number, speed = GLIDE_PX_PER_MS): { duration: number; easing: string } {
  const ramps = speed * (RAMP_IN_MS + RAMP_OUT_MS) / 2;
  const share = Math.min(1, Math.sqrt(Math.max(px, 1) / ramps));
  const up = RAMP_IN_MS * share;
  const down = RAMP_OUT_MS * share;
  const run = Math.max(0, (px - ramps) / speed);
  const duration = up + run + down;
  const top = 1 / (up / 2 + run + down / 2);
  const at = (t: number) => t < up ? top * t * t / (2 * up)
    : t < up + run ? top * (up / 2 + t - up)
      : 1 - top * (duration - t) ** 2 / (2 * down);
  const stops = Array.from({ length: 25 }, (_, i) => at(duration * i / 24).toFixed(4));
  stops[0] = '0';
  stops[24] = '1';
  return { duration: Math.round(duration), easing: `linear(${stops.join(',')})` };
}

/** Elements whose height is on its way. */
const moving = new Set<HTMLElement>();
/** Something inside `root` is opening or folding: what stands under it goes with it, step for step. */
export function gliding(root: Element): boolean {
  for (const el of Array.from(moving)) {
    if (!el.isConnected) moving.delete(el); // taken away before it came to rest
    else if (root.contains(el)) return true;
  }
  return false;
}

/**
 * Takes `el` from one height to another. It is an animation over the finished layout, so stopping it at
 * any moment leaves the element at its real size. Opening from nothing or folding to nothing takes the
 * gap to its neighbour along, which would otherwise come or go in one frame. `delay` holds the first height
 * for that long before it moves.
 */
export function glideHeight(el: HTMLElement, from: number, to: number, { speed, delay = 0 }: { speed?: number; delay?: number } = {}): Animation | null {
  if (calm() || Math.abs(to - from) < 1) return null;
  const { duration, easing } = glideTiming(Math.abs(to - from), speed);
  el.classList.add('is-gliding');
  moving.add(el);
  const gap = el.parentElement && (!from || !to) ? parseFloat(getComputedStyle(el.parentElement).rowGap) || 0 : 0;
  const frame = (h: number) => ({ height: `${h}px`, ...(gap ? { marginTop: `${h ? 0 : -gap}px` } : {}) });
  const move = el.animate([frame(from), frame(to)], { duration, easing, delay, fill: 'backwards' });
  const done = () => {
    if (el.getAnimations().some(a => a !== move && a.id === 'glide')) return;
    el.classList.remove('is-gliding');
    moving.delete(el);
  };
  move.id = 'glide';
  move.onfinish = done;
  move.oncancel = done;
  return move;
}

/** Asks the thread to keep the room `el` is about to give up, so the text above does not slide down. */
export const HOLD_ROOM = 'gm:hold-room';
/** Sent on the thread after each step it took towards its end. */
export const FOLLOWED = 'gm:followed';

/** Bubbles from a fold the user opens (`true`) and once it stands still (`false`): the line under the pointer stays there. */
export const HOLD_VIEW = 'gm:hold-view';
export const holdView = (el: Element, on: boolean) => { el.dispatchEvent(new CustomEvent(HOLD_VIEW, { bubbles: true, detail: on })); };
export const holdRoom = (el: Element) => { el.dispatchEvent(new CustomEvent(HOLD_ROOM, { bubbles: true })); };
