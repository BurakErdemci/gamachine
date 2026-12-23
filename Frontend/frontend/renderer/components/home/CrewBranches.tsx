import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm } from '../../lib/motion';
import { castOf, helperDoing, type Doing } from '../../lib/robotPhase';
import {
  canClearHelper, crewChoice, crewLine, crewRows, crewShape, isAsking, isWorking, saveCrewChoice,
  type CrewChoice, type CrewLine, type CrewShape, type CrewStore,
} from '../../lib/crewTree';
import type { Helper } from '../../hooks/home/useHelpers';
import { StillRobot } from '../robot/Robot';
import { COLOURS, type Mood } from '../robot/robotArt';
import { usePaced } from '../robot/usePaced';

/** Everybody is done: the group folds by itself after this long, and never while the pointer is on the list. */
export const CREW_FOLD_MS = 2500;
const NO_CREW: readonly Helper[] = [];
const never = () => () => {};

export interface CrewGroup {
  helpers: readonly Helper[];
  shape: CrewShape;
  line: CrewLine;
  working: boolean;
  asks: boolean;
  toggle: () => void;
  older?: number;
  showOlder?: () => void;
  clear?: (helper?: Helper) => void;
}

/** The helpers of one row of the chat list: `chats` are the ids of its chat and of that chat's branches. */
export function useCrewGroup({ store, chats, root, here, held, asking }: {
  store?: CrewStore; chats: string; root: number;
  /** Its chat is on screen. */
  here: boolean;
  /** One of its helpers is on screen: the group does not fold by itself. */
  held: boolean;
  asking?: ReadonlySet<number>;
}): CrewGroup {
  const ids = useMemo(() => chats.split(',').map(Number), [chats]);
  // One string for all lists of the family: `get` answers with the same array until its chat has news.
  const last = useRef<{ lists: readonly (readonly Helper[])[]; all: readonly Helper[] }>({ lists: [], all: NO_CREW });
  const read = useCallback(() => {
    if (!store) return NO_CREW;
    const lists = ids.map(store.get);
    const was = last.current;
    if (lists.length !== was.lists.length || lists.some((l, i) => l !== was.lists[i])) {
      last.current = { lists, all: lists.length === 1 ? lists[0] : lists.flat() };
    }
    return last.current.all;
  }, [store, ids]);
  const helpers = useSyncExternalStore(store?.subscribe ?? never, read, read);
  const readOlder = () => store ? ids.reduce((count, chat) => count + store.olderRemaining(chat), 0) : 0;
  const older = useSyncExternalStore(store?.subscribe ?? never, readOlder, readOlder);

  const asks = helpers.some(h => isAsking(h, asking));
  const working = asks || helpers.some(isWorking);
  const [choice, setChoice] = useState<CrewChoice | null>(() => crewChoice(root));
  const [, redraw] = useState(0);
  if (store && here && working) store.autoOpen.add(root);

  const over = !working && !held && !!store?.autoOpen.has(root);
  useEffect(() => {
    if (!over || !store) return;
    let id = 0;
    const fold = () => {
      if (document.querySelector('.side-scroll:hover')) { id = window.setTimeout(fold, 400); return; }
      store.autoOpen.delete(root);
      redraw(n => n + 1);
    };
    id = window.setTimeout(fold, CREW_FOLD_MS);
    return () => clearTimeout(id);
  }, [over, store, root]);

  const shape = crewShape({
    count: helpers.length + older, choice, auto: !!store?.autoOpen.has(root), here: here || older > 0, working, touched: !!store?.touched.has(root),
  });
  const toggle = useCallback(() => {
    const wanted = shape === 'open' ? 'shut' : 'open';
    const next = (wanted === 'open') === !!store?.autoOpen.has(root) ? null : wanted;
    store?.touched.add(root);
    saveCrewChoice(root, next);
    setChoice(next);
  }, [shape, store, root]);
  const line = useMemo(() => crewLine(helpers, shape === 'open', asking), [helpers, shape, asking]);
  return {
    helpers, shape, line, working, asks, toggle, older,
    showOlder: store?.loadOlder ? () => {
      if (shape !== 'open') toggle();
      void Promise.allSettled(ids.filter(id => store.olderRemaining(id) > 0).map(id => store.moreOlder(id)));
    } : undefined,
    clear: store?.clearFinished ? helper => {
      const parents = helper?.parent_conv == null ? ids : [helper.parent_conv];
      void store.clearFinished?.(parents, helper);
    } : undefined,
  };
}

const LINE_KEY = {
  one: 'helper.countOne', count: 'helper.count', asksOne: 'tree.asksOne', asks: 'tree.asks', works: 'tree.works', worksOne: 'tree.worksOne',
  failed: 'tree.failed', ended: 'tree.ended', endedOne: 'tree.endedOne', done: 'tree.done', doneOne: 'tree.doneOne',
} as const;
export const useLineText = () => {
  const { t } = useLang();
  // With only older helpers unread there is nothing to count yet.
  return (l: CrewLine) => l.n === 0 ? t('helper.strip') : t(LINE_KEY[l.key], { n: l.n, f: l.f ?? 0, name: stripBidi(l.name ?? '') });
};

const ENDED: ReadonlySet<Doing['phase']> = new Set(['done', 'fail', 'stop']);
const MOOD: Partial<Record<Doing['phase'], Mood>> = { done: 'glad', fail: 'hurt', stop: 'shut' };

const ClearIcon = () => (
  <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4.5h11M6 2.5h4m-6 2 1 9h6l1-9M7 7v4m2-4v4" /></svg>
);

/** One helper: a line of the tree, its face, its name and what it does now. */
const Branch = React.memo(function Branch({ helper, asks, active, onOpen, onClear }: {
  helper: Helper; asks: boolean; active: boolean; onOpen: (h: Helper) => void; onClear?: (helper: Helper) => void;
}) {
  const { t } = useLang();
  const truth = helperDoing(helper, asks ? new Set([helper.chat_id]) : undefined);
  const paced = usePaced(truth, `${truth.phase} ${truth.key} ${truth.values?.ad ?? truth.values?.n ?? ''}`);
  const doing = helper.stale ? truth : paced;
  const cast = castOf(helper.provider_type, helper.model_name);
  const ended = ENDED.has(doing.phase) && !isWorking(helper);
  const name = stripBidi(helper.name);
  // The list is narrow: "needs you" is the part that must be read whole.
  const words = doing.phase === 'ask' ? t('helper.st.asks') : t(doing.key, doing.values);
  return (
    <li role="none">
      <div
        role="treeitem" aria-level={2} tabIndex={-1} aria-current={active ? 'page' : undefined}
        aria-label={`${name}, ${words}`} title={[name, helper.model_name, words].filter(Boolean).join(' · ')}
        className={`br-row${active ? ' is-active' : ''}${ended ? ' is-ended' : ''}${ended && doing.phase === 'done' ? ' is-done' : ''}`}
        data-phase={doing.phase} data-testid={`branch-${helper.agent_id}`}
        style={{ '--cli': COLOURS[cast][0] } as React.CSSProperties}
        onClick={() => onOpen(helper)}
      >
        <svg className="br-twig" viewBox="0 0 16 8" aria-hidden="true"><path d="M.7 .7l5.3 6H15" /></svg>
        <StillRobot cast={cast} mood={ended ? MOOD[doing.phase] : undefined} />
        <span className="br-text">
          <span className="br-name">{name}</span>
          {!(ended && doing.phase === 'done') && <span key={words} className="br-does">{words}</span>}
        </span>
        {ended && doing.phase === 'done' && <svg className="br-check" viewBox="0 0 12 12" aria-hidden="true"><path d="M2 6.5l2.8 2.8L10 3.5" /></svg>}
      </div>
      {!asks && canClearHelper(helper) && onClear && (
        <button type="button" className="br-clear br-clear-helper" title={t('tree.clearOne')}
          aria-label={t('tree.clearNamed', { name })} onClick={() => onClear(helper)}><ClearIcon /></button>
      )}
    </li>
  );
});

const RANK: Record<CrewShape, number> = { none: 0, line: 1, open: 2 };
const EASE = 'cubic-bezier(.2, .7, .2, 1)';

/**
 * What hangs under a chat. The first line folds and unfolds the group and never moves, so a second press lands
 * on the same thing. Everything that changes the height takes the rows below along instead of jumping them.
 */
export const CrewBranches: React.FC<{
  id: string; group: CrewGroup; asking?: ReadonlySet<number>; active: string | null; onOpen: (h: Helper) => void;
}> = ({ id, group, asking, active, onOpen }) => {
  const { t } = useLang();
  const lineText = useLineText();
  const { helpers, shape, line, asks, toggle, older = 0, showOlder, clear } = group;
  const [all, setAll] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  // What is drawn: on its way down the old content stays until the group has closed over it.
  const [drawn, setDrawn] = useState(shape);
  const show = RANK[shape] >= RANK[drawn] ? shape : drawn;
  const recent = helpers.filter(h => !h.older);
  const history = helpers.filter(h => h.older);
  const { rows: recentRows, more } = crewRows(recent, all, h => isWorking(h) || isAsking(h, asking) || h.agent_id === active);
  const rows = [...recentRows, ...history];
  const canClear = clear && (older > 0 || helpers.some(h => canClearHelper(h, asking)));

  const stood = useRef<number | null>(null);
  const move = useRef<Animation | null>(null);
  useLayoutEffect(() => {
    const el = box.current;
    const first = stood.current === null;
    // An unfinished move is still in charge of the height: go on from where the eye sees it.
    const from = move.current && el ? el.getBoundingClientRect().height : stood.current ?? 0;
    move.current?.cancel();
    move.current = null;
    const to = !el || shape === 'none' ? 0 : shape === 'line' ? (el.firstElementChild as HTMLElement).offsetHeight : el.offsetHeight;
    stood.current = to;
    const rest = () => { if (drawn !== shape) flushSync(() => setDrawn(shape)); };
    if (first || !el || calm() || Math.abs(to - from) < 1) {
      if (drawn !== shape) setDrawn(shape);
      return;
    }
    el.classList.add('is-moving');
    const run = el.animate([{ height: `${from}px` }, { height: `${to}px` }], { duration: 200 + Math.min(140, Math.abs(to - from) / 2), easing: EASE, fill: 'forwards' });
    move.current = run;
    run.onfinish = () => { rest(); el.classList.remove('is-moving'); if (move.current === run) move.current = null; run.cancel(); };
  }, [shape, rows.length, more]); // eslint-disable-line react-hooks/exhaustive-deps

  if (show === 'none') return null;
  const text = lineText(line);
  // A long name gives way, "needs you" never does.
  const [before, after = ''] = line.key === 'asksOne' ? lineText({ ...line, name: '\u0000' }).split('\u0000') : [];
  return (
    <div ref={box} className="br" data-shape={shape} data-asks={asks || undefined} style={{ '--n': rows.length } as React.CSSProperties}>
      <div className="br-fold">
      <button
        type="button" tabIndex={-1} className={`br-line${shape !== 'open' && active ? ' is-holding' : ''}`} data-testid={`${id}-line`}
        title={shape === 'open' ? t('tree.fold') : t('tree.unfold')} aria-label={`${text}. ${shape === 'open' ? t('tree.fold') : t('tree.unfold')}`}
        onClick={toggle}
      >
        <svg className="br-chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2.5L8 6 4 9.5" /></svg>
        {before === undefined ? <span className="br-line-text">{helpers.length ? text : t('helper.strip')}</span>
          : <span className="br-line-text is-named">{before && <span>{before}</span>}<span className="br-line-name">{stripBidi(line.name ?? '')}</span><span>{after}</span></span>}
        {shape !== 'open' && !asks && <span className="br-faces" aria-hidden="true">{helpers.slice(0, 4).map(h => <StillRobot key={h.agent_id} cast={castOf(h.provider_type, h.model_name)} />)}</span>}
      </button>
        {/* Folded, the sidebar has no room for this next to the count and the robots: the count was cut to "4." */}
        {older > 0 && showOlder && (show === 'open' || !helpers.length) && (
          <button type="button" className="br-older" aria-controls={show === 'open' ? id : undefined}
            onClick={showOlder}>{t('tree.older', { n: older })}</button>
        )}
        {canClear && (
          <button type="button" className="br-clear" title={t('tree.clearFinished')}
            aria-label={t('tree.clearFinished')} onClick={() => clear?.()}><ClearIcon /></button>
        )}
      </div>
      {show === 'open' && (
        <ul role="group" id={id} className="br-rows" aria-label={t('helper.strip')}>
          {rows.map(h => <Branch key={h.agent_id} helper={h} asks={isAsking(h, asking)} active={h.agent_id === active} onOpen={onOpen} onClear={clear} />)}
          {more > 0 && (
            <li role="none"><button type="button" tabIndex={-1} className="br-more" onClick={() => setAll(true)}>{t('tree.more', { n: more })}</button></li>
          )}
        </ul>
      )}
    </div>
  );
};
