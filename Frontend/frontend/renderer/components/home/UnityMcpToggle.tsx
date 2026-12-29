import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';

import { useLang, type LangContextValue } from '../../lib/i18n';
import type { UnityMCPDialog, UnityMCPStatus } from '../../hooks/home/useAIConfig';
import { journeyIsQuiet, unityJourney, type JourneyAction, type UnityAttempt } from '../../lib/unityJourney';
import { JourneyClock, UnityJourneyCard, elapsedClock } from './UnityJourneyCard';

type Anahtar = Parameters<LangContextValue['t']>[0];

/** The pill's looks (maket/base.css `.unity[data-unity]`); the pill never shows a "connecting" look. */
export type UnityVisual = 'off' | 'on' | 'closed' | 'blocked';

/**
 * Real status -> look, words and tooltip.
 *
 * `Record<UnityMCPStatus, …>` on purpose: a new status in the type is a COMPILE error here. The
 * guard has a measured limit, and it is why this component exists: `SettingsModal` used the
 * same pattern and still crashed on `blocked`, because the hook cast `res.data.status as
 * UnityMCPStatus` and let a value outside the type in. `Record` only protects a truthful type.
 *
 * `unknown` takes the "closed" look (hollow knob, no light, no motion): the light means "we know
 * it is live", and we do not. Leaving it green was finding I-2: a failed poll kept the switch on
 * `connected` forever and the user could not see they were attached to a foreign server.
 */
const STATE: Record<UnityMCPStatus, { visual: UnityVisual; word: Anahtar; hint: Anahtar | null; title: Anahtar }> = {
  off: { visual: 'off', word: 'unity.wordOff', hint: 'unity.hintOff', title: 'home.unityOpen' },
  blocked: { visual: 'blocked', word: 'unity.wordBlocked', hint: null, title: 'home.unityBlocked' },
  // The user sees only connected or not connected; a wait is "not connected" (see useShownUnityStatus).
  starting: { visual: 'closed', word: 'unity.wordDisconnected', hint: null, title: 'home.unityStarting' },
  running: { visual: 'closed', word: 'unity.wordDisconnected', hint: null, title: 'home.unityConnecting' },
  connected: { visual: 'on', word: 'unity.wordOn', hint: null, title: 'home.unityConnected' },
  unknown: { visual: 'closed', word: 'unity.wordUnknown', hint: 'unity.hintUnknown', title: 'home.unityUnknown' },
};

export const unityVisual = (status: UnityMCPStatus): UnityVisual => STATE[status].visual;

/** A drop shorter than this after `connected` still shows as connected. */
export const UNITY_DROP_GRACE_MS = 60_000;

/**
 * The status the pill and the sidebar show. A domain reload (the agent compiles) drops the editor
 * link for 10-31 s and it comes back by itself, so once `connected` has been seen a following
 * `starting`/`running`/`unknown` still reads `connected` until UNITY_DROP_GRACE_MS has passed since
 * it left `connected`. `off`/`blocked` are the user's or a real stop: shown at once, grace reset.
 * Display only: everything functional keeps reading the real status.
 */
export function useShownUnityStatus(status: UnityMCPStatus): UnityMCPStatus;
export function useShownUnityStatus(status: UnityMCPStatus | undefined): UnityMCPStatus | undefined;
export function useShownUnityStatus(status: UnityMCPStatus | undefined): UnityMCPStatus | undefined {
  const seen = useRef(false);
  const leftAt = useRef<number | null>(null);
  const [, rerender] = useState(0);
  if (status === 'connected') { seen.current = true; leftAt.current = null; }
  else if (status === 'off' || status === 'blocked') { seen.current = false; leftAt.current = null; }
  else if (seen.current && leftAt.current === null) leftAt.current = performance.now();
  const left = leftAt.current;
  const inGrace = left !== null && performance.now() - left < UNITY_DROP_GRACE_MS;
  useEffect(() => {
    if (left === null) return;
    const id = setTimeout(() => rerender(n => n + 1), Math.max(0, UNITY_DROP_GRACE_MS - (performance.now() - left)));
    return () => clearTimeout(id);
  }, [left]);
  return inGrace ? 'connected' : status;
}

/** How long the "link landed" moment stays on (mockup: replay(..., 'is-linked', 700)). */
export const LINK_PULSE_MS = 700;

/**
 * True for a moment when the status turns `connected` from another KNOWN status. The first
 * status after mount is not a link landing (the app opened onto an existing connection), so it
 * does not pulse. The sidebar's visor blink and the knob's pop both read this, each with its
 * own instance: same input, same timing. Reduced motion is CSS's job (the animation is removed),
 * the class itself is harmless.
 */
export function useUnityLinkPulse(status: UnityMCPStatus | undefined): boolean {
  const [linked, setLinked] = useState(false);
  const previous = useRef<UnityMCPStatus | undefined>(undefined);
  useEffect(() => {
    const before = previous.current;
    previous.current = status;
    if (status !== 'connected' || before === undefined || before === 'connected') return;
    setLinked(true);
    const id = setTimeout(() => setLinked(false), LINK_PULSE_MS);
    return () => clearTimeout(id);
  }, [status]);
  return linked;
}

interface UnityMcpToggleProps {
  status: UnityMCPStatus;
  toggling: boolean;
  autoResuming?: boolean;
  /** A blocked connection diagnostic from the backend. */
  reason: string | null;
  reasonCode?: string | null;
  reasonLines?: string[];
  /** A failed toggle attempt; the caller clears it after 6 s. */
  error: string | null;
  onToggle: () => void;
  onRetry?: () => void;
  workspaceConnected?: boolean;
  canFocus?: boolean;
  /** Shown after "Connected"; the backend reports no scene yet, so this is the project name. */
  projectName?: string | null;
  /** The Gamachine workspace name, used in the slow-connect hint. */
  targetProject?: string | null;
  projectMismatch?: boolean;
  slowConnect?: boolean;
  /** A Unity dialog of this project that holds the connection until the user closes it. */
  dialog?: UnityMCPDialog | null;
  /** Whether this project's Unity editor is open: null/undefined = unknown. */
  editorOpen?: boolean | null;
  /** Starts the editor for this project and says whether it opened (false = refused, the
   * handler already told the user why); omitted where the page cannot (remote browser, no project). */
  onLaunchUnity?: () => Promise<boolean | void> | boolean | void;
  /** Identifies the open project; a change drops the launch cooldown of the previous one. */
  projectKey?: string;
  /** When this project's editor started while it has not opened the project yet (NaN = time unknown). */
  editorLoadingSince?: number | null;
  /** The press being carried out; its card hangs under the switch until the connection stands. */
  attempt?: UnityAttempt | null;
  onCancel?: () => void;
  onAction?: (action: JourneyAction) => void;
}

/** A quiet press names its wait only when it outlasts this. */
export const QUIET_CHIP_MS = 1500;

/** After a launch resolves the editor takes a while to appear; a second click in that window would spawn a second one. */
export const LAUNCH_COOLDOWN_MS = 60000;

const PlugGlyph = () => (
  <svg className="ic us-plug" viewBox="0 0 20 20" aria-hidden="true">
    <path d="M7.5 2.5v4M12.5 2.5v4M5 6.5h10v3.2a5 5 0 01-10 0zM10 14.7v2.8" />
  </svg>
);
const LockGlyph = () => (
  <svg className="ic us-lock" viewBox="0 0 20 20" aria-hidden="true">
    <rect x="4.5" y="9" width="11" height="8" rx="1" />
    <path d="M7 9V6.5a3 3 0 016 0V9" />
  </svg>
);

/**
 * The Unity connection switch, the top bar's signature control (mockup round 7-8 `.unity` bay):
 * the switch position is the user's intent, the light is the real state.
 *
 * Kept as its own component because `home.tsx` cannot be rendered in jsdom (Monaco, electron
 * IPC, six hooks): inline, none of these states could be tested in the DOM.
 */
export const UnityMcpToggle: React.FC<UnityMcpToggleProps> = ({
  status,
  toggling,
  autoResuming = false,
  reason,
  reasonCode = null,
  reasonLines = [],
  error,
  onToggle,
  onRetry = onToggle,
  workspaceConnected = false,
  canFocus = true,
  projectName = null,
  targetProject = null,
  projectMismatch = false,
  slowConnect = false,
  dialog = null,
  editorOpen = null,
  onLaunchUnity,
  projectKey,
  editorLoadingSince = null,
  attempt = null,
  onCancel,
  onAction,
}) => {
  const { t } = useLang();
  const [launching, setLaunching] = useState(false);
  const [launched, setLaunched] = useState(false);
  const launchedAt = useRef(0);
  useEffect(() => { if (editorOpen === true) setLaunched(false); }, [editorOpen]);
  useEffect(() => { setLaunched(false); }, [projectKey]);
  useEffect(() => {
    if (!launched) return;
    const id = setTimeout(() => setLaunched(false), LAUNCH_COOLDOWN_MS);
    return () => clearTimeout(id);
  }, [launched]);
  const launchUnity = async () => {
    if (!onLaunchUnity || launching) return;
    setLaunching(true);
    try {
      // A refused launch keeps the button: only a started editor needs the cooldown.
      if ((await onLaunchUnity()) !== false) { launchedAt.current = Date.now(); setLaunched(true); }
    } catch {
      // The handler reports its own failure; the button stays so the user can retry.
    } finally {
      setLaunching(false);
    }
  };
  const shown = useShownUnityStatus(status);
  // Everything the pill shows follows `shown`: inside the drop grace it reads "connected", so no
  // waiting hint, launch button or compile reason may contradict it. The switch itself stays real.
  // The editor is on its way (this app launched it, or the backend sees it opening the project): "not open"
  // and a second Launch would both be wrong. A first open took ~8 min (12 Nov 2026).
  const loadingSince = shown === 'connected' || status === 'blocked' || editorOpen === true ? null
    : editorLoadingSince ?? (launched ? launchedAt.current : null);
  const [, tick] = useState(0);
  useEffect(() => {
    if (loadingSince === null) return;
    const id = setInterval(() => tick(n => n + 1), 1000);
    return () => clearInterval(id);
  }, [loadingSince]);
  const journey = attempt ? unityJourney(attempt, {
    status, workspaceConnected, canFocus, editorOpen, loadingSince: editorLoadingSince, dialog, reasonCode, reasonLines,
    project: targetProject ?? '', now: Date.now(),
  }) : null;
  useEffect(() => {
    if (!attempt) return;
    // The time limits of the journey pass between two polls too.
    const id = setInterval(() => tick(n => n + 1), 1000);
    return () => clearInterval(id);
  }, [attempt]);
  // The card folds when the user goes on working and opens once more for each new thing he is needed for.
  const quiet = !!attempt && !!journey && journeyIsQuiet(attempt, journey);
  const [wide, setWide] = useState<boolean | null>(null);
  const [foldedNeed, setFoldedNeed] = useState<string | null>(null);
  const cardOpen = !!journey && (journey.tone === 'need' ? foldedNeed !== journey.title : wide ?? !quiet);
  const [pressedAt, setPressedAt] = useState(0);
  useEffect(() => { setPressedAt(Date.now()); setWide(null); setFoldedNeed(null); }, [attempt?.id]);
  const showChip = !!journey && !cardOpen && journey.tone !== 'done' && (!quiet || Date.now() - pressedAt >= QUIET_CHIP_MS);
  const chipText = showChip && journey ? t(journey.tone === 'need' ? 'uj.chipNeed'
    : journey.step === 0 ? 'uj.chipGo' : journey.step === 1 ? 'uj.chipOpening' : 'uj.chipLink') : null;
  const switchRef = useRef<HTMLButtonElement>(null);
  const lastFocused = useRef<HTMLElement | null>(null);
  const moveIntoCard = useRef(false);
  const bayRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (moveIntoCard.current && cardOpen) {
      moveIntoCard.current = false;
      bayRef.current?.querySelector<HTMLElement>('.uj')?.focus();
    } else if (lastFocused.current && !lastFocused.current.isConnected && document.activeElement === document.body) {
      switchRef.current?.focus();
    }
  });
  const fold = (open: boolean) => { setWide(open); setFoldedNeed(!open && journey?.tone === 'need' ? journey.title : null); };
  const live = !!attempt && (attempt.sent || (toggling && !attempt.problem));
  const refusedStatus = attempt?.problem?.kind === 'refused' ? attempt.statusBefore : undefined;
  const switchStatus = refusedStatus ?? status;
  const showLaunch = (status === 'starting' || status === 'running') && !autoResuming && !attempt && !toggling
    && !!onLaunchUnity && editorOpen === false && shown !== 'connected' && !launched && loadingSince === null;
  // The press answers at once: the knob goes over while the request is still on its way.
  const state = STATE[live && (status === 'off' || status === 'blocked') ? 'starting' : refusedStatus ?? shown];
  // The supervisor gave up restarting our own server: the port is free, so "Blocked" (port taken) is the wrong word.
  const gaveUp = switchStatus === 'blocked' && reasonCode === 'supervisor_gave_up';
  const waiting = shown === 'starting' || shown === 'running';
  const hint = loadingSince !== null ? 'unity.hintLoading' : state.hint ?? (state.visual === 'on' && projectMismatch ? 'unity.hintProjectMismatch'
    : waiting && autoResuming && editorOpen === false ? 'unity.hintAutoResume'
    : waiting && dialog ? 'unity.dialogBlocking'
    : waiting && slowConnect && !autoResuming ? 'unity.hintBringForward' : null);
  const hintText = hint === 'unity.hintLoading' && loadingSince !== null
    ? `${typeof targetProject === 'string' && targetProject.length > 0 ? t('unity.hintLoading', { name: targetProject }) : t('unity.hintLoadingGeneric')}${
      Number.isFinite(loadingSince) ? ` · ${elapsedClock(Date.now() - loadingSince)}` : ''}`
    : hint === 'unity.dialogBlocking' && dialog ? t('unity.dialogBlocking', { title: dialog.title })
    : hint === 'unity.hintBringForward'
    ? typeof targetProject === 'string' && targetProject.length > 0
      ? t('unity.hintBringForward', { name: targetProject }) : t('unity.hintBringForwardGeneric')
    : hint ? t(hint) : null;
  const ids = useId();
  const stateId = `${ids}-state`;
  const whyId = `${ids}-why`;
  const linked = useUnityLinkPulse(shown);
  const compileFailed = shown === 'running' && reasonCode === 'bridge_compile_failed';
  const sebep = status === 'blocked' ? reason : compileFailed ? reasonLines.join('\n') : null;
  const showReason = !attempt && (status === 'blocked' || compileFailed);
  const title: Anahtar = gaveUp ? 'home.unityGaveUp' : state.title;

  // The reason opens by itself when the block arrives (the old strip showed it without a click,
  // and the user must act on it); "Why?" then closes and reopens it, as in the mockup.
  const [whyOpen, setWhyOpen] = useState(status === 'blocked');
  useEffect(() => { setWhyOpen(status === 'blocked'); }, [status]);
  useEffect(() => {
    if (!whyOpen) return;
    const onDown = (e: MouseEvent) => {
      if (bayRef.current && !bayRef.current.contains(e.target as Node)) setWhyOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); setWhyOpen(false); } };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [whyOpen]);

  useEffect(() => {
    if (!cardOpen) return;
    const onDown = (e: MouseEvent) => {
      if (bayRef.current && !bayRef.current.contains(e.target as Node)) fold(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || !bayRef.current?.contains(document.activeElement)) return;
      e.preventDefault();
      fold(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }); // `fold` closes over the message on screen

  // The bay may shrink, but `.unity { min-width: min-content }` in shell.css keeps its
  // own content minimum; its labels give way through the `topbar` container queries.
  const cls = ['unity', '!shrink', linked ? 'is-linked' : '', showReason ? 'has-reason' : '', whyOpen && showReason ? 'why-open' : '']
    .filter(Boolean).join(' ');

  return (
    <div ref={bayRef} onFocusCapture={e => { lastFocused.current = e.target as HTMLElement; }} className={cls} data-unity={state.visual} data-status={refusedStatus ?? shown} data-steps={journey && journey.tone !== 'done' ? journey.step : undefined} data-testid="unity-bay" data-guide="unity-switch">
      <button
        ref={switchRef}
        className="unity-switch"
        data-guide="unity-light"
        type="button"
        role="switch"
        // Checked = clicking turns it off. `blocked` is not: a click there retries the start
        // (useAIConfig treats off and blocked alike), so it reads as off to assistive tech.
        aria-checked={live || (switchStatus !== 'off' && switchStatus !== 'blocked')}
        aria-describedby={showReason ? `${stateId} ${whyId}` : stateId}
        title={live && !workspaceConnected ? t('uj.cancelHint') : t(title)}
        onClick={live && !workspaceConnected && onCancel ? onCancel
          : refusedStatus === 'off' || refusedStatus === 'blocked' ? onRetry : () => onToggle()}
        // `blocked` stays PRESSABLE: after the user closes the conflicting server, this button
        // is their only way to retry.
        disabled={!attempt && (toggling || (status === 'starting' && !autoResuming))}
      >
        <span className="sr-only">{t('unity.switchLabel')}</span>
        <span className="us-track" aria-hidden="true">
          <span className="us-knob"><PlugGlyph /><LockGlyph /></span>
        </span>
        <span className="us-leds" aria-hidden="true"><i /><i /><i /></span>
      </button>
      <span className="unity-read min-w-0">
        <span className="unity-text" id={stateId} aria-live="polite">
          <span className="unity-k" lang="en">{t('unity.kicker')}</span>{' '}
          <span className="unity-word">{t(gaveUp ? 'unity.wordGaveUp' : state.word)}</span>
        </span>
        {state.visual === 'on' && projectName && (
          <span className="unity-path min-w-0 max-w-[220px] truncate" title={projectName}>{projectName}</span>
        )}
        {hint && !showReason && !attempt && <span className="unity-hint" data-testid={hint === 'unity.hintLoading' ? 'unity-loading' : undefined}>{hintText}</span>}
        {showReason && (
          <button
            className="unity-why-btn"
            type="button"
            aria-expanded={whyOpen}
            aria-controls={whyId}
            onClick={(e) => { e.stopPropagation(); setWhyOpen(o => !o); }}
          >
            {t('unity.why')}
          </button>
        )}
      </span>
      {showLaunch && (
        <button
          className="unity-launch shrink-0 whitespace-nowrap text-[length:var(--fs-small)] text-[color:var(--shell-text-dim)] underline decoration-dotted underline-offset-[3px] hover:text-[color:var(--shell-text)] disabled:opacity-50"
          type="button"
          data-testid="unity-launch"
          title={t('unity.launch')}
          disabled={launching}
          onClick={launchUnity}
        >
          <span className="unity-launch-word">{t('unity.launch')}</span>
          <svg className="ic ic-sm unity-launch-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="M7 4.5l8 5.5-8 5.5z" /></svg>
        </button>
      )}
      {showChip && journey && (
        <button type="button" className="uj-chip" data-tone={journey.tone} data-testid="unity-journey-chip"
          aria-expanded={false} title={`${chipText} · ${t('uj.showAll')}`} onClick={() => { moveIntoCard.current = true; fold(true); }}>
          <span className="uj-chip-t">{chipText}</span>
          {journey.tone === 'go' && journey.since !== null && <JourneyClock since={journey.since} />}
          <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M5.5 7.5L10 12l4.5-4.5" /></svg>
        </button>
      )}
      {cardOpen && journey && attempt && (
        <UnityJourneyCard id={`${ids}-journey`} journey={journey} packageAdded={attempt.packageAdded === true}
          onAction={action => onAction?.(action)}
          onCancel={() => { onCancel?.(); switchRef.current?.focus(); }}
          onFold={() => fold(false)} />
      )}
      {/* The card already carries a refused press; the reason of a block may be the same sentence. */}
      {(showReason || (error && !attempt)) && (
        // Both can be up at once (a toggle on a blocked port gets a 500), so they stack in one
        // column under the bay instead of covering each other.
        <span className="unity-pops">
          {showReason && (
            // In the DOM while a reason exists, shown by CSS when open / hovered / focused:
            // it follows the status, not a timer.
            <span className="unity-why" id={whyId} role="alert">
              <b>{t(compileFailed ? 'unity.compileWhyTitle' : gaveUp ? 'unity.gaveUpWhyTitle' : 'unity.whyTitle')}</b>{' '}
              {/* No nowrap: the reason carries a process name and PID, so it is long. */}
              {status === 'blocked' ? (gaveUp ? t('uj.gaveUpBody') : sebep || t(title)) : <span className="unity-compile-lines">{sebep}</span>}
              {status === 'blocked' && (
                <button type="button" className="btn btn-primary uj-act" data-testid="unity-retry" disabled={toggling} onClick={onRetry}>
                  {t('uj.actRetry')}
                </button>
              )}
            </span>
          )}
          {error && !attempt && error !== reason && <span className="unity-err" role="alert">{error}</span>}
        </span>
      )}
    </div>
  );
};
