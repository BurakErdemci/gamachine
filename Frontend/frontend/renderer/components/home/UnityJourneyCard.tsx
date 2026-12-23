import React, { useEffect, useState } from 'react';

import { useLang, type LangContextValue } from '../../lib/i18n';
import type { JourneyAction, UnityJourney } from '../../lib/unityJourney';

type TKey = Parameters<LangContextValue['t']>[0];

const STEPS: TKey[] = ['uj.stepProject', 'uj.stepUnity', 'uj.stepLink'];
const ACTIONS: Record<JourneyAction, TKey> = {
  launch: 'uj.actLaunch', beside: 'uj.actBeside', install: 'uj.actInstall', retry: 'uj.actRetry', focus: 'uj.actFocus', project: 'uj.actProject',
};
const STROKES = [0, 1, 2, 3, 4, 5, 6, 7];

/** m:ss, or h:mm:ss past an hour. */
export const elapsedClock = (ms: number) => {
  const s = Math.max(0, Math.floor(ms / 1000));
  const mmss = `${Math.floor(s / 60) % 60}:${String(s % 60).padStart(2, '0')}`;
  return s >= 3600 ? `${Math.floor(s / 3600)}:${mmss.padStart(5, '0')}` : mmss;
};

/** The running time of a step; only it re-renders every second. */
export const JourneyClock: React.FC<{ since: number }> = ({ since }) => {
  const [, tick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => tick(n => n + 1), 1000);
    return () => clearInterval(id);
  }, []);
  return <span className="uj-clock">{elapsedClock(Date.now() - since)}</span>;
};

/**
 * The switch in slow motion: the same track, plug and slanted strokes, stretched over the three things
 * that must happen. The plug stands where the connection really is and lands at the right end with it.
 */
export const JourneyRail: React.FC<{ step: UnityJourney['step']; tone: UnityJourney['tone'] }> = ({ step, tone }) => {
  const { t } = useLang();
  return (
    <div className="uj-way" data-step={step} data-tone={tone}>
      <div className="uj-rail" aria-hidden="true">
        {STEPS.map((key, i) => (
          <span key={key} className="uj-leg" data-leg={i < step ? 'done' : i === step ? 'now' : 'next'}>
            {STROKES.map(n => <i key={n} style={{ '--n': n + i * STROKES.length, '--m': n } as React.CSSProperties} />)}
          </span>
        ))}
        <span className="uj-knob">
          <svg className="ic" viewBox="0 0 20 20"><path d="M7.5 2.5v4M12.5 2.5v4M5 6.5h10v3.2a5 5 0 01-10 0zM10 14.7v2.8" /></svg>
        </span>
      </div>
      <ol className="uj-legs">
        {STEPS.map((key, i) => (
          <li key={key} data-leg={i < step ? 'done' : i === step ? 'now' : 'next'} aria-current={i === step ? 'step' : undefined}>{t(key)}</li>
        ))}
      </ol>
    </div>
  );
};

interface UnityJourneyCardProps {
  id: string;
  journey: UnityJourney;
  /** The package went into the project with this press: the card names it until it leaves. */
  packageAdded: boolean;
  onAction: (action: JourneyAction) => void;
  onCancel: () => void;
  onFold: () => void;
}

export const UnityJourneyCard: React.FC<UnityJourneyCardProps> = ({ id, journey, packageAdded, onAction, onCancel, onFold }) => {
  const { t } = useLang();
  const { step, tone, title, body, values, lines, since, action, secondaryAction } = journey;
  return (
    <section className="uj" id={id} tabIndex={-1} data-tone={tone} data-testid="unity-journey" aria-label={t('uj.region')}>
      <JourneyRail step={step} tone={tone} />
      <div className="uj-say">
        {/* The sentence is announced, the running clock beside it is not. */}
        <div role="status">
          <p className="uj-title">{t(title, values)}</p>
          {body && <p className="uj-body">{t(body, values)}</p>}
        </div>
        {since !== null && tone === 'go' && <JourneyClock since={since} />}
      </div>
      {lines.length > 0 && <div className="uj-lines" data-code={lines.some(l => /\): error /.test(l)) || undefined}>{lines.map(line => <p key={line}>{line}</p>)}</div>}
      {packageAdded && tone === 'go' && step > 0 && (
        <p className="uj-note" title={t('uj.addedPath')}>
          <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M4.5 10.5l3.5 3.5 7.5-8" /></svg>
          <span>{t('uj.added')}</span>
        </p>
      )}
      {tone !== 'done' && (
        <div className="uj-foot">
          <button type="button" className="uj-quit" title={t('uj.cancelHint')} onClick={onCancel}>{t('uj.cancel')}</button>
          {action && (
            <button type="button" className="btn btn-primary uj-act" data-testid="unity-journey-action" onClick={() => onAction(action)}>
              {t(ACTIONS[action], values)}
            </button>
          )}
          {secondaryAction && (
            <button type="button" className="btn uj-act" onClick={() => onAction(secondaryAction)}>
              {t(ACTIONS[secondaryAction], values)}
            </button>
          )}
          <button type="button" className="uj-fold" aria-label={t('uj.fold')} title={t('uj.fold')} onClick={onFold}>
            <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M5.5 12.5L10 8l4.5 4.5" /></svg>
          </button>
        </div>
      )}
    </section>
  );
};
