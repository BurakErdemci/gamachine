import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { displayAddress } from './browserAddress';
import type { HistoryItem } from './browserSuggest';
import { hostOf, liveWork, type Work } from './liveWork';

/** What the agent browser offers before a page is open: only addresses that were really there. */

export interface StartLink { url: string; title: string; where: string; favicon: string; picture?: string }

const LOOPBACK = /^(?:localhost|127\.\d+\.\d+\.\d+|\[::1\]|[\w-]+\.localhost)$/i;
export const isLocal = (url: string): boolean => { try { return LOOPBACK.test(new URL(url).hostname); } catch { return false; } };

/** Host and path. Never the query: it may carry a key or a name. */
export function whereOf(url: string): string {
  try {
    const u = new URL(url);
    if (u.protocol === 'file:') return decodeURIComponent(u.pathname.split('/').pop() || '');
    return `${isLocal(url) ? u.host : displayAddress(url)}${u.pathname === '/' ? '' : u.pathname.replace(/\/$/, '')}`;
  } catch { return ''; }
}

/** Sign-in and payment pages are shown to nobody again, also when nothing marked them as such. */
const PRIVATE = /(?:^|[/._-])(?:log-?in|sign-?in|sign-?up|auth|oauth2?|sso|password|checkout|payment|billing)(?:[/._-]|$)/i;
const mayShow = (url: string): boolean => {
  try { const u = new URL(url); return /^https?:$/.test(u.protocol) && !PRIVATE.test(u.pathname) && !/^(?:login|signin|auth|accounts?|sso|checkout|pay)\./i.test(u.hostname); } catch { return false; }
};

export const PAGES_MOST = 4;
/**
 * The pages the agent of this chat and its helpers opened last, newest first, each once. Only those the browser's own
 * history holds: it leaves out addresses with a key in them, and what the user deletes there is gone from here too.
 */
export function agentPages(all: Iterable<Work>, chat: number | null, history: readonly HistoryItem[]): StartLink[] {
  if (chat === null) return [];
  const known = new Map(history.map(h => [h.url.replace(/#.*$/, ''), h]));
  const out = new Map<string, StartLink>();
  for (const w of [...all].reverse()) {
    if (w.surface !== 'browser' || (w.source !== chat && w.helper?.parent_conv !== chat) || w.private) continue;
    const now = w.url.replace(/#.*$/, '');
    for (const url of [now, ...[...w.pages].reverse()]) {
      if (!url || out.has(url) || !mayShow(url)) continue;
      const kept = known.get(url);
      if (!kept) continue;
      out.set(url, {
        url, title: (url === now && w.title) || kept.title || hostOf(url), where: whereOf(url), favicon: kept.favicon,
        ...(url === now && w.frame && !w.held ? { picture: w.frame.src } : {}),
      });
      if (out.size === PAGES_MOST) return [...out.values()];
    }
  }
  return [...out.values()];
}
export function useAgentPages(chat: number | null, history: readonly HistoryItem[]): StartLink[] {
  const shape = useSyncExternalStore(liveWork.subscribe, liveWork.shape, liveWork.shape);
  return useMemo(() => agentPages(liveWork.all().values(), chat, history), [shape, chat, history]); // eslint-disable-line react-hooks/exhaustive-deps
}

/** Addresses on this computer that were opened before, one for each port. */
export function localPages(pages: readonly StartLink[], history: readonly HistoryItem[]): StartLink[] {
  const out = new Map<string, StartLink>();
  for (const p of [...pages, ...history.map(h => ({ url: h.url, title: h.title, where: whereOf(h.url), favicon: h.favicon }))]) {
    if (!isLocal(p.url) || !mayShow(p.url)) continue;
    const host = new URL(p.url).host;
    if (!out.has(host)) out.set(host, p);
  }
  return [...out.values()].slice(0, PAGES_MOST);
}

/** Those of `links` whose server answers now. Asked once each time the page is shown; a silent one is not offered. */
export function useAnswering(links: StartLink[], ask: boolean): StartLink[] {
  const key = links.map(l => new URL(l.url).origin).join('\n');
  const [up, setUp] = useState<ReadonlySet<string>>(new Set());
  useEffect(() => {
    if (!ask || !key || typeof fetch !== 'function') return;
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), 1500);
    let alive = true;
    // A `no-cors` request with any `redirect` but follow always fails (measured in Electron). One that leads off this
    // computer is stopped by the page's own connect-src (main/helpers/csp.ts).
    void Promise.all(key.split('\n').map(origin => fetch(origin, { mode: 'no-cors', credentials: 'omit', cache: 'no-store', signal: stop.signal }).then(() => origin, () => null)))
      .then(found => { if (alive) setUp(new Set(found.filter((o): o is string => o !== null))); });
    return () => { alive = false; clearTimeout(timer); stop.abort(); };
  }, [key, ask]);
  return links.filter(l => up.has(new URL(l.url).origin));
}

/** Unity's own pages for the project's version ("6000.6.8f1" has its pages under 6000.6). */
export function unityDocs(version: string | null): { manual: string; api: string; label: string } {
  const short = /^(\d+\.\d+)\./.exec(version ?? '')?.[1];
  const base = short ? `https://docs.unity3d.com/${short}/Documentation` : 'https://docs.unity3d.com';
  return { manual: `${base}/Manual/index.html`, api: `${base}/ScriptReference/index.html`, label: short ? `Unity ${short}` : 'Unity' };
}
