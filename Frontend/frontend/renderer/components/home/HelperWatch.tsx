import React, { useEffect, useLayoutEffect, useRef } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { NewsContext, useArrival, useNews } from '../../lib/arrival';
import { holdRoom } from '../../lib/motion';
import { isScriptTool } from '../../lib/scriptReply';
import type { Helper } from '../../hooks/home/useHelpers';
import { HelperLogo, familyOf, shownStatus } from './HelperStrip';
import { PlaytestGallery, useLightbox, useShots, type OpenPicture } from './PlayPictures';
import { useSteady } from './NowLine';

type T = (key: TKey, values?: Record<string, string | number>) => string;

const PLAYS = /(?:play_\w+|run_playtest)$/;

/** What the helper does, in a few words that stand still: no seconds, no step counter. */
export function watchLine(h: Helper, t: T, asking?: ReadonlySet<number>): string {
  if (shownStatus(h, asking) === 'asks') return t('helper.doing.asks');
  const p = h.progress;
  const step = p?.phase === 'running_tool' ? p.step : null;
  if (step && PLAYS.test(step.tool)) return t('helper.watch.play');
  if (step && isScriptTool(step.tool)) return t('helper.doing.script');
  if (step) return t('helper.watch.tool');
  return t(p?.phase === 'writing' ? 'helper.doing.writing' : p?.phase === 'thinking' ? 'helper.doing.thinking' : 'helper.watch.work');
}

/** The newest picture that can be shown: one that was refused or is gone gives way to the one before it. */
const TRIED = 3;

const Tile: React.FC<{ helper: Helper; asking?: ReadonlySet<number>; workspacePath?: string | null; onOpen?: (h: Helper) => void; onShow: (picture: OpenPicture) => void }> = ({ helper, asking, workspacePath, onOpen, onShow }) => {
  const all = (helper.pictures ?? []).map(p => p.path);
  // The picture on the page stays until a newer one is in hand, even when the list has forgotten it.
  const held = useRef<string>();
  const newest = all.slice(-TRIED);
  const urls = useShots(held.current && !newest.includes(held.current) ? [held.current, ...newest] : newest, workspacePath);
  const path = [...newest].reverse().find(p => urls.get(p)) ?? (held.current && urls.get(held.current) ? held.current : undefined);
  useEffect(() => { if (path) held.current = path; }, [path]);
  if (!path) return null;
  return <TileCard helper={helper} asking={asking} workspacePath={workspacePath} onOpen={onOpen} onShow={onShow} path={path} url={urls.get(path)!} paths={(all.includes(path) ? all : [...all, path]).filter(p => urls.get(p) !== null)} />;
};

const TileCard: React.FC<{ helper: Helper; asking?: ReadonlySet<number>; workspacePath?: string | null; onOpen?: (h: Helper) => void; onShow: (picture: OpenPicture) => void; path: string; url: string; paths: string[] }> = ({ helper, asking, workspacePath, onOpen, onShow, path, url, paths }) => {
  const { t } = useLang();
  const slot = useArrival<HTMLLIElement>();
  const name = stripBidi(helper.name);
  return (
    <li ref={slot} className="watch-tile" data-m={familyOf(helper)} data-testid={`helper-watch-${helper.agent_id}`}>
      <div className="watch-shot">
        <PlaytestGallery onShow={onShow} paths={paths} at={paths.indexOf(path)} firstUrl={url} workspacePath={workspacePath} />
      </div>
      <button type="button" className="watch-who" title={t('helper.openConv')} onClick={() => onOpen?.(helper)}>
        <HelperLogo helper={helper} size={14} />
        <span className="nm">{name}</span>
        <span className="watch-does">{watchLine(helper, t, asking)}</span>
      </button>
    </li>
  );
};

/** At most this many helpers have a picture in the chat; the strip above lists them all. */
export const WATCH_MOST = 3;

/**
 * What the helpers at work saw last, at the end of the chat: a small still picture for each, who it is and
 * what it does. It is there only while a helper works and has a picture that can be shown, and leaves when
 * the result card comes. The pictures change by themselves; nothing here moves.
 */
export const HelperWatch: React.FC<{ helpers?: Helper[]; asking?: ReadonlySet<number>; workspacePath?: string | null; onOpen?: (h: Helper) => void }> = ({ helpers, asking, workspacePath, onOpen }) => {
  const watched = (helpers ?? []).filter(h => h.status === 'running' && !h.dismissed && h.pictures?.length);
  // Here and not in the tile: a picture somebody is looking at stays when its helper is done.
  const [show, dialog] = useLightbox(workspacePath);
  return <>{watched.length > 0 && <Watch watched={watched} asking={asking} workspacePath={workspacePath} onOpen={onOpen} onShow={show} />}{dialog}</>;
};

const Watch: React.FC<{ watched: Helper[]; asking?: ReadonlySet<number>; workspacePath?: string | null; onOpen?: (h: Helper) => void; onShow: (picture: OpenPicture) => void }> = ({ watched, asking, workspacePath, onOpen, onShow }) => {
  const { t } = useLang();
  const row = useRef<HTMLElement>(null);
  const news = useNews();
  useSteady(row);
  // It leaves when its helper is done: the text above stays where it is while the result card takes the room.
  useLayoutEffect(() => {
    const el = row.current;
    return () => { if (el?.isConnected) holdRoom(el); };
  }, []);
  return (
    <NewsContext.Provider value={news}>
    <section ref={row} className="watch" aria-label={t('helper.watch.label')} data-testid="helper-watch">
      <ul className="watch-row">
        {watched.slice(0, WATCH_MOST).map(h => <Tile key={h.agent_id} helper={h} asking={asking} workspacePath={workspacePath} onOpen={onOpen} onShow={onShow} />)}
      </ul>
    </section>
    </NewsContext.Provider>
  );
};
