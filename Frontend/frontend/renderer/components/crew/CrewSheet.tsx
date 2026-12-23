import React, { useEffect, useRef, useState } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { didOf, jobOf, type CrewLog } from '../../lib/crewLog';
import { liveWork, useAllWork, type Work } from '../../lib/liveWork';
import type { Doing } from '../../lib/robotPhase';
import type { Helper } from '../../hooks/home/useHelpers';
import type { Message, ToolCallEntry } from '../home/types';
import { namedPictures } from '../home/HelperResultCard';
import { useNewestPicture } from '../home/HelperWatch';
import { StepText } from '../home/NowLine';
import { PictureRow, useLightbox } from '../home/PlayPictures';
import { MarkdownRenderer } from '../home/MarkdownRenderer';
import { AddedNote } from '../home/AddedNote';

type Http = { get: (...a: any[]) => Promise<any> };

const Chev = () => <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg>;

/** Whose wish this is, in the words it was given in. A long one opens on a press. */
export const Job: React.FC<{ from: string; text?: string | null }> = ({ from, text }) => {
  const { t } = useLang();
  const [open, setOpen] = useState(false);
  const job = jobOf(text);
  if (!job) return <div className="cs-job" />;
  const words = <><span className="cs-from">{from}</span><span className="cs-asked">{job.line}</span></>;
  return (
    <div className="cs-job" data-open={open || undefined}>
      {job.more ? <button type="button" aria-expanded={open} title={t('crewView.whole')} onClick={() => setOpen(v => !v)}>{words}<Chev /></button> : <p>{words}</p>}
      {open && <div className="cs-paper cs-brief custom-scrollbar" tabIndex={0}><div className="msg-body"><MarkdownRenderer content={job.whole} /></div><AddedNote text={job.added} /></div>}
    </div>
  );
};

/** 0:42, 12:05, 1:06:40. */
export const clock = (seconds: number): string => {
  const s = Math.max(0, Math.floor(seconds));
  const two = (n: number) => String(n).padStart(2, '0');
  return s < 3600 ? `${Math.floor(s / 60)}:${two(s % 60)}` : `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
};

/** The seconds since the record was read are added, so the counter runs on between two reads. */
export const Clock: React.FC<{ seconds: number; since?: number | null }> = ({ seconds, since }) => {
  const [, tick] = useState(0);
  useEffect(() => {
    if (since == null) return;
    const id = setInterval(() => tick(n => n + 1), 1000);
    return () => clearInterval(id);
  }, [since == null]); // eslint-disable-line react-hooks/exhaustive-deps
  return <time className="num">{clock(seconds + (since != null ? Math.max(0, (Date.now() - since) / 1000) : 0))}</time>;
};

export const Now: React.FC<{ text: string; asks?: boolean; children?: React.ReactNode }> = ({ text, asks, children }) => (
  <div className="cs-now" data-asks={asks || undefined}><h2><StepText text={text} /></h2>{children}</div>
);

export const Steps: React.FC<{ steps: Parameters<typeof didOf>[0]; most: number }> = ({ steps, most }) => {
  const { t } = useLang();
  const all = didOf(steps);
  if (!all.length) return null;
  const from = Math.max(0, all.length - most);
  return (
    <ol className="cs-steps" aria-label={t('crewView.steps')} data-testid="crew-steps">
      {all.slice(from).map((s, i) => (
        <li key={from + i} data-failed={!s.ok || undefined}>
          <span>{t(s.key, s.values)}</span>
          {s.times > 1 && <span className="cs-times num" aria-label={t('crewView.times', { n: s.times })}>×{s.times}</span>}
          {!s.ok && <span className="cs-times">{t('crewView.stepFailed')}</span>}
        </li>
      ))}
    </ol>
  );
};

/** The agent's newest page or window. While the screen is open, this is the one whose pictures are asked for. */
function useScreenOf(chat: number | null): Work | null {
  const all = useAllWork();
  const mine = chat === null ? [] : [...all.values()].filter(w => w.source === chat && w.shown);
  const work = mine.findLast(w => w.going) ?? mine.at(-1) ?? null;
  const id = work?.id ?? null;
  useEffect(() => {
    if (!id) return;
    // The cards of the chat are covered: the one in front here takes their turn, and gives it back.
    const seen = [...liveWork.all().keys()].filter(k => k !== id && liveWork.isSeen(k));
    const had = liveWork.isSeen(id);
    seen.forEach(k => liveWork.see(k, false));
    liveWork.see(id, true);
    return () => { if (!had) liveWork.see(id, false); seen.forEach(k => liveWork.see(k, true)); };
  }, [id]);
  return work;
}

/** The last thing it saw, large: its page while it is at one, else the newest picture of the game. A new one comes over the old one. */
export const Sight: React.FC<{ name: string; chat: number | null; pictures: string[]; workspacePath?: string | null }> = ({ name, chat, pictures, workspacePath }) => {
  const { t } = useLang();
  const work = useScreenOf(chat);
  const newest = useNewestPicture(pictures, workspacePath);
  const [show, dialog] = useLightbox(workspacePath);
  // Finished work whose picture was not kept has nothing coming: an empty screen would promise one.
  const page = work && (work.going || (!newest && work.frame?.src)) ? work : null;
  const src = page ? page.frame?.src : newest?.url;
  // What was drawn before stays under the new one until that has come up.
  const under = useRef<string>();
  const drawn = useRef<string>();
  if (src !== drawn.current) { under.current = drawn.current; drawn.current = src; }
  if (!src && !page) return null;
  return (
    <figure className="cs-sight" data-testid="crew-sight" data-live={page?.going || undefined}>
      <div className="cs-screen">
        {!src ? <p>{t(page!.private ? 'work.private' : 'work.waiting')}</p> : (
          <button type="button" disabled={!!page} aria-label={t('crewView.picture', { ad: name })}
            onClick={e => { e.currentTarget.focus(); if (newest) show({ paths: newest.paths, at: newest.paths.indexOf(newest.path), url: src }); }}>
            {under.current && <img key={`old ${under.current}`} className="is-old" src={under.current} alt="" aria-hidden="true" />}
            <img key={src} className="is-new" src={src} alt="" />
          </button>
        )}
      </div>
      {page && <figcaption>{stripBidi(page.title || page.url)}</figcaption>}
      {dialog}
    </figure>
  );
};

const EMPTY_HISTORY = { chat: null, brief: null, fromUser: false, pending: false, ids: new Set<number>(), steps: [] };
const READ_PENDING_MS = 2000;

/** What it was told last, and the steps of its finished turns: the stored conversation, read when somebody looks at it. */
export function useStored(API: string | undefined, helper: Helper | null, http: Http, sent?: number) {
  const chat = helper?.compacted_at == null ? helper?.chat_id ?? null : null;
  const [stored, setStored] = useState<{
    chat: number | null; brief: string | null; fromUser: boolean; pending: boolean; ids: Set<number>; steps: ToolCallEntry[];
  }>(EMPTY_HISTORY);
  useEffect(() => {
    if (!API || chat === null) return;
    let gone = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let waiting = sent !== undefined;
    const read = async () => {
      try {
        const res = await http.get(`${API}/conversations/${chat}/messages`);
        if (gone) return;
        const all: (Message & { helper_user?: boolean; helper_user_pending?: boolean })[] = Array.isArray(res?.data) ? res.data : [];
        const told = all.findLastIndex(m => m.role === 'user');
        const ids = new Set(all.flatMap(m => typeof m.id === 'number' ? [m.id] : []));
        const pending = !!all[told]?.helper_user_pending;
        waiting = pending || (sent !== undefined && !ids.has(sent));
        setStored({
          chat, brief: all[told]?.content ?? null, fromUser: !!all[told]?.helper_user, pending, ids,
          steps: all.slice(told + 1).flatMap(m => m.tool_calls ?? m.tools ?? []),
        });
      } catch { /* The previous brief stays visible until it can be reread. */ }
      if (!gone && waiting && helper?.status === 'running') timer = setTimeout(read, READ_PENDING_MS);
    };
    void read();
    return () => { gone = true; clearTimeout(timer); };
  }, [API, chat, helper?.status, helper?.last_result, helper?.updated_at, http, sent]);
  return stored.chat === chat ? stored : EMPTY_HISTORY;
}

const FEW = 2;
const MANY = 9;

/** One helper's work: what it does now, what it sees, what it did; or, when it is over, what came of it. */
export const HelperWork: React.FC<{ helper: Helper; doing: Doing; log?: CrewLog; stored: ReturnType<typeof useStored>; workspacePath?: string | null; onOpenFile?: (path: string) => void }> = ({ helper, doing, log, stored, workspacePath, onOpenFile }) => {
  const { t } = useLang();
  const running = helper.status === 'running';
  const name = stripBidi(helper.name);
  const steps = running || stored.chat === null
    ? log?.steps ?? []
    : stored.steps.map(s => ({ tool: s.tool, args: s.args, target: s.summary, ok: s.success }));
  const pictures = (helper.pictures ?? []).map(p => p.path);
  // Why its workplace could not be opened is the one thing to know then.
  const why = stripBidi(helper.progress?.phase === 'lane_failed' ? helper.progress.lane?.reason ?? '' : '');
  const said = running && doing.phase !== 'ask' ? stripBidi(log?.said ?? '') : '';
  if (running || (helper.status === 'idle' && !helper.last_result)) {
    const sees = pictures.length > 0;
    return <>
      {why ? <p className="cs-said">{why}</p> : said && <p className="cs-said">“{said}”</p>}
      <Sight name={name} chat={helper.chat_id} pictures={pictures} workspacePath={workspacePath} />
      <Steps steps={steps} most={sees ? FEW : MANY} />
    </>;
  }
  const result = stripBidi(helper.last_result ?? '').trim();
  const named = namedPictures(result);
  return <>
    <div className="cs-paper cs-result custom-scrollbar" tabIndex={0} role="group" aria-label={t('crewView.result')} data-testid="crew-result">
      <div className="msg-body">{result ? <MarkdownRenderer content={result} workspacePath={workspacePath} onOpenFile={onOpenFile} /> : <p>{t('crewView.noResult')}</p>}</div>
      {(named.length > 0 || pictures.length > 0) && <PictureRow paths={named.length ? named : [...pictures].reverse()} workspacePath={workspacePath} />}
    </div>
    <Steps steps={steps} most={FEW} />
  </>;
};
