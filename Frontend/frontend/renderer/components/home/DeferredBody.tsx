import React, { useEffect, useRef, useState } from 'react';

/** How far outside the thread's view a body is already drawn, so ordinary scrolling never meets a raw one. */
const NEAR_PX = 1500;

const watchers = new WeakMap<Element, IntersectionObserver>();
const onNear = new WeakMap<Element, () => void>();

/** Calls `near` once, when `el` comes within NEAR_PX of the visible part of its thread. */
function watchNear(el: Element, near: () => void): () => void {
  const thread = el.closest('.thread');
  if (!thread) { near(); return () => {}; }
  let observer = watchers.get(thread);
  if (!observer) {
    observer = new IntersectionObserver(entries => {
      for (const entry of entries) if (entry.isIntersecting) onNear.get(entry.target)?.();
    }, { root: thread, rootMargin: `${NEAR_PX}px 0px` });
    watchers.set(thread, observer);
  }
  const used = observer;
  onNear.set(el, near);
  used.observe(el);
  return () => { used.unobserve(el); onNear.delete(el); };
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
