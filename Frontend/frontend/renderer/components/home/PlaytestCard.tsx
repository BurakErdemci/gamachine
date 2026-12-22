import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm, glideHeight } from '../../lib/motion';
import { playFacts, playShows, type Outcome, type PlayCall, type PlayFacts } from '../../lib/playtest';
import { useArrival } from '../../lib/arrival';
import { ToolBlock } from './ToolBlock';
import { ZoomableImage } from './ZoomableImage';

type T = (key: TKey, values?: Record<string, string | number>) => string;

/** "1 dk 12 sn" / "1 min 12 s". */
export const spokenTime = (seconds: number, t: T): string => {
  const s = Math.max(1, Math.round(seconds));
  return s < 60 ? t('time.s', { s }) : s % 60 ? t('time.ms', { m: Math.floor(s / 60), s: s % 60 }) : t('time.m', { m: s / 60 });
};

const count = (f: PlayFacts, o: Outcome) => f.runs.filter(r => r.outcome === o).length;

/** One sentence for what the test showed. Wins are named only when the game itself said so. */
export function playHeadline(f: PlayFacts, t: T): string {
  if (f.failed && !playShows(f)) return t('play.failed');
  if (f.scenarios) {
    const all = f.scenarios.passed + f.scenarios.failed;
    return f.scenarios.failed ? t('play.scenariosSome', { n: all, k: f.scenarios.passed }) : t('play.scenariosAll', { n: all });
  }
  const n = f.runs.length;
  if (n) {
    const won = count(f, 'won');
    const lost = count(f, 'lost');
    const goal = count(f, 'goal');
    if (count(f, 'error')) return t('play.brokeIn', { n, k: count(f, 'error') });
    if (n === 1) return t(won ? 'play.wonOne' : lost ? 'play.lostOne' : goal ? 'play.goalOne' : f.bench ? 'play.benchOne' : 'play.timeOne');
    if (won || lost) return won === n ? t('play.wonAll', { n }) : t('play.wonSome', { n, k: won });
    if (goal) return goal === n ? t('play.goalAll', { n }) : t('play.goalSome', { n, k: goal });
    return t('play.timeAll', { n });
  }
  if (f.frames) return t('play.stepped');
  return t(f.shot ? 'play.looked' : 'play.opened');
}

/** The picture the test left on disk. Read through the same guarded channel as the preview panel; nothing is shown until it is decoded. */
function useShot(path: string | undefined, workspacePath?: string | null) {
  const [shot, setShot] = useState<{ path: string; url: string | null } | null>(null);
  useEffect(() => {
    if (!path) return;
    let gone = false;
    let url: string | null = null;
    const ipc = (window as any).ipc;
    void (async () => {
      const read = workspacePath ? await ipc?.invoke?.('read-image-file', path, workspacePath).catch(() => null) : null;
      if (gone) return;
      if (read?.data) {
        url = URL.createObjectURL(new Blob([read.data], { type: /\.png$/i.test(path) ? 'image/png' : 'image/jpeg' }));
        const image = new Image();
        image.src = url;
        await image.decode?.().catch(() => { URL.revokeObjectURL(url!); url = null; });
      }
      if (!gone) setShot({ path, url });
    })();
    return () => { gone = true; if (url) URL.revokeObjectURL(url); };
  }, [path, workspacePath]);
  // The last frame stays until the next one is ready, so the picture never blinks.
  return { url: shot?.url ?? null, waiting: !!path && shot?.path !== path };
}

const Pips: React.FC<{ facts: PlayFacts; busy: boolean }> = ({ facts, busy }) => {
  const { t } = useLang();
  const total = Math.max(facts.asked, facts.runs.length);
  if (total < 2) return null;
  return (
    <ol className="play-pips" aria-label={t('play.runs')}>
      {Array.from({ length: Math.min(total, 24) }, (_, i) => {
        const run = facts.runs[i];
        const state = run ? run.outcome : busy ? (i === facts.runs.length ? 'now' : 'next') : 'unknown';
        const said = run
          ? t('play.run', { n: i + 1, what: t(`play.o.${run.outcome}` as TKey) }) + (run.seconds ? ` · ${spokenTime(run.seconds, t)}` : '')
          : t('play.run', { n: i + 1, what: t(busy ? 'play.o.next' : 'play.o.unknown') });
        return <li key={i} data-o={state} title={said}><span className="sr-only">{said}</span></li>;
      })}
    </ol>
  );
};

/**
 * The agent playing the game, as one card instead of a row of tool names: a line while it opens the
 * game, then the runs as they end, the last frame and what the game reported. Every raw reply stays one
 * click away. It shows only what the tools sent.
 */
export const PlaytestCard: React.FC<{ calls: PlayCall[]; earlier?: PlayCall[]; live?: boolean; workspacePath?: string | null }> = ({ calls, earlier, live, workspacePath }) => {
  const { t } = useLang();
  // The stream writes a reply into the call it already has, so the calls are compared by what they hold.
  const held = calls.map(c => `${c.entry.id}:${c.entry.success}:${(c.entry.output ?? c.entry.summary ?? '').length}`).join();
  const facts = useMemo(() => playFacts(calls, earlier), [held]); // eslint-disable-line react-hooks/exhaustive-deps
  const { url, waiting } = useShot(facts.shot, workspacePath);
  const busy = !!live && facts.busy;
  const rows = calls[calls.length - 1]?.tool === 'play_run' || facts.runs.length > 0;
  const full = playShows(facts);
  const slot = useArrival<HTMLDivElement>();
  const inner = useRef<HTMLDivElement>(null);
  // It grows with what it learns; each growth opens at the reading pace instead of snapping.
  const tall = useRef<number | null>(null);
  useLayoutEffect(() => {
    const el = slot.current;
    if (!el || !inner.current) return;
    const now = inner.current.offsetHeight;
    const before = tall.current;
    tall.current = now;
    if (before === null || Math.abs(before - now) < 2 || calm()) return;
    const from = el.getAnimations().some(a => a.id === 'glide') ? el.offsetHeight : before;
    el.getAnimations().forEach(a => { if (a.id === 'glide') a.cancel(); });
    glideHeight(el, from, now);
  });

  const seconds = facts.runs.reduce((n, r) => n + (r.seconds ?? 0), 0);
  const played = facts.runs.length;
  const title = busy
    ? facts.asked > 1 ? t('play.nowRun', { k: Math.min(played + 1, facts.asked), n: facts.asked }) : t(facts.calls === 1 && !rows ? 'play.opening' : 'play.now')
    : playHeadline(facts, t);
  const small = [
    seconds ? t('play.gameTime', { sure: spokenTime(seconds, t) }) : null,
    facts.frames && !played ? t('play.frames', { n: facts.frames }) : null,
    facts.errors === 0 && !facts.cut ? t('play.clean') : facts.errors ? t('play.errors', { n: facts.errors }) : null,
    !busy && facts.cut ? t('play.cut', { k: played, n: facts.asked }) : null,
  ].filter(Boolean).join(' · ');
  const bad = !busy && (!!facts.failed || !!facts.errors || facts.runs.some(r => r.outcome === 'error') || !!facts.scenarios?.failed);

  return (
    <div ref={slot} className="play-slot" data-settling={waiting && full ? '' : undefined}>
      <div ref={inner} className="play" data-full={full || undefined} data-busy={busy || undefined} data-bad={bad || undefined} data-testid="playtest-card">
        <div className="play-main">
          {url && <div className="play-shot"><ZoomableImage src={url} name={t('play.shot')} alt={t('play.shot')} /></div>}
          <div className="play-text">
            <span className="tag-cut">{t(busy ? 'play.tagNow' : 'play.tag')}</span>
            <p className="play-title" role="status">{title}</p>
            <Pips facts={facts} busy={busy} />
            {small && <p className="play-small num">{small}</p>}
            {(facts.failed || facts.firstError) && !busy && <p className="play-error">{stripBidi(facts.failed || facts.firstError || '')}</p>}
            {full && facts.state.length > 0 && (
              <dl className="play-state">
                {facts.state.slice(0, 4).map(([k, v]) => <div key={k}><dt>{stripBidi(k)}</dt><dd className="num">{stripBidi(v)}</dd></div>)}
              </dl>
            )}
          </div>
        </div>
        <details className="play-steps fold-host">
          <summary>{t('play.steps', { n: calls.length })}<svg className="ic ic-sm tool-chev" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg></summary>
          <div className="fold"><div className="fold-in">
            <ol className="tool-steps">
              {calls.map(({ entry }, i) => <ToolBlock key={entry.id || i} tool={entry.tool} args={entry.args} summary={entry.summary} success={entry.success} output={entry.output} />)}
            </ol>
          </div></div>
        </details>
      </div>
    </div>
  );
};
