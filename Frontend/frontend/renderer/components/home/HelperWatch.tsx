import React, { useEffect, useLayoutEffect, useReducer, useRef } from 'react';
import { flushSync } from 'react-dom';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { NewsContext, useArrival, useNews } from '../../lib/arrival';
import { calm, gliding, holdRoom } from '../../lib/motion';
import { isScriptTool } from '../../lib/scriptReply';
import { castOf, helperDoing, missedSteps, numbersOf, type Cast, type Doing } from '../../lib/robotPhase';
import type { Helper } from '../../hooks/home/useHelpers';
import { Robot } from '../robot/Robot';
import { stage, type Rig } from '../robot/stage';
import { NOD, SEND } from '../robot/poses';
import { usePaced } from '../robot/usePaced';
import { PlaytestGallery, useLightbox, useShots, type OpenPicture } from './PlayPictures';
import { StepText, useSteady } from './NowLine';

/** The newest picture that can be shown: one that was refused or is gone gives way to the one before it. */
const TRIED = 3;
/** At most this many helpers have a picture in the chat; every one of them has its robot. */
export const WATCH_MOST = 3;

const CLI_NAME: Record<Cast, string> = {
  claude: 'Claude Code', codex: 'Codex', antigravity: 'Antigravity', copilot: 'Copilot', cursor: 'Cursor', opencode: 'OpenCode', kimi: 'Kimi Code', other: '',
};

const Shot: React.FC<{ helper: Helper; workspacePath?: string | null; onShow: (picture: OpenPicture) => void }> = ({ helper, workspacePath, onShow }) => {
  const all = (helper.pictures ?? []).map(p => p.path);
  // The picture on the page stays until a newer one is in hand, even when the list has forgotten it.
  const held = useRef<string>();
  const newest = all.slice(-TRIED);
  const urls = useShots(held.current && !newest.includes(held.current) ? [held.current, ...newest] : newest, workspacePath);
  const path = [...newest].reverse().find(p => urls.get(p)) ?? (held.current && urls.get(held.current) ? held.current : undefined);
  useEffect(() => { if (path) held.current = path; }, [path]);
  if (!path) return null;
  return <ShotPlace id={helper.agent_id} path={path} url={urls.get(path)!} paths={(all.includes(path) ? all : [...all, path]).filter(p => urls.get(p) !== null)} workspacePath={workspacePath} onShow={onShow} />;
};

/** The game as its player saw it last: a still picture that opens its place once and then only changes what is in it. */
const ShotPlace: React.FC<{ id: string; path: string; url: string; paths: string[]; workspacePath?: string | null; onShow: (picture: OpenPicture) => void }> = ({ id, path, url, paths, workspacePath, onShow }) => {
  const place = useArrival<HTMLDivElement>();
  return (
    <div ref={place} className="watch-shot" data-testid={`helper-watch-${id}`}>
      <PlaytestGallery onShow={onShow} paths={paths} at={paths.indexOf(path)} firstUrl={url} workspacePath={workspacePath} />
    </div>
  );
};

/** The body of the chat's own agent on the last line of this thread. */
const leadOf = (el: Element | null): Rig | undefined => stage.rigOf(el?.closest('.thread-col')?.querySelector('[data-robot="lead"]'));
/** It was just set going: only then it is seen coming, not when a chat with helpers at work is opened. */
const FRESH_S = 8;
const isFresh = (h: Helper) => h.status === 'running' && !!h.progress && (h.progress.elapsed_s ?? 0) <= FRESH_S;
/** The bow a helper makes at the end of its work, before it goes. */
const LAST_LOOK_MS = { done: 1200, fail: 1500, stop: 1100 } as const;

/** What it does now, and the steps nobody saw because they began and ended between two reads of its record. */
function useDoing(h: Helper, asking?: ReadonlySet<number>): Doing {
  const before = useRef(h.progress ?? null);
  const seen = useRef({ step: '', picture: h.pictures?.at(-1)?.path, plays: false });
  const step = h.progress?.phase === 'running_tool' ? h.progress.step?.tool ?? '' : '';
  const picture = h.pictures?.at(-1);
  // A program says nothing about itself, but a new picture of the game while it runs does: it plays.
  if (step !== seen.current.step) seen.current = { step, picture: seen.current.picture, plays: false };
  if (picture && picture.path !== seen.current.picture) {
    seen.current = { step, picture: picture.path, plays: picture.kind === 'game' && isScriptTool(step) };
  }
  let truth = helperDoing(h, asking);
  if (seen.current.plays && truth.phase === 'run') truth = { phase: 'play', key: 'now.play' };
  return usePaced(truth, `${truth.phase} ${truth.key} ${truth.values?.ad ?? truth.values?.n ?? ''} ${h.progress?.steps_done ?? ''}`, () => {
    const missed = missedSteps(before.current, h.progress);
    before.current = h.progress ?? null;
    return missed;
  });
}

const Member: React.FC<{
  helper: Helper; no?: number; asking?: ReadonlySet<number>; picture: boolean; workspacePath?: string | null;
  onOpen?: (h: Helper) => void; onShow: (picture: OpenPicture) => void; onGone: (id: string) => void;
}> = ({ helper, no, asking, picture, workspacePath, onOpen, onShow, onGone }) => {
  const { t } = useLang();
  const cell = useArrival<HTMLLIElement>();
  const rig = useRef<Rig>(null);
  const news = React.useContext(NewsContext);
  const cast = castOf(helper.provider_type, helper.model_name);
  const doing = useDoing(helper, asking);
  const over = doing.phase === 'done' || doing.phase === 'fail' || doing.phase === 'stop' ? doing.phase : null;

  // It sets off from the agent that called it, as soon as its own place stands open.
  useLayoutEffect(() => {
    const el = rig.current?.el;
    const lead = leadOf(cell.current);
    if (!el || !lead || !news.current || !isFresh(helper) || calm()) return;
    el.style.visibility = 'hidden';
    const since = performance.now();
    let frame = requestAnimationFrame(function wait(now) {
      const thread = el.closest('.thread');
      if (thread && gliding(thread) && now - since < 900) { frame = requestAnimationFrame(wait); return; }
      el.style.visibility = '';
      lead.play(SEND);
      void rig.current?.fly({ from: lead.el.getBoundingClientRect(), bow: 18 });
    });
    return () => { cancelAnimationFrame(frame); el.style.visibility = ''; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Its work is over: a last look, then it carries what it has to the agent that called it.
  useEffect(() => {
    if (!over) return;
    let gone = false;
    const id = setTimeout(async () => {
      const mine = rig.current;
      const lead = leadOf(cell.current);
      // Asked for while its place is still there: the text above does not slide down into it.
      const left = () => { if (gone) return; if (cell.current) holdRoom(cell.current); onGone(helper.agent_id); };
      if (!mine || !lead || !mine.seen || over === 'stop') {
        // Nothing to hand over, or nobody to see it.
        const out = mine?.el.animate?.([{ opacity: 1 }, { opacity: 0 }], { duration: 160, fill: 'forwards' });
        out?.finished.then(left, () => {}) ?? left();
        return;
      }
      if (over === 'done') { mine.carry(); await new Promise(r => setTimeout(r, 300)); }
      if (gone) return;
      cell.current?.classList.add('is-leaving');
      await mine.fly({ to: lead.el.getBoundingClientRect(), bow: 18 });
      lead.play(NOD);
      left();
    }, LAST_LOOK_MS[over]);
    return () => { gone = true; clearTimeout(id); };
  }, [over]); // eslint-disable-line react-hooks/exhaustive-deps

  const cli = [CLI_NAME[cast] || helper.model_name || '', no].filter(Boolean).join(' ');
  return (
    <li ref={cell} className="crew-cell" data-id={helper.agent_id} data-phase={doing.phase} data-testid={`crew-cell-${helper.agent_id}`}>
      {picture && <Shot helper={helper} workspacePath={workspacePath} onShow={onShow} />}
      <button type="button" className="crew-bot" title={t('helper.openConv')} onClick={() => onOpen?.(helper)}>
        <Robot ref={rig} cast={cast} phase={doing.phase} no={no} />
        <span className="crew-words">
          <span className="nm">{stripBidi(helper.name)}</span>
          <span className="sr-only"> · {cli}: </span>
          <span className="crew-does"><StepText text={t(doing.key, doing.values)} /></span>
        </span>
      </button>
    </li>
  );
};

/**
 * The helpers at work, at the end of the chat above the agent that called them: a robot for each that acts
 * out its real work, what that is in a few words, and over the one that plays the game as it saw it last.
 * One that is done carries its result down to the agent and its place closes.
 */
export const HelperWatch: React.FC<{ helpers?: Helper[]; lead?: Cast | null; asking?: ReadonlySet<number>; workspacePath?: string | null; onOpen?: (h: Helper) => void; /** Somebody of the crew is still on the page, also after the work is over. */ onHere?: (on: boolean) => void }> = ({ helpers = [], lead = null, asking, workspacePath, onOpen, onHere }) => {
  const [, redraw] = useReducer((n: number) => n + 1, 0);
  // Who is on the page: everybody at work, and those who finished before our eyes until they have left.
  const here = useRef(new Map<string, Helper>()).current;
  const listed = new Map(helpers.filter(h => !h.dismissed).map(h => [h.agent_id, h]));
  for (const id of [...here.keys()]) if (!listed.has(id) || (calm() && listed.get(id)!.status !== 'running')) here.delete(id);
  for (const [id, h] of listed) if (h.status === 'running' || here.has(id)) here.set(id, h);
  const crew = [...here.values()].sort((a, b) => Number(a.agent_id) - Number(b.agent_id) || 0);
  const pictured = new Set(crew.filter(h => h.pictures?.length).slice(0, WATCH_MOST).map(h => h.agent_id));
  const numbers = numbersOf(lead, [...listed.values()]);
  // In the same frame its room is kept in: the thread is never a cell shorter in between.
  const gone = useRef((id: string) => { here.delete(id); flushSync(redraw); }).current;
  const anybody = crew.length > 0;
  useLayoutEffect(() => { onHere?.(anybody); return () => onHere?.(false); }, [anybody, onHere]);
  // Here and not in the cell: a picture somebody is looking at stays when its helper is done.
  const [show, dialog] = useLightbox(workspacePath);
  return <>
    {crew.length > 0 && (
      <Crew ids={crew.map(h => h.agent_id).join()} fresh={crew.some(isFresh)}>
        {crew.map(h => <Member key={h.agent_id} helper={h} no={numbers.get(h.agent_id)} asking={asking} picture={pictured.has(h.agent_id)} workspacePath={workspacePath} onOpen={onOpen} onShow={show} onGone={gone} />)}
      </Crew>
    )}
    {dialog}
  </>;
};

const Crew: React.FC<{ ids: string; fresh: boolean; children: React.ReactNode }> = ({ ids, fresh, children }) => {
  const { t } = useLang();
  const row = useRef<HTMLElement>(null);
  const news = useNews(fresh);
  const places = useRef(new Map<string, [number, number]>());
  useSteady(row);
  // It leaves when the last one has gone: the text above stays where it is while the result card takes the room.
  useLayoutEffect(() => {
    const el = row.current;
    return () => { if (el?.isConnected) holdRoom(el); };
  }, []);
  // The others move up into the place of one who left; nobody is suddenly somewhere else.
  useLayoutEffect(() => {
    const el = row.current;
    if (!el) return;
    const was = places.current;
    const of = new Map<string, [number, number]>();
    el.querySelectorAll<HTMLElement>('.crew-cell').forEach(cell => {
      const at: [number, number] = [cell.offsetLeft, cell.offsetTop];
      of.set(cell.dataset.id!, at);
      const before = was.get(cell.dataset.id!);
      if (!before || !news.current || calm() || (before[0] === at[0] && before[1] === at[1])) return;
      cell.animate([{ transform: `translate(${before[0] - at[0]}px, ${before[1] - at[1]}px)` }, { transform: 'none' }], { duration: 280, easing: 'cubic-bezier(.3,.7,.2,1)' });
    });
    places.current = of;
  }, [ids]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <NewsContext.Provider value={news}>
      <section ref={row} className="watch" data-robots="" aria-label={t('crew.label')} data-testid="helper-watch">
        <ul className="crew-row">{children}</ul>
      </section>
    </NewsContext.Provider>
  );
};
