/** Which undrawn message bodies (components/home/DeferredBody.tsx) are near the visible part of their thread. */
import { flushSync } from 'react-dom';

/** How far outside the thread's view a body is already drawn, so ordinary scrolling never meets a raw one. */
const NEAR_PX = 1500;

interface Watcher { observer: IntersectionObserver; waiting: Map<Element, () => void>; near: Set<Element>; frame: number }
const watchers = new WeakMap<Element, Watcher>();

/**
 * One body per frame, the nearest to the middle of the view first, so scrolling fast does not meet
 * several long answers in one frame. Everything actually in view is drawn at once.
 */
function drawNearest(thread: Element, w: Watcher) {
  w.frame = 0;
  const view = thread.getBoundingClientRect();
  const middle = (view.top + view.bottom) / 2;
  const byDistance = [...w.near].map(el => {
    const box = el.getBoundingClientRect();
    return { el, seen: box.bottom > view.top && box.top < view.bottom, away: Math.max(box.top - middle, middle - box.bottom) };
  }).sort((a, b) => a.away - b.away);
  byDistance.forEach(({ el, seen }, i) => {
    if (i > 0 && !seen) return;
    w.near.delete(el);
    w.waiting.get(el)?.();
  });
  if (w.near.size) w.frame = requestAnimationFrame(() => drawNearest(thread, w));
}

function watcherOf(thread: Element): Watcher {
  const known = watchers.get(thread);
  if (known) return known;
  const w: Watcher = {
    waiting: new Map(), near: new Set(), frame: 0,
    observer: new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting) w.near.add(entry.target); else w.near.delete(entry.target);
      }
      if (w.near.size && !w.frame) w.frame = requestAnimationFrame(() => drawNearest(thread, w));
    }, { root: thread, rootMargin: `${NEAR_PX}px 0px` }),
  };
  watchers.set(thread, w);
  return w;
}

/** Calls `draw` once `el` comes within NEAR_PX of the visible part of its thread. */
export function watchNear(el: Element, draw: () => void): () => void {
  const thread = el.closest('.thread');
  if (!thread) { draw(); return () => {}; }
  const w = watcherOf(thread);
  w.waiting.set(el, draw);
  w.observer.observe(el);
  return () => { w.observer.unobserve(el); w.waiting.delete(el); w.near.delete(el); };
}

/**
 * Draws the bodies around a place the thread is about to scroll to, so none takes its real height on
 * the way and the scroll lands where it was aimed. False when they were all drawn already.
 */
export function drawBodiesAround(thread: Element, scrollTop: number): boolean {
  const w = watchers.get(thread);
  if (!w) return false;
  const top = thread.getBoundingClientRect().top + scrollTop - thread.scrollTop;
  const around = [...w.waiting].filter(([el]) => {
    const box = el.getBoundingClientRect();
    return box.bottom > top - NEAR_PX && box.top < top + thread.clientHeight + NEAR_PX;
  });
  if (around.length === 0) return false;
  flushSync(() => { for (const [, draw] of around) draw(); });
  return true;
}
