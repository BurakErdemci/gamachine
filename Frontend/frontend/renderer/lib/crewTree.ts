import type { Helper } from '../hooks/home/useHelpers';
import type { ConvStatus } from '../hooks/home/useChat';
import { helperDoing } from './robotPhase';

/**
 * The helpers of every chat, as the branches of the chat list draw them. One small store outside React: a
 * helper's step redraws its own row and nothing else, and a read that brings no news redraws nothing at all.
 */

const NOBODY: readonly Helper[] = [];

export const isWorking = (h: Pick<Helper, 'status'>) => h.status === 'running';
export const isAsking = (h: Helper, asking?: ReadonlySet<number>) => helperDoing(h, asking).phase === 'ask';

/** Everything a row says about a helper; two records with the same look need no new drawing. */
const look = (h: Helper): string => {
  const d = helperDoing(h);
  return [h.chat_id, h.name, h.model_name, h.provider_type, h.status, d.phase, d.key, d.values?.ad ?? d.values?.n ?? ''].join('\u0000');
};

export class CrewStore {
  private of = new Map<number, readonly Helper[]>();
  private listeners = new Set<() => void>();
  private atWork: ReadonlySet<number> = new Set();
  /** The chat whose own, faster read (`useHelpers`) is the one to believe. */
  private owned: number | null = null;
  /** Groups that opened by themselves, and the ones the user pressed in this session. Kept here: a row is
   *  drawn anew when its chat moves between the two lists. */
  readonly autoOpen = new Set<number>();
  readonly touched = new Set<number>();

  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  get = (chat: number): readonly Helper[] => this.of.get(chat) ?? NOBODY;
  /** Chats with a helper at work. The same set until that changes. */
  working = (): ReadonlySet<number> => this.atWork;

  own(chat: number | null) { this.owned = chat; }

  /** The whole list of one chat. */
  put(chat: number, helpers: readonly Helper[]) { if (this.write(chat, helpers)) this.tell(); }

  /** Every chat's helpers in one read; a chat that is not in it has none. */
  putAll(rows: readonly Helper[]) {
    const by = new Map<number, Helper[]>();
    for (const h of rows) {
      if (h.parent_conv == null) continue;
      const list = by.get(h.parent_conv);
      if (list) list.push(h); else by.set(h.parent_conv, [h]);
    }
    let news = false;
    for (const chat of new Set([...this.of.keys(), ...by.keys()])) {
      if (chat !== this.owned) news = this.write(chat, by.get(chat) ?? NOBODY) || news;
    }
    if (news) this.tell();
  }

  private write(chat: number, helpers: readonly Helper[]): boolean {
    const was = this.get(chat);
    const listed = helpers.filter(h => !h.dismissed);
    const before = new Map(was.map(h => [h.agent_id, h]));
    const next = listed.map(h => { const old = before.get(h.agent_id); return old && look(old) === look(h) ? old : h; });
    if (next.length === was.length && next.every((h, i) => h === was[i])) return false;
    if (next.length) this.of.set(chat, next); else this.of.delete(chat);
    return true;
  }

  private tell() {
    const now = [...this.of].filter(([, list]) => list.some(isWorking)).map(([id]) => id);
    if (now.length !== this.atWork.size || now.some(id => !this.atWork.has(id))) this.atWork = new Set(now);
    this.listeners.forEach(fn => fn());
  }
}

/**
 * A chat whose own turn is over while its helpers still work is not over: their results will wake it. Without
 * this it left the active tasks the moment the main agent stopped talking.
 */
export function withCrew(status: Record<number, ConvStatus>, working: ReadonlySet<number>): Record<number, ConvStatus> {
  let out = status;
  for (const id of working) {
    if (status[id] === 'running' || status[id] === 'awaiting') continue;
    if (out === status) out = { ...status };
    out[id] = 'running';
  }
  return out;
}

// ---- open or folded ----

export type CrewChoice = 'open' | 'shut';
export const CREW_CHOICE_KEY = 'gm.crewTree';
/** The newest choices are kept; a list of thousands of chats must not fill the storage. */
const CHOICES_MOST = 200;

const readChoices = (): [number, CrewChoice][] => {
  try {
    const raw = JSON.parse(localStorage.getItem(CREW_CHOICE_KEY) || '[]');
    return Array.isArray(raw) ? raw.filter(e => Array.isArray(e) && Number.isInteger(e[0]) && (e[1] === 'open' || e[1] === 'shut')) : [];
  } catch { return []; }
};
export const crewChoice = (chat: number): CrewChoice | null => readChoices().find(([id]) => id === chat)?.[1] ?? null;
/** `null`: the user went back to what the group does by itself, so there is nothing to remember. */
export const saveCrewChoice = (chat: number, choice: CrewChoice | null) => {
  try {
    localStorage.setItem(CREW_CHOICE_KEY, JSON.stringify([...(choice ? [[chat, choice]] : []), ...readChoices().filter(([id]) => id !== chat)].slice(0, CHOICES_MOST)));
  } catch { /* The choice holds for this session when storage is denied. */ }
};

/**
 * `none`: nothing under the chat (its row only says how many). `line`: one quiet line. `open`: a row for each.
 * The user's own choice wins; otherwise a group is open while it opened by itself, a line under the chat on
 * screen and wherever somebody works, and no line at all under a chat that is neither.
 */
export type CrewShape = 'none' | 'line' | 'open';
export function crewShape({ count, choice, auto, here, working, touched }: {
  count: number; choice: CrewChoice | null; auto: boolean; here: boolean; working: boolean; touched: boolean;
}): CrewShape {
  if (!count) return 'none';
  if (choice === 'open' || (choice === null && auto)) return 'open';
  return here || working || touched ? 'line' : 'none';
}

// ---- what the line says ----

export interface CrewLine { key: 'one' | 'asksOne' | 'asks' | 'works' | 'worksOne' | 'failed' | 'ended' | 'endedOne' | 'done' | 'doneOne' | 'count'; n: number; name?: string; f?: number }

/** One sentence for a folded group: who waits for the user, else who works, else how it ended. */
export function crewLine(helpers: readonly Helper[], open: boolean, asking?: ReadonlySet<number>): CrewLine {
  const n = helpers.length;
  if (open) return { key: n === 1 ? 'one' : 'count', n };
  const asks = helpers.filter(h => isAsking(h, asking));
  if (asks.length) return asks.length === 1 ? { key: 'asksOne', n: 1, name: asks[0].name } : { key: 'asks', n: asks.length };
  const works = helpers.filter(isWorking).length;
  if (works) return { key: works === 1 ? 'worksOne' : 'works', n: works };
  const failed = helpers.filter(h => h.status === 'error').length;
  if (failed) return { key: 'failed', n, f: failed };
  if (helpers.every(h => h.status === 'done')) return { key: n === 1 ? 'doneOne' : 'done', n };
  return { key: n === 1 ? 'endedOne' : 'ended', n };
}

// ---- a very large crew ----

export const CREW_ROWS = 8;
/** The rows to draw: at most `CREW_ROWS`, and never without one that waits, works or is open. In their own order. */
export function crewRows(helpers: readonly Helper[], all: boolean, keep: (h: Helper) => boolean): { rows: readonly Helper[]; more: number } {
  if (all || helpers.length <= CREW_ROWS + 1) return { rows: helpers, more: 0 };
  const must = new Set(helpers.filter(keep));
  for (const h of helpers) { if (must.size >= CREW_ROWS) break; must.add(h); }
  const rows = helpers.filter(h => must.has(h));
  return { rows, more: helpers.length - rows.length };
}
