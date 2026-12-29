import { useMemo, useRef } from 'react';
import axios from 'axios';
import type { RemoteOrigin, UserFileAttachment } from './useChat';
import { cevir } from '../../lib/i18n';
import { parseGuideCommand } from '../../lib/guide/command';

export const isWindowCommand = (line: string) =>
  /^\/(status|model|effort)(?:\s|$)/.test(line.trim()) || parseGuideCommand(line) != null;

export type QueuedView = {
  id?: number | string;
  client_id: string;
  text: string;
  images?: string[];
  remote?: RemoteOrigin;
  state: 'posting' | 'waiting' | 'handed';
};

export type Withdrawn = {
  client_id: string;
  message: string;
  images?: string[];
  videos?: { name?: string; path?: string; url?: string }[];
  files?: UserFileAttachment[];
};

export function parseServerQueue(data: any): QueuedView[] {
  const items = Array.isArray(data) ? data : data?.items;
  if (!Array.isArray(items)) return [];
  return items.filter(row => row && ['string', 'number'].includes(typeof row.id) && typeof row.text === 'string')
    .map(({ id, client_id, text, images, state }) => ({
      id, client_id: client_id || String(id), text, images, state: state === 'handed' ? state : 'waiting',
    }));
}

// A projection of GET plus the bubbles of POSTs still in flight. Nothing here
// owns a request body or starts a turn. A late read must not undo a mutation.
export function useTurnQueue(
  api: string | undefined, token: string | undefined,
  read: (id: number) => { queue: QueuedView[] },
  patch: (id: number, change: (r: { queue: QueuedView[] }) => { queue: QueuedView[] }) => void,
  toast: (message: string, type: 'error') => void,
) {
  const reads = useRef(new Map<number, symbol>());
  const error = useRef(toast);
  error.current = toast;
  return useMemo(() => {
    const headers = token ? { headers: { 'X-Session-Token': token } } : undefined;
    const path = (id: number) => api + '/conversations/' + id + '/queue';
    const update = (id: number, fn: (items: QueuedView[]) => QueuedView[]) =>
      patch(id, r => ({ queue: fn(r.queue) }));
    const refresh = async (id: number) => {
      if (!api || !id) return;
      const request = Symbol();
      reads.current.set(id, request);
      try {
        const { data } = await axios.get(path(id), headers);
        if (reads.current.get(id) !== request) return;
        const rows = parseServerQueue(data);
        update(id, old => {
          const seen = new Set(rows.map(row => row.client_id));
          const previous = new Map(old.map(row => [row.client_id, row]));
          for (const row of rows) row.remote = previous.get(row.client_id)?.remote;
          return rows.concat(old.filter(i => i.state === 'posting' && !seen.has(i.client_id)));
        });
      } catch { /* Keep the last snapshot until the next notification or reconnect. */ }
      finally {
        if (reads.current.get(id) === request) reads.current.delete(id);
      }
    };
    const forget = (id: number) => { reads.current.delete(id); };
    // An outstanding snapshot may also contain messages from another client.
    const invalidate = (id: number) => { if (reads.current.has(id)) void refresh(id); };
    const begin = (id: number, bubble: QueuedView) => update(id, old => [...old, bubble]);
    const settle = (id: number, client: string, result?: { id: number | string; state: string }) => {
      const item = read(id).queue.find(i => i.client_id === client);
      // A wake read, withdrawal or ordered response already resolved the POST.
      if (item?.state !== 'posting') return;
      invalidate(id);
      update(id, old => old.flatMap(i => i !== item ? [i] : result?.state === 'waiting'
        ? [{ ...i, state: 'waiting', id: result.id }] : []));
    };
    const consume = (id: number, rowIds: (number | string)[], clients: string[]) => {
      const rows = read(id).queue;
      const taken = rowIds.map((row, index) => rows.find(i =>
        i.id != null ? String(i.id) === String(row) : i.client_id === clients[index]));
      invalidate(id);
      update(id, old => old.filter(i => !taken.includes(i)));
      return taken;
    };
    const withdraw = async (id: number, row?: QueuedView): Promise<Withdrawn[]> => {
      if (!api || !id || (row && row.id == null)) return [];
      try {
        const { data } = await axios.delete(path(id) + (row ? '/' + row.id : ''), headers);
        const items: Withdrawn[] = row ? [data.item] : data.items;
        const clients = new Set(items.map(i => i.client_id));
        if (items.length) {
          invalidate(id);
          update(id, old => old.filter(i => !clients.has(i.client_id) && (!row || i.id !== row.id)));
        }
        return items;
      } catch (err: any) {
        if (err?.response?.status === 409) {
          if (row) update(id, old => old.map(i => i.id === row.id ? { ...i, state: 'handed' } : i));
          void refresh(id);
        } else error.current(cevir('queue.removeFailed'), 'error');
        return [];
      }
    };
    return { refresh, begin, settle, consume, withdraw, forget };
  }, [api, token, patch, read]);
}
