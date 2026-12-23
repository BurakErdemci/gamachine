import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { Message } from '../../components/home/types';
import type { Helper } from './useHelpers';
import {
  chatWork, fileKey, helperFiles, helperNow, inProject, joinFiles,
  type WorkBook, type WorkFile,
} from '../../lib/chatWork';

/** What lies on the table for the chat on screen. */
export interface Desk {
  /** Changed in this chat, in the order they were first touched. */
  files: readonly WorkFile[];
  /** Keys (`fileKey`) of the files somebody writes at this moment. */
  now: ReadonlySet<string>;
  /** Pictures of the game, newest last. */
  shots: readonly string[];
}

const NOTHING: Desk = { files: [], now: new Set(), shots: [] };
const nothing = () => null;

/**
 * The record of the chat on screen (lib/chatWork.ts) together with the turn that runs right now. The page is
 * redrawn many times a second while an answer streams; the answer here stays the same object until a step
 * begins or ends.
 */
export function useDesk({ chat, messages, loading, helpers, project, book = chatWork }: {
  chat: number | null; messages: readonly Message[]; loading: boolean; helpers: readonly Helper[]; project: string | null; book?: WorkBook;
}): Desk {
  const kept = useSyncExternalStore(book.subscribe, () => (chat === null ? null : book.get(chat)), nothing);

  // Only the running turn: what came before it is in the record already. A step's object is filled in place
  // when its result comes, so the signature counts the answers too.
  const last = messages[messages.length - 1];
  const steps = (loading && last?.role === 'assistant' && last.tool_calls) || null;
  const sign = steps ? `${last!.id} ${steps.length} ${steps.reduce((n, s) => n + (s.success === undefined ? 0 : 1), 0)}` : '';
  const live = useMemo(() => (steps && chat !== null && project ? book.lay(chat, project, steps) : null), [sign, chat, project, kept, book]); // eslint-disable-line react-hooks/exhaustive-deps

  // The helpers' records forget; what they said is written down as it is read.
  useEffect(() => {
    if (chat === null || !helpers.length) return;
    book.add(chat, project, helpers.flatMap(h => helperFiles(h, project)),
      helpers.filter(h => h.status !== 'running').flatMap(h => (h.pictures ?? []).filter(p => p.kind === 'game' && inProject(p.path, project)).map(p => p.path)));
  }, [helpers, chat, project, book]);
  const helpersNow = helpers.map(h => helperNow(h, project)).filter((p): p is string => p !== null).join('\n');

  const was = useRef(NOTHING);
  return useMemo(() => {
    const mine = kept && project && fileKey(kept.project) === fileKey(project) ? kept : null;
    const at = [...(live?.now ? [live.now] : []), ...(helpersNow ? helpersNow.split('\n') : [])];
    const files = joinFiles(live?.files ?? mine?.files ?? NOTHING.files, at.map(path => ({ path })));
    const now = new Set(at.map(fileKey));
    const shots = live?.shots ?? mine?.shots ?? NOTHING.shots;
    const old = was.current;
    const sameNow = now.size === old.now.size && [...now].every(k => old.now.has(k));
    if (files === old.files && shots === old.shots && sameNow) return old;
    return (was.current = { files, now: sameNow ? old.now : now, shots });
  }, [kept, live, helpersNow, project]);
}
