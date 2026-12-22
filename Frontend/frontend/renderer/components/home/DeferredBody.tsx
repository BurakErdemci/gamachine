import React, { useEffect, useRef, useState } from 'react';
import { watchNear } from '../../lib/nearBodies';

/**
 * A rough drawn height for a markdown answer in the thread column (sizes measured in the app, 22 Dec
 * 2026). Only the scrollbar depends on it: scroll anchoring keeps the text on screen in place when a
 * body above takes its real height.
 */
export function estimateBodyHeight(text: string): number {
  let height = 0;
  let code = -1;
  for (const line of text.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) {
      if (code >= 0) height += Math.min(500, code * 20.5 + 21) + 46;
      code = code >= 0 ? -1 : 0;
    } else if (code >= 0) code++;
    else if (/^#{1,6} /.test(line)) height += 46;
    else if (/^\s*\|/.test(line)) height += 36;
    else if (line) height += Math.ceil(line.length / 84) * 23.5 + (/^\s*([-*+]|\d+[.)]) /.test(line) ? 3 : 8);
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
  if (now && !drawn) setDrawn(true);
  const waiting = !drawn && !now;
  useEffect(() => {
    if (!waiting || !ref.current) return;
    return watchNear(ref.current, () => setDrawn(true));
  }, [waiting]);
  if (!waiting) return <>{children}</>;
  return <div ref={ref} className="msg-deferred" style={{ height: estimateBodyHeight(text) }}>{text}</div>;
}
