import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import axios from 'axios';
import { CrewStore } from '../../lib/crewTree';
import { parseHelperList } from './useHelpers';
import type { ConvStatus } from './useChat';

export const CREW_POLL_MS = 2500;
type Http = { get: (...a: any[]) => Promise<any> };

/**
 * The helpers of all chats for the chat list (GET /subagents/overview). The chat on screen has its own read
 * (`useHelpers`, which writes into the same store), so this one runs on a timer only while a helper or a turn
 * of ANOTHER chat is at work; otherwise it reads once when the chats, or what they do, change.
 */
export function useCrewTree({ API, token, chat, status, chats, http = axios as unknown as Http, pollMs = CREW_POLL_MS }: {
  API?: string;
  token?: string | null;
  /** The chat on screen. */
  chat: number | null;
  status: Record<number, ConvStatus>;
  /** How many chats are listed: a deleted one took its helpers along. */
  chats: number;
  http?: Http;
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
  const read = useRef(async () => {});
  read.current = async () => {
    if (!API || token == null) return;
    const mine = ++seq.current;
    try {
      const res = await http.get(`${API}/subagents/overview`, token ? { headers: { 'X-Session-Token': token } } : undefined);
      if (mine === seq.current) crew.putAll(parseHelperList(res?.data).helpers);
    } catch (err: any) {
      if (err?.response?.status === 404) setMissing(true);
      // Anything else is a blip: the rows stay as they were and the next read tells.
    }
  };

  useEffect(() => { crew.own(null); }, [chat, crew]);
  useEffect(() => { if (!missing) void read.current(); }, [API, token, chat, running, chats, missing]);
  useEffect(() => {
    if (!elsewhere || missing) return;
    const id = setInterval(() => { void read.current(); }, pollMs);
    return () => clearInterval(id);
  }, [elsewhere, missing, pollMs]);
  return { store: crew, working };
}
