import React, { useEffect, useRef, useState } from 'react';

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
function watchNear(el: Element, draw: () => void): () => void {
  const thread = el.closest('.thread');
  if (!thread) { draw(); return () => {}; }
  const w = watcherOf(thread);
  w.waiting.set(el, draw);
  w.observer.observe(el);
  return () => { w.observer.unobserve(el); w.waiting.delete(el); w.near.delete(el); };
}

/**
 * A rough drawn height for a markdown answer in the thread column. Only the scrollbar depends on
 * it: scroll anchoring keeps the text on screen in place when a body above takes its real height.
 */
export function estimateBodyHeight(text: string): number {
  let height = 0;
  let code = -1;
  for (const line of text.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) {
      if (code >= 0) height += Math.min(500, code * 20.5 + 21) + 58;
      code = code >= 0 ? -1 : 0;
    } else if (code >= 0) code++;
    else if (line) height += Math.ceil(line.length / 84) * 25 + 3;
    else height += 7;
  }
  return Math.max(24, Math.round(height));
}

/**
 * Draws a message body only once it is near the visible part of the thread. Parsing and
 * highlighting every answer of a 600-message chat blocked the page for seconds on each opening
 * (22 Dec 2026). Until then the raw text stands in, so select-all and copy still reach it; a drawn
 * body stays drawn, so what the user opened or closed in it is kept.
 */
export function DeferredBody({ now, text, children }: { now: boolean; text: string; children: React.ReactNode }) {
  const [drawn, setDrawn] = useState(() => now || typeof IntersectionObserver === 'undefined');
  const ref = useRef<HTMLDivElement>(null);
  const waiting = !drawn && !now;
  useEffect(() => {
    if (!waiting || !ref.current) return;
    return watchNear(ref.current, () => setDrawn(true));
  }, [waiting]);
  if (!waiting) return <>{children}</>;
  return <div ref={ref} className="msg-deferred" style={{ height: estimateBodyHeight(text) }}>{text}</div>;
}
