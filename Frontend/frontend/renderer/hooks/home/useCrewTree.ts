import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import axios from 'axios';
import { canClearHelper, CrewStore } from '../../lib/crewTree';
import { parseHelperList } from './useHelpers';
import type { ConvStatus } from './useChat';

export const CREW_POLL_MS = 2500;
type Http = { get: (...a: any[]) => Promise<any>; post?: (...a: any[]) => Promise<any> };

/**
 * The helpers of all chats for the chat list (GET /subagents/overview). The chat on screen has its own read
 * (useHelpers, which writes into the same store). Other chats poll quickly during work and refresh
 * slowly when idle so the overview reflects the 24-hour threshold.
 */
export function useCrewTree({ API, token, chat, status, chats, onDismissed, onDismissError, refreshChat, http = axios as unknown as Http, pollMs = CREW_POLL_MS }: {
  API?: string;
  token?: string | null;
  /** The chat on screen. */
  chat: number | null;
  status: Record<number, ConvStatus>;
  /** How many chats are listed: a deleted one took its helpers along. */
  chats: number;
  http?: Http;
  refreshChat?: () => Promise<void>;
  onDismissed?: (undo: () => void) => void;
  onDismissError?: () => void;
  pollMs?: number;
}): { store: CrewStore; working: ReadonlySet<number> } {
  const store = useRef<CrewStore>();
  store.current ??= new CrewStore();
  const crew = store.current;
  const working = useSyncExternalStore(crew.subscribe, crew.working, crew.working);
  // A backend without this read answers 404: the chat on screen still has its branches.
  const [missing, setMissing] = useState(false);
  useEffect(() => { setMissing(false); }, [API]);

  const running = useMemo(() => Object.keys(status).filter(id => status[Number(id)] === 'running').join(), [status]);
  const elsewhere = [...working, ...running.split(',').filter(Boolean).map(Number)].some(id => id !== chat);

  const seq = useRef(0);
  const applied = useRef(0);
  const failures = useRef(0);
  const [stale, setStale] = useState(false);
  useEffect(() => {
    applied.current = seq.current;
    failures.current = 0;
  }, [API, token]);
  const read = useRef(async () => {});
  read.current = async () => {
    if (!API || token == null) return;
    const mine = ++seq.current;
    try {
      const res = await http.get(`${API}/subagents/overview`, token ? { headers: { 'X-Session-Token': token } } : undefined);
      if (mine <= applied.current) return;
      applied.current = mine;
      failures.current = 0;
      setStale(false);
      crew.putAll(parseHelperList(res?.data).helpers, res?.data?.older);
    } catch (err: any) {
      if (mine <= applied.current) return;
      applied.current = mine;
      if (err?.response?.status === 404) setMissing(true);
      else if (++failures.current === 3) {
        setStale(true);
        crew.setOverviewStale();
      }
    }
  };

  const headers = token ? { headers: { 'X-Session-Token': token } } : undefined;
  crew.loadOlder = API ? async (parent, cursor) => {
    try {
      const suffix = cursor ? '&cursor=' + encodeURIComponent(cursor) : '';
      const res = await http.get(API + '/subagents/overview?conversation_id=' + parent + '&older=1' + suffix, headers);
      return {
        helpers: parseHelperList(res?.data).helpers.map(h => ({ ...h, older: true })),
        cursor: typeof res?.data?.cursor === 'string' ? res.data.cursor : null,
      };
    } catch (error) {
      onDismissError?.();
      throw error;
    }
  } : undefined;
  crew.clearFinished = API && http.post ? async (parents, helper) => {
    const post = http.post!;
    const refresh = async () => { await Promise.all([read.current(), refreshChat?.()]); };
    const dismissed = await Promise.all(parents.map(async parent => {
      const visible = helper ? [helper] : crew.get(parent).filter(h => canClearHelper(h));
      const ids = visible.map(h => h.agent_id);
      const body = { conversation_id: parent, ...(helper ? { agent_id: helper.agent_id } : {}) };
      crew.hide(parent, ids, !helper);
      try {
        const res = await post(API + '/subagents/dismiss', body, headers);
        const removed: string[] = Array.isArray(res?.data?.agent_ids) ? res.data.agent_ids.map(String) : [];
        const history = visible.filter(h => h.older && removed.includes(h.agent_id));
        return { parent, ids, removed, history, body, at: res?.data?.dismissed_at, count: Number(res?.data?.dismissed), failed: false };
      } catch {
        return { parent, ids, removed: [], history: [], body, at: null, count: 0, failed: true };
      }
    }));
    await refresh();
    for (const item of dismissed) {
      crew.settleHide(item.parent, item.removed, true);
      crew.settleHide(item.parent, item.ids, false);
    }
    if (dismissed.some(item => item.failed)) onDismissError?.();
    if (dismissed.some(item => item.count > 0)) {
      onDismissed?.(() => {
        void (async () => {
          const undo = dismissed.filter(item => item.count > 0 && typeof item.at === 'number');
          const results = await Promise.allSettled(undo.map(async item => {
            const res = await post(API + '/subagents/restore', { ...item.body, dismissed_at: item.at }, headers);
            if (res?.data?.restored === item.count) crew.restoreOlder(item.parent, item.history);
          }));
          await refresh();
          if (results.some(result => result.status === 'rejected')) onDismissError?.();
        })();
      });
    }
  } : undefined;

  useEffect(() => { crew.own(null); }, [chat, crew]);
  useEffect(() => { if (!missing) void read.current(); }, [API, token, chat, running, chats, missing]);
  useEffect(() => {
    if (missing || !chats) return;
    const id = setInterval(() => { void read.current(); }, elsewhere || stale ? pollMs : 60_000);
    return () => clearInterval(id);
  }, [elsewhere, stale, missing, pollMs, chats]);
  return { store: crew, working };
}
