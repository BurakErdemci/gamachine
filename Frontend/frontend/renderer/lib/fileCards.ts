import { useCallback, useMemo, useState, useSyncExternalStore } from 'react';
import type { PendingFile } from '../components/home/FileCreationApproval';

export type CreateRequest = { messageId: number; files: PendingFile[] };
export type DeleteRequest = { messageId: number; path: string };
export type FileRequest = CreateRequest | DeleteRequest;
export type FileCard<T extends FileRequest = FileRequest> = T & {
  id: string;
  progress: FileProgress;
  close?: () => boolean;
};

let sequence = 0;
// A plain request supplied by a single-card host keeps its identity across remounts too.
const records = new WeakMap<FileRequest, FileCard>();
export function fileCard<T extends FileRequest>(request: T, id?: string): FileCard<T>;
export function fileCard(request: FileRequest, id?: string): FileCard {
  if ('progress' in request && 'id' in request) return request as FileCard;
  const supplied = 'id' in request && typeof request.id === 'string' ? request.id : undefined;
  if (!records.has(request)) records.set(request, { ...request, id: id ?? supplied ?? `file-${++sequence}`, progress: progressStore() });
  return records.get(request)!;
}

type Update<T extends FileRequest> = (card: FileCard<T> | null) => FileCard<T> | null;
export type FileSetter<T extends FileRequest = FileRequest> = (value: FileCard<T> | Update<T>) => void;

// Works for both a single-card host and the screen queue. A stale dismissal is a no-op.
export function removeFileCard<T extends FileRequest>(set: FileSetter<T>, id: string) {
  set(card => card && fileCard(card).id === id ? null : card);
}

export function useFileQueue<T extends FileRequest>() {
  const [cards, setCards] = useState<FileCard<T>[]>([]);
  const set = useCallback((value: T | Update<T>) => {
    if (typeof value === 'function') setCards(list => list.map(card => value(card)).filter(card => card !== null));
    else if (value) {
      const card = fileCard(value);
      setCards(list => list.some(c => c.id === card.id) ? list : [...list, card]);
    }
  }, []);
  return [cards[0] ?? null, set] as const;
}

export type FileResult = 'written' | 'skipped' | 'failed';
interface Progress {
  current: number;
  results: (FileResult | undefined)[];
  busy: boolean;
  bulkFailed: boolean;
}

function progressStore() {
  let value: Progress = { current: 0, results: [], busy: false, bulkFailed: false };
  const listeners = new Set<() => void>();
  return {
    read: () => value,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    update(patch: Partial<Progress>) {
      value = { ...value, ...patch };
      listeners.forEach(listener => listener());
    },
  };
}

export type FileProgress = ReturnType<typeof progressStore>;

// Standalone approvals have no owner record. Never share their state through a reusable file list.
export function useFileProgress(progress?: FileProgress) {
  const store = useMemo(() => progress ?? progressStore(), [progress]);
  return [useSyncExternalStore(store.subscribe, store.read), store] as const;
}
