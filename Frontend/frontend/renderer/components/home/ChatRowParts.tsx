import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { STATUS_DOT } from '../../lib/convFamily';
import { chatWork, inProject, type ChatWork } from '../../lib/chatWork';
import type { ChatNow, ConvStatus } from '../../hooks/home/useChat';
import { usePaced } from '../robot/usePaced';
import { ChatStatusLamp } from '../phone/ChatRow';
import { nowPhase, nowText } from './NowLine';
import { useShot } from './PlayPictures';

const none = () => null;

/** The newest record among a chat and its branches (`chats`: their ids, joined). */
export function useChatWork(chats: string): ChatWork | null {
  const read = () => chats.split(',').reduce<ChatWork | null>((best, id) => {
    const w = chatWork.get(Number(id));
    return w && (!best || w.at > best.at) ? w : best;
  }, null);
  return useSyncExternalStore(chatWork.subscribe, read, none);
}

const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() ?? p;

/** How the chat's last turn ended, in words; empty when nothing is known. */
export const useEndText = () => {
  const { t } = useLang();
  return (w: ChatWork | null): string => {
    if (!w?.end) return '';
    const n = w.files.length;
    const files = n === 0 ? '' : n > 2 ? t('done.files', { n }) : t('done.changed', { ad: w.files.map(f => stripBidi(baseName(f.path))).join(` ${t('done.and')} `) });
    return [t(w.end === 'done' ? 'sidebar.end.done' : w.end === 'fail' ? 'sidebar.end.fail' : 'sidebar.end.stop'), files].filter(Boolean).join(' · ');
  };
};

/**
 * The sign in front of a chat. While something goes on it is the lamp it always was. Afterwards it says how the
 * last turn ended: files were changed, it broke, it was stopped. Its colour says one thing only: you have not
 * seen this yet. A chat nothing is known about has no sign.
 */
export const ChatSign: React.FC<{ convId: number; status: ConvStatus | undefined; work: ChatWork | null }> = ({ convId, status, work }) => {
  const { t } = useLang();
  const say = useEndText();
  const shape = status === 'running' || status === 'awaiting' || !work?.end ? null
    : work.end === 'fail' ? 'fail' : work.end === 'stop' ? 'stop' : work.files.length ? 'files' : null;
  if (!shape) return status ? <ChatStatusLamp convId={convId} status={status} /> : <span className="cs" aria-hidden="true" />;
  const text = [status ? t(STATUS_DOT[status].label) : '', say(work)].filter(Boolean).join(', ');
  return (
    <span className="cs" role="img" aria-label={text} title={text} data-end={shape} data-new={status === 'unread' || undefined} data-testid={`conv-status-${convId}`}>
      <svg viewBox="0 0 14 14" aria-hidden="true">
        {shape === 'files' ? <><path d="M3 1.5h5l3 3v8H3z" /><path d="M8 1.5v3h3" /></> : shape === 'fail' ? <path d="M3.5 3.5l7 7M10.5 3.5l-7 7" /> : <path d="M3.5 3.5h7v7h-7z" />}
      </svg>
    </span>
  );
};

/** What a working chat does now: the same words, at the same pace, as the last line of the chat itself. */
export const RowNow: React.FC<{ now: ChatNow }> = ({ now }) => {
  const { t } = useLang();
  const facts = { activity: now.detail ? { detail: now.detail } : null, steps: now.step ? [now.step] : [], text: now.wrote ? ' ' : '' };
  const truth = { phase: nowPhase(t, facts), text: nowText(t, facts) };
  const shown = usePaced(truth, `${truth.phase}\n${truth.text}`);
  return <span key={shown.text} className="chat-does">{shown.text}</span>;
};

/** The project's own face: the newest picture anybody saw of its game, else its first letter. */
export const ProjectFace: React.FC<{ name: string; path: string | null }> = ({ name, path }) => {
  const read = () => chatWork.face(path);
  const shot = useSyncExternalStore(chatWork.subscribe, read, none);
  // The old picture stays until the new one can be drawn.
  const { url } = useShot(shot && inProject(shot, path) ? shot : undefined, path);
  return (
    <span className="proj-face" aria-hidden="true" data-face={url ? 'game' : undefined}>
      {url ? <img key={url} src={url} alt="" draggable={false} /> : <span>{[...name][0]?.toLocaleUpperCase() ?? '?'}</span>}
    </span>
  );
};

/** The Unity version of the open project, as its own files say; asked once per project. */
export function useUnityVersion(path: string | null): string | null {
  const [found, setFound] = useState<{ path: string; version: string | null } | null>(null);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    Promise.resolve((window as any).ipc?.invoke?.('workspace-info', [path]))
      .then((rows: any) => { if (alive) setFound({ path, version: typeof rows?.[0]?.unityVersion === 'string' ? rows[0].unityVersion : null }); })
      .catch(() => {});
    return () => { alive = false; };
  }, [path]);
  return found && found.path === path ? found.version : null;
}
