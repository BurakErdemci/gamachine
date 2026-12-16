import type { TKey } from './i18n';
import type { PendingPair, RemoteDevice, RemoteResult } from './remoteControl';

export type TeamSide = 'hub' | 'peer';

export interface TeamStatus {
  state: 'off' | 'connecting' | 'online' | 'teammate_offline' | 'version_mismatch';
  role?: TeamSide;
  teammate?: string | null;
  project?: string | null;
}

export interface TeamInvite {
  link: string;
  qr_url?: string;
  expires_at?: number;
}

export interface TeamChat { id: number; title: string; busy: boolean }

export interface TeamBoardEntry {
  id: number;
  side: TeamSide;
  owner_name: string;
  chat_id: number;
  chat_title: string;
  paths: string[];
  doing: string;
  updated_at: string;
}

interface TeamBoardSnapshot {
  state: string;
  entries: TeamBoardEntry[];
  rev?: number;
}

const ERROR_KEYS: Record<string, TKey> = {
  offline: 'team.err.offline',
  timeout: 'team.err.timeout',
  not_linked: 'team.err.notLinked',
  version: 'team.err.version',
  remote_off: 'team.err.remoteOff',
  not_bound: 'team.err.notBound',
  unknown_chat: 'team.err.unknownChat',
  empty: 'team.err.empty',
  too_long: 'team.err.tooLong',
  chain_limit: 'team.err.chainLimit',
  rate_limited: 'team.err.rateLimited',
  not_allowed: 'team.err.notAllowed',
  invite_expired: 'team.err.inviteExpired',
  no_pending_pairing: 'remote.err.noPending',
  phone_left: 'team.err.pairLeft',
  relay_unreachable: 'remote.err.relayUnreachable',
  relay_reconnecting: 'remote.err.relayReconnecting',
  unreachable: 'remote.err.unreachable',
};

export function teamErrorKey(code: string): TKey {
  return Object.hasOwn(ERROR_KEYS, code) ? ERROR_KEYS[code] : 'team.err.generic';
}

export function createTeamLink(api: string, token: string) {
  async function invoke<T>(action: string, arg?: unknown): Promise<RemoteResult<T>> {
    try {
      return await window.ipc.invoke('team-link', action, arg);
    } catch {
      return { ok: false, code: 'unreachable' };
    }
  }

  async function call<T>(path: string, signal?: AbortSignal, body?: object): Promise<RemoteResult<T>> {
    try {
      const response = await fetch(`${api}/team${path}`, {
        method: body ? 'POST' : 'GET', signal,
        headers: {
          'X-Session-Token': token,
          ...(body ? { 'Content-Type': 'application/json' } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      });
      const data = await response.json().catch(() => undefined);
      if (!response.ok) {
        const detail = data?.detail ?? data;
        const code = detail?.code ?? detail?.error ?? detail;
        return { ok: false, status: response.status, code: typeof code === 'string' ? code : 'unknown' };
      }
      if (data === undefined) return { ok: false, code: 'unknown' };
      return { ok: true, data };
    } catch {
      return { ok: false, code: 'unreachable' };
    }
  }

  return {
    status: (signal?: AbortSignal) => call<TeamStatus>('/status', signal),
    invite: (projectPath: string) => invoke<TeamInvite>('invite', projectPath),
    pending: (signal?: AbortSignal) => call<{ pending: PendingPair | null }>('/pending', signal),
    approve: () => invoke<{ device: RemoteDevice }>('approve'),
    reject: () => invoke<{ rejected: boolean }>('reject'),
    join: (link: string, projectPath: string, name: string) =>
      invoke<{ sas: string }>('join', { link, project_path: projectPath, name }),
    disconnect: () => invoke<void>('unlink'),
    getAutoWake: (signal?: AbortSignal) => call<{ enabled: boolean }>('/auto-wake', signal),
    setAutoWake: (enabled: boolean) => invoke<{ enabled: boolean }>('set-auto-wake', enabled),
    getBoard: (signal?: AbortSignal) => call<TeamBoardSnapshot>('/board', signal),
    releaseBoardEntry: (conversationId: number, paths?: string[]) =>
      invoke<{ status: 'released'; entry: TeamBoardEntry | null }>('release', {
        conversation_id: conversationId, paths,
      }),
    chats: (conversationId: number) => call<{ chats: TeamChat[] }>(`/chats?conversation_id=${conversationId}`),
    send: (conversationId: number, to: number, body: string) =>
      call<{ status: 'accepted' }>('/send', undefined, { conversation_id: conversationId, to, body }),
  };
}
