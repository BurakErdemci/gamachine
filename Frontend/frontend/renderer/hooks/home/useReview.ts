import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ToolCallEntry } from '../../components/home/types';
import { chatWork, fileKey, type WorkFile } from '../../lib/chatWork';
import { changeInChat, changeSinceCommit, type FileChange } from '../../lib/fileChange';
import type { Desk } from './useDesk';

const ipc = () => (typeof window !== 'undefined' ? (window as any).ipc : null);
const keyOf = (path: string | null) => (path ? fileKey(path) : '');

/** What the Kod tab says about the file on screen: its change, and its place among the files of this chat. */
export interface Review {
  /** null: nothing is known about how it was before. */
  change: FileChange | null;
  /** The change is on screen, not the file. */
  on: boolean;
  setOn: (on: boolean) => void;
  file: WorkFile | null;
  /** 1-based; 0 when it is not one of this chat's files. */
  at: number;
  of: number;
  step: (by: number) => void;
  /** Files of this chat that changed since somebody looked at them. */
  unseen: ReadonlySet<string>;
  /** Opens a file on its change (or on its text, when there is none). */
  look: (path: string) => void;
  /** Goes through the files one by one, from the first that has not been looked at. */
  begin: () => void;
}

/**
 * Reading what an agent did, file after file. `open` brings a file to the Kod tab; the list is the one of the
 * right panel, newest first. A file that is written again while it is open is read again, unless the user is
 * typing in it.
 */
export function useReview({ chat, desk, path, code, dirty, project, git, on, setOn, open, steps }: {
  chat: number | null; desk: Desk; path: string | null; code: string; dirty: boolean; project: string | null; git: boolean;
  /** Kept by the page: opening a file from the tree or a link shows its text. */
  on: boolean; setOn: (on: boolean) => void;
  open: (path: string, quiet?: boolean) => void; steps: readonly ToolCallEntry[];
}): Review {
  const list = useMemo(() => [...desk.files].reverse(), [desk.files]);
  const place = list.findIndex(f => fileKey(f.path) === keyOf(path));
  const file = place < 0 ? null : list[place];

  const [head, setHead] = useState<{ key: string; got: { content?: string; missing?: boolean } | null } | null>(null);
  const here = keyOf(path);
  const touches = file?.n ?? 0;
  // The steps' own objects are filled in place: the number of touches says when there is something new in them.
  const mine = useMemo(() => (path && chat !== null ? changeInChat(chatWork.stepsOf(chat, steps), path, code, project) : null), [path, code, chat, project, touches]); // eslint-disable-line react-hooks/exhaustive-deps
  const wanted = on && !mine && git && !!path && !!project && head?.key !== here;
  useEffect(() => {
    if (!wanted) return;
    let alive = true;
    const got = (r: any) => { if (alive) setHead({ key: here, got: r && typeof r === 'object' ? r : null }); };
    Promise.resolve(ipc()?.invoke?.('git-original', path, project)).then(got, () => got(null));
    return () => { alive = false; };
  }, [wanted, here, path, project]);
  const change = useMemo(() => mine ?? (head?.key === here ? changeSinceCommit(head.got, code) : null), [mine, head, here, code]);

  // It is written again while it is on screen: the text is read again, and nobody's typing is lost.
  const last = useRef({ here, touches });
  useEffect(() => {
    const was = last.current;
    last.current = { here, touches };
    if (path && was.here === here && touches > was.touches && !dirty) open(path, true);
  }, [here, touches, dirty, path, open]);

  // What was looked at, and at which touch; in memory, for this window.
  const looked = useRef(new Map<string, number>());
  const [, redraw] = useState(0);
  const mark = `${chat} ${here}`;
  useEffect(() => {
    if (!file || looked.current.get(mark) === touches) return;
    looked.current.set(mark, touches);
    redraw(n => n + 1);
  }, [mark, touches, file]);
  const unseen = new Set(list.filter(f => looked.current.get(`${chat} ${fileKey(f.path)}`) !== (f.n ?? 0)).map(f => fileKey(f.path)));

  const look = useCallback((next: string) => { setOn(true); open(next); }, [open, setOn]);
  const step = (by: number) => {
    if (!list.length) return;
    const to = place < 0 ? 0 : (place + by + list.length) % list.length;
    look(list[to].path);
  };
  const begin = () => { const first = list.find(f => unseen.has(fileKey(f.path))) ?? list[0]; if (first) look(first.path); };
  return { change, on: on && !!change, setOn, file, at: place + 1, of: list.length, step, unseen, look, begin };
}
