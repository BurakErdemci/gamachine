import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAppearance, ZOOM_FACTORS } from '../../lib/appearance';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { addressToUrl, displayAddress } from '../../lib/browserAddress';
import { cleanHistory, isMacPlatform, shortcutLabel, suggest, tabShortcutOf, type HistoryItem } from '../../lib/browserSuggest';
import { addNotesFromEvent, addPageChip, BROWSER_NOTES_CHANNEL, isAnnotateShortcut } from '../../lib/browserNotes';
import { BrowserTabs, SuggestionList, type BrowserTab } from './BrowserTabs';
import { BrowserStart } from './BrowserStart';
import { isRemotePage, watchRemoteStatus } from '../../lib/remote/transport';
import { ipcOf } from '../../lib/ipc';

/** Main-process event and invoke channel for the agent browser (docs/agent-browser.md). */
export const BROWSER_CHANNEL = 'browser-live';
/** Main -> renderer: the agent tab's downscaled picture for the web remote, {conversationId, frame} (docs/remote-control-web.md). */
export const BROWSER_REMOTE_FRAME_CHANNEL = 'browser-remote-frame';

export interface BrowserState {
  active: boolean;
  /** Main has not answered for this chat yet: nothing is drawn, so the start page never flashes before a live one. */
  unread?: boolean;
  conversationId: number | null;
  url: string;
  title: string;
  loading: boolean;
  blockedOrigins?: string;
  /** The chat's agent tab is taken over by the user. */
  userControl: boolean;
  tabs: BrowserTab[];
  activeTabId: number | null;
  /** The selected tab is in annotate mode. */
  annotating: boolean;
  /** The chat's last few downloads, oldest first. */
  downloads: BrowserDownload[];
  pageMessage?: { kind: string; message: string; tabId: number };
  promptUnavailable?: boolean;
}

const DOWNLOAD_STATES = ['awaiting_approval', 'progressing', 'completed', 'cancelled', 'interrupted', 'blocked'] as const;

export interface BrowserDownload {
  id: string;
  filename: string;
  bytes: number | null;
  received: number;
  state: typeof DOWNLOAD_STATES[number];
}

const EMPTY: BrowserState = { active: false, conversationId: null, url: '', title: '', loading: false, userControl: false, tabs: [], activeTabId: null, annotating: false, downloads: [] };

function toDownloads(raw: unknown): BrowserDownload[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((d: any): BrowserDownload[] => (d && typeof d.id === 'string' && typeof d.filename === 'string'
    && DOWNLOAD_STATES.includes(d.state) ? [{
      id: d.id, filename: d.filename, state: d.state,
      bytes: Number.isSafeInteger(d.bytes) && d.bytes > 0 ? d.bytes : null,
      received: Number.isSafeInteger(d.received) && d.received >= 0 ? d.received : 0,
    }] : []));
}

function toTabs(raw: unknown): BrowserTab[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((tab: any): BrowserTab[] => (tab && Number.isInteger(tab.id) ? [{
    id: tab.id,
    url: typeof tab.url === 'string' ? tab.url : '',
    title: typeof tab.title === 'string' ? tab.title : '',
    loading: tab.loading === true,
    favicon: typeof tab.favicon === 'string' ? tab.favicon : '',
    agent: tab.agent === true,
  }] : []));
}


const invoke = (payload: Record<string, unknown>) =>
  Promise.resolve(ipcOf()?.invoke?.(BROWSER_CHANNEL, payload)).catch(() => undefined);

function toState(raw: any): BrowserState {
  if (!raw || typeof raw !== 'object') return EMPTY;
  return {
    active: raw.active === true,
    conversationId: Number.isInteger(raw.conversationId) ? raw.conversationId : null,
    url: typeof raw.url === 'string' ? raw.url : '',
    title: typeof raw.title === 'string' ? raw.title : '',
    loading: raw.loading === true,
    blockedOrigins: typeof raw.blockedOrigins === 'string' ? raw.blockedOrigins : undefined,
    userControl: raw.userControl === true,
    tabs: toTabs(raw.tabs),
    activeTabId: Number.isInteger(raw.activeTabId) ? raw.activeTabId : null,
    annotating: raw.annotating === true,
    downloads: toDownloads(raw.downloads),
    promptUnavailable: raw.promptUnavailable === true,
    ...(typeof raw.pageMessage?.message === 'string' && typeof raw.pageMessage.kind === 'string' && Number.isInteger(raw.pageMessage.tab_id)
      ? { pageMessage: { kind: raw.pageMessage.kind, message: stripBidi(raw.pageMessage.message), tabId: raw.pageMessage.tab_id } } : {}),
  };
}

/**
 * The open chat's tab: one status read when the chat changes, then its event stream. Events of
 * other chats are dropped; a late status never rolls back a newer event. On the web remote a new
 * session reads the status again, so a tab opened while the link was down is shown.
 */
export function useBrowserLive(conversationId: number | null): BrowserState {
  const [state, setState] = useState<BrowserState>(() => (ipcOf() && conversationId != null ? { ...EMPTY, unread: true } : EMPTY));
  useEffect(() => {
    const ipc = ipcOf();
    setState(ipc && conversationId != null ? { ...EMPTY, unread: true } : EMPTY);
    if (!ipc || conversationId == null) return;
    let alive = true;
    let seen = 0;
    const read = () => {
      const mine = seen;
      // The web remote may not read the panel's every-tab status; `status` answers with the agent's page.
      Promise.resolve(ipc.invoke?.(BROWSER_CHANNEL, { op: isRemotePage() ? 'status' : 'panel-status', conversationId }))
        .then((raw: any) => { if (alive && seen === mine) setState(raw && !raw.error ? toState(raw) : was => (was.unread ? EMPTY : was)); })
        .catch(() => { if (alive) setState(was => (was.unread ? EMPTY : was)); });
    };
    read();
    const unwatch = isRemotePage() ? watchRemoteStatus(status => { if (status === 'ready') read(); }) : undefined;
    const off = ipc.on?.(BROWSER_CHANNEL, (raw: any) => {
      if (!raw || raw.conversationId !== conversationId) return;
      seen += 1;
      if (alive) setState(toState(raw));
    });
    return () => { alive = false; unwatch?.(); if (typeof off === 'function') off(); };
  }, [conversationId]);
  return state;
}

// Anything that can sit above the native view: menus, modals and the approval card stack.
const OVERLAY_SELECTOR = '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .approval-slot, .approval';
// The collapsed floating chat (home.tsx, shell.css) is hidden but keeps its boxes: nothing inside it covers the page.
const COLLAPSED_CHAT = '[data-bf-chat="closed"] .app-main';

/** Something drawn in the window stands over the page's place. */
const coveredNow = (el: Element) => {
  const r = el.getBoundingClientRect();
  return Array.from(document.querySelectorAll(OVERLAY_SELECTOR))
    .some(o => !el.contains(o) && !o.closest(COLLAPSED_CHAT) && intersects(r, o.getBoundingClientRect()));
};
const intersects = (a: DOMRect, b: DOMRect) =>
  a.width > 0 && a.height > 0 && b.width > 0 && b.height > 0
  && a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;

const FULL_ICON = (
  <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M4 8V4h4M12 4h4v4M16 12v4h-4M8 16H4v-4" /></svg>
);
const FULL_LEAVE_ICON = (
  <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M8 4v4H4M16 8h-4V4M12 16v-4h4M4 12h4v4" /></svg>
);

const MARK_ICON = (
  <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M4 4h12v9H9l-3 3v-3H4z" /></svg>
);
const ASK_ICON = (
  <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="6.5" /><path d="M8.2 8.2a1.9 1.9 0 1 1 2.6 1.8c-.6.3-.8.6-.8 1.2M10 13.6v.1" /></svg>
);

const CHAT_ICON = (
  <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 4.5h13v8h-7l-3.5 3v-3H3.5z" /><path d="M7 8.5h6" /></svg>
);

const STOP_ICON = <svg className="bp-stop-ic" viewBox="0 0 12 12" aria-hidden="true"><rect x="2" y="2" width="8" height="8" rx="1" /></svg>;

/**
 * The right panel's "Tarayıcı" tab. The page itself is a native view that main lays over the
 * placeholder, so this component only measures the placeholder and tells main when the view may
 * be shown: never while the tab is hidden, something in the DOM overlaps it or the selected tab
 * has no page yet (the Suggested grid shows instead). It shows the tabs of the chat open in the
 * UI (`conversationId`); every op names that chat.
 */
export function BrowserPanel({ visible, conversationId, running, onStop, onNeedChat, full = false, onToggleFull, chatOpen = true, onToggleChat, unityVersion = null }: {
  visible: boolean;
  conversationId: number | null;
  /** The chat on screen has a turn in flight. */
  running: boolean;
  /** The chat's own Stop: ends the whole turn, not only the browser tools. */
  onStop: () => Promise<void>;
  /** Creates the chat for an `open` from a fresh, unsaved chat; null when it failed. */
  onNeedChat: () => Promise<number | null>;
  /** Full-screen mode is on (the page fills the window); the toggle shows only with a handler. */
  full?: boolean;
  onToggleFull?: () => void;
  /** Full screen only: the floating chat over the page is open; its toolbar toggle shows only with a handler. */
  chatOpen?: boolean;
  onToggleChat?: () => void;
  /** The open project's Unity, for the documentation on the start page. */
  unityVersion?: string | null;
}) {
  const { t, lang } = useLang();
  const { appearance } = useAppearance();
  const remote = isRemotePage();
  const state = useBrowserLive(conversationId);
  // The web remote only watches: the newest picture of this chat's agent tab (null: none yet or no agent tab).
  const [remoteFrame, setRemoteFrame] = useState<string | null>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const [covered, setCovered] = useState(false);
  // idle -> busy (calls in flight) -> sent (waiting for the turn to end) -> stopped (until the next turn).
  const [stop, setStop] = useState<'idle' | 'busy' | 'sent' | 'stopped'>('idle');
  const [stopFailed, setStopFailed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  // The omnibox: rows appear once the user types, over the remembered pages.
  const [typed, setTyped] = useState(false);
  const [row, setRow] = useState(-1);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const mac = isMacPlatform();
  const lastBounds = useRef('');
  const chatId = useRef(conversationId);
  chatId.current = conversationId;
  const stateRef = useRef(state);
  stateRef.current = state;
  const prevRunning = useRef(running);
  const runningNow = useRef(running);
  const stopGen = useRef(0);
  const opening = useRef(false);

  const measure = useCallback(() => {
    const el = hostRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const bounds = { x: Math.round(r.left), y: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) };
    const key = JSON.stringify(bounds);
    if (!remote && key !== lastBounds.current && chatId.current != null) {
      lastBounds.current = key;
      void invoke({ op: 'set-bounds', conversationId: chatId.current, bounds });
    }
    setCovered(coveredNow(el));
  }, [remote]);

  // Entering or leaving full screen, or opening or collapsing the floating chat, moves the page area: measure at once
  // and once the layout has settled.
  useEffect(() => {
    measure();
    const frame = requestAnimationFrame(() => measure());
    return () => cancelAnimationFrame(frame);
  }, [full, chatOpen, measure]);

  // A new chat has its own tab, so its bounds are sent again.
  useEffect(() => { lastBounds.current = ''; measure(); }, [conversationId, measure]);

  // AppearanceProvider sets zoom without exposing its promise. Repeat the same absolute
  // setting on a change so we can measure after acknowledgement even with a stable CSS box.
  const textSizeRef = useRef(appearance.textSize);
  useEffect(() => {
    if (textSizeRef.current === appearance.textSize) return;
    textSizeRef.current = appearance.textSize;
    if (remote) return;
    let active = true;
    lastBounds.current = '';
    const frame = requestAnimationFrame(() => measure());
    const resync = () => {
      if (!active) return;
      lastBounds.current = '';
      measure();
    };
    void Promise.resolve(ipcOf()?.invoke?.('app-zoom-set', ZOOM_FACTORS[appearance.textSize])).then(resync, resync);
    return () => { active = false; cancelAnimationFrame(frame); };
  }, [appearance.textSize, measure, remote]);

  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    measure();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => measure()) : null;
    ro?.observe(el);
    let frame = 0;
    const later = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => { frame = 0; measure(); });
    };
    const mo = new MutationObserver(later);
    mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style', 'hidden', 'open'] });
    window.addEventListener('resize', later);
    window.addEventListener('scroll', later, true);
    return () => {
      ro?.disconnect();
      mo.disconnect();
      if (frame) cancelAnimationFrame(frame);
      window.removeEventListener('resize', later);
      window.removeEventListener('scroll', later, true);
    };
  }, [measure]);

  const blank = state.active && (state.url === '' || state.url === 'about:blank');
  const open = visible && state.active && !blank && conversationId != null;
  const show = open && !covered;
  useEffect(() => {
    if (remote || conversationId == null) return;
    // `covered` is from the last measure: when the panel opens under something, the page must not flash up first.
    const free = show && !(hostRef.current && coveredNow(hostRef.current));
    if (show && !free) setCovered(true);
    // Under a cover the page keeps its place (`open`): it is not laid out anew for every menu that opens over it.
    void invoke({ op: 'visible', conversationId, visible: free, ...(open && !free ? { open: true } : {}) });
  }, [show, open, conversationId, remote]);
  // Leaving a chat (or the panel) hides that chat's view.
  useEffect(() => () => {
    if (!remote && conversationId != null) void invoke({ op: 'visible', conversationId, visible: false });
  }, [conversationId, remote]);
  // A new chat starts with no picture.
  useEffect(() => { setRemoteFrame(null); }, [conversationId]);
  // A picture belongs to the agent tab it was taken from: hiding the panel or closing the tab clears it, so an old
  // picture never shows over a new tab. A navigation inside the tab keeps it: the agent navigates constantly and a
  // cleared picture would blink to the waiting line on every page.
  useEffect(() => { if (!visible || !state.active) setRemoteFrame(null); }, [visible, state.active]);
  // Remote: the PC captures the agent tab only while this panel is on screen for a chat. A hidden panel (the
  // workspace keeps it mounted) asks for nothing; a replaced remote session re-asks, since the desktop stopped its loop.
  useEffect(() => {
    if (!remote || conversationId == null || !visible) return;
    const ipc = ipcOf();
    const off = ipc?.on?.(BROWSER_REMOTE_FRAME_CHANNEL, (raw: any) => {
      if (!raw || raw.conversationId !== conversationId) return;
      setRemoteFrame(typeof raw.frame === 'string' && raw.frame !== '' ? raw.frame : null);
    });
    const announce = () => { void invoke({ op: 'panel-visible', conversationId, visible: true }); };
    announce();
    const unwatch = watchRemoteStatus(status => { if (status === 'ready') announce(); });
    return () => {
      unwatch();
      if (typeof off === 'function') off();
      void invoke({ op: 'panel-visible', conversationId, visible: false });
    };
  }, [remote, conversationId, visible]);
  useEffect(() => { stopGen.current += 1; setStop('idle'); setStopFailed(false); setEditing(false); }, [state.active, conversationId]);
  // A new turn starts: whatever the last stop was doing, the button is armed again and results still in flight are dropped.
  useEffect(() => {
    if (running && !prevRunning.current) { stopGen.current += 1; setStop('idle'); setStopFailed(false); }
    prevRunning.current = running;
    runningNow.current = running;
  }, [running]);
  useEffect(() => {
    if (stop === 'sent' && !running) setStop('stopped');
  }, [stop, running]);

  // Only the newest request may fill the list: a slow older reply must not bring back a deleted site.
  const historySeq = useRef(0);
  const loadHistory = useCallback(() => {
    const mine = ++historySeq.current;
    void invoke({ op: 'history' }).then((r: any) => {
      if (mine === historySeq.current) setHistory(cleanHistory(r?.entries));
    });
  }, []);
  const emptyView = (!state.active && !state.unread) || blank;
  useEffect(() => { if (!remote && visible && emptyView) loadHistory(); }, [remote, visible, emptyView, loadHistory]);
  // Settings deleted history or a site: refresh what an already-mounted empty tab suggests.
  useEffect(() => {
    window.addEventListener('gm-browser-history-changed', loadHistory);
    return () => window.removeEventListener('gm-browser-history-changed', loadHistory);
  }, [loadHistory]);

  const rows = useMemo(() => (editing && typed ? suggest(draft, history) : []), [editing, typed, draft, history]);
  useEffect(() => { setRow(-1); }, [draft]);

  const send = (op: string, extra: Record<string, unknown> = {}) => {
    if (conversationId != null) void invoke({ op, conversationId, ...extra });
  };

  // The page stops at once (halt); the chat's Stop ends the turn itself.
  const doStop = async () => {
    if (stop !== 'idle' || !running || conversationId == null) return;
    const id = conversationId;
    const gen = stopGen.current;
    setStop('busy');
    setStopFailed(false);
    try {
      // A refused halt is not a failure: the chat's Stop halts the browser tools too.
      await Promise.all([invoke({ op: 'halt', conversationId: id }), onStop()]);
      if (stopGen.current !== gen) return;
      setStop(runningNow.current ? 'sent' : 'stopped');
    } catch {
      if (stopGen.current !== gen) return;
      setStopFailed(true);
      setStop('idle');
    }
  };

  // A new tab of the user's own; without an address it is a blank tab showing the Suggested grid.
  const openTab = async (target?: string) => {
    if (opening.current) return;
    opening.current = true;
    try {
      const id = conversationId ?? await onNeedChat();
      if (id) void invoke(target ? { op: 'open', conversationId: id, url: target } : { op: 'open', conversationId: id });
    } finally {
      opening.current = false;
    }
  };
  const openFromIdle = async (text: string) => {
    const target = addressToUrl(text);
    if (target) await openTab(target);
  };

  const pick = (url: string) => {
    send('navigate', { url });
    setEditing(false);
    setTyped(false);
    (document.activeElement as HTMLElement | null)?.blur?.();
  };

  const onShortcut = (e: React.KeyboardEvent) => {
    const shortcut = tabShortcutOf(e, mac);
    if (!shortcut || e.nativeEvent.isComposing) return;
    const { tabs, activeTabId } = state;
    let handled = true;
    if (shortcut.action === 'new') void openTab();
    else if (shortcut.action === 'reopen') send('reopen-tab');
    else if (shortcut.action === 'close' && tabs.length > 0 && activeTabId != null) send('close-tab', { tabId: activeTabId });
    else if (shortcut.action === 'select' && tabs.length > 0) {
      const target = shortcut.index === 9 ? tabs[tabs.length - 1] : tabs[shortcut.index - 1];
      if (target) send('select', { tabId: target.id });
    } else handled = false;
    if (handled) e.preventDefault();
  };

  const submit = (text: string) => {
    const target = addressToUrl(text);
    if (!target) return;
    send('navigate', { url: target });
  };

  const keyOf = (url: string) => (e: React.KeyboardEvent) => {
    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
    if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && rows.length > 0) {
      e.preventDefault();
      setRow(r => (e.key === 'ArrowDown' ? (r + 1) % rows.length : (r <= 0 ? rows.length : r) - 1));
      return;
    }
    if (e.key === 'Escape' && editing) { e.preventDefault(); setEditing(false); setTyped(false); (e.currentTarget as HTMLInputElement).blur(); return; }
    // IME Enter commits the composition first.
    if (e.key !== 'Enter') return;
    e.preventDefault();
    if (rows[row]) { pick(rows[row].url); return; }
    submit(url);
    setEditing(false);
    setTyped(false);
    (e.currentTarget as HTMLInputElement).blur();
  };

  const nav = (op: 'back' | 'forward' | 'reload', glyph: string) => (
    <button type="button" className="bp-nav" onClick={() => send(op)} disabled={!state.active}
      aria-label={t(`bp.${op}`)} title={t(`bp.${op}`)}>{glyph}</button>
  );

  const toggleAnnotate = useCallback(() => {
    const { active, activeTabId, annotating } = stateRef.current;
    const id = chatId.current;
    if (id != null && active && activeTabId != null) void invoke({ op: 'annotate', conversationId: id, tabId: activeTabId, on: !annotating });
  }, []);
  const askAboutPage = () => {
    const tab = state.tabs.find(one => one.id === state.activeTabId);
    if (conversationId != null && tab && /^https?:\/\//i.test(tab.url)) addPageChip(conversationId, { tabId: tab.id, url: tab.url, title: tab.title });
  };

  // Notes saved in the page arrive from main; the same chord in the page itself is claimed there.
  useEffect(() => {
    const off = ipcOf()?.on?.(BROWSER_NOTES_CHANNEL, addNotesFromEvent);
    return () => { if (typeof off === 'function') off(); };
  }, []);
  useEffect(() => {
    if (!visible || !state.active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || e.defaultPrevented || e.repeat || !isAnnotateShortcut(e, mac)) return;
      if (document.querySelector('[aria-modal="true"], [role="dialog"], [role="alertdialog"]')) return;
      e.preventDefault();
      toggleAnnotate();
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [visible, state.active, mac, toggleAnnotate]);

  // A notice is one line; a press shows all of it. It stood five lines tall over the page before.
  const [unfolded, setUnfolded] = useState(false);
  const agentShown = state.tabs.find(tab => tab.id === state.activeTabId)?.agent === true;
  const listId = 'bp-suggest';
  const markLabel = t('bp.markHint', { kisayol: shortcutLabel('Shift+E', mac) });
  const fullLabel = t(full ? 'bp.fullLeave' : 'bp.fullEnter', { kisayol: shortcutLabel('Shift+F', mac) });
  const fullToggle = onToggleFull && (
    <button type="button" className="bp-full" onClick={onToggleFull} aria-pressed={full}
      aria-label={fullLabel} title={fullLabel}>{full ? FULL_LEAVE_ICON : FULL_ICON}</button>
  );
  const chatLabel = t(chatOpen ? 'bf.chatHide' : 'bf.chatShow');
  const chatToggle = full && onToggleChat && (
    <button type="button" className="bp-tool bp-chat" onClick={onToggleChat} aria-pressed={chatOpen}
      aria-label={chatLabel} title={chatLabel}>
      {CHAT_ICON}<span className="bp-label">{t('bf.chat')}</span>
      {running && <span className="bp-chat-run" aria-hidden="true" />}
    </button>
  );
  // The chat and full-screen toggles end the toolbar, or sit at the top of the empty view.
  const endTools = <>{chatToggle}{fullToggle}</>;

  const notice = { className: 'bp-notice', role: 'status', tabIndex: 0, 'data-open': unfolded || undefined, onClick: () => setUnfolded(v => !v),
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setUnfolded(v => !v); } } } as const;

  return (
    <section className="bp-panel" data-state={state.active ? 'active' : 'idle'} data-blank={!remote && emptyView ? '' : undefined} data-full={full ? 'true' : undefined} aria-label={t('ws.tabBrowser')} onKeyDown={remote ? undefined : onShortcut}>
      <div className="bp-bars">
      {!remote && state.tabs.length > 0 && (
        <BrowserTabs tabs={state.tabs} activeId={state.activeTabId} mac={mac}
          onSelect={tabId => send('select', { tabId })} onClose={tabId => send('close-tab', { tabId })} onNew={() => void openTab()} />
      )}
      {state.active && (
        <header className="bp-head">
          {!remote && nav('back', '‹')}
          {!remote && nav('forward', '›')}
          {!remote && nav('reload', '↻')}
          <div className="bp-omni" data-agent={agentShown ? 'true' : 'false'}>
            <span className="bp-dot" data-loading={state.loading ? 'true' : 'false'} aria-hidden="true" />
            <input className="bp-address" type="text" readOnly={remote} value={editing ? draft : displayAddress(state.url)} placeholder={t('bp.addressHint')}
              role="combobox" aria-expanded={rows.length > 0} aria-controls={listId} aria-autocomplete="list"
              aria-activedescendant={rows[row] ? `${listId}-${row}` : undefined}
              aria-label={t('bp.address')} title={state.url} spellCheck={false}
              onFocus={remote ? undefined : e => { setDraft(state.url); setEditing(true); setTyped(false); loadHistory(); e.currentTarget.select(); }}
              onBlur={remote ? undefined : () => { setEditing(false); setTyped(false); }}
              onChange={remote ? undefined : e => { setDraft(e.target.value); setTyped(true); }}
              onKeyDown={remote ? undefined : keyOf(draft)} />
            {state.userControl && (remote || agentShown) && (
              <span className="bp-control-t" role="status" title={t('bp.userControl')}>{t('bp.userControlShort')}</span>
            )}
            {state.loading && <span className="bp-sr" role="status">{t('bp.loading')}</span>}
            {rows.length > 0 && <SuggestionList id={listId} items={rows} active={row} onPick={pick} />}
          </div>
          <span className="bp-tools">
          {!remote && <button type="button" className="bp-tool bp-mark" onClick={toggleAnnotate} aria-pressed={state.annotating}
            aria-label={markLabel} title={markLabel}>{MARK_ICON}<span className="bp-label">{t('bp.mark')}</span></button>}
          {!remote && <button type="button" className="bp-tool bp-ask" onClick={askAboutPage}
            aria-label={t('bp.askPage')} title={t('bp.askPageHint')}>{ASK_ICON}<span className="bp-label">{t('bp.askPage')}</span></button>}
          <button type="button" className="bp-stop" onClick={doStop} disabled={stop !== 'idle' || !running} title={t('bp.stopNote')}>
            {STOP_ICON}<span className="bp-label">{t(stop === 'busy' || stop === 'sent' ? 'bp.stopping' : stop === 'stopped' ? 'bp.stopped' : 'bp.stop')}</span>
          </button>
          {!remote && endTools}
          </span>
        </header>
      )}
      </div>
      {stopFailed && <p className="bp-stop-failed" role="alert">{t('bp.stopFailed')}</p>}
      {state.blockedOrigins && (
        <p {...notice}>
          {t('bp.blockedOrigins', { origins: stripBidi(state.blockedOrigins) })}
        </p>
      )}
      {!remote && state.promptUnavailable && (
        <p {...notice}>{t('bp.promptUnavailable')}</p>
      )}
      {!remote && state.pageMessage && (
        <div {...notice} className="bp-notice bp-page-message" title={state.pageMessage.kind}>
          {t('bp.pageMessage')} #{state.pageMessage.tabId} ({state.pageMessage.kind}) · {state.pageMessage.message}
        </div>
      )}
      {!remote && state.downloads.length > 0 && (
        // Inline layout: the panel's stylesheet is not part of this change.
        <div className="bp-downloads" data-testid="bp-downloads" role="status" aria-label={t('bp.dl.label')}
          style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 14px', alignItems: 'center', padding: '3px 10px', fontSize: 12 }}>
          {state.downloads.map(d => (
            <span key={d.id} className="bp-download" data-testid="bp-download" data-state={d.state}
              style={{ display: 'inline-flex', gap: 6, alignItems: 'center', minWidth: 0 }}>
              <span className="bp-download-name" style={{ maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                title={stripBidi(d.filename)}>{stripBidi(d.filename)}</span>
              <span className="bp-download-state" data-testid="bp-download-state">
                {d.state === 'progressing' && d.bytes ? `${Math.min(100, Math.floor((d.received * 100) / d.bytes))}%` : t(`bp.dl.${d.state}`)}
              </span>
              {d.state === 'completed' && (
                <button type="button" className="btn btn-ghost" data-testid="bp-download-show"
                  onClick={() => send('download_show', { id: d.id })}>{t('bp.dl.show')}</button>
              )}
            </span>
          ))}
        </div>
      )}
      <div className="bp-view" ref={hostRef} data-testid="bp-view">
        {remote && state.active && (remoteFrame
          ? <img className="bp-remote-frame" data-testid="bp-remote-frame" src={remoteFrame} alt={state.title || t('ws.tabBrowser')} draggable={false} />
          : <span className="bp-remote-waiting">{t('bp.remoteWaiting')}</span>)}
        {!state.active && !state.unread && remote && <div className="bp-idle"><p className="bp-idle-title">{t('bp.idle')}</p></div>}
        {!remote && !state.active && !state.unread && (fullToggle || chatToggle) && <div className="bp-idle-tools">{endTools}</div>}
        {!remote && emptyView && (
          <BrowserStart chat={conversationId} history={history} unityVersion={unityVersion} visible={visible} idle={!state.active}
            onOpen={text => { if (!state.active) void openFromIdle(text); else submit(text); }}
            onPick={url => (state.active ? send('navigate', { url }) : void openTab(url))} />
        )}
      </div>
      {remote && <p className="bp-remote-note">{t('bp.remoteViewOnly')}</p>}
    </section>
  );
}
