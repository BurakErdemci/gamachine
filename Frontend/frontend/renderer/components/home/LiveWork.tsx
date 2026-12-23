import React, { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { NewsContext, useArrival } from '../../lib/arrival';
import { calm, glideHeight, holdRoom } from '../../lib/motion';
import { isRemotePage } from '../../lib/remote/transport';
import type { FlowPiece } from '../../lib/answerFlow';
import type { LiveSide } from '../../lib/workspacePanel';
import type { Helper } from '../../hooks/home/useHelpers';
import { actOf, goingOn, hostOf, keepsComputerPicture, liveWork, MOVED_ON_CHARS, saysWhat, surfaceOf, useAllWork, useSeenWork, useSignal, useWork, type Work, type WorkFrame, type WorkSurface } from '../../lib/liveWork';
import { actionKey, haltKeys } from './ComputerLivePanel';
import { HelperLogo } from './HelperStrip';
import { spokenTime } from './PlaytestCard';
import { ZoomableImage } from './ZoomableImage';
import { toolKind } from './ToolBlock';
import type { Message } from './types';
import { ipcOf } from '../../lib/ipc';

/**
 * The agent in the browser or at the computer, live in the chat at the point of the answer where it went
 * there. A click lets the picture grow into the right panel; while the panel shows it the card is one line,
 * so the same live thing is never on screen twice. When the work ends the last picture of a page stays.
 */
const BROWSER = 'browser-live';
const BROWSER_FRAME = 'browser-card-frame';
const COMPUTER = 'computer-use-live';

/** Pictures exist only in the desktop app's own window; anywhere else the chat keeps its text rows. */
const onDesktop = () => !!ipcOf()?.on && !isRemotePage();
const ask = (channel: string, req: Record<string, unknown>): Promise<any> => {
  try { return Promise.resolve(ipcOf()?.invoke?.(channel, req)).catch(() => null); } catch { return Promise.resolve(null); }
};

const SIDE: Record<WorkSurface, LiveSide> = { browser: 'tarayici', computer: 'bilgisayar' };

export interface LiveWorkApi {
  /** The chat on screen; null: no cards here. */
  chat: number | null;
  /** The side the open panel shows. */
  side: LiveSide | null;
  /** The helper's browser work the panel shows instead of this chat's own browser. */
  watching: string | null;
  /** Its agent tab is the one the panel has in front (the user may look at a tab of their own). */
  agentInFront: boolean;
  /** Whether the panel has reported an agent tab for this chat. */
  hasAgentTab: boolean | undefined;
  open: (work: Work) => void;
  leave: () => void;
  stop: (work: Work) => Promise<void>;
  openHelper?: (helper: Helper) => void;
}
export const LiveWorkContext = createContext<LiveWorkApi | null>(null);

/** The panel shows this very thing right now. */
const inPanel = (api: LiveWorkApi, w: Work): boolean => w.surface === 'computer'
  ? api.side === 'bilgisayar' && w.going
  : api.side === 'tarayici' && (w.helper ? api.watching === w.id : !api.watching && api.agentInFront && liveWork.newest('browser', w.source)?.id === w.id);

const IDLE_HELPER_MS = 15_000;

/**
 * Follows what main says about the agents' pages and windows, decides which single picture is asked for,
 * and carries the panel's side of it. Mounted once, in pages/home.tsx.
 */
export function useLiveWork({ chat, user, answer, helpers, side, reveal, onStop, onStopHelper, onOpenHelper }: {
  chat: number | null;
  user: number | null | undefined;
  /** The newest answer: a helper's card stands under it. */
  answer?: Message;
  helpers: Helper[];
  side: LiveSide | null;
  /** `wide`: a page needs more than the narrow panel to be larger than it was in the card. */
  reveal: (side: LiveSide, wide?: boolean) => void;
  onStop: () => Promise<void>;
  onStopHelper: (agentId: string) => Promise<void>;
  onOpenHelper?: (helper: Helper) => void;
}): LiveWorkApi {
  const all = useAllWork();
  useSeenWork();
  const [watching, setWatching] = useState<string | null>(null);
  const [inFront, setInFront] = useState<{ chat: number; agent: number | null; front: number | null } | null>(null);
  const [pageShown, setPageShown] = useState(true);
  const now = useRef({ chat, answer, helpers, all });
  now.current = { chat, answer, helpers, all };
  const heard = useRef(new Map<number, number>());

  useEffect(() => { liveWork.clear(); setWatching(null); }, [user]);
  useEffect(() => {
    setWatching(null);
    // Only the chat on screen says when its agent leaves the page or the desktop. Once it is left, its stretch is over
    // here: no time is counted that nobody watched, and no picture of the desktop is kept because of it.
    return () => liveWork.all().forEach(w => { if (w.source === chat && !w.helper) liveWork.change(w.id, { going: false }); });
  }, [chat]);
  // The stored answer takes the place of the streamed one under another id: the cards go with it.
  const newest = useRef<{ chat: number | null; id: Message['id'] | undefined }>({ chat, id: answer?.id });
  useEffect(() => {
    const was = newest.current;
    newest.current = { chat, id: answer?.id };
    if (!answer || was.chat !== chat || was.id === answer.id || !(Number(was.id) >= 1e12) || Number(answer.id) >= 1e12) return;
    liveWork.all().forEach(w => {
      if (w.answer !== was.id && w.anchor !== `m${was.id}`) return;
      const kept = answer.tool_calls?.some(s => s.id === w.anchor);
      liveWork.change(w.id, { ...(w.answer === was.id ? { answer: answer.id } : {}), ...(kept ? {} : { anchor: `m${answer.id}` }) });
    });
  }, [chat, answer]);
  useEffect(() => {
    const read = () => setPageShown(document.visibilityState !== 'hidden');
    read();
    document.addEventListener('visibilitychange', read);
    return () => document.removeEventListener('visibilitychange', read);
  }, []);

  useEffect(() => {
    if (!onDesktop()) return;
    const ipc = ipcOf();
    const page = (raw: any) => {
      if (!raw || typeof raw.conversationId !== 'number' || !Array.isArray(raw.tabs)) return;
      const agent = raw.tabs.find((tab: any) => tab?.agent);
      const { chat: open, helpers: list } = now.current;
      if (raw.conversationId === open) {
        const next = { chat: open!, agent: agent?.id ?? null, front: raw.activeTabId ?? null };
        setInFront(was => (was && was.chat === next.chat && was.agent === next.agent && was.front === next.front ? was : next));
      }
      if (!agent) {
        liveWork.clearSignal('browser', raw.conversationId);
        heard.current.delete(raw.conversationId);
        const work = liveWork.newest('browser', raw.conversationId);
        if (work?.helper) liveWork.change(work.id, { going: false });
        return;
      }
      liveWork.signal('browser', raw.conversationId, raw.agentOp ?? null, typeof raw.agentOp === 'string');
      const helper = list.find(h => h.chat_id === raw.conversationId);
      if (helper && agent.url && agent.url !== 'about:blank') { heard.current.set(helper.chat_id, Date.now()); helperAt('browser', helper); }
      const work = helper && liveWork.newest('browser', helper.chat_id);
      if (work && typeof raw.agentOp === 'string') liveWork.change(work.id, { act: raw.agentOp });
      liveWork.page(raw.conversationId, agent.url, agent.title);
    };
    let desktopOf: number | null = null;
    const computer = (raw: any) => {
      if (raw?.active === false) {
        if (desktopOf !== null) liveWork.signal('computer', desktopOf, null, false);
        desktopOf = null;
        // The chat on screen ends its own with its answer; nobody else would end these.
        liveWork.all().forEach(w => { if (w.surface === 'computer' && (w.helper || w.source !== now.current.chat)) liveWork.change(w.id, { going: false }); });
        return;
      }
      if (raw?.active !== true || typeof raw.conversationId !== 'number') return;
      if (desktopOf !== null && desktopOf !== raw.conversationId) liveWork.signal('computer', desktopOf, null, false);
      desktopOf = raw.conversationId;
      liveWork.signal('computer', raw.conversationId, raw.last?.tool ?? null, true, raw.last?.at);
      const helper = now.current.helpers.find(h => h.chat_id === raw.conversationId);
      if (helper) helperAt('computer', helper);
      const w = liveWork.newest('computer', raw.conversationId);
      if (!w?.going) return;
      const name = raw.target?.app_name || raw.last?.app_name || raw.target?.bundle_id || '';
      liveWork.change(w.id, { shown: true, title: String(name), act: raw.last?.tool ?? w.act });
      if (typeof raw.frame !== 'string' || !raw.frame.startsWith('data:image/')) return;
      const img = new Image();
      // By the time it is decoded the work may be over, and with it the reason to show the desktop.
      img.onload = () => { if (liveWork.get(w.id)?.going) liveWork.change(w.id, { frame: { src: raw.frame, w: img.naturalWidth, h: img.naturalHeight, at: Date.now() } }); };
      img.src = raw.frame;
    };
    const picture = (raw: any) => {
      if (typeof raw?.forget?.conversationId === 'number') heard.current.delete(raw.forget.conversationId);
      liveWork.picture(raw);
    };
    const offs = [ipc.on(BROWSER, page), ipc.on(BROWSER_FRAME, picture), ipc.on(COMPUTER, computer)];
    return () => offs.forEach(off => { if (typeof off === 'function') off(); });
  }, []);

  /** A helper is at work on this surface: its card stands under the newest answer, and stays there while it can be seen. */
  const helperAt = (surface: WorkSurface, helper: Helper) => {
    const { answer: last } = now.current;
    if (helper.status !== 'running' || !last) return;
    const steps = last.tool_calls ?? [];
    const anchor = steps[steps.length - 1]?.id ?? `m${last.id}`;
    const was = liveWork.newest(surface, helper.chat_id);
    if (was?.helper && (was.going || liveWork.isSeen(was.id))) {
      const here = was.anchor === `m${last.id}` || steps.some(s => s.id === was.anchor);
      liveWork.change(was.id, { going: true, helper, ...(here || liveWork.isSeen(was.id) ? {} : { anchor }) });
      return;
    }
    liveWork.begin({ id: `${surface}:h${helper.agent_id}:${Date.now()}`, surface, source: helper.chat_id, helper, anchor });
  };

  // The tabs of a chat that is opened later were announced before: ask once.
  useEffect(() => {
    setInFront(null);
    if (chat === null || !onDesktop()) return;
    let gone = false;
    void ask(BROWSER, { op: 'panel-status', conversationId: chat }).then(raw => {
      if (gone || !Array.isArray(raw?.tabs)) return;
      setInFront(was => was ?? { chat, agent: raw.tabs.find((tab: any) => tab?.agent)?.id ?? null, front: raw.activeTabId ?? null });
    });
    return () => { gone = true; };
  }, [chat]);

  // A helper that has gone on to other work, or is done, has left the browser.
  useEffect(() => {
    all.forEach(w => {
      if (!w.helper || !w.going) return;
      const h = helpers.find(x => x.agent_id === w.helper!.agent_id);
      if (!h) return;
      const step = h.progress?.phase === 'running_tool' ? h.progress.step?.tool : undefined;
      const at = (!!step && surfaceOf({ tool: step }) === w.surface) || !!liveWork.signalOf(w.surface, h.chat_id)?.busy;
      const since = Date.now() - (heard.current.get(h.chat_id) ?? w.since);
      const going = h.status === 'running' && (at || since < IDLE_HELPER_MS);
      liveWork.change(w.id, { helper: h, going, ...(step && surfaceOf({ tool: step }) === w.surface ? { act: actOf({ tool: step }) } : {}) });
    });
  }, [helpers]); // eslint-disable-line react-hooks/exhaustive-deps

  // The end of a stretch: one last picture of the page as it was left. The desktop's is dropped unless asked for.
  const wasGoing = useRef(new Set<string>());
  useEffect(() => {
    const going = new Set([...all.values()].filter(w => w.going).map(w => w.id));
    for (const id of wasGoing.current) {
      const w = all.get(id);
      if (!w || going.has(id)) continue;
      if (w.surface === 'computer') { if (!keepsComputerPicture()) liveWork.change(id, { frame: null }); }
      else if (!w.private && !w.held) void ask(BROWSER, { op: 'card-still', conversationId: w.source }).then(raw => { if (raw) liveWork.picture(raw, true); });
    }
    wasGoing.current = going;
  }, [all]);

  const api = useMemo<LiveWorkApi>(() => ({
    chat, side, watching,
    hasAgentTab: inFront?.chat === chat ? inFront.agent !== null : undefined,
    agentInFront: inFront !== null && inFront.chat === chat && inFront.agent !== null && inFront.agent === inFront.front,
    open: w => {
      if (w.surface === 'browser' && w.helper) setWatching(w.id);
      else if (w.surface === 'browser') {
        setWatching(null);
        if (inFront?.agent != null && inFront.agent !== inFront.front) void ask(BROWSER, { op: 'select', conversationId: w.source, tabId: inFront.agent });
      }
      reveal(SIDE[w.surface], w.surface === 'browser');
    },
    leave: () => setWatching(null),
    stop: async w => {
      if (w.surface === 'computer') {
        const r = await ask(COMPUTER, { op: 'halt', conversationId: w.source });
        if (r?.halted !== true) throw new Error('halt failed');
        return;
      }
      // As the panel's own Stop: the page stops at once, then the turn that drives it.
      const [r] = await Promise.all([ask(BROWSER, { op: 'halt', conversationId: w.source }), w.helper ? onStopHelper(w.helper.agent_id) : onStop()]);
      if (r?.halted !== true) throw new Error('halt failed');
    },
    openHelper: onOpenHelper,
  }), [chat, side, watching, inFront, reveal, onStop, onStopHelper, onOpenHelper]);

  // One picture at a time: the one in the panel first, then this chat's own card, then a helper's.
  const live = pageShown ? [...all.values()].filter(w => w.shown && w.going) : [];
  const large = live.find(w => w.id === watching && side === 'tarayici');
  const card = (surface: WorkSurface) => live.filter(w => w.surface === surface && liveWork.isSeen(w.id) && !inPanel(api, w)).sort((a, b) => Number(!!a.helper) - Number(!!b.helper))[0];
  const small = large ? undefined : card('browser');
  const page = (large ?? small)?.source ?? null;
  const isLarge = !!large;
  useEffect(() => {
    if (page === null || !onDesktop()) return;
    liveWork.watch(page);
    void ask(BROWSER, { op: 'card-watch', conversationId: page, visible: true, large: isLarge });
    return () => { liveWork.watch(null); void ask(BROWSER, { op: 'card-watch', visible: false }); };
  }, [page, isLarge]);
  const desktop = !!card('computer');
  useEffect(() => {
    if (!desktop) return;
    void ask(COMPUTER, { op: 'card-visible', visible: true });
    return () => { void ask(COMPUTER, { op: 'card-visible', visible: false }); };
  }, [desktop]);

  return api;
}

// ---- places in the answer ----

/**
 * Keeps this answer's own cards: at most one for the browser and one for the computer, however often the
 * agent goes back. A card stays where it is while it can be seen; once it has scrolled away and the agent
 * goes to the browser again, it takes its place at the new stretch, and the old one keeps its line of steps.
 */
export const OwnWork: React.FC<{ msg: Message; flow: FlowPiece[]; live: boolean }> = ({ msg, flow, live }) => {
  const api = useContext(LiveWorkContext);
  const all = useAllWork();
  const chat = api?.chat ?? null;
  const signals = { browser: useSignal('browser', chat), computer: useSignal('computer', chat) };
  // Main's last word on each surface, and where the answer stood when it came.
  const heard = useRef<{ chat: number | null; at: Partial<Record<WorkSurface, { n: number; own: boolean; steps: number; text: number }>> }>({ chat, at: {} });
  useEffect(() => {
    if (chat === null || !onDesktop()) return;
    if (heard.current.chat !== chat) heard.current = { chat, at: {} };
    const steps = msg.tool_calls ?? [];
    const text = msg.content.length;
    for (const surface of ['browser', 'computer'] as const) {
      // That an agent is at a page or a window is known from main, which carries its steps out: some agents name a step
      // only after their own way, or not at all. The names tell more where they are there: which step, and when it moved on.
      const signal = signals[surface];
      if (!signal) delete heard.current.at[surface];
      const was = heard.current.at[surface] ??= { n: (signal?.n ?? 0) - (signal?.busy ? 1 : 0), own: false, steps: 0, text: 0 };
      if (live && signal && signal.n > was.n) Object.assign(was, { n: signal.n, own: true, steps: steps.length, text });
      const isMine = (s: (typeof steps)[number]) => !!s.id && surfaceOf(s) === surface;
      const mine = steps.filter(isMine);
      const atIt = was.own && text - was.text < MOVED_ON_CHARS && steps.slice(was.steps).every(s => !saysWhat(s) || surfaceOf(s) === surface);
      const available = surface === 'computer' || api?.hasAgentTab !== false;
      const going = live && available && (goingOn(steps, text, surface) || atIt);
      const known = [...liveWork.all().values()].find(w => w.surface === surface && !w.helper && w.source === chat && (w.answer === msg.id || mine.some(s => w.id === `${surface}:${s.id}`)));
      const id = known?.id ?? `${surface}:${mine[0]?.id ?? `m${msg.id}`}`;
      const unnamed = [...steps].reverse().find(s => s.id && !saysWhat(s))?.id;
      if (!known) {
        if (!going) continue;
        liveWork.begin({ id, surface, source: chat, helper: null, answer: msg.id, anchor: mine[0]?.id ?? unnamed ?? `m${msg.id}` });
        if (surface === 'browser') void ask(BROWSER, { op: 'status', conversationId: chat }).then(raw => { if (raw?.active) liveWork.page(chat, raw.url, raw.title); });
      }
      const act = was.own && signal ? signal.op : mine.length ? actOf(mine[mine.length - 1]) : null;
      if (surface === 'browser' && act) liveWork.change(id, { act });
      liveWork.change(id, { going });
      const stretch = [...flow].reverse().find(p => p.kind === 'steps' && p.steps.some(isMine));
      const first = stretch?.kind === 'steps' ? stretch.steps.find(isMine)?.id : undefined;
      const anchor = liveWork.get(id)!.anchor;
      const lost = !mine.length ? anchor === `m${msg.id}` && unnamed : !steps.some(s => s.id === anchor && surfaceOf(s) === surface) && first;
      if (lost) liveWork.change(id, { anchor: lost });
      else if (going && first && !liveWork.isSeen(id)) liveWork.change(id, { anchor: first });
    }
  });
  // No step to stand at: the end of the answer.
  return <>{[...all.values()].filter(w => w.shown && !w.helper && w.source === chat && w.anchor === `m${msg.id}`).map(w => <WorkCard key={w.id} id={w.id} />)}</>;
};

/** The cards that stand at these steps, around the row that lists them. */
export const WorkPlace: React.FC<{ steps: { id?: string; tool: string }[]; children: React.ReactNode }> = ({ steps, children }) => {
  const api = useContext(LiveWorkContext);
  const all = useAllWork();
  const here = api?.chat == null ? [] : [...all.values()].filter(w => w.shown && !w.helper && steps.some(s => s.id === w.anchor));
  // The row of steps grows while the agent works. Under a card it does so without moving it; only a row that
  // was already there (other steps came first) stays above.
  const first = (w: Work) => steps.length > 0 && steps[0].id === w.anchor;
  const cards = (list: Work[]) => list.map(w => <WorkCard key={w.id} id={w.id} />);
  return <>{cards(here.filter(first))}{children}{cards(here.filter(w => !first(w)))}</>;
};

/** The helpers that went to the browser or the computer while this was the newest answer. The first has the picture, the others a line each. */
export const HelperWork: React.FC<{ msg: Message }> = ({ msg }) => {
  const api = useContext(LiveWorkContext);
  const all = useAllWork();
  if (api?.chat == null) return null;
  const here = [...all.values()].filter(w => w.shown && w.helper && (w.anchor === `m${msg.id}` || msg.tool_calls?.some(s => s.id === w.anchor)));
  return <>{here.map((w, i) => <WorkCard key={w.id} id={w.id} asLine={i > 0} />)}</>;
};

// ---- the card ----

const ACT: Record<string, TKey> = {
  navigate: 'work.act.open', reload: 'work.act.open', back: 'work.act.open', forward: 'work.act.open', use_tab: 'work.act.open',
  search: 'work.act.search', snapshot: 'work.act.read', screenshot: 'work.act.look', click: 'work.act.click',
  fill: 'work.act.fill', select: 'work.act.fill', press: 'work.act.key', scroll: 'work.act.scroll',
};
const HAS_TARGET = /(?:^|_)(?:click|fill|select)$/;
const TARGET_MS = 2600;
const DWELL_MS = 700;

/** Words that stay long enough to be read, whatever comes in between. */
function useDwell(text: string): string {
  const [shown, setShown] = useState(text);
  const since = useRef(0);
  useEffect(() => {
    if (text === shown) return;
    const id = setTimeout(() => { since.current = performance.now(); setShown(text); }, Math.max(0, DWELL_MS - (performance.now() - since.current)));
    return () => clearTimeout(id);
  }, [text, shown]);
  return shown;
}

/** The newest picture that is ready to be drawn; the one before it stays until then, so it never blinks. */
function useDecoded(frame: WorkFrame | null): WorkFrame | null {
  const [ready, setReady] = useState(frame);
  useEffect(() => {
    if (!frame) { setReady(null); return; }
    let gone = false;
    const img = new Image();
    img.src = frame.src;
    if (typeof img.decode !== 'function') { setReady(frame); return; }
    img.decode().then(() => { if (!gone) setReady(frame); }, () => {});
    return () => { gone = true; };
  }, [frame]);
  return ready;
}

/** Height of the stage as a share of its width. */
const STAGE = 10 / 16;

/** A page in the stage: as wide as it, and moved up to where the agent acts when it is taller. */
const Page: React.FC<{ work: Work; frame: WorkFrame; alt: string }> = ({ work, frame, alt }) => {
  const [aimed, setAimed] = useState(false);
  const target = work.target && frame.at >= work.target.at ? work.target : null;
  useEffect(() => {
    if (!target?.w || !work.going) { setAimed(false); return; }
    const left = TARGET_MS - (Date.now() - target.at);
    if (left <= 0) return;
    setAimed(true);
    const id = setTimeout(() => setAimed(false), left);
    return () => clearTimeout(id);
  }, [target, work.going]);
  const tall = frame.h / frame.w / STAGE;
  const up = tall > 1 && target?.w ? Math.min(1 - 1 / tall, Math.max(0, target.y + target.h / 2 - 0.5 / tall)) : 0;
  const pct = (n: number) => `${(Math.min(1, Math.max(0, n)) * 100).toFixed(2)}%`;
  return (
    <span className="work-page" style={{ aspectRatio: `${frame.w} / ${frame.h}`, transform: `translateY(${(-up * 100).toFixed(2)}%)` }} data-short={tall < 1 || undefined}>
      <img src={frame.src} alt={alt} draggable={false} />
      {target && target.w > 0 && <i className="work-aim" data-on={aimed || undefined} style={{ left: pct(target.x), top: pct(target.y), width: pct(target.w), height: pct(target.h) }} aria-hidden="true" />}
    </span>
  );
};

const FLY_MS = 320;
/** How long the picture waits on its place for the page that takes over from it. */
const LAND_MS = 700;
const HANDOVER_MS = 260;
const PLACES = '.work-pane-stage, .live-side:not([hidden]) .bp-view, .live-side:not([hidden]) .cul-screen';

/** The page as the panel is about to draw it: taller than the card's picture, with the same top. */
async function paneFrame(work: Work, place: () => DOMRect | null): Promise<string | null> {
  if (work.surface !== 'browser' || work.helper) return null;
  for (let tries = 0; tries < 8; tries++) {
    const to = place();
    const raw = to && await ask(BROWSER, { op: 'card-still', conversationId: work.source, large: true });
    if (raw?.private || raw?.held) return null;
    // Main lays the page out for the panel a moment after the panel has said how large it is.
    if (raw?.frame && Math.abs(raw.height / raw.width - to!.height / to!.width) < 0.02) return raw.frame;
    await new Promise(done => setTimeout(done, 50));
  }
  return null;
}

/**
 * Takes the picture from the card to the place its page has in the panel. It keeps its proportions and is only ever drawn
 * inside the panel: it comes in from the panel's edge and never lies over the text of the chat. It lands on the top of the
 * page at exactly the page's width, and gives way once the page itself stands there.
 */
function grow(from: DOMRect, frame: WorkFrame, work: Work): void {
  if (calm()) return;
  const ghost = document.createElement('div');
  ghost.className = 'work-ghost';
  // The page itself is a native view laid over everything in the window; it waits while a dialog stands over its
  // place (BrowserPanel's OVERLAY_SELECTOR). Until the panel is there this one stands over the whole window, empty.
  ghost.setAttribute('role', 'dialog');
  ghost.setAttribute('aria-hidden', 'true');
  const picture = (src: string) => {
    const img = document.createElement('img');
    img.src = src;
    img.alt = '';
    return img;
  };
  const sheet = document.createElement('div');
  sheet.appendChild(picture(frame.src));
  sheet.hidden = true;
  ghost.appendChild(sheet);
  document.body.appendChild(ghost);

  const place = () => [...document.querySelectorAll(PLACES)].find(el => { const r = el.getBoundingClientRect(); return r.width > 40 && r.height > 40; });
  let start = 0;
  let waited = 0;
  let whole = work.surface !== 'browser' || !!work.helper;
  void paneFrame(work, () => place()?.getBoundingClientRect() ?? null).then(async src => {
    if (src) {
      const img = picture(src);
      try { await img.decode(); } catch { /* the first picture stays */ }
      if (ghost.isConnected) {
        // The same top, going on below it: it is drawn on downwards behind the first picture. That one only fades out
        // because of what the page keeps at its lower edge (a cookie bar), which has another place now.
        const first = sheet.lastElementChild!;
        const seen = first.getBoundingClientRect().height;
        sheet.prepend(img);
        const below = Math.max(0, 1 - seen / (img.getBoundingClientRect().height || seen)) * 100;
        img.animate([{ clipPath: `inset(0 0 ${below}% 0)` }, { clipPath: 'inset(0)' }], { duration: 120, easing: 'ease-out' });
        first.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 120, fill: 'forwards' });
      }
    }
    whole = true;
  });
  const land = () => {
    // The page may take its place now. It is painted over this picture; only then does the picture go.
    ghost.removeAttribute('role');
    ghost.classList.add('is-landed');
    setTimeout(() => ghost.remove(), HANDOVER_MS);
  };
  // The panel may still be changing its width: the place is read again for every step, so the picture lands on it.
  const step = (at: number) => {
    const el = place();
    if (!el) { if (waited++ < 30) requestAnimationFrame(step); else ghost.remove(); return; }
    start ||= at;
    const to = el.getBoundingClientRect();
    const room = (el.closest('.app-right') ?? el).getBoundingClientRect();
    const p = Math.min(1, (at - start) / FLY_MS);
    const e = 1 - (1 - p) ** 3;
    const mix = (x: number, y: number) => x + (y - x) * e;
    Object.assign(ghost.style, { left: `${room.left}px`, top: `${room.top}px`, right: 'auto', bottom: 'auto', width: `${room.width}px`, height: `${room.height}px` });
    sheet.hidden = false;
    sheet.style.width = `${mix(from.width, to.width)}px`;
    // On its place it ends where the page ends.
    sheet.style.maxHeight = `${mix(room.height * 2, to.height)}px`;
    sheet.style.transform = `translate(${mix(from.left, to.left) - room.left}px, ${mix(from.top, to.top) - room.top}px)`;
    if (p < 1 || (!whole && at - start < FLY_MS + LAND_MS)) requestAnimationFrame(step);
    else land();
  };
  requestAnimationFrame(step);
}

const STOP = <svg viewBox="0 0 12 12" aria-hidden="true"><rect x="2" y="2" width="8" height="8" rx="1" /></svg>;
const GROW = <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M11.5 4H16v4.500M16 4l-5.500 5.500M8.500 16H4v-4.500M4 16l5.500-5.500" /></svg>;

function useStop(api: LiveWorkApi | null, work: Work | undefined) {
  const [state, setState] = useState<'idle' | 'busy' | 'failed'>('idle');
  const going = !!work?.going;
  useEffect(() => { setState('idle'); }, [going]);
  const stop = async () => {
    if (!api || !work || state === 'busy') return;
    setState('busy');
    try { await api.stop(work); } catch { setState('failed'); }
  };
  return { state, stop };
}

const StopButton: React.FC<{ work: Work; api: LiveWorkApi }> = ({ work, api }) => {
  const { t } = useLang();
  const { state, stop } = useStop(api, work);
  return (
    <button type="button" className="work-stop" onClick={() => { void stop(); }} disabled={state === 'busy'}
      title={work.surface === 'computer' ? t('cu.live.stopTitle', { keys: haltKeys() }) : undefined}>
      {STOP}<span role={state === 'failed' ? 'alert' : undefined}>{t(state === 'busy' ? 'work.stopping' : state === 'failed' ? 'work.stopFailed' : 'work.stop')}</span>
    </button>
  );
};

const nameOf = (w: Work, t: (key: TKey) => string) => stripBidi(w.title || (w.surface === 'browser' ? hostOf(w.url) : '')) || t(w.surface === 'browser' ? 'work.page' : 'cu.live.unknownApp');

const WorkCard: React.FC<{ id: string; asLine?: boolean }> = ({ id, asLine }) => {
  const { t } = useLang();
  const api = useContext(LiveWorkContext);
  const news = useContext(NewsContext);
  const work = useWork(id)!;
  const slot = useArrival<HTMLElement>();
  const inner = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLButtonElement>(null);
  const frame = useDecoded(work?.frame ?? null);

  useEffect(() => {
    const el = slot.current;
    if (!el || typeof IntersectionObserver === 'undefined') { liveWork.see(id, true); return () => liveWork.see(id, false); }
    const watch = new IntersectionObserver(([entry]) => liveWork.see(id, entry.isIntersecting), { threshold: 0.5 });
    watch.observe(el);
    return () => { watch.disconnect(); liveWork.see(id, false); };
  }, [id, slot]);

  const shownInPanel = !!api && !!work && inPanel(api, work);
  // At work there is always a stage, also before the first picture: the card opens once, at its full size.
  const line = !work || !!asLine || shownInPanel || (!work.going && !frame);

  const tall = useRef<number | null>(null);
  useLayoutEffect(() => {
    const el = slot.current;
    if (!el || !inner.current) return;
    const now = inner.current.offsetHeight;
    const before = tall.current;
    tall.current = now;
    if (before === null || Math.abs(before - now) < 2 || !news.current) return;
    if (now < before) holdRoom(el);
    glideHeight(el, before, now);
  }, [line]); // eslint-disable-line react-hooks/exhaustive-deps

  const verb = work?.act ? (work.surface === 'computer' ? actionKey(work.act.replace(/^.*__/, '')) : ACT[work.act.replace(/^.*browser_/, '')]) : undefined;
  const aimedAt = work?.act && HAS_TARGET.test(work.act) ? stripBidi(work.target?.name ?? '') : '';
  const does = useDwell(!work?.going ? '' : work.held ? t('bp.userControlShort') : [verb ? t(verb) : '', aimedAt].filter(Boolean).join(' · '));
  if (!work || !api) return null;

  const title = nameOf(work, t);
  const host = work.surface === 'browser' ? stripBidi(hostOf(work.url)) : '';
  const facts = [
    host !== title ? host : '',
    !work.going && work.pages.length > 1 ? t('work.pages', { n: work.pages.length }) : '',
    !work.going && work.workedMs >= 1000 ? spokenTime(work.workedMs / 1000, t) : '',
    shownInPanel ? t('work.inPanel') : '',
  ].filter(Boolean);
  const open = () => {
    const from = stage.current?.getBoundingClientRect();
    if (from && frame && !shownInPanel) grow(from, frame, work);
    api.open(work);
  };
  // What is over opens as the picture it left; the page may be somewhere else by now.
  const picture = frame && <Page work={work} frame={frame} alt={t('work.alt', { ad: title })} />;
  return (
    <section ref={slot} className="work-slot" aria-label={t(work.surface === 'browser' ? 'work.browser' : 'work.computer')}>
      <div ref={inner} className="work" data-line={line || undefined} data-going={work.going || undefined} data-testid="live-work" data-surface={work.surface}>
        <div className="work-text">
          <div className="work-top">
            <span className="tag-cut">{t(work.surface === 'browser' ? 'work.browser' : 'work.computer')}</span>
            {work.helper && (
              <button type="button" className="work-who" title={t('helper.openConv')} onClick={() => api.openHelper?.(work.helper!)}>
                <HelperLogo helper={work.helper} size={14} /><span>{stripBidi(work.helper.name)}</span>
              </button>
            )}
          </div>
          <p className="work-title" title={title}>{title}</p>
          {facts.length > 0 && <p className="work-facts num">{facts.map((fact, i) => <React.Fragment key={i}>{i > 0 && ' · '}<span>{fact}</span></React.Fragment>)}</p>}
          {!line && work.going && (
            <div className="work-foot">
              <p className="work-does" title={does}>{does}</p>
              <StopButton work={work} api={api} />
            </div>
          )}
        </div>
        {!line && (work.going ? (
          <button ref={stage} type="button" className="work-stage" onClick={open} aria-label={t('work.grow', { ad: title })} title={t('work.growHint')}>
            {picture ?? <span className="work-none">{t(work.private ? 'work.private' : 'work.waiting')}</span>}
            <span className="work-grow">{GROW}</span>
          </button>
        ) : (
          <div className="work-stage"><ZoomableImage src={frame!.src} name={title} alt={t('work.alt', { ad: title })} /></div>
        ))}
        {line && !shownInPanel && work.going && (
          <button type="button" className="work-peek" onClick={open} aria-label={t('work.grow', { ad: title })} title={t('work.growHint')}>{GROW}</button>
        )}
      </div>
    </section>
  );
};

// ---- a helper's page in the panel ----

/** A helper's browser in the Canlı tab: to watch only, so nothing typed here can take the page from it. */
export const WorkPane: React.FC<{ api: LiveWorkApi }> = ({ api }) => {
  const { t } = useLang();
  const work = useWork(api.watching);
  const frame = useDecoded(work?.frame ?? null);
  if (!work?.helper) return null;
  const title = nameOf(work, t);
  return (
    <section className="work-pane" aria-label={title} data-testid="live-work-pane">
      <header className="work-pane-head">
        <span className="work-who"><HelperLogo helper={work.helper} size={14} /><span>{stripBidi(work.helper.name)}</span></span>
        <span className="work-pane-host" title={stripBidi(work.url)}>{stripBidi(hostOf(work.url))}</span>
        {work.going && <StopButton work={work} api={api} />}
        <button type="button" className="work-peek" onClick={api.leave} aria-label={t('work.leave')} title={t('work.leave')}>
          <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 5l10 10M15 5L5 15" /></svg>
        </button>
      </header>
      <div className="work-pane-stage" style={{ aspectRatio: frame ? `${frame.w} / ${frame.h}` : '16 / 10' }}>
        {frame ? <img src={frame.src} alt={t('work.alt', { ad: title })} draggable={false} />
          : <span className="work-none">{t(work.private ? 'work.private' : 'work.waiting')}</span>}
      </div>
    </section>
  );
};
