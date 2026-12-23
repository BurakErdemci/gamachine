import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { Message, ToolCallEntry } from '../../components/home/types';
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
export function useDesk({ chat, messages, loading, helpers, project, turnProject = project, turnSteps, book = chatWork }: {
  chat: number | null; messages: readonly Message[]; loading: boolean; helpers: readonly Helper[]; project: string | null; turnProject?: string | null; turnSteps?: readonly ToolCallEntry[]; book?: WorkBook;
}): Desk {
  const kept = useSyncExternalStore(book.subscribe, () => (chat === null ? null : book.get(chat)), nothing);

  // Streams keep the same step array until a tool event changes it.
  const last = messages[messages.length - 1];
  const inTurnProject = project && turnProject && fileKey(project) === fileKey(turnProject);
  const steps = loading && inTurnProject ? turnSteps ?? (last?.role === 'assistant' ? last.tool_calls : null) : null;
  const live = useMemo(() => {
    if (!steps || chat === null || !project) return null;
    return book.lay(chat, project, steps);
  // The persisted record can change while the same turn is still on screen.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [steps, chat, project, kept, book]);

  const owned = useMemo(() => helpers.filter(h => h.parent_conv == null || h.parent_conv === chat), [helpers, chat]);
  // The helpers' records forget; what they said is written down as it is read.
  useEffect(() => {
    if (chat === null || !owned.length) return;
    book.add(chat, project, owned.flatMap(h => helperFiles(h, project)),
      owned.filter(h => h.status !== 'running').flatMap(h => (h.pictures ?? []).filter(p => p.kind === 'game' && inProject(p.path, project)).map(p => p.path)));
  }, [owned, chat, project, book]);
  const helpersNow = useMemo(() => owned.map(h => helperNow(h, project)).filter((p): p is string => p !== null), [owned, project]);

  const was = useRef(NOTHING);
  return useMemo(() => {
    const mine = kept && project && fileKey(kept.project) === fileKey(project) ? kept : null;
    const at = [...(live?.now ? [live.now] : []), ...helpersNow];
    const files = joinFiles(live?.files ?? mine?.files ?? NOTHING.files, at.map(path => ({ path })));
    const now = new Set(at.map(fileKey));
    const shots = live?.shots ?? mine?.shots ?? NOTHING.shots;
    const old = was.current;
    const sameNow = now.size === old.now.size && [...now].every(k => old.now.has(k));
    if (files === old.files && shots === old.shots && sameNow) return old;
    return (was.current = { files, now: sameNow ? old.now : now, shots });
  }, [kept, live, helpersNow, project]);
}
