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
  /** The answer it belongs to, when the work is this chat's own. */
  answer: number | string | null;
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
/** Records kept at most in one window that stays open: the oldest finished ones that cannot be seen go, line and all. */
export const MOST_RECORDS = 200;

/** What main last said about an agent's page or window. It is the same for every agent, whatever its steps are called. */
export interface Signal { surface: WorkSurface; source: number; op: string; busy: boolean; /** Counts its steps. */ n: number; at: number }

export const hostOf = (url: string): string => {
  try {
    const u = new URL(url);
    return u.protocol === 'file:' ? decodeURIComponent(u.pathname.split('/').pop() || '') : u.hostname.replace(/^www\./, '');
  } catch { return ''; }
};
const pageKey = (url: string) => url.replace(/#.*$/, '');
const realPage = (url: unknown): url is string => typeof url === 'string' && url !== '' && url !== 'about:blank';

/** Codex and agy send every call to a server under one name of their own; the tool itself is inside. */
const WRAPPER = /^(?:mcpToolCall|call_mcp_tool|mcp_tool)$/i;
type Step = Pick<ToolCallEntry, 'tool' | 'args' | 'summary'>;
function toolOf({ tool, args, summary }: Step): string {
  if (!WRAPPER.test(tool)) return tool;
  const named = args && typeof args === 'object'
    ? Object.entries(args).find(([key, value]) => /^(?:tool|toolname|mcptoolname)$/.test(key.toLowerCase().replace(/_/g, '')) && typeof value === 'string')?.[1] as string | undefined : undefined;
  // A turn followed from outside brings no arguments, only "server · tool".
  return named ?? /^[\w.-]+ · ([\w.-]+)$/.exec(summary ?? '')?.[1] ?? tool;
}
const bare = (tool: string) => tool.replace(/^.*(?:__|\.)/, '');
/** Listing tabs or files opens no page: such a step alone makes no card. */
const NO_PAGE = /^browser_(?:tabs|downloads?\w*)$/;

const kindOf = (tool: string): string => /^(?:browser|computer)_/.exec(bare(tool))?.[0].slice(0, -1) ?? toolKind(tool);

export function surfaceOf(step: Step): WorkSurface | null {
  const tool = toolOf(step);
  const kind = kindOf(tool);
  if (kind === 'browser') return NO_PAGE.test(bare(tool)) ? null : 'browser';
  return kind === 'computer' ? 'computer' : null;
}
/** The step's name says what it is; an unnamed call to some server does not. */
export const saysWhat = (step: Step): boolean => !WRAPPER.test(toolOf(step));
/** The verb a step stands for, without the server in front of it. */
export const actOf = (step: Step): string => bare(toolOf(step));

/** Words after the last look at the page: this many mean the agent has moved on to writing. */
export const MOVED_ON_CHARS = 240;

/** Whether the answer is at this work right now: its newest step belongs to it and no long text has followed. */
export function goingOn(steps: ToolCallEntry[], textLength: number, surface: WorkSurface): boolean {
  const last = steps[steps.length - 1];
  if (!last || kindOf(toolOf(last)) !== surface) return false;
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
  const signals = new Map<string, Signal>();
  /** Moves when a card comes, goes, changes its place or its state; not with every picture. */
  let shape = 0;
  const SHAPE: (keyof Work)[] = ['anchor', 'shown', 'going', 'private', 'held', 'helper'];
  const tell = () => listeners.forEach(l => l());
  const put = (work: Work) => {
    const was = all.get(work.id);
    if (!was || SHAPE.some(k => was[k] !== work[k])) shape++;
    all = new Map(all).set(work.id, work);
  };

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

  const drop = (gone: (w: Work) => boolean, signalChanged = false) => {
    const left = [...all].filter(([, w]) => !gone(w));
    if (left.length === all.size) {
      if (signalChanged) tell();
      return;
    }
    all = new Map(left);
    shape++;
    tell();
  };

  return {
    subscribe: (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; },
    all: () => all,
    get: (id: string) => all.get(id),
    newest,
    change,
    /** Cards standing, and in what state: the same number means nothing but pictures and words changed. */
    shape: () => shape,
    /** Main reports a step of an agent on its page or window, or (`busy` false) that it is between steps. */
    signal: (surface: WorkSurface, source: number, op: string | null, busy: boolean, step?: number) => {
      const key = `${surface}:${source}`;
      const was = signals.get(key);
      if (!was && !busy) return;
      const next = !was || (busy && (step !== undefined ? step !== was.at : !was.busy || op !== was.op));
      if (!next && was!.busy === busy) return;
      signals.set(key, { surface, source, op: op ?? was?.op ?? '', busy, n: (was?.n ?? 0) + (next ? 1 : 0), at: step ?? now() });
      tell();
    },
    clearSignal: (surface: WorkSurface, source: number) => {
      if (signals.delete(`${surface}:${source}`)) tell();
    },
    signalOf: (surface: WorkSurface, source: number | null): Signal | undefined => (source === null ? undefined : signals.get(`${surface}:${source}`)),
    begin: (work: Pick<Work, 'id' | 'surface' | 'source' | 'helper' | 'anchor'> & { answer?: Work['answer'] }) => {
      if (all.has(work.id)) return;
      if (all.size >= MOST_RECORDS) {
        const old = [...all.values()].filter(w => !w.going && !seen.has(w.id)).slice(0, all.size - MOST_RECORDS + 1).map(w => w.id);
        drop(w => old.includes(w.id));
      }
      put({ answer: null, shown: false, going: true, since: now(), workedMs: 0, url: '', title: '', pages: [], frame: null, target: null, private: false, held: false, act: null, ...work });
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
        else if (typeof what.conversationId === 'number') {
          const browser = signals.delete(`browser:${what.conversationId}`);
          const computer = signals.delete(`computer:${what.conversationId}`);
          drop(w => w.source === what.conversationId, browser || computer);
        }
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
    clear: () => { signals.clear(); drop(() => true); },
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
/** Every card, read again when one comes, goes or changes state. A new picture is no reason to draw the chat again. */
export const useAllWork = () => { useSyncExternalStore(liveWork.subscribe, liveWork.shape, liveWork.shape); return liveWork.all(); };
export const useSignal = (surface: WorkSurface, source: number | null): Signal | undefined => {
  const read = () => liveWork.signalOf(surface, source);
  return useSyncExternalStore(liveWork.subscribe, read, read);
};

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
