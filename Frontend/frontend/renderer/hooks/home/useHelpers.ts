/**
 * useHelpers — the helpers (sub-agents) a chat started, read from GET /subagents/list.
 *
 * Polls quickly while work or results are pending. A chat with finished helpers refreshes more
 * slowly so an open branch can cross its 24-hour threshold without another turn. `nudge` re-reads once when the caller sees something that may have started or
 * finished a helper (a turn ending, a helper result arriving), which restarts the poll if needed.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { isRemotePage } from '../../lib/remote/transport';
import { picturePath } from '../../lib/playtest-motion';

export type HelperStatus = 'running' | 'done' | 'idle' | 'error' | 'stopped' | 'interrupted';
export type HelperPhase = 'thinking' | 'writing' | 'running_tool' | 'waiting_approval' | 'waiting_background' | 'queued' | 'lane_starting' | 'lane_failed';

export interface HelperStep { tool: string; target?: string | null; seconds?: number | null }
export interface HelperLastStep { tool: string; target?: string | null; ok?: boolean; seconds?: number | null }

export interface HelperContext { percent: number; used: number; window: number }
export interface HelperWait {
  for: 'play' | 'scene_visit' | 'memory';
  holder?: string | null;
  position?: number | null;
  held_s?: number | null;
  remaining_s?: number | null;
}

export interface HelperProgress {
  wait?: HelperWait | null;
  phase?: HelperPhase | null;
  step?: HelperStep | null;
  steps_done?: number;
  steps_failed?: number;
  elapsed_s?: number;
  last_said?: string | null;
  idle_s?: number | null;
  card?: { title?: string | null; waiting_s?: number | null } | null;
  last_steps?: HelperLastStep[];
  /** The helper's worker lane (phase lane_starting / lane_failed): `reason` says why a lane did not open. */
  lane?: { name?: string | null; state?: string | null; elapsed_s?: number | null; reason?: string | null } | null;
  /** Tools that ran without reporting a result; the backend lists each name once. */
  unreported?: string[];
}

export interface Helper {
  agent_id: string;
  chat_id: number;
  /** The chat that started it. */
  parent_conv?: number;
  name: string;
  model_name?: string | null;
  provider_type?: string | null;
  effort?: string | null;
  status: HelperStatus;
  stale?: boolean;
  last_result?: string | null;
  progress?: HelperProgress | null;
  context?: HelperContext | null;
  dismissed?: boolean;
  older?: boolean;
  updated_at?: number;
  protected?: boolean;
  compacted_at?: number | null;
  /** Newest last: pictures of the game it captured (`game`) or opened (`look`) in its current or last turn. */
  pictures?: { path: string; kind?: string }[];
}

/**
 * Backend SUBAGENTS_API.md: `tripped` once the chat's automatic turns reached the limit,
 * `paused` after the user's Stop, `held` = results waiting. Continue is offered while held > 0.
 */
export interface FuseState { tripped: boolean; paused?: boolean; held: number; count?: number; limit?: number }

const NO_HELPERS: Helper[] = [];

export interface HelpersApi {
  helpers: Helper[];
  fuse: FuseState | null;
  /** When the last list arrived (ms): the strip adds the time since then to running counters. */
  fetchedAt: number;
  refresh: () => Promise<void>;
  stop: (agentId: string) => Promise<boolean>;
  stopAll: () => Promise<boolean>;
  say: SayHelper;
  stale: boolean;
  dismissFinished: () => Promise<void>;
  /** The held-results notice's Continue: releases them (and, after the fuse, allows ten more turns). */
  continueTurns: () => Promise<ContinueResult>;
}

/** ok: released (or already released); running: a turn still runs, try when it stops; failed. */
export type ContinueResult = 'ok' | 'running' | 'failed';

export type SayHelper = (agentId: string, text: string) => Promise<{ message_id: number; status: 'queued' | 'started' }>;

type Http = { get: (...a: any[]) => Promise<any>; post: (...a: any[]) => Promise<any> };

export const HELPER_POLL_MS = 2000;

const STATUSES: HelperStatus[] = ['running', 'done', 'idle', 'error', 'stopped', 'interrupted'];

/**
 * The list endpoint's rows (backend SUBAGENTS_API.md: `{agents: [...], fuse, text}`, a row is the
 * subagents table row: `id`, `child_conv`, ...). Named here as agent_id / chat_id; malformed rows
 * are dropped.
 */
export function parseHelperList(data: any): { helpers: Helper[]; fuse: FuseState | null } {
  const rows = Array.isArray(data) ? data
    : Array.isArray(data?.agents) ? data.agents
    : Array.isArray(data?.subagents) ? data.subagents
    : Array.isArray(data?.helpers) ? data.helpers
    : Array.isArray(data?.rows) ? data.rows : [];
  const helpers: Helper[] = rows
    .filter((r: any) => r && typeof r === 'object' && (r.agent_id ?? r.id) != null && typeof r.name === 'string')
    .map((r: any) => ({
      ...r,
      agent_id: String(r.agent_id ?? r.id),
      chat_id: Number(r.chat_id ?? r.child_conv),
      status: STATUSES.includes(r.status) ? r.status : 'idle',
      dismissed: Boolean(r.dismissed),
      pictures: (Array.isArray(r.pictures) ? r.pictures : []).filter((p: any) => picturePath(p?.path)).slice(-6),
    }));
  const f = data && !Array.isArray(data) ? data.fuse : null;
  const held = f && typeof f === 'object' ? Number(f.held) : 0;
  const fuse = f && typeof f === 'object'
    ? { tripped: !!f.tripped, paused: !!f.paused, held: Number.isFinite(held) ? held : 0,
        ...(typeof f.count === 'number' ? { count: f.count } : {}), ...(typeof f.limit === 'number' ? { limit: f.limit } : {}) }
    : null;
  return { helpers, fuse };
}

/** The id the backend's helper routes take: its numeric row id when the string is one. */
export const helperIdParam = (agentId: string): number | string =>
  /^\d+$/.test(agentId) ? Number(agentId) : agentId;

export const runningIds = (helpers: readonly Helper[]): string =>
  helpers.filter(h => h.status === 'running').map(h => h.agent_id).sort().join(',');

const STARTS = /(?:^|[_./:])agent_(?:start|send)$/;
/**
 * Finished calls of the newest answer that set a helper going. The parent may work on for minutes after
 * that, and nothing else would tell the page before its turn ends that there is a helper to follow.
 */
export const helperStarts = (messages: { tool_calls?: { tool: string; args?: any; success?: boolean }[] }[]): number =>
  (messages[messages.length - 1]?.tool_calls ?? [])
    .filter(c => c.success === true && (STARTS.test(c.tool) || STARTS.test(String(c.args?.tool ?? c.args?.ToolName ?? '')))).length;

/** What the helper list is read again on: another chat, a turn that begins or ends, a new message, a helper set going. */
export const helperNudge = (chat: { activeConvId: number | null; loading: boolean; messages: Parameters<typeof helperStarts>[0] }): HelperNudge =>
  `${chat.activeConvId}:${chat.loading}:${chat.messages.length + helperStarts(chat.messages)}`;

// The parent chat signals its conversation, loading state, and message count.
type HelperNudge = `${number | null | undefined}:${boolean}:${number}`;

export function useHelpers({ API, conversationId, token, http = axios as unknown as Http, nudge, pollMs = HELPER_POLL_MS, onList }: {
  API?: string;
  conversationId: number | null | undefined;
  token?: string | null;
  http?: Http;
  nudge?: HelperNudge;
  pollMs?: number;
  /** Every list that is applied, with the chat it belongs to. */
  onList?: (chat: number, helpers: Helper[]) => void;
}): HelpersApi {
  const [list, setList] = useState<{ owner: number; helpers: Helper[] } | null>(null);
  const helpers = list && list.owner === conversationId ? list.helpers : NO_HELPERS;
  const [fuse, setFuse] = useState<FuseState | null>(null);
  const [stale, setStale] = useState(false);
  /** The last read failed: with an empty list nothing else would ask again, and helpers at work stayed unseen. */
  const [missed, setMissed] = useState(false);
  const snapshot = useRef<Helper[]>([]);
  const failures = useRef(0);
  const stopBatch = useRef<{ chat: number; ids: string } | null>(null);
  const [fetchedAt, setFetchedAt] = useState(() => Date.now());
  const convRef = useRef(conversationId);
  convRef.current = conversationId;
  const onListRef = useRef(onList);
  onListRef.current = onList;
  // Reads can land out of order: a list read that left before a Stop and lands after the Stop's
  // own read would show the helper Running again (audit F1). Every read is numbered; a response is
  // applied only if it is newer than the last one applied and than the last action (Stop, Continue).
  const seqRef = useRef(0);
  const appliedRef = useRef(0);
  const barrierRef = useRef(0);
  // Only a real token goes on the call: an empty one would override the session header
  // useAuth puts on axios.defaults (the trap useAIConfig.ts documents).
  const headers = token ? { headers: { 'X-Session-Token': token } } : undefined;

  const refresh = useCallback(async () => {
    const id = convRef.current;
    if (!API || id == null) return;
    const seq = ++seqRef.current;
    const current = () => convRef.current === id && seq > appliedRef.current && seq >= barrierRef.current;
    try {
      const res = await http.get(`${API}/subagents/list?conversation_id=${id}`, headers);
      if (!current()) return;
      appliedRef.current = seq;
      failures.current = 0;
      setStale(false);
      setMissed(false);
      const parsed = parseHelperList(res?.data);
      snapshot.current = parsed.helpers;
      if (stopBatch.current?.ids !== runningIds(parsed.helpers)) stopBatch.current = null;
      setList({ owner: id, helpers: parsed.helpers });
      onListRef.current?.(id, parsed.helpers);
      setFuse(parsed.fuse);
      setFetchedAt(Date.now());
    } catch (error: any) {
      if (!current()) return;
      appliedRef.current = seq;
      // A backend without helpers answers 404 for good.
      setMissed(error?.response?.status !== 404);
      if (++failures.current === 3) {
        setStale(true);
        const list = snapshot.current.map(helper => ({ ...helper, stale: true }));
        setList({ owner: id, helpers: list });
        onListRef.current?.(id, list);
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token]);

  /** Reads already on their way when an action starts can only describe the state before it. */
  const fence = () => { barrierRef.current = seqRef.current + 1; };

  // A different chat: forget the old one's helpers at once, then read the new one's.
  useEffect(() => {
    snapshot.current = [];
    failures.current = 0;
    stopBatch.current = null;
    setStale(false);
    setMissed(false);
    setList(null);
    setFuse(null);
    fence();
    void refresh();
  }, [conversationId, refresh]);

  useEffect(() => { if (nudge !== undefined) void refresh(); }, [nudge, refresh]);

  const [, parentLoading] = nudge?.split(':') ?? [];
  // A parent can resume a dismissed helper without adding another message to the turn.
  const live = parentLoading === 'true' || helpers.some(h => h.status === 'running')
    || (fuse?.held ?? 0) > 0;
  const hasHelpers = helpers.length > 0;
  const wasLive = useRef(live);
  useEffect(() => {
    // The poll is ending: one last read settles what the final tick may have missed.
    if (wasLive.current && !live) void refresh();
    wasLive.current = live;
    if (!live && !hasHelpers && !stale && !missed) return;
    const id = setInterval(() => { void refresh(); }, live || stale || missed ? pollMs : 60_000);
    return () => clearInterval(id);
  }, [live, hasHelpers, stale, missed, pollMs, refresh]);

  const stop = useCallback(async (agentId: string) => {
    if (!API) return false;
    fence();
    let ok = true;
    try {
      await http.post(`${API}/subagents/stop`, { conversation_id: convRef.current, agent_id: helperIdParam(agentId) }, headers);
    } catch { ok = false; }
    fence();
    await refresh();
    return ok;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token, refresh]);

  const stopAll = useCallback(async () => {
    const chat = convRef.current;
    const running = snapshot.current.filter(h => h.status === 'running');
    if (!API || chat == null || !running.length) return false;
    const ids = runningIds(running);
    if (stopBatch.current?.chat === chat && stopBatch.current.ids === ids) return true;
    const batch = { chat, ids };
    stopBatch.current = batch;
    fence();
    const results = await Promise.allSettled(running.map(async h =>
      http.post(API + '/subagents/stop', { conversation_id: chat, agent_id: helperIdParam(h.agent_id) }, headers)));
    const ok = results.every(result => result.status === 'fulfilled');
    if (!ok && stopBatch.current === batch) stopBatch.current = null;
    if (convRef.current === chat) {
      fence();
      await refresh();
    }
    return ok;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token, refresh]);

  const say: SayHelper = useCallback(async (agentId, text) => {
    if (!API || conversationId == null) throw new Error();
    const id = helperIdParam(agentId);
    let data;
    try {
      if (isRemotePage()) {
        const response = await http.post(API + '/subagents/say', { conversation_id: conversationId, agent_id: id, text }, headers);
        data = response.data;
      } else {
        const ipc = (window as any).ipc;
        data = await ipc?.invoke('subagent-say', conversationId, id, text);
      }
    } catch (error: any) {
      const detail = error?.response?.data?.detail;
      throw new Error(typeof detail === 'string' ? detail : detail?.message);
    } finally {
      if (convRef.current === conversationId) void refresh();
    }
    if (typeof data?.error === 'string') throw new Error(data.error);
    if (!Number.isSafeInteger(data?.message_id) || !['queued', 'started'].includes(data.status)) throw new Error();
    return data;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, conversationId, http, token, refresh]);

  const dismissFinished = useCallback(async () => {
    const id = convRef.current;
    if (!API || id == null) return;
    fence();
    try {
      await http.post(`${API}/subagents/dismiss`, { conversation_id: id }, headers);
    } catch { /* the next read shows the truth */ }
    fence();
    await refresh();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token, refresh]);

  const continueTurns = useCallback(async (): Promise<ContinueResult> => {
    const id = convRef.current;
    if (!API || id == null) return 'failed';
    fence();
    try {
      if (isRemotePage()) {
        await http.post(`${API}/subagents/continue`, { conversation_id: id }, headers);
      } else {
        const answer = await (window as any).ipc?.invoke('subagent-continue', id);
        if (answer !== 'ok') return answer === 'running' ? 'running' : 'failed';
      }
    } catch (err: any) {
      if (err?.response?.status !== 409) return 'failed';
      // 409 nothing_held: already released (a second click, another window). Any other 409: a turn
      // of the parent chat is still running.
      if (err?.response?.data?.detail?.code !== 'nothing_held') return 'running';
    }
    fence();
    setFuse(f => (f ? { ...f, tripped: false, paused: false, held: 0 } : f));
    await refresh();
    return 'ok';
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token, refresh]);

  return { helpers, fuse, fetchedAt, refresh, stop, stopAll, say, stale, dismissFinished, continueTurns };
}
