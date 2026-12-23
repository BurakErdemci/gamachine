import React, { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm, glideHeight } from '../../lib/motion';
import { playFacts, playShows, type Outcome, type PlayCall, type PlayFacts } from '../../lib/playtest';
import { NewsContext, useArrival } from '../../lib/arrival';
import { knownSize } from '../../lib/imageSize';
import { scriptPlay } from '../../lib/playtest-script';
import { FilmStrip, PlaytestGallery, stripOf, useNear, useShot, useShots } from './PlayPictures';
import { ScriptBlock, scriptVerdict } from './ScriptBlock';
import { ToolBlock } from './ToolBlock';
import { ZoomableImage } from './ZoomableImage';

type T = (key: TKey, values?: Record<string, string | number>) => string;

/** "1 dk 12 sn" / "1 min 12 s". */
export const spokenTime = (seconds: number, t: T): string => {
  const s = Math.max(1, Math.round(seconds));
  return s < 60 ? t('time.s', { s }) : s % 60 ? t('time.ms', { m: Math.floor(s / 60), s: s % 60 }) : t('time.m', { m: s / 60 });
};

const count = (f: PlayFacts, o: Outcome) => f.runs.filter(r => r.outcome === o).length;

/** The runs are over or on their way, but none of their rows is here: said as it is, not as a missing result. */
const runsUnseen = (f: PlayFacts) => !f.runs.length && (f.finished > 0 || f.launched > 0);

function headlineReportsMissingRuns(f: PlayFacts): boolean {
  return !runsUnseen(f) && f.asked > f.runs.length && !f.scenarios && (f.runs.length > 0 || (!f.frames && !f.shot && !f.failed));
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
  if (!n && f.finished) return f.finished > 1 ? t(f.bench ? 'play.benchMany' : 'play.timeAll', { n: f.finished }) : t(f.bench ? 'play.benchOne' : 'play.played');
  if (!n && f.launched) return f.launched > 1 ? t('play.launched', { n: f.launched }) : t('play.launchedOne');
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
  if (f.scripted?.ran) return t('play.played');
  if (f.frames || f.scripted?.stepped) return t('play.stepped');
  if (f.moreShots.length) return t('play.lookedMany', { n: f.moreShots.length + 1 });
  return t(f.shot ? 'play.looked' : 'play.opened');
}

const Pips: React.FC<{ facts: PlayFacts; busy: boolean }> = ({ facts, busy }) => {
  const { t } = useLang();
  const total = Math.max(facts.asked, facts.runs.length);
  if (total < 2 || !busy && !facts.runs.length && facts.launched) return null;
  const over = facts.finished >= total;
  return (
    <ol className="play-pips" aria-label={t('play.runs')}>
      {Array.from({ length: Math.min(total, 24) }, (_, i) => {
        const run = facts.runs[i];
        const state = run ? run.outcome : busy ? (i === facts.runs.length ? 'now' : 'next') : over ? 'over' : 'unknown';
        const said = run
          ? t('play.run', { n: i + 1, what: t(`play.o.${run.outcome}` as TKey) }) + (run.seconds ? ` · ${spokenTime(run.seconds, t)}` : '')
          : t('play.run', { n: i + 1, what: t(busy ? 'play.o.next' : over ? 'play.o.over' : 'play.o.unknown') });
        return <li key={i} data-o={state} title={said}><span className="sr-only">{said}</span></li>;
      })}
    </ol>
  );
};

/** When each running program was first seen here: a chat that is left and opened again goes on counting. */
const began = new Map<string, number>();
const Since: React.FC<{ id: string }> = ({ id }) => {
  const { t } = useLang();
  if (!began.has(id)) began.set(id, Date.now());
  const [now, setNow] = useState(Date.now);
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, []);
  return <>{spokenTime((now - began.get(id)!) / 1000, t)}</>;
};

/** How long each frame of a new film stands on the stage when it is shown once. */
const FRAME_MS = 640;
/**
 * New frames of a test that has moved on in time go over the stage once, in their order, and it comes to
 * rest on the last. A frame the user picks stays. Returns the frame on the stage, undefined for the resting one.
 */
function useFilm(strip: string[], urls: ReadonlyMap<string, string | null>, ready: boolean, moves: boolean) {
  const news = useContext(NewsContext);
  const [on, setOn] = useState<string>();
  const seen = useRef(new Set<string>());
  const timer = useRef(0);
  const loaded = strip.filter(path => urls.get(path));
  const whole = strip.every(path => urls.has(path));
  useEffect(() => {
    if (!ready || !whole) return;
    const fresh = loaded.filter(path => !seen.current.has(path));
    fresh.forEach(path => seen.current.add(path));
    if (fresh.length < 3 || !moves || !news.current || calm()) return;
    clearInterval(timer.current);
    let i = 0;
    setOn(fresh[0]);
    timer.current = window.setInterval(() => {
      if (++i < fresh.length) setOn(fresh[i]);
      else { clearInterval(timer.current); setOn(undefined); }
    }, FRAME_MS);
  }, [loaded.join('\n'), whole, ready]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { clearInterval(timer.current); seen.current.clear(); }, []);
  return [on && urls.get(on) ? on : undefined, (path: string) => { clearInterval(timer.current); setOn(path); }] as const;
}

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
export const PlaytestCard: React.FC<{ calls: PlayCall[]; earlier?: PlayCall[]; live?: boolean; workspacePath?: string | null; onOpenFile?: (path: string) => void }> = ({ calls, earlier, live, workspacePath, onOpenFile }) => {
  const { t } = useLang();
  const facts = useMemo(() => playFacts(calls, earlier), [calls, earlier]);
  const slot = useArrival<HTMLDivElement>();
  const near = useNear(slot);
  const { url: restUrl, waiting } = useShot(facts.shot, workspacePath, near);
  const news = useContext(NewsContext);
  const busy = !!live && facts.busy;
  const newest = calls[calls.length - 1];
  const rows = newest?.tool === 'play_run' || newest?.tool === 'run_script' || facts.runs.length > 0;
  const running = busy && newest?.tool === 'run_script' && newest.entry.success === undefined ? newest.entry.id : undefined;
  // A test that ended in a program that stopped: its own sentence says where and what stays.
  const stop = useMemo(() => {
    const reply = newest?.tool === 'run_script' ? scriptPlay(newest.entry)?.reply : null;
    const verdict = reply && !reply.finished ? scriptVerdict(reply, t as any) : null;
    return verdict ? [verdict.head, verdict.tail].filter(Boolean).join(' ') : null;
  }, [newest, newest?.entry.output, t]); // eslint-disable-line react-hooks/exhaustive-deps
  // Without a picture or a result there is one sentence to say, and a line says it.
  const shows = playShows(facts) && (facts.reel.length > 0 || facts.runs.length > 0 || facts.motionFaults.length > 0 || !!facts.scenarios || facts.state.length > 0 || !!stop);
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
  // Three pictures or more are a film: a strip under the stage.
  const reel = useMemo(() => facts.reel.map(shot => shot.path), [facts]);
  const strip = reel.length > 2 ? stripOf(reel, busy) : [];
  const urls = useShots(strip, workspacePath, { near });
  const [on, pick] = useFilm(strip, urls, full && !waiting, facts.runs.length > 0 || !!facts.frames || !!facts.scripted?.stepped || !!facts.scripted?.ran);
  // The resting picture may be gone from the disk while others are there.
  const stage = on ?? (restUrl !== null ? facts.shot : waiting ? undefined : [...strip].reverse().find(path => urls.get(path) != null));
  const url = (stage && stage !== facts.shot && urls.get(stage)) || (restUrl ?? (stage && urls.get(stage)) ?? null);
  const at = facts.reel.find(shot => shot.path === stage)?.frame;
  // Where the game is played by hand the stage is wide from its first picture: it does not change size as others come.
  const wide = useRef(false);
  if (strip.length || facts.scripted || facts.frames) wide.current = true;
  const size = url && facts.shot ? knownSize(facts.shot) : null;
  if (size) shape.current ??= Math.max(LOWEST, size.w / size.h);
  const inner = useRef<HTMLDivElement>(null);
  useCarry(slot, full);
  const drawn = full && url !== null;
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
    !busy && !seconds && facts.scripted?.seconds ? t('play.took', { sure: spokenTime(facts.scripted.seconds, t) }) : null,
    reel.length > 2 && title !== t('play.lookedMany', { n: reel.length }) ? t('play.pictureCount', { n: reel.length }) : null,
    !busy && !played && facts.finished ? t('play.long') : null,
    facts.errors === 0 && !running && !missingRuns && !missingScenarios ? t('play.clean') : facts.errors ? t('play.errors', { n: facts.errors }) : null,
    !busy && missingRuns && !headlineReportsMissingRuns(facts) && !runsUnseen(facts) ? t('play.cut', { k: played, n: facts.asked }) : null,
  ].filter((fact): fact is string => !!fact);
  const motionCount = facts.motionFaults.reduce((total, fault) => total + fault.count, 0);
  const motionKinds = [...new Set(facts.motionFaults.map(fault => fault.kind))];
  const motionLabels = motionKinds.map(kind => t(`play.motion.${kind}`)).join(', ');
  const motionDetail = [...new Set(facts.motionFaults.map(fault => stripBidi(fault.message)))].join('\n');
  const bad = !busy && (!!facts.failed || !!stop || !!facts.errors || facts.runs.some(r => r.outcome === 'error' || !!r.errors) || !!facts.scenarios?.failed);

  return (
    <div ref={slot} className="play-slot" data-settling={waiting && shows ? '' : undefined}>
      <div ref={inner} className="play" data-wide={wide.current || undefined} data-full={full || undefined} data-busy={busy || undefined} data-bad={bad || undefined} data-testid="playtest-card">
        <div className="play-main">
          <div className="play-text">
            <span className="tag-cut">{t(busy ? 'play.tagNow' : 'play.tag')}</span>
            <p className="play-title" role="status">{title}</p>
            <Pips facts={facts} busy={busy} />
            {(small.length > 0 || running) && (
              <p className="play-small num">
                {[...small, ...(running ? [<Since key="since" id={running} />] : [])].map((fact, i) => <React.Fragment key={i}>{i > 0 && ' · '}<span className="play-fact">{fact}</span></React.Fragment>)}
              </p>
            )}
            {motionCount > 0 && (
              <p className="play-small" title={motionDetail}>
                {t(motionCount === 1 ? 'play.motionOne' : 'play.motionMany', { n: motionCount, kinds: motionLabels })}
              </p>
            )}
            {(facts.failed || facts.firstError || stop) && !busy && <p className="play-error">{stripBidi(facts.failed || facts.firstError || stop || '')}</p>}
            {full && facts.state.length > 0 && (
              <dl className="play-state">
                {facts.state.slice(0, 4).map(([k, v]) => <div key={k}><dt>{stripBidi(k)}</dt><dd className="num">{stripBidi(v)}</dd></div>)}
              </dl>
            )}
            {full && strip.length > 0 && at !== undefined && <p className="play-at num">{t('play.frameAt', { n: at })}</p>}
          </div>
          {drawn && (
            <div className="play-shot" style={{ aspectRatio: shape.current ?? undefined }}>
              {stage && strip.length > 0 && (on || !waiting)
                ? <PlaytestGallery paths={reel} at={Math.max(0, reel.indexOf(stage))} firstUrl={url} workspacePath={workspacePath} />
                : facts.shot && facts.moreShots.length > 0 && !waiting
                ? <PlaytestGallery paths={[facts.shot, ...facts.moreShots]} firstUrl={url} workspacePath={workspacePath} />
                : url && <ZoomableImage src={url} name={t('play.shot')} alt={t('play.shot')} />}
            </div>
          )}
        </div>
        {full && strip.length > 0 && <FilmStrip paths={strip} all={reel} urls={urls} on={stage} onPick={pick} />}
        <details className="play-steps fold-host">
          <summary>{t('play.steps', { n: calls.length })}<svg className="ic ic-sm tool-chev" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg></summary>
          <div className="fold"><div className="fold-in">
            <ol className="tool-steps">
              {calls.map(({ tool, entry }, i) => tool === 'run_script'
                ? <li key={entry.id || i} className="play-script"><ScriptBlock args={entry.args} output={entry.output} success={entry.success} live={live} onOpenFile={onOpenFile} /></li>
                : <ToolBlock key={entry.id || i} tool={entry.tool} args={entry.args} summary={entry.summary} success={entry.success} output={entry.output} />)}
            </ol>
          </div></div>
        </details>
      </div>
    </div>
  );
};
