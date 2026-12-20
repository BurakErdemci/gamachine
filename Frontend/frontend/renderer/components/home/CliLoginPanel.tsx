import React, { useEffect, useId, useRef, useState } from 'react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';

import { useLang } from '../../lib/i18n';
import { onThemeChange, readColorTokens, readToken } from '../../lib/themeTokens';
import { CLI_GROUPS } from './providerGroups';

interface Props {
  family: string;
  refreshLogin: (family: string) => Promise<boolean | null>;
  openExternalLogin: (family: string) => Promise<boolean>;
  onClose: () => void;
}

type Phase = 'running' | 'checking' | 'success' | 'finished' | 'signedOut' | 'unconfirmed' | 'startFailed' | 'cancelled';

const TERMINAL_COLORS = {
  '--term-bg': '#10141e', '--term-text': '#e1e3ea', '--term-prompt': '#8ccfc2',
};

function terminalTheme() {
  const colors = readColorTokens(TERMINAL_COLORS);
  return { background: colors['--term-bg'], foreground: colors['--term-text'], cursor: colors['--term-prompt'] };
}

export function CliLoginPanel({ family, refreshLogin, openExternalLogin, onClose }: Props) {
  const { t } = useLang();
  const titleId = useId();
  const hintId = useId();
  const hostRef = useRef<HTMLDivElement>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const mounted = useRef(false);
  const onCloseRef = useRef(onClose);
  const refreshRef = useRef(refreshLogin);
  onCloseRef.current = onClose;
  refreshRef.current = refreshLogin;

  const [phase, setPhase] = useState<Phase>('running');
  const [attempt, setAttempt] = useState(0);
  const [externalPending, setExternalPending] = useState(false);
  const cancelled = phase === 'cancelled';
  const canRetry = cancelled || phase === 'signedOut' || phase === 'unconfirmed' || phase === 'startFailed';

  useEffect(() => {
    mounted.current = true;
    const previousFocus = document.activeElement;
    // The focused Cancel button can disappear as the PTY exits.
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      onCloseRef.current();
    };
    window.addEventListener('keydown', handleEscape, true);
    return () => {
      window.removeEventListener('keydown', handleEscape, true);
      mounted.current = false;
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected) previousFocus.focus();
    };
  }, []);

  useEffect(() => {
    if (phase === 'cancelled') retryRef.current?.focus();
    else if (phase !== 'running') closeRef.current?.focus();
  }, [phase]);

  useEffect(() => {
    const ipc = window.ipc;
    const host = hostRef.current;
    if (cancelled || !host) return;
    if (!ipc?.invoke || !ipc?.on) {
      setPhase('startFailed');
      return;
    }

    const randomBytes = window.crypto.getRandomValues(new Uint8Array(16));
    const id = 'cli-login.' + Array.from(randomBytes, byte => byte.toString(16).padStart(2, '0')).join('');
    const font = () => readToken('--font-mono') || 'Menlo, Monaco, "Courier New", monospace';
    const term = new Terminal({ cursorBlink: true, fontSize: 13, fontFamily: font(), theme: terminalTheme(), scrollback: 1000 });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    if (host.offsetWidth && host.offsetHeight) fit.fit();
    term.focus();

    let active = true;
    let running = true;
    let closeTimer: ReturnType<typeof setTimeout> | undefined;
    const offData = ipc.on(`terminal-data-${id}`, data => {
      if (active && typeof data === 'string') term.write(data);
    });
    const offExit = ipc.on(`terminal-exit-${id}`, async (result: { exitCode?: number } | undefined) => {
      if (!active || !running) return;
      running = false;
      term.options.disableStdin = true;
      setPhase('checking');

      const loggedIn = await refreshRef.current(family).catch(() => null);
      if (!active) return;
      if (loggedIn === true || (loggedIn === null && result?.exitCode === 0)) {
        setPhase(loggedIn === true ? 'success' : 'finished');
        closeTimer = setTimeout(() => onCloseRef.current(), 1200);
      } else {
        setPhase(loggedIn === false ? 'signedOut' : 'unconfirmed');
      }
    });
    const input = term.onData(data => {
      if (running) void ipc.invoke('terminal-write', { id, data }).catch(() => {});
    });
    const resize = () => {
      if (!host.offsetWidth || !host.offsetHeight) return;
      fit.fit();
      if (running) void ipc.invoke('terminal-resize', { id, cols: term.cols, rows: term.rows }).catch(() => {});
    };
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(resize);
    observer?.observe(host);
    window.addEventListener('resize', resize);
    const offTheme = onThemeChange(() => {
      term.options.theme = terminalTheme();
      term.options.fontFamily = font();
      resize();
    });

    const spawnFailed = () => {
      if (!active || !running) return;
      running = false;
      term.options.disableStdin = true;
      setPhase('startFailed');
    };
    void ipc.invoke('cli-login-spawn', { id, family, cols: term.cols, rows: term.rows }).then(
      result => { if (!result?.success) spawnFailed(); },
      spawnFailed,
    );

    return () => {
      active = false;
      if (running) void ipc.invoke('cli-login-kill', { id }).catch(() => {});
      clearTimeout(closeTimer);
      offData();
      offExit();
      offTheme();
      input.dispose();
      observer?.disconnect();
      window.removeEventListener('resize', resize);
      term.dispose();
    };
  }, [family, attempt, cancelled]);

  const retry = () => {
    setPhase('running');
    setAttempt(previous => previous + 1);
  };
  const openExternal = async () => {
    setExternalPending(true);
    try {
      if (await openExternalLogin(family) && mounted.current) onClose();
    } finally {
      if (mounted.current) setExternalPending(false);
    }
  };

  return (
    <div className="confirm-veil" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <section
        className="confirm"
        role="dialog"
        aria-modal="true"
        data-confirm-dialog
        aria-labelledby={titleId}
        aria-describedby={hintId}
        style={{ width: 'min(760px, 100%)', maxHeight: '100%', overflowY: 'auto' }}
      >
        <span className="confirm-stub" aria-hidden="true" />
        <header>
          <h2 id={titleId} className="confirm-msg font-semibold">{CLI_GROUPS.find(g => g.availKey === family)?.label ?? family}</h2>
          <p id={hintId} className="menu-row-d">{t('cliLogin.instruction')}</p>
        </header>
        {!cancelled && (
          <div style={{ background: 'var(--term-bg, #10141e)', borderRadius: 'var(--radius-md)', padding: 10 }}>
            <div ref={hostRef} role="group" aria-label={t('cliLogin.terminal')} style={{ height: 'clamp(120px, 45vh, 360px)' }} />
          </div>
        )}
        <p role="status" className="menu-row-d">{t(`cliLogin.${phase}`)}</p>
        <footer className="confirm-actions">
          {phase === 'running' && (
            <button type="button" className="btn btn-ghost" onClick={() => setPhase('cancelled')}>{t('confirm.cancel')}</button>
          )}
          <button ref={closeRef} type="button" className="btn btn-ghost" onClick={onClose}>{t('cliLogin.close')}</button>
          {canRetry && (
            <>
              <button type="button" className="btn btn-ghost" disabled={externalPending} onClick={() => { void openExternal(); }}>
                {t('cliLogin.external')}
              </button>
              <button ref={retryRef} type="button" className="btn btn-primary confirm-go" disabled={externalPending} onClick={retry}>{t('cliLogin.retry')}</button>
            </>
          )}
        </footer>
      </section>
    </div>
  );
}
