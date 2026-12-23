import { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import type { Helper } from '../hooks/home/useHelpers';
import type { ToolCallEntry } from '../components/home/types';
import { toolKind } from '../components/home/ToolBlock';

/**
 * What the live cards in the chat are drawn from (components/home/LiveWork.tsx): one record for each stretch
 * of browser or computer work in an answer. The pictures live here, in this window's memory: a restart
 * forgets them, and so does deleting the chat or clearing the browser.
 */
export type WorkSurface = 'browser' | 'computer';

/** Where the agent acts on the page, as shares of the viewport, and the element's name. */
export interface WorkTarget { x: number; y: number; w: number; h: number; name: string; at: number; url: string }
export interface WorkFrame { src: string; w: number; h: number; at: number }

export interface Work {
  id: string;
  surface: WorkSurface;
  /** The chat whose agent does it; a helper has its own. */
  source: number;
  helper: Helper | null;
  /** The step the card stands at; for a helper, a step (or the id) of the answer it stands under. */
  anchor: string;
  /** There is a real page or window: until then nothing is drawn. */
  shown: boolean;
  /** The agent is at it right now. */
  going: boolean;
  since: number;
  workedMs: number;
  url: string;
  title: string;
  /** Distinct pages, newest last. */
  pages: string[];
  frame: WorkFrame | null;
  target: WorkTarget | null;
  /** A sign-in or payment page: it has no picture here. */
  private: boolean;
  /** The user has the tab. */
  held: boolean;
  /** What it is doing, as a tool name. */
  act: string | null;
}

/** Pictures kept at most; the oldest finished ones go first and leave their line. */
export const MOST_PICTURES = 40;

export const hostOf = (url: string): string => {
  try {
    const u = new URL(url);
    return u.protocol === 'file:' ? decodeURIComponent(u.pathname.split('/').pop() || '') : u.hostname.replace(/^www\./, '');
  } catch { return ''; }
};
const pageKey = (url: string) => url.replace(/#.*$/, '');
const realPage = (url: unknown): url is string => typeof url === 'string' && url !== '' && url !== 'about:blank';

const bare = (tool: string) => tool.slice(tool.lastIndexOf('__') < 0 ? 0 : tool.lastIndexOf('__') + 2);
/** Listing tabs or files opens no page: such a step alone makes no card. */
const NO_PAGE = /^browser_(?:tabs|downloads?\w*)$/;

export function surfaceOf(tool: string): WorkSurface | null {
  const kind = toolKind(tool);
  if (kind === 'browser') return NO_PAGE.test(bare(tool)) ? null : 'browser';
  return kind === 'computer' ? 'computer' : null;
}

/** Words after the last look at the page: this many mean the agent has moved on to writing. */
const MOVED_ON_CHARS = 240;

/** Whether the answer is at this work right now: its newest step belongs to it and no long text has followed. */
export function goingOn(steps: ToolCallEntry[], textLength: number, surface: WorkSurface): boolean {
  const last = steps[steps.length - 1];
  if (!last || toolKind(last.tool) !== surface) return false;
  return last.success === undefined || textLength - (last.at ?? 0) < MOVED_ON_CHARS;
}

export function createLiveWork(now: () => number = Date.now) {
  let all: ReadonlyMap<string, Work> = new Map();
  /** Cards that can be seen now. Apart from the records: scrolling draws nothing again. */
  const seen = new Set<string>();
  let looks = 0;
  /** The chat whose pictures are coming in: they bring their own address and title. */
  let watched: number | null = null;
  const listeners = new Set<() => void>();
  const tell = () => listeners.forEach(l => l());
  const put = (work: Work) => { all = new Map(all).set(work.id, work); };

  const trim = () => {
    const pictures = [...all.values()].filter(w => w.frame && !w.going);
    for (const w of pictures.slice(0, Math.max(0, pictures.length - MOST_PICTURES))) put({ ...w, frame: null });
  };

  const change = (id: string, next: Partial<Work>) => {
    const was = all.get(id);
    if (!was || (Object.keys(next) as (keyof Work)[]).every(k => was[k] === next[k])) return;
    const work = { ...was, ...next };
    if (next.going !== undefined && next.going !== was.going) {
      if (next.going) work.since = now();
      else work.workedMs = was.workedMs + now() - was.since;
    }
    put(work);
    if (next.frame) trim();
    tell();
  };

  const newest = (surface: WorkSurface, source: number): Work | null =>
    [...all.values()].reverse().find(w => w.surface === surface && w.source === source) ?? null;

  const drop = (gone: (w: Work) => boolean) => {
    const left = [...all].filter(([, w]) => !gone(w));
    if (left.length === all.size) return;
    all = new Map(left);
    tell();
  };

  return {
    subscribe: (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; },
    all: () => all,
    get: (id: string) => all.get(id),
    newest,
    change,
    begin: (work: Pick<Work, 'id' | 'surface' | 'source' | 'helper' | 'anchor'>) => {
      if (all.has(work.id)) return;
      put({ shown: false, going: true, since: now(), workedMs: 0, url: '', title: '', pages: [], frame: null, target: null, private: false, held: false, act: null, ...work });
      tell();
    },
    watch: (source: number | null) => { watched = source; },
    isSeen: (id: string) => seen.has(id),
    /** Changes whenever a card comes into or out of view. */
    looks: () => looks,
    see: (id: string, on: boolean) => { if (seen.has(id) !== on) { if (on) seen.add(id); else seen.delete(id); looks++; tell(); } },
    /** The agent's page of a chat, from any event that names it. */
    page: (source: number, url: unknown, title: unknown) => {
      const w = newest('browser', source);
      if (!w?.going || !realPage(url)) return;
      const key = pageKey(url);
      change(w.id, {
        shown: true,
        // A new title over the old page's picture would be untrue for a moment.
        ...(watched === source && w.frame ? {} : { url, title: typeof title === 'string' ? title : '' }),
        ...(w.pages.includes(key) ? {} : { pages: [...w.pages, key].slice(-200) }),
      });
    },
    /** One message of main/helpers/browser-card.ts. `last`: the picture taken when the work ended. */
    picture: (raw: any, last = false) => {
      if (!raw || typeof raw !== 'object') return;
      if (raw.forget) {
        const what = raw.forget;
        if (what === 'all') all.forEach(w => { if (w.surface === 'browser') change(w.id, { frame: null }); });
        else if (typeof what.conversationId === 'number') drop(w => w.source === what.conversationId);
        else if (typeof what.site === 'string') all.forEach(w => {
          const host = hostOf(w.url);
          if (host === what.site || host.endsWith(`.${what.site}`)) change(w.id, { frame: null });
        });
        return;
      }
      const w = typeof raw.conversationId === 'number' ? newest('browser', raw.conversationId) : null;
      if (!w || (!w.going && !last)) return;
      if (raw.target) { change(w.id, { target: { ...raw.target, at: now() } }); return; }
      if (raw.held) { change(w.id, { held: true }); return; }
      // After the end the tab may already show something else: that is not this work's last picture.
      if (last && pageKey(raw.url ?? '') !== pageKey(w.url)) return;
      if (raw.private) { change(w.id, { private: true, held: false, frame: null, url: raw.url, title: raw.title }); return; }
      if (typeof raw.frame === 'string' && raw.frame.startsWith('data:image/')) {
        change(w.id, { shown: true, private: false, held: false, url: raw.url, title: raw.title, ...(w.target && pageKey(raw.url) !== pageKey(w.target.url ?? '') ? { target: null } : {}), frame: { src: raw.frame, w: raw.width, h: raw.height, at: now() } });
      }
    },
    /** The chat was deleted: nothing of it stays. */
    forget: (source: number) => drop(w => w.source === source),
    clear: () => drop(() => true),
  };
}
export type LiveWorkStore = ReturnType<typeof createLiveWork>;

/** One store for the window, like the decided cards (lib/decisions.ts). */
export const liveWork = createLiveWork();

export const useWork = (id: string | null): Work | undefined => {
  const read = () => (id === null ? undefined : liveWork.get(id));
  return useSyncExternalStore(liveWork.subscribe, read, read);
};
export const useSeenWork = () => useSyncExternalStore(liveWork.subscribe, liveWork.looks, liveWork.looks);
export const useAllWork = () => useSyncExternalStore(liveWork.subscribe, liveWork.all, liveWork.all);

// ---- "keep the last picture of computer work" (Settings > Computer) ----

const KEEP = 'app-keep-computer-picture';
const KEEP_EVENT = 'app-keep-computer-picture-changed';

/** Off unless the user turned it on: a desktop window can show private things. */
export function keepsComputerPicture(): boolean {
  try { return localStorage.getItem(KEEP) === 'on'; } catch { return false; }
}
export function useKeepComputerPicture(): readonly [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(false);
  useEffect(() => {
    const read = () => setOn(keepsComputerPicture());
    read();
    window.addEventListener(KEEP_EVENT, read);
    return () => window.removeEventListener(KEEP_EVENT, read);
  }, []);
  return [on, useCallback((value: boolean) => {
    try { localStorage.setItem(KEEP, value ? 'on' : 'off'); } catch { /* it stays off */ }
    if (!value) liveWork.all().forEach(w => { if (w.surface === 'computer' && !w.going) liveWork.change(w.id, { frame: null }); });
    window.dispatchEvent(new Event(KEEP_EVENT));
  }, [])];
}
