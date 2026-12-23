import React, { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useDialogKeys } from '../../hooks/useDialogKeys';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm, glideHeight } from '../../lib/motion';
import { playFacts, playShows, type Outcome, type PlayCall, type PlayFacts } from '../../lib/playtest';
import { NewsContext, useArrival } from '../../lib/arrival';
import { knownSize, readSize } from '../../lib/imageSize';
import { ToolBlock } from './ToolBlock';
import { ZoomableImage } from './ZoomableImage';

type T = (key: TKey, values?: Record<string, string | number>) => string;

/** "1 dk 12 sn" / "1 min 12 s". */
export const spokenTime = (seconds: number, t: T): string => {
  const s = Math.max(1, Math.round(seconds));
  return s < 60 ? t('time.s', { s }) : s % 60 ? t('time.ms', { m: Math.floor(s / 60), s: s % 60 }) : t('time.m', { m: s / 60 });
};

const count = (f: PlayFacts, o: Outcome) => f.runs.filter(r => r.outcome === o).length;

function headlineReportsMissingRuns(f: PlayFacts): boolean {
  return f.asked > f.runs.length && !f.scenarios && (f.runs.length > 0 || (!f.frames && !f.shot && !f.failed));
}

/** One sentence for what the test showed. Wins are named only when the game itself said so. */
export function playHeadline(f: PlayFacts, t: T): string {
  if (f.failed && !playShows(f)) return t('play.failed');
  if (f.scenarios) {
    const { passed, failed } = f.scenarios;
    if (passed === null) return t('play.scenariosMissing');
    if (failed === null) return t('play.scenariosPartial', { k: passed });
    const all = passed + failed;
    return failed ? t('play.scenariosSome', { n: all, k: passed }) : t('play.scenariosAll', { n: all });
  }
  const n = f.runs.length;
  const won = count(f, 'won');
  const lost = count(f, 'lost');
  const errors = count(f, 'error');
  const stopped = count(f, 'stopped');
  const missing = headlineReportsMissingRuns(f);
  if (stopped) {
    let title: string;
    if (errors) title = t('play.brokeIn', { n, k: errors });
    else if (n > 1) title = t('play.stoppedSome', { n, k: stopped });
    else title = t(f.bench ? 'play.benchStopped' : 'play.stoppedOne');
    return [
      title,
      won ? t('play.wonSome', { n, k: won }) : null,
      lost ? t('play.lostCount', { k: lost }) : null,
      missing ? t('play.partial', { n: f.asked, k: n }) : null,
    ].filter(Boolean).join(' · ');
  }
  if (missing) {
    if (!n) return t('play.noRunResult');
    return won || lost
      ? t('play.partialWins', { n: f.asked, k: n, w: won })
      : t('play.partial', { n: f.asked, k: n });
  }
  if (n) {
    const goal = count(f, 'goal');
    if (errors) return t('play.brokeIn', { n, k: errors });
    if (n === 1) return t(won ? 'play.wonOne' : lost ? 'play.lostOne' : goal ? 'play.goalOne' : f.bench ? 'play.benchOne' : 'play.timeOne');
    if (won || lost) return won === n ? t('play.wonAll', { n }) : t('play.wonSome', { n, k: won });
    if (goal) return goal === n ? t('play.goalAll', { n }) : t('play.goalSome', { n, k: goal });
    return t('play.timeAll', { n });
  }
  if (f.frames) return t('play.stepped');
  if (f.moreShots.length) return t('play.lookedMany', { n: f.moreShots.length + 1 });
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
        await readSize(path, url);
      }
      if (!gone) setShot({ path, url });
    })();
    return () => { gone = true; if (url) URL.revokeObjectURL(url); };
  }, [path, workspacePath]);
  // The last frame stays until the next one is ready, so the picture never blinks.
  return { url: shot?.url ?? null, waiting: !!path && shot?.path !== path };
}

function PlaytestGallery({ paths, firstUrl, workspacePath }: { paths: string[]; firstUrl: string; workspacePath?: string | null }) {
  const { t } = useLang();
  const opener = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const close = useCallback(() => {
    setOpen(false);
    opener.current?.focus();
  }, []);
  const label = t('play.pictureOf', { k: 1, n: paths.length });
  return (
    <>
      <button ref={opener} className="chat-zoom-image" type="button"
        aria-label={t('chat.image.enlarge', { name: label })} onClick={() => setOpen(true)}>
        <img src={firstUrl} alt={label} />
      </button>
      {open && <PlaytestLightbox paths={paths} firstUrl={firstUrl} workspacePath={workspacePath} onClose={close} />}
    </>
  );
}

function PlaytestLightbox({ paths, firstUrl, workspacePath, onClose }: {
  paths: string[]; firstUrl: string; workspacePath?: string | null; onClose: () => void;
}) {
  const { t } = useLang();
  const panel = useRef<HTMLDivElement>(null);
  const close = useRef<HTMLButtonElement>(null);
  const [page, setPage] = useState(0);
  const total = paths.length;
  const index = Math.min(page, total - 1);
  const move = useCallback((by: number) => {
    setPage(current => Math.max(0, Math.min(total - 1, Math.min(current, total - 1) + by)));
  }, [total]);
  const navigate = useCallback((event: KeyboardEvent) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    move(event.key === 'ArrowLeft' ? -1 : 1);
  }, [move]);
  useDialogKeys(panel, close, onClose, navigate);
  const label = t('play.pictureOf', { k: index + 1, n: total });
  return createPortal(
    <div ref={panel} className="chat-img-lightbox play-lightbox" role="dialog" aria-modal="true" aria-label={t('play.pictures')}
      onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
      <button ref={close} className="chat-img-close" type="button" aria-label={t('chat.image.close')} onClick={onClose}>×</button>
      {index === 0
        ? <img src={firstUrl} alt={label} />
        : <LightboxPicture key={paths[index]} path={paths[index]} workspacePath={workspacePath} label={label} />}
      <div className="play-lightbox-nav">
        <button type="button" className="chat-img-close" aria-label={t('play.previousPicture')} disabled={index === 0} onClick={() => move(-1)}>‹</button>
        <span className="num" aria-live="polite" aria-label={label}>{index + 1} / {total}</span>
        <button type="button" className="chat-img-close" aria-label={t('play.nextPicture')} disabled={index === total - 1} onClick={() => move(1)}>›</button>
      </div>
    </div>,
    document.body,
  );
}

function LightboxPicture({ path, workspacePath, label }: { path: string; workspacePath?: string | null; label: string }) {
  const { t } = useLang();
  const { url, waiting } = useShot(path, workspacePath);
  return url ? <img src={url} alt={label} /> : <p role="status">{t(waiting ? 'chat.image.loading' : 'chat.image.failed')}</p>;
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

/** A card opens with its picture in it; a picture slower than this comes into the room kept for it. */
const PICTURE_MS = 700;
/** Width by height of the picture's room: never taller than 260 px at its full width of 296. */
const LOWEST = 296 / 260;

/** From (dx, dy) and `scale` to rest: down first, then to the left, so the title goes round the tag and not over it. `hidden` px at its end, which the line had no room for, come out on the way. */
const carry = (dx: number, dy: number, scale: number, hidden: number): Keyframe[] => {
  const soft = (t: number) => { const c = Math.min(1, Math.max(0, t)); return c * c * (3 - 2 * c); };
  return Array.from({ length: 17 }, (_, i) => {
    const down = soft(i / 16 / 0.55);
    const left = soft((i / 16 - 0.3) / 0.7);
    return { transformOrigin: '0 0', transform: `translate(${dx * (1 - left)}px, ${dy * (1 - down)}px) scale(${scale + (1 - scale) * left})`, ...(hidden > 1 ? { clipPath: `inset(-4px ${hidden * (1 - left)}px -4px -4px)` } : {}) };
  });
};

/** What the line already shows goes to its new place when the line becomes a card, and is seen all the way. */
const CARRIED = ['.tag-cut', '.play-title', '.play-pips', '.play-small'];
function useCarry(slot: React.RefObject<HTMLElement>, full: boolean) {
  const at = useRef(new Map<string, { x: number; y: number; size: number; width: number }>());
  const was = useRef(full);
  useLayoutEffect(() => {
    const el = slot.current;
    if (!el) return;
    const base = el.getBoundingClientRect();
    const turned = full && !was.current && !calm();
    was.current = full;
    const carried = new Set<Element>();
    for (const part of CARRIED) {
      const word = el.querySelector<HTMLElement>(part);
      if (!word) continue;
      const r = word.getBoundingClientRect();
      const now = { x: r.left - base.left, y: r.top - base.top, size: parseFloat(getComputedStyle(word).fontSize) || 1, width: word.offsetWidth };
      const from = at.current.get(part);
      at.current.set(part, now);
      if (!turned || !from) continue;
      carried.add(word);
      // The title is bolder on the card: it starts as wide as it was, or it would touch the marks beside it.
      const size = from.size / now.size;
      const fit = from.width / (now.width || 1);
      const scale = fit < size && fit > size * 0.8 ? fit : size;
      word.animate(carry(from.x - now.x, from.y - now.y, scale, now.width - from.width / scale), { duration: 320 });
    }
    if (turned) el.querySelectorAll('.play-text > *').forEach(part => !carried.has(part) && part.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, delay: 140, easing: 'ease-out', fill: 'backwards' }));
  });
}

/**
 * The agent playing the game, as one card instead of a row of tool names: a line while it opens the
 * game, then the runs as they end, the last frame and what the game reported. Every raw reply stays one
 * click away. It shows only what the tools sent.
 */
export const PlaytestCard: React.FC<{ calls: PlayCall[]; earlier?: PlayCall[]; live?: boolean; workspacePath?: string | null }> = ({ calls, earlier, live, workspacePath }) => {
  const { t } = useLang();
  const facts = useMemo(() => playFacts(calls, earlier), [calls, earlier]);
  const { url, waiting } = useShot(facts.shot, workspacePath);
  const news = useContext(NewsContext);
  const busy = !!live && facts.busy;
  const rows = calls[calls.length - 1]?.tool === 'play_run' || facts.runs.length > 0;
  const shows = playShows(facts);
  // From the line to the card in one step, with the picture already in hand.
  const [late, setLate] = useState(!news.current);
  const card = useRef(false);
  if (shows && (!waiting || late)) card.current = true;
  const full = shows && card.current;
  useEffect(() => {
    if (!shows || card.current) return;
    const id = setTimeout(() => setLate(true), PICTURE_MS);
    return () => clearTimeout(id);
  }, [shows]);
  // The room keeps the shape of the first picture; a later one of another shape fits itself into it whole.
  const shape = useRef<number | null>(null);
  const size = url && facts.shot ? knownSize(facts.shot) : null;
  if (size) shape.current ??= Math.max(LOWEST, size.w / size.h);
  const slot = useArrival<HTMLDivElement>();
  const inner = useRef<HTMLDivElement>(null);
  useCarry(slot, full);
  const drawn = full && !!url;
  useLayoutEffect(() => {
    if (drawn && news.current && !calm()) slot.current?.querySelector('.play-shot')?.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' });
  }, [drawn]); // eslint-disable-line react-hooks/exhaustive-deps
  // It grows with what it learns; each growth opens at the reading pace instead of snapping.
  const tall = useRef<number | null>(null);
  const had = useRef(drawn);
  useLayoutEffect(() => {
    const el = slot.current;
    const fresh = drawn && !had.current;
    had.current = drawn;
    if (!el || !inner.current) return;
    const now = inner.current.offsetHeight;
    const before = tall.current;
    tall.current = now;
    if (before === null || Math.abs(before - now) < 2 || calm()) return;
    const from = el.getAnimations().some(a => a.id === 'glide') ? el.offsetHeight : before;
    el.getAnimations().forEach(a => { if (a.id === 'glide') a.cancel(); });
    const move = glideHeight(el, from, now);
    if (!full || !move) return;
    // The number of steps stands on the card's lower edge and rides it, and a new picture is uncovered behind it.
    const timing = { duration: Number(move.effect?.getTiming().duration) || 0, easing: move.effect?.getTiming().easing };
    const steps = el.querySelector<HTMLDetailsElement>('.play-steps');
    if (steps && !steps.open) steps.animate([{ transform: `translateY(${from - now}px)` }, { transform: 'none' }], timing);
    if (fresh && now > from) el.querySelector('.play-shot')?.animate([{ clipPath: `inset(0 0 ${now - from}px 0)` }, { clipPath: 'inset(0 0 0 0)' }], timing);
  });

  const seconds = facts.runs.reduce((n, r) => n + (r.seconds ?? 0), 0);
  const played = facts.runs.length;
  const missingRuns = facts.asked > played;
  const missingScenarios = facts.scenarios?.passed === null || facts.scenarios?.failed === null;
  const title = busy
    ? facts.asked > 1 ? t('play.nowRun', { k: Math.min(played + 1, facts.asked), n: facts.asked }) : t(facts.calls === 1 && !rows ? 'play.opening' : 'play.now')
    : playHeadline(facts, t);
  const small = [
    seconds ? t('play.gameTime', { sure: spokenTime(seconds, t) }) : null,
    facts.frames && !played ? t('play.frames', { n: facts.frames }) : null,
    facts.errors === 0 && !missingRuns && !missingScenarios ? t('play.clean') : facts.errors ? t('play.errors', { n: facts.errors }) : null,
    !busy && missingRuns && !headlineReportsMissingRuns(facts) ? t('play.cut', { k: played, n: facts.asked }) : null,
  ].filter(Boolean).join(' · ');
  const motionCount = facts.motionFaults.reduce((total, fault) => total + fault.count, 0);
  const motionKinds = [...new Set(facts.motionFaults.map(fault => fault.kind))];
  const motionLabels = motionKinds.map(kind => t(`play.motion.${kind}`)).join(', ');
  const motionDetail = [...new Set(facts.motionFaults.map(fault => stripBidi(fault.message)))].join('\n');
  const bad = !busy && (!!facts.failed || !!facts.errors || facts.runs.some(r => r.outcome === 'error' || !!r.errors) || !!facts.scenarios?.failed);

  return (
    <div ref={slot} className="play-slot" data-settling={waiting && shows ? '' : undefined}>
      <div ref={inner} className="play" data-full={full || undefined} data-busy={busy || undefined} data-bad={bad || undefined} data-testid="playtest-card">
        <div className="play-main">
          <div className="play-text">
            <span className="tag-cut">{t(busy ? 'play.tagNow' : 'play.tag')}</span>
            <p className="play-title" role="status">{title}</p>
            <Pips facts={facts} busy={busy} />
            {small && <p className="play-small num">{small}</p>}
            {motionCount > 0 && (
              <p className="play-small" title={motionDetail}>
                {t(motionCount === 1 ? 'play.motionOne' : 'play.motionMany', { n: motionCount, kinds: motionLabels })}
              </p>
            )}
            {(facts.failed || facts.firstError) && !busy && <p className="play-error">{stripBidi(facts.failed || facts.firstError || '')}</p>}
            {full && facts.state.length > 0 && (
              <dl className="play-state">
                {facts.state.slice(0, 4).map(([k, v]) => <div key={k}><dt>{stripBidi(k)}</dt><dd className="num">{stripBidi(v)}</dd></div>)}
              </dl>
            )}
          </div>
          {drawn && url && (
            <div className="play-shot" style={{ aspectRatio: shape.current ?? undefined }}>
              {facts.shot && facts.moreShots.length > 0 && !waiting
                ? <PlaytestGallery key={facts.shot} paths={[facts.shot, ...facts.moreShots]} firstUrl={url} workspacePath={workspacePath} />
                : <ZoomableImage src={url} name={t('play.shot')} alt={t('play.shot')} />}
            </div>
          )}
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
