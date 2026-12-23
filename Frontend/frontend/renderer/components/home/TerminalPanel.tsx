import React, { useEffect, useRef, useState, useCallback } from 'react';
import { Terminal, type ITheme } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import axios from 'axios';
import { useLang, type TKey } from '../../lib/i18n';
import { useAutoScroll } from '../../hooks/home/useAutoScroll';
import { isLight, onThemeChange, readColorTokens, readToken } from '../../lib/themeTokens';
import { useAppearance } from '../../lib/appearance';
import { announceCopied } from '../../lib/copyOnSelect';
import { isWindowsPlatform } from '../../lib/platformKeys';

interface TerminalPanelProps {
  id: string;
  isOpen: boolean;
  /** Collapse the drawer to its strip (the PTY keeps running). */
  onClose: () => void;
  /** Open the drawer; the strip's tabs and toggle call this. Defaults to nothing for old callers. */
  onOpen?: () => void;
  workspacePath: string | null;
  problems?: any[];
  /** False until diagnostics have reported once: the strip says nothing rather than "0 errors". */
  problemsKnown?: boolean;
  onProblemClick?: (problem: any) => void;
  apiUrl?: string;
  sessionToken?: string;
  unityConnected?: boolean;
  /** Show this tab (the guide's `drawer:<tab>` step). A new object each time, so asking for the
   *  tab the user has since left still switches back to it. */
  tabRequest?: { tab: DrawerTab } | null;
  /** Changes when a piece of the agent's work is over: the closed strip then looks at Unity's console once. */
  pulse?: string | number;
  /** Reports the drawer's active tab, so the guide can put it back when a topic ends. */
  onTabChange?: (tab: DrawerTab) => void;
}

const ipc = typeof window !== 'undefined' ? (window as any).ipc : null;

/** Mockup line icons (maket index.html). */
const Ic = ({ children, className = 'ic' }: { children: React.ReactNode; className?: string }) => (
  <svg className={className} viewBox="0 0 20 20" aria-hidden="true">{children}</svg>
);

// ── xterm colours from the terminal tokens ───────────────────────────────────
const TERM_DEFAULTS = {
  '--term-bg': '#10141e', '--term-text': '#e1e3ea', '--term-dim': '#8c95ab', '--term-prompt': '#8ccfc2',
  '--term-warn': '#e9c98a', '--ed-kw': '#8fb3f0', '--ed-num': '#f2a585', '--ed-line': '#2b3248',
  '--diff-del-mark': '#f2937c', '--diff-add-mark': '#4fd8c8',
} as const;

/**
 * xterm draws on a canvas, so it cannot read CSS: the palette is built from the tokens and
 * rebuilt on a theme switch. The ANSI colours map to the editor's syntax inks, so `git status`
 * reds and greens stay readable on the paper themes' light terminal too; "black" and "white"
 * swap on a light ground, or white text would vanish on it.
 */
export const xtermThemeFromTokens = (tk: Record<keyof typeof TERM_DEFAULTS, string>): ITheme => {
  const light = isLight(tk['--term-bg']);
  return {
    background: tk['--term-bg'],
    foreground: tk['--term-text'],
    cursor: tk['--term-text'],
    cursorAccent: tk['--term-bg'],
    selectionBackground: `${tk['--ed-kw']}55`,
    black: light ? tk['--term-text'] : tk['--ed-line'],
    brightBlack: tk['--term-dim'],
    red: tk['--diff-del-mark'],
    brightRed: tk['--diff-del-mark'],
    green: tk['--term-prompt'],
    brightGreen: tk['--diff-add-mark'],
    yellow: tk['--term-warn'],
    brightYellow: tk['--term-warn'],
    blue: tk['--ed-kw'],
    brightBlue: tk['--ed-kw'],
    magenta: tk['--ed-num'],
    brightMagenta: tk['--ed-num'],
    cyan: tk['--term-prompt'],
    brightCyan: tk['--term-prompt'],
    white: light ? tk['--term-dim'] : tk['--term-text'],
    brightWhite: tk['--term-text'],
  };
};
const currentXtermTheme = () => xtermThemeFromTokens(readColorTokens(TERM_DEFAULTS));

const levelOf = (entry: any): 'error' | 'warning' | 'log' => {
  const t = String(entry?.type || entry?.logType || '').toLowerCase();
  if (t.includes('error') || t.includes('exception')) return 'error';
  if (t.includes('warn')) return 'warning';
  return 'log';
};

/** `Assets/Scripts/Room.cs:88` or `Room.cs(88,12)`: where a line of the console points. */
export function placeIn(text: string): { file: string; line: number } | null {
  const m = /((?:Assets|Packages)[\\/][^:*?"<>|\n]*?\.cs)(?::(\d+)|\((\d+)(?:,\d+)?\))/.exec(text);
  return m ? { file: m[1], line: Number(m[2] ?? m[3]) } : null;
}
const textOf = (entry: any) => String(entry?.message || entry?.text || JSON.stringify(entry)).trimEnd();

/** Errors after the entry somebody saw last; all of them when that one is not in the list any more. */
export function newErrors(entries: any[], seen: string | null): any[] {
  const from = seen === null ? -1 : entries.map(e => textOf(e)).lastIndexOf(seen);
  return entries.slice(from + 1).filter(e => levelOf(e) === 'error');
}

// ── Konsol: the Unity console stream ─────────────────────────────────────────
const FILTER_KEY: Record<'all' | 'log' | 'warning' | 'error', TKey> = {
  all: 'terminal.filterAll', log: 'terminal.filterLog', warning: 'terminal.filterWarning', error: 'terminal.filterError',
};

const ConsolePane: React.FC<{ apiUrl?: string; sessionToken?: string; unityConnected?: boolean; onSeen?: (entries: any[]) => void; onPlace?: (place: { file: string; line: number }) => void }> = ({ apiUrl, sessionToken, unityConnected, onSeen, onPlace }) => {
  const { t: ceviri } = useLang();
  const [entries, setEntries] = useState<any[]>([]);
  const [filter, setFilter] = useState<'all' | 'log' | 'warning' | 'error'>('all');
  const autoScroll = useAutoScroll();
  const seen = useRef(onSeen);
  seen.current = onSeen;

  useEffect(() => {
    if (!apiUrl || !sessionToken || !unityConnected) return;
    const fetch = async () => {
      try {
        const res = await axios.get(`${apiUrl}/mcp/unity/console`, {
          headers: { 'X-Session-Token': sessionToken }
        });
        if (res.data.connected && Array.isArray(res.data.logs)) {
          const rows = res.data.logs.slice(-200);
          setEntries(rows);
          seen.current?.(rows);
        }
      } catch { /* Unity bağlı değil */ }
    };
    fetch();
    const interval = setInterval(fetch, 3000);
    return () => clearInterval(interval);
  }, [apiUrl, sessionToken, unityConnected]);

  // The scroll moved out of the poll callback: it fired on every 3 s poll whether
  // or not anything new arrived, and unconditionally — reading an older error in
  // this tab was impossible, the view jumped back down three seconds later.
  useEffect(() => {
    autoScroll.followIfPinned();
  }, [entries, autoScroll.followIfPinned]);

  if (!unityConnected) {
    return <p className="prob-note">{ceviri('terminal.unityNoConnectionHint')}</p>;
  }
  const filtered = filter === 'all' ? entries : entries.filter(e => levelOf(e) === filter);
  return (
    <>
      <div className="con-filters">
        {(['all', 'log', 'warning', 'error'] as const).map(f => (
          <button key={f} type="button" className="con-filter" aria-pressed={filter === f} onClick={() => setFilter(f)}>
            {ceviri(FILTER_KEY[f])}
          </button>
        ))}
        <span className="con-count">{ceviri('terminal.entries', { sayi: filtered.length })}</span>
      </div>
      <div className="con-list" onScroll={autoScroll.onScroll} style={{ overflow: 'auto', flex: 1, minHeight: 0 }}>
        {filtered.length === 0 ? (
          <p className="prob-note">{ceviri('terminal.unityConsoleEmpty')}</p>
        ) : filtered.map((entry, i) => {
          // Unity puts the stack under the message: the first line is what happened, the rest where it came from.
          const text = textOf(entry);
          const cut = text.indexOf('\n');
          const place = placeIn(text);
          return (
            <div key={i} className="con-row" data-level={levelOf(entry)}>
              <span>
                <span className="con-say">{cut < 0 ? text : text.slice(0, cut)}</span>
                {cut >= 0 && <span className="con-trail">{text.slice(cut + 1)}</span>}
                {place && onPlace && <button type="button" className="con-place" onClick={() => onPlace(place)}>{place.file.split(/[\\/]/).pop()}:{place.line}</button>}
              </span>
            </div>
          );
        })}
        <div ref={autoScroll.endRef} />
      </div>
    </>
  );
};

interface TerminalSession {
  id: string;
  name: string;
  cwd: string | null;
}

export type DrawerTab = 'terminal' | 'konsol' | 'sorunlar' | 'baglantilar';

const ConnectionsPane: React.FC<{ apiUrl?: string }> = ({ apiUrl }) => {
  const { t } = useLang();
  const [backendOk, setBackendOk] = useState<boolean | null>(null);
  const [mcpOk, setMcpOk] = useState<boolean | null>(null);
  const alive = useRef(false);
  const check = useCallback(async () => {
    if (!alive.current) return;
    try {
      await axios.get(`${apiUrl}/health`);
      if (!alive.current) return;
      setBackendOk(true);
    } catch { if (!alive.current) return; setBackendOk(false); }
    if (!alive.current) return;
    try {
      // Asked of the backend, not of the port: in a paired browser localhost is not the desktop.
      const res = await axios.get(`${apiUrl}/mcp/unity/status`);
      if (!alive.current) return;
      setMcpOk(res.data?.status === 'running' || res.data?.status === 'connected');
    } catch { if (alive.current) setMcpOk(false); }
  }, [apiUrl]);
  // The historical PortsTab checks on mount and on refresh, without an interval.
  useEffect(() => {
    alive.current = true;
    void check();
    return () => { alive.current = false; };
  }, [check]);
  const ports = [
    { name: 'Backend API', port: apiUrl ? new URL(apiUrl).port || '8000' : '8000', ok: backendOk, desc: 'FastAPI · Gamachine' },
    { name: 'Unity MCP', port: '8080', ok: mcpOk, desc: t('terminal.unityMcpDesc') },
  ];
  return <>
    <div className="con-filters">
      <span>{t('terminal.activePorts')}</span>
      <button type="button" className="con-filter" onClick={check}>{t('report.refresh')}</button>
    </div>
    {ports.map(port => <div className="connection-row" key={port.name} data-online={port.ok === null ? 'unknown' : String(port.ok)}>
      <span className="connection-dot" aria-hidden="true" />
      <span className="prob-text"><b>{port.name} <span className="tm">:{port.port}</span></b><span className="prob-at">{port.desc}</span></span>
      <span className="connection-status">{port.ok === null ? '…' : t(port.ok ? 'terminal.online' : 'terminal.offline')}</span>
    </div>)}
  </>;
};
const DEFAULT_HEIGHT = 228;
/** The shell main starts (terminalShell); on Windows every chip said "zsh" over a PowerShell. */
const shellName = () => (isWindowsPlatform() ? 'PowerShell' : 'zsh');

/**
 * The terminal drawer at the foot of the workspace (mockup `.term`, KARAKTER 13B): Terminal /
 * Konsol / Sorunlar. Closed it is a 34 px strip with the tabs and a one-line status; open it is
 * 228 px (resizable, or filling the panel).
 *
 * PTY lifecycle: a shell is spawned the first time the drawer opens and lives as long as the
 * panel. Collapsing the drawer, switching tabs or changing the panel width only hides or resizes
 * its host; xterm is never re-opened. (The old floating panel returned null when closed, which
 * detached xterm from the page: reopening showed an empty box over a shell still running.)
 */
export const TerminalPanel: React.FC<TerminalPanelProps> = ({
  id, isOpen, onClose, onOpen, workspacePath, problems = [], problemsKnown = false, onProblemClick,
  apiUrl, sessionToken, unityConnected, tabRequest, onTabChange, pulse
}) => {
  const { t: ceviri } = useLang();
  const { appearance } = useAppearance();
  const copyOnSelect = useRef(appearance.copyOnSelect);
  copyOnSelect.current = appearance.copyOnSelect;
  const [tab, setTab] = useState<DrawerTab>('terminal');
  useEffect(() => { if (tabRequest) setTab(tabRequest.tab); }, [tabRequest]);
  // guide audit, 2 Oct 2026: the page snapshots this before a tour step moves the drawer.
  useEffect(() => { onTabChange?.(tab); }, [tab]); // eslint-disable-line react-hooks/exhaustive-deps
  const [isMaximized, setIsMaximized] = useState(false);
  const [terminalHeight, setTerminalHeight] = useState(DEFAULT_HEIGHT);
  const [isResizing, setIsResizing] = useState(false);
  // #5 katla: the body folds open once per opening.
  const [opening, setOpening] = useState(false);

  // What the closed strip has to say. The console is asked once when Unity connects and once after each piece of
  // work, never on a clock; the terminal says so itself when something is written while nobody looks.
  const lookingAt = isOpen ? tab : null;
  const looking = useRef(lookingAt);
  looking.current = lookingAt;
  const seenEntry = useRef<string | null>(null);
  const [fresh, setFresh] = useState<any[]>([]);
  const onSeen = useCallback((rows: any[]) => { seenEntry.current = rows.length ? textOf(rows[rows.length - 1]) : null; setFresh(was => (was.length ? [] : was)); }, []);
  const first = useRef(true);
  useEffect(() => {
    if (!apiUrl || !sessionToken || !unityConnected || looking.current === 'konsol') return;
    let alive = true;
    axios.get(`${apiUrl}/mcp/unity/console`, { headers: { 'X-Session-Token': sessionToken } }).then(res => {
      if (!alive || !res?.data?.connected || !Array.isArray(res.data.logs)) return;
      const rows = res.data.logs.slice(-200);
      // What stood there before the window opened is not news.
      if (first.current) { first.current = false; onSeen(rows); return; }
      if (looking.current !== 'konsol') setFresh(newErrors(rows, seenEntry.current));
    }).catch(() => {});
    return () => { alive = false; };
  }, [pulse, apiUrl, sessionToken, unityConnected, onSeen]);
  const [written, setWritten] = useState<'now' | 'since' | null>(null);
  const quiet = useRef<ReturnType<typeof setTimeout>>();
  // A shell greets with its prompt when the drawer first opens, on whichever tab: no news before it was ever looked at.
  const met = useRef(false);
  if (lookingAt === 'terminal') met.current = true;
  const onOutput = useCallback(() => {
    if (looking.current === 'terminal' || !met.current) return;
    setWritten('now');
    clearTimeout(quiet.current);
    quiet.current = setTimeout(() => setWritten(w => (w ? 'since' : w)), 1200);
  }, []);
  useEffect(() => () => clearTimeout(quiet.current), []);
  useEffect(() => { if (lookingAt === 'terminal') setWritten(null); }, [lookingAt]);

  // Multi-session Terminal State
  const [sessions, setSessions] = useState<TerminalSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string>('');

  const terminalRefs = useRef<{ [id: string]: HTMLDivElement | null }>({});
  const terminalInstancesRef = useRef<{ [id: string]: Terminal }>({});
  const fitAddonsRef = useRef<{ [id: string]: FitAddon }>({});
  const [initializedIds, setInitializedIds] = useState<Set<string>>(new Set());

  const open = () => { onOpen?.(); };
  const pickTab = (next: DrawerTab) => { setTab(next); if (!isOpen) open(); };

  useEffect(() => {
    if (!isOpen) return;
    setOpening(true);
    const id = setTimeout(() => setOpening(false), 260);
    return () => clearTimeout(id);
  }, [isOpen]);

  // Drag the open drawer's top edge. The drawer sits on the window's bottom edge, so its height is
  // the distance from the pointer to the bottom.
  useEffect(() => {
    if (!isResizing) return;
    const move = (e: MouseEvent) => {
      const h = window.innerHeight - e.clientY - 34;
      if (h > 120 && h < window.innerHeight * 0.8) setTerminalHeight(h);
    };
    const up = () => setIsResizing(false);
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
  }, [isResizing]);

  // Default session initialization
  useEffect(() => {
    if (isOpen && sessions.length === 0) {
      const initialId = id || `term-${Date.now()}`;
      setSessions([
        { id: initialId, name: shellName(), cwd: workspacePath }
      ]);
      setActiveSessionId(initialId);
    }
  }, [isOpen, workspacePath, sessions.length, id]);

  // Dynamic initialization for each session
  useEffect(() => {
    if (!isOpen || !ipc) return;

    sessions.forEach(session => {
      const { id: sId, cwd } = session;
      if (initializedIds.has(sId) || !terminalRefs.current[sId]) return;

      // Mark as initialized
      setInitializedIds(prev => {
        const next = new Set(prev);
        next.add(sId);
        return next;
      });

      const term = new Terminal({
        cursorBlink: true,
        fontSize: 13,
        fontFamily: readToken('--font-mono') || 'Menlo, Monaco, "Courier New", monospace',
        theme: currentXtermTheme(),
        allowProposedApi: true,
        scrollback: 5000,
      });

      const fitAddon = new FitAddon();
      term.loadAddon(fitAddon);
      const terminalElement = terminalRefs.current[sId]!;
      term.open(terminalElement);

      let selectionPressed = false;
      let selectionChanged = false;
      const onSelectionMouseDown = () => {
        selectionPressed = true;
        selectionChanged = false;
      };
      const selectionSubscription = term.onSelectionChange(() => {
        if (selectionPressed) selectionChanged = true;
      });
      // Copy only when this press changed the selection so activation clicks cannot re-copy stale text.
      const onSelectionMouseUp = (event: MouseEvent) => {
        const shouldCopy = selectionPressed && selectionChanged;
        selectionPressed = false;
        if (!shouldCopy || !copyOnSelect.current || !term.hasSelection()) return;
        const text = term.getSelection();
        if (!text.trim()) return;
        const { clientX: x, clientY: y } = event;
        try {
          void Promise.resolve(navigator.clipboard.writeText(text)).then(() => announceCopied(x, y)).catch(() => {});
        } catch {}
      };
      terminalElement.addEventListener('mousedown', onSelectionMouseDown, true);
      terminalElement.addEventListener('mouseup', onSelectionMouseUp);

      terminalInstancesRef.current[sId] = term;
      fitAddonsRef.current[sId] = fitAddon;

      // Spawn PTY process via Electron background helper
      ipc.invoke('terminal-spawn', { id: sId, cwd }).then((res: any) => {
        if (res.success) {
          ipc.invoke('terminal-write', { id: sId, data: '\r' });
        }
      });

      // IPC listeners
      const unsubscribeData = ipc.on(`terminal-data-${sId}`, (data: string) => {
        term.write(data);
        onOutput();
      });

      term.onData((data) => {
        ipc.invoke('terminal-write', { id: sId, data });
      });

      const unsubscribeExit = ipc.on(`terminal-exit-${sId}`, () => {
        term.write(`\r\n${ceviri('terminal.processTerminated')}\r\n`);
      });

      const handleResize = () => {
        try {
          // A hidden host (drawer collapsed, another tab) measures 0: fitting then would shrink
          // the shell to one column and reflow its scrollback.
          const host = terminalRefs.current[sId];
          if (!host?.offsetWidth || !host.offsetHeight) return;
          fitAddon.fit();
          ipc.invoke('terminal-resize', { id: sId, cols: term.cols, rows: term.rows });
        } catch {}
      };

      // The panel changes width (dar / yarim / odak) and the drawer height without any window
      // resize, so the host is observed too.
      const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(handleResize) : null;
      observer?.observe(terminalRefs.current[sId]!);

      // Store cleanup routines
      (term as any)._cleanups = [
        unsubscribeData,
        unsubscribeExit,
        () => {
          observer?.disconnect();
          window.removeEventListener('resize', handleResize);
          terminalElement.removeEventListener('mousedown', onSelectionMouseDown, true);
          terminalElement.removeEventListener('mouseup', onSelectionMouseUp);
          selectionSubscription.dispose();
          term.dispose();
        }
      ];

      window.addEventListener('resize', handleResize);

      setTimeout(() => {
        try {
          handleResize();
          if (sId === activeSessionId) term.focus();
        } catch {}
      }, 150);
    });
  }, [sessions, initializedIds, isOpen, activeSessionId]);

  // xterm cannot read CSS: recolour every shell when the appearance changes.
  useEffect(() => onThemeChange(() => {
    const theme = currentXtermTheme();
    const fontFamily = readToken('--font-mono') || 'Menlo, Monaco, "Courier New", monospace';
    Object.entries(terminalInstancesRef.current).forEach(([id, term]) => {
      try {
        term.options.theme = theme;
        term.options.fontFamily = fontFamily;
        const host = terminalRefs.current[id];
        if (host?.offsetWidth && host.offsetHeight) fitAddonsRef.current[id]?.fit();
      } catch {}
    });
  }), []);

  // Cleanup removed sessions
  useEffect(() => {
    const sessionIds = new Set(sessions.map(s => s.id));
    initializedIds.forEach(sId => {
      if (!sessionIds.has(sId)) {
        const term = terminalInstancesRef.current[sId];
        if (term) {
          if ((term as any)._cleanups) {
            (term as any)._cleanups.forEach((c: any) => c());
          }
          delete terminalInstancesRef.current[sId];
        }
        delete fitAddonsRef.current[sId];
        delete terminalRefs.current[sId];
        setInitializedIds(prev => {
          const next = new Set(prev);
          next.delete(sId);
          return next;
        });
      }
    });
  }, [sessions, initializedIds]);

  // Terminal > Clear Terminal in the app menu clears the active shell's screen only (nothing goes to the PTY).
  // The active id is read through a ref so the subscription is not re-created on every tab switch.
  const activeSessionIdRef = useRef('');
  activeSessionIdRef.current = activeSessionId;
  useEffect(() => {
    if (!ipc) return;
    const off = ipc.on('menu-clear-terminal', () => {
      terminalInstancesRef.current[activeSessionIdRef.current]?.clear();
    });
    return () => { if (typeof off === 'function') off(); };
  }, []);

  // Clean up all on unmount
  useEffect(() => {
    return () => {
      Object.keys(terminalInstancesRef.current).forEach(sId => {
        const term = terminalInstancesRef.current[sId];
        if (term) {
          if ((term as any)._cleanups) {
            (term as any)._cleanups.forEach((c: any) => c());
          }
        }
      });
      terminalInstancesRef.current = {};
      fitAddonsRef.current = {};
      terminalRefs.current = {};
    };
  }, []);

  // Back on the Terminal tab (or the drawer opened): fit and focus the shell on screen.
  useEffect(() => {
    if (!isOpen || tab !== 'terminal' || !activeSessionId) return;
    const timer = setTimeout(() => {
      try {
        const host = terminalRefs.current[activeSessionId];
        if (host?.offsetWidth && host.offsetHeight) fitAddonsRef.current[activeSessionId]?.fit();
        terminalInstancesRef.current[activeSessionId]?.focus();
      } catch {}
    }, 100);
    return () => clearTimeout(timer);
  }, [isOpen, tab, activeSessionId, terminalHeight, isMaximized]);

  const addSession = () => {
    const newId = `term-${Date.now()}`;
    const newSession = {
      id: newId,
      name: `${shellName()} (${sessions.length + 1})`,
      cwd: workspacePath,
    };
    setSessions(prev => [...prev, newSession]);
    setActiveSessionId(newId);
    setTab('terminal');
  };

  const nextSession = () => {
    if (sessions.length <= 1) return;
    const currentIndex = sessions.findIndex(s => s.id === activeSessionId);
    const nextIndex = (currentIndex + 1) % sessions.length;
    const nextId = sessions[nextIndex].id;
    setActiveSessionId(nextId);
    setTab('terminal');
  };

  const removeSession = (sessionIdToRemove?: string) => {
    const targetId = sessionIdToRemove || activeSessionId;
    if (!targetId) return;

    // Send exit command to the terminal process
    ipc?.invoke('terminal-write', { id: targetId, data: 'exit\r' });

    setSessions(prev => {
      if (prev.length <= 1) {
        // Clear instead of removing if it's the last active session
        const term = terminalInstancesRef.current[targetId];
        term?.clear();
        return prev;
      }

      const filtered = prev.filter(s => s.id !== targetId);

      if (targetId === activeSessionId) {
        const deletedIndex = prev.findIndex(s => s.id === targetId);
        const newActiveIndex = deletedIndex === prev.length - 1 ? deletedIndex - 1 : deletedIndex;
        setTimeout(() => {
          setActiveSessionId(filtered[newActiveIndex].id);
        }, 0);
      }

      return filtered;
    });
  };

  const errors = problems.filter(p => String(p.severity).toLowerCase() === 'error').length;
  const warnings = problems.length - errors;
  const counts = `${ceviri(errors === 1 ? 'terminal.errorOne' : 'terminal.errors', { sayi: errors })} · ${ceviri(warnings === 1 ? 'terminal.warningOne' : 'terminal.warnings', { sayi: warnings })}`;
  const tabs: { id: DrawerTab; label: TKey }[] = [
    { id: 'terminal', label: 'terminal.tabTerminal' },
    { id: 'konsol', label: 'terminal.tabConsole' },
    { id: 'sorunlar', label: 'terminal.tabProblems' },
    { id: 'baglantilar', label: 'terminal.tabConnections' },
  ];

  return (
    <div
      className={`term${opening ? ' is-opening' : ''}${isMaximized && isOpen ? ' is-max' : ''}`}
      data-open={isOpen ? 'true' : 'false'}
      data-term={tab}
      data-testid="terminal-drawer"
      data-guide="drawer"
      style={{ '--term-h': `${terminalHeight}px` } as React.CSSProperties}
    >
      {isOpen && !isMaximized && (
        <div
          className="term-resize"
          role="separator"
          aria-orientation="horizontal"
          aria-label={ceviri('terminal.resize')}
          onMouseDown={(e) => { e.preventDefault(); setIsResizing(true); }}
        />
      )}
      <div className="term-bar">
        <div className="term-tabs" role="tablist" aria-label={ceviri('terminal.drawer')}>
          {tabs.map(({ id: tid, label }) => (
            <button
              key={tid}
              type="button"
              role="tab"
              className="term-tab"
              data-term={tid}
              aria-selected={tab === tid}
              onClick={() => pickTab(tid)}
            >
              {tid === 'terminal' && <Ic className="ic ic-sm"><path d="M4 6l4 4-4 4M10 14.5h6" /></Ic>}
              {ceviri(label)}
              {tid === 'sorunlar' && problems.length > 0 && <span className="term-n num" data-bad={errors > 0 || undefined}>{problems.length}</span>}
              {tid === 'konsol' && fresh.length > 0 && <span className="term-n num" data-bad="" aria-label={ceviri(fresh.length === 1 ? 'terminal.errorOne' : 'terminal.errors', { sayi: fresh.length })}>{fresh.length}</span>}
              {tid === 'terminal' && written && <span className={`status ${written === 'now' ? 'status-running' : 'status-ok'}`} role="img" aria-label={ceviri(written === 'now' ? 'terminal.writing' : 'terminal.wrote')} title={ceviri(written === 'now' ? 'terminal.writing' : 'terminal.wrote')} />}
            </button>
          ))}
        </div>
        {/* Silent while there is nothing: then only the counts beside the names speak. */}
        {!isOpen && fresh.length > 0 ? (
          <button type="button" className="term-last term-say" title={textOf(fresh[fresh.length - 1])} onClick={() => pickTab('konsol')}>{textOf(fresh[fresh.length - 1]).split('\n')[0]}</button>
        ) : problemsKnown && (
          <span className="term-last" data-calm={problems.length === 0 || undefined}>
            <span className="tl-full">{ceviri('terminal.statusFull', { durum: counts })}</span>
            <span className="tl-short">{counts}</span>
          </span>
        )}
        <span className="term-acts" style={!problemsKnown ? { marginLeft: 'auto' } : undefined}>
          {tab === 'terminal' && (
            <>
              <button type="button" className="icon-btn" onClick={addSession} aria-label={ceviri('terminal.newSession')} title={ceviri('terminal.newSession')}>
                <Ic><path d="M10 4v12M4 10h12" /></Ic>
              </button>
              {sessions.length > 1 && (
                <button type="button" className="icon-btn" onClick={nextSession} aria-label={ceviri('terminal.nextSession')} title={ceviri('terminal.nextSession')}>
                  <Ic><path d="M8 6l4 4-4 4" /></Ic>
                </button>
              )}
              <button type="button" className="icon-btn" onClick={() => removeSession()} aria-label={ceviri('terminal.killSession')} title={ceviri('terminal.killSession')}>
                <Ic><path d="M4.5 6h11M8 6V4.5h4V6M6 6l.7 10h6.6L14 6" /></Ic>
              </button>
            </>
          )}
          <button type="button" className="icon-btn" onClick={() => setIsMaximized(v => !v)}
            aria-pressed={isMaximized} aria-label={ceviri(isMaximized ? 'terminal.restore' : 'terminal.maximize')} title={ceviri(isMaximized ? 'terminal.restore' : 'terminal.maximize')}>
            <Ic>{isMaximized ? <path d="M6 9l4-4 4 4M6 15l4-4 4 4" /> : <path d="M6 11l4 4 4-4M6 5l4 4 4-4" />}</Ic>
          </button>
        </span>
        <button
          type="button"
          className="icon-btn term-toggle"
          style={!isOpen && !problemsKnown ? { marginLeft: 'auto' } : undefined}
          aria-expanded={isOpen}
          aria-controls={`${id}-body`}
          aria-label={ceviri(isOpen ? 'terminal.close' : 'terminal.open')}
          title={ceviri(isOpen ? 'terminal.close' : 'terminal.open')}
          onClick={() => (isOpen ? onClose() : open())}
        >
          <Ic className="ic ic-sm"><path d="M6 12l4-4 4 4" /></Ic>
        </button>
      </div>

      <div className="term-body" id={`${id}-body`}>
        <div className="term-in">
          {/* Terminal: one host per shell, mounted from the first opening on and only hidden after. */}
          <div className="term-pane" data-term="terminal">
            {sessions.length > 1 && (
              <div className="term-sessions" role="tablist" aria-label={ceviri('terminal.sessions')}>
                {sessions.map(s => (
                  <span key={s.id} className="term-sess-wrap" role="presentation" data-active={activeSessionId === s.id || undefined}>
                    <button type="button" role="tab" className="term-sess" aria-selected={activeSessionId === s.id}
                      onClick={() => { setActiveSessionId(s.id); setTab('terminal'); }}>
                      {s.name}
                    </button>
                    {/* a sibling, not a child: a button cannot hold another button */}
                    <button type="button" className="term-sess-x" aria-label={ceviri('terminal.closeSession', { ad: s.name })}
                      title={ceviri('terminal.closeSession', { ad: s.name })} onClick={() => removeSession(s.id)}>
                      <Ic className="ic"><path d="M6 6l8 8M14 6l-8 8" /></Ic>
                    </button>
                  </span>
                ))}
              </div>
            )}
            {sessions.map(session => (
              <div
                key={session.id}
                className="term-host"
                style={{ display: activeSessionId === session.id ? 'block' : 'none' }}
                onClick={() => terminalInstancesRef.current[session.id]?.focus()}
                ref={(el) => { terminalRefs.current[session.id] = el; }}
              />
            ))}
          </div>

          <div className="term-pane" data-term="konsol">
            {/* Polls only while it is on screen, as the old Debug Console tab did. */}
            {isOpen && tab === 'konsol' && (
              <ConsolePane apiUrl={apiUrl} sessionToken={sessionToken} unityConnected={unityConnected} onSeen={onSeen} onPlace={onProblemClick} />
            )}
          </div>

          <div className="term-pane" data-term="baglantilar">
            {isOpen && tab === 'baglantilar' && <ConnectionsPane apiUrl={apiUrl} />}
          </div>

          <div className="term-pane" data-term="sorunlar">
            {problems.length === 0 ? (
              <p className="prob-note">{ceviri(problemsKnown ? 'terminal.noProblems' : 'terminal.problemsUnknown')}</p>
            ) : problems.map((prob, i) => (
              <button key={i} type="button" className="prob" data-severity={String(prob.severity).toLowerCase() === 'error' ? 'error' : 'warning'} onClick={() => onProblemClick?.(prob)}>
                <Ic><path d="M10 3l7.5 13h-15z" /><path d="M10 8v3.6M10 13.6v.2" /></Ic>
                <span className="prob-text">
                  <b>{prob.message}</b>
                  <span className="prob-at">
                    {prob.file && <><span className="prob-file">{String(prob.file).split(/[\\/]/).pop()}</span> · </>}
                    {ceviri('terminal.line', { satir: prob.line, sutun: prob.column })}
                  </span>
                </span>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};
