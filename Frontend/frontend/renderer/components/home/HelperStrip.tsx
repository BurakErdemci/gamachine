import React, { useEffect, useRef, useState } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { modelFamily } from '../../lib/modelFamily';
import { ModelLogo } from '../ui/ModelLogos';
import { isScriptTool } from '../../lib/scriptReply';
import { helperWaitText } from '../../lib/robotPhase';
import type { FuseState, Helper, HelperContext } from '../../hooks/home/useHelpers';

type T = (key: any, values?: Record<string, string | number>) => string;

/** A helper's state as the strip shows it: the backend's status, or "asks" while a card waits. */
export type HelperShown = Helper['status'] | 'asks' | 'stale' | 'started';

/** "no activity" starts here (INFO_DESIGN.md D6); the backend's progress record uses the same. */
export const IDLE_WARN_S = 90;
/** The chips give way to one summary sentence from this many helpers on. */
export const STRIP_CHIP_MAX = 4;

const STATUS_WORD: Record<HelperShown, string> = {
  running: 'helper.st.running', idle: 'helper.st.idle', done: 'helper.st.done', stopped: 'helper.st.stopped',
  interrupted: 'helper.st.interrupted', error: 'helper.st.error', asks: 'helper.st.asks',
  stale: 'helper.st.stale', started: 'crew.started',
};

const KNOWN_PHASES: ReadonlySet<string> = new Set(['thinking', 'writing', 'running_tool', 'waiting_approval', 'waiting_background', 'queued', 'lane_starting', 'lane_failed']);

export const shownStatus = (h: Helper, asking?: ReadonlySet<number>): HelperShown =>
  h.stale ? 'stale' : (h.status === 'running' || h.status === 'idle') && (asking?.has(h.chat_id) || h.progress?.phase === 'waiting_approval')
    ? 'asks' : h.status === 'running' && !h.progress?.phase ? 'started' : h.status;

/** m:ss, the timer format the app's working line uses. */
export const clock = (s: number) => {
  const v = Math.max(0, Math.floor(s));
  return `${Math.floor(v / 60)}:${String(v % 60).padStart(2, '0')}`;
};
/** "40 s" under a minute, then m:ss. */
const secs = (s: number) => (s < 10 ? `${Math.max(0, s).toFixed(1)} s` : s < 60 ? `${Math.floor(s)} s` : clock(s));

export const familyOf = (h: Pick<Helper, 'model_name' | 'provider_type'>) => modelFamily(h.model_name, h.provider_type);
const LOGO_OF = { claude: 'claude', codex: 'openai', gemini: 'gemini' } as const;

/** The model's mark in the model's colour (the author line's logo system; no new colour). */
export const HelperLogo = ({ helper, size = 16 }: { helper: Pick<Helper, 'model_name' | 'provider_type'>; size?: number }) => {
  const fam = familyOf(helper);
  return (
    <span className="mlogo" data-m={fam} aria-hidden="true">
      <ModelLogo provider={fam === 'other' ? (helper.provider_type || '') : LOGO_OF[fam]} size={size} />
    </span>
  );
};

export const StatusLamp = ({ status, t }: { status: HelperShown; t: T }) => (
  <span className="st" data-s={status} data-testid="helper-status"><span className="st-l" aria-hidden="true" />{t(STATUS_WORD[status])}</span>
);

// This is the same compaction threshold used by the context usage endpoint.
const CONTEXT_WARNING_PERCENT = 85;

export const HelperContextGauge = ({ context }: { context?: HelperContext | null }) => {
  const { t, lang } = useLang();
  if (!context || !Number.isFinite(context.percent) || context.percent < 0 || context.percent > 100
      || !Number.isInteger(context.used) || context.used < 0 || !Number.isInteger(context.window) || context.window <= 0) return null;

  const { percent, used, window } = context;
  const warning = percent >= CONTEXT_WARNING_PERCENT;
  const energy = Math.round(percent / 20);
  const label = t('strip.memory');
  const fullness = t('strip.pct', { yuzde: percent });
  const title = `${label} ${fullness} · ${used.toLocaleString(lang)}/${window.toLocaleString(lang)}`;
  return (
    <span className="strip-item strip-memory helper-context" data-level={warning ? 'full' : 'ok'}
      data-testid="helper-context" title={title}>
      <span className="helper-context-label">{label}</span>
      <span className="energy" aria-hidden="true">
        {Array.from({ length: 5 }, (_, i) => <i key={i} className={i < energy ? 'on' : undefined} />)}
      </span>
      <b className="num">{fullness}</b>
      {warning && <span className="strip-alert" data-should-compact aria-hidden="true" />}
    </span>
  );
};

export interface DoingLine { text: string; tone?: 'asks' | 'stale' | 'bad'; stale?: boolean; waiting?: boolean }

/**
 * The "what is it doing" line (INFO_DESIGN.md D6). `drift` is the seconds since the record was
 * read: running counters keep ticking between polls and are corrected when the next one lands.
 * `finished` adds the closing sentence a done/failed/stopped helper gets in the list; chips leave
 * it out (a finished helper's chip is quiet).
 */
export function doingLine(h: Helper, t: T, drift = 0, asking?: ReadonlySet<number>, finished = false, ignoreIdle = false): DoingLine | null {
  const p = h.progress || null;
  const shown = shownStatus(h, asking);
  if (shown === 'stale') return { text: t('helper.st.stale'), tone: 'stale', stale: true };
  const steps = p?.steps_done ?? 0;
  if (shown === 'asks') {
    const waited = (p?.card?.waiting_s ?? 0) + drift;
    return { text: `${t('helper.doing.asks')} · ${clock(waited)}`, tone: 'asks' };
  }
  if (h.status === 'running' || (h.status === 'idle' && p?.phase === 'queued')) {
    const wait = helperWaitText(p?.wait, t);
    if (wait) return { text: wait, waiting: true };
    if (p?.phase === 'waiting_background') return { text: t('helper.doing.background') };
    if (p?.phase === 'queued') return { text: t('helper.doing.queued') };
    if (p?.phase === 'lane_failed') {
      const why = stripBidi(p.lane?.reason || '').slice(0, 120);
      return { text: why ? t('helper.doing.laneFailed', { why }) : t('helper.doing.laneFailedBare'), tone: 'bad' };
    }
    if (p?.phase === 'lane_starting') {
      const lane = p.lane;
      const n = Math.max(1, Math.round(((lane?.elapsed_s ?? 0) + drift) / 60));
      return { text: lane?.name ? t('helper.doing.laneStarting', { name: stripBidi(lane.name), n }) : t('helper.doing.laneStartingBare', { n }) };
    }
    if (!ignoreIdle && p?.idle_s != null && p.idle_s + drift >= IDLE_WARN_S) {
      return { text: t('helper.doing.idle', { n: Math.max(1, Math.round((p.idle_s + drift) / 60)) }), tone: 'stale', stale: true };
    }
    if (!p) return null;
    const parts: string[] = [];
    if (p.phase === 'running_tool' && p.step) {
      parts.push(isScriptTool(p.step.tool) ? t('helper.doing.script')
        : stripBidi([p.step.tool, p.step.target].filter(Boolean).join(' ')));
      if (p.step.seconds != null) parts.push(secs(p.step.seconds + drift));
    } else if (p.phase === 'thinking' || p.phase === 'writing') {
      parts.push(t(p.phase === 'thinking' ? 'helper.doing.thinking' : 'helper.doing.writing'));
      if (p.step?.seconds != null) parts.push(secs(p.step.seconds + drift));
    } else if (p.phase === 'running_tool') {
      parts.push(t('helper.doing.tool'));
    }
    if (steps) parts.push(t('helper.doing.steps', { n: steps }));
    // A phase this build does not know (a newer backend) still reads as running, not as a blank line.
    if (!parts.length && p.phase && !KNOWN_PHASES.has(p.phase)) return { text: t('helper.st.running') };
    return parts.length ? { text: parts.join(' · ') } : null;
  }
  if (!finished) return null;
  // The backend keeps a progress record only while a helper runs: a finished one has no step
  // count to tell, and "0 steps" would be a wrong number, not a missing one.
  const counted = !!p && steps > 0;
  if (h.status === 'done') return { text: counted ? t('helper.doing.done', { n: steps }) : t('helper.doing.doneBare') };
  if (h.status === 'error') {
    const failed = [...(p?.last_steps ?? [])].reverse().find(s => s.ok === false);
    const why = stripBidi((h.last_result || '').split('\n')[0]).slice(0, 120);
    if (failed) return { text: t('helper.doing.failedAt', { what: stripBidi([failed.tool, failed.target].filter(Boolean).join(' ')) }) + (why ? `: ${why}` : ''), tone: 'bad' };
    return { text: why ? t('helper.doing.failed', { why }) : t('helper.st.error'), tone: 'bad' };
  }
  if (h.status === 'interrupted') return { text: counted ? t('helper.doing.interrupted', { n: steps + 1 }) : t('helper.doing.interruptedBare') };
  if (h.status === 'stopped') return { text: counted ? t('helper.doing.stopped', { n: steps }) : t('helper.doing.stoppedBare') };
  return null;
}

const ClockIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7" /><path d="M10 6v4.3l2.8 1.8" /></svg>;
const CrewIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="7" cy="7.5" r="2.4" /><circle cx="13.5" cy="7.5" r="2" /><path d="M2.8 15.5c.6-2.6 2.2-4 4.2-4s3.6 1.4 4.2 4M12 11.6c2.2-.3 4 1 4.6 3.9" /></svg>;
const StopIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><rect x="5" y="5" width="10" height="10" rx="1.5" /></svg>;
const ChevIc = ({ up }: { up?: boolean }) => <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d={up ? 'M6 12l4-4 4 4' : 'M6 8l4 4 4-4'} /></svg>;
const CloseIc = () => <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 6l8 8M14 6l-8 8" /></svg>;

/** One global choice, not per chat: someone who opens or closes the strip wants it everywhere; default closed. */
export const STRIP_OPEN_KEY = 'gm.helperStrip.open';
const loadOpen = (): boolean => {
  try { return localStorage.getItem(STRIP_OPEN_KEY) === '1'; } catch { return false; }
};
const saveOpen = (open: boolean) => {
  try { localStorage.setItem(STRIP_OPEN_KEY, open ? '1' : '0'); } catch { /* The choice holds for this mount when storage is denied. */ }
};

export const Doing = ({ line }: { line: DoingLine }) => (
  <span className="crew-doing" data-tone={line.tone} data-wait={line.waiting || undefined} data-testid="helper-doing">
    {line.stale && <ClockIc />}{line.text}
  </span>
);

interface StripProps {
  helpers: Helper[];
  fetchedAt: number;
  fuse?: FuseState | null;
  /** Chat ids of helpers whose approval card is on the parent's screen right now. */
  asking?: ReadonlySet<number>;
  openAgentId?: string | null;
  onOpen: (h: Helper) => void;
  onStop: (agentId: string) => void;
  onStopAll: () => void;
  onClear: () => void;
}

/** The hover card: the whole progress record, the last thing the helper said included. */
const HelperPop = ({ h, t, drift, asking, onOpen, onStop }: {
  h: Helper; t: T; drift: number; asking?: ReadonlySet<number>; onOpen: () => void; onStop: () => void;
}) => {
  const p = h.progress || null;
  // "Now" is what it is doing; how long it has been quiet has its own row (Last activity).
  const now = doingLine(h, t, drift, asking, true, true);
  const idle = p?.idle_s != null ? p.idle_s + (h.status === 'running' ? drift : 0) : null;
  const meta = [h.model_name, h.effort].filter(Boolean).join(' · ');
  return (
    <div className="crew-pop" role="dialog" aria-label={h.name} data-testid="helper-pop" onClick={e => e.stopPropagation()}>
      <div className="crew-pop-h"><HelperLogo helper={h} size={14} /><b>{stripBidi(h.name)}</b>{meta && <span>{stripBidi(meta)}</span>}</div>
      {now && <><span className="crew-pop-k">{t('helper.pop.now')}</span><span className="crew-pop-v">{now.text}</span></>}
      <span className="crew-pop-k">{t('helper.pop.steps')}</span>
      <span className="crew-pop-v num">{t('helper.pop.stepsVal', { d: p?.steps_done ?? 0, f: p?.steps_failed ?? 0 })}</span>
      {p?.elapsed_s != null && <>
        <span className="crew-pop-k">{t('helper.pop.elapsed')}</span>
        <span className="crew-pop-v num">{clock(p.elapsed_s + (h.status === 'running' ? drift : 0))}</span>
      </>}
      {p?.last_said && <><span className="crew-pop-k">{t('helper.pop.said')}</span><span className="crew-pop-v">“{stripBidi(p.last_said)}”</span></>}
      {idle != null && !p?.wait && <>
        <span className="crew-pop-k">{t('helper.pop.activity')}</span>
        <span className="crew-pop-v num" data-tone={idle >= IDLE_WARN_S ? 'stale' : undefined}>
          {idle < 5 ? t('helper.pop.justNow') : t('helper.pop.ago', { t: idle < 60 ? `${Math.floor(idle)} s` : `${Math.round(idle / 60)} min` })}
        </span>
      </>}
      <div className="crew-pop-acts">
        <button type="button" className="ev-link" onClick={onOpen}>{t('helper.openConv')}</button>
        {h.status === 'running' && <button type="button" className="ev-link" onClick={onStop}>{t('helper.stop')}</button>}
      </div>
    </div>
  );
};

const Chip = ({ h, t, drift, asking, open, onOpen, onStop }: {
  h: Helper; t: T; drift: number; asking?: ReadonlySet<number>; open: boolean; onOpen: () => void; onStop: () => void;
}) => {
  const [pop, setPop] = useState(false);
  const touch = useRef(false);
  const shown = shownStatus(h, asking);
  const line = doingLine(h, t, drift, asking);
  return (
    <span className={`crew-chip${open ? ' is-open' : ''}`} data-s={shown} data-m={familyOf(h)} data-testid={`helper-chip-${h.agent_id}`}
      onMouseEnter={() => { if (!touch.current) setPop(true); }}
      onMouseLeave={() => setPop(false)}
      onPointerDown={e => { touch.current = e.pointerType === 'touch'; }}>
      {/* A tap opens the card first on touch screens (no hover there); a click opens the conversation. */}
      <button type="button" className="crew-chip-top" aria-pressed={open}
        onClick={() => { if (touch.current) setPop(v => !v); else onOpen(); }}>
        <HelperLogo helper={h} />
        <span className="nm">{stripBidi(h.name)}</span>
        <StatusLamp status={shown} t={t} />
      </button>
      {h.status === 'running' && (
        <button type="button" className="crew-x" title={t('helper.stopOne', { name: h.name })} aria-label={t('helper.stopOne', { name: h.name })}
          onClick={onStop}><StopIc /></button>
      )}
      {line && <Doing line={line} />}
      <HelperContextGauge context={h.context} />
      {pop && <HelperPop h={h} t={t} drift={drift} asking={asking} onOpen={onOpen} onStop={onStop} />}
    </span>
  );
};

/**
 * The helpers strip above the chat (INFO_DESIGN.md D1, D6): closed by default to a small top-right
 * pill, opens to chips (up to four) or a summary sentence with problem chips and a full list on demand,
 * and hides finished helpers via onClear. Nothing at all when no visible helpers exist.
 */
export const HelperStrip = ({ helpers, fetchedAt, fuse, asking, openAgentId, onOpen, onStop, onStopAll, onClear }: StripProps) => {
  const { t } = useLang();
  const [expanded, setExpanded] = useState(false);
  const [open, setOpen] = useState(loadOpen);
  const [now, setNow] = useState(() => Date.now());
  const toggleButton = useRef<HTMLButtonElement>(null);
  const restoreToggleFocus = useRef(false);
  useEffect(() => {
    if (!restoreToggleFocus.current) return;
    restoreToggleFocus.current = false;
    toggleButton.current?.focus({ preventScroll: true });
  }, [open]);
  const visible = helpers.filter(h => !h.dismissed);
  const ticking = visible.some(h => h.status === 'running');
  useEffect(() => {
    if (!ticking) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [ticking]);
  if (visible.length === 0) return null;
  const drift = Math.max(0, (now - fetchedAt) / 1000);
  const many = visible.length > STRIP_CHIP_MAX;
  const shown = visible.map(h => shownStatus(h, asking));
  const problem = visible.filter((_, i) => shown[i] === 'asks' || shown[i] === 'error');
  const chips = many ? problem : visible;
  const count = (s: HelperShown) => shown.filter(v => v === s).length;
  const rest = count('idle') + count('stopped') + count('interrupted');
  const toggleOpen = (next: boolean) => {
    restoreToggleFocus.current = document.activeElement === toggleButton.current;
    setOpen(next);
    if (!next) setExpanded(false);
    saveOpen(next);
  };

  const hasFinished = visible.some(h => h.status !== 'running');
  if (!open) {
    const waiting = count('asks');
    const pillText = count('stale') ? t('helper.st.stale') : waiting > 0 ? t('helper.pill.waiting', { n: waiting }) : !hasFinished
      ? t('helper.pill.working', { n: visible.length })
      : (visible.length === 1 ? t('helper.pill.countOne') : t('helper.pill.count', { n: visible.length }));
    const needsAttn = problem.length > 0;
    const pillLabel = t(needsAttn ? 'helper.pill.attn' : 'helper.pill.open', { text: pillText });
    return (
      <button ref={toggleButton} type="button" className="crew-pill" data-testid="helper-strip"
        data-attn={needsAttn ? '1' : undefined} aria-expanded={false}
        aria-label={pillLabel} title={pillLabel} onClick={() => toggleOpen(true)}>
        <CrewIc />
        <span>{pillText}</span>
        {needsAttn && <span className="crew-pill-dot" aria-hidden="true" />}
      </button>
    );
  }

  const clearBtn = (
    <button type="button" className="crew-clear" disabled={!hasFinished}
      onClick={onClear}>{t('helper.clear')}</button>
  );
  const closeBtn = (
    <button ref={toggleButton} type="button" className="crew-close" aria-expanded={true}
      title={t('helper.close')} aria-label={t('helper.close')}
      onClick={() => toggleOpen(false)}><CloseIc /></button>
  );
  const chipOf = (h: Helper) => (
    <Chip key={h.agent_id} h={h} t={t} drift={drift} asking={asking} open={openAgentId === h.agent_id}
      onOpen={() => onOpen(h)} onStop={() => onStop(h.agent_id)} />
  );
  const label = <span className="crew-k" title={t('helper.strip')}><CrewIc /><span className="crew-k-t">{t('helper.strip')}</span></span>;

  return (
    <div className={`crew${expanded ? ' is-expanded' : ''}${many ? ' is-many' : ''}`} data-testid="helper-strip">
      <div className="crew-in">
      {label}
      {chips.map(h => chipOf(h))}
      {!many && (fuse?.held ?? 0) > 0 && <span className="st" data-s="asks">{t('helper.sum.paused')}</span>}
      {!many && (
        <button type="button" className="crew-more" aria-expanded={expanded} onClick={() => setExpanded(v => !v)}>
          {expanded ? t('helper.hide') : t('helper.all')}<ChevIc up={expanded} />
        </button>
      )}
      {!many && clearBtn}
      {!many && closeBtn}
      {many && (
        <div className="crew-sum-row">
          <span className="crew-sum num" data-testid="helper-summary">
            <span>{t('helper.count', { n: visible.length })}</span>
            {count('running') > 0 && <><span className="sep">·</span><span className="st" data-s="running"><span className="st-l" />{t('helper.sum.working', { n: count('running') })}</span></>}
            {count('stale') > 0 && <><span className="sep">·</span><span>{t('helper.st.stale')}</span></>}
            {count('started') > 0 && <><span className="sep">·</span><span>{count('started')} {t('crew.started')}</span></>}
            {count('done') > 0 && <><span className="sep">·</span><span className="st" data-s="done"><span className="st-l" />{t('helper.sum.done', { n: count('done') })}</span></>}
            {count('error') > 0 && <><span className="sep">·</span><span className="st" data-s="error"><span className="st-l" />{t('helper.sum.error', { n: count('error') })}</span></>}
            {count('asks') > 0 && <><span className="sep">·</span><span className="st" data-s="asks"><span className="st-l" />{t('helper.sum.asks', { n: count('asks') })}</span></>}
            {rest > 0 && <><span className="sep">·</span><span>{t('helper.sum.rest', { n: rest })}</span></>}
            {(fuse?.held ?? 0) > 0 && <><span className="sep">·</span><span className="st" data-s="asks"><span className="st-l" />{t('helper.sum.paused')}</span></>}
          </span>
          <button type="button" className="crew-more" aria-expanded={expanded} onClick={() => setExpanded(v => !v)}>
            {expanded ? t('helper.hide') : t('helper.showAll')}<ChevIc up={expanded} />
          </button>
          {clearBtn}
          {closeBtn}
        </div>
      )}
      {expanded && (
        <div className="crew-list" role="table" data-testid="helper-list">
          <div className="h" role="row">
            <span>{t('helper.col.helper')}</span><span>{t('helper.col.model')}</span><span>{t('helper.col.effort')}</span>
            <span>{t('helper.col.status')}</span><span>{t('helper.col.time')}</span><span />
          </div>
          {visible.map((h, i) => {
            const line = doingLine(h, t, drift, asking, true);
            const said = !h.stale && h.status === 'running' ? h.progress?.last_said : null;
            const elapsed = h.stale ? null : h.progress?.elapsed_s;
            return (
              <div key={h.agent_id} role="row" data-testid={`helper-row-${h.agent_id}`}>
                <span className="nm-cell"><HelperLogo helper={h} /><span className="nm">{stripBidi(h.name)}</span></span>
                <span className="md">{stripBidi(h.model_name || '')}</span>
                <span className="md">{stripBidi(h.effort || '')}</span>
                <span><StatusLamp status={shown[i]} t={t} /></span>
                <span className="md num">{elapsed != null ? clock(elapsed + (h.status === 'running' ? drift : 0)) : ''}</span>
                <span className="acts">
                  <button type="button" className="crew-act" onClick={() => onOpen(h)}>{t('helper.open')}</button>
                  {h.status === 'running' && (
                    <button type="button" className="crew-x" title={t('helper.stopOne', { name: h.name })} aria-label={t('helper.stopOne', { name: h.name })}
                      onClick={() => onStop(h.agent_id)}><StopIc /></button>
                  )}
                </span>
                {(line || said || h.context) && (
                  <span className="doing-row">
                    <HelperContextGauge context={h.context} />
                    {line && <Doing line={line} />}
                    {said && <span className="crew-said">“{stripBidi(said)}”</span>}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}
      {expanded && visible.some(h => h.status === 'running') && (
        <div className="crew-foot">
          <button type="button" className="btn btn-ghost btn-sm" onClick={onStopAll}><StopIc />{t('helper.stopAll')}</button>
        </div>
      )}
      </div>
    </div>
  );
};
