import type { Helper, HelperLastStep, HelperProgress } from '../hooks/home/useHelpers';
import { stepDoing, type Doing } from './robotPhase';
import { stripBidi } from './modelText';
import type { TKey } from './i18n';

/**
 * What the crew screen knows of a helper beyond its last record. The backend keeps the newest five steps of
 * the running turn and forgets them when it ends, so this window writes down what it reads while it reads it.
 * Nothing here is worked out or guessed: a step that no record ever showed is not in the list.
 */
export interface CrewLog {
  steps: HelperLastStep[];
  /** `steps_done` of the last record. */
  done: number;
  failed: number;
  /** The last thing it said, and how long its turn has taken so far. */
  said: string;
  seconds: number;
}

const MOST_STEPS = 200;
const MOST_HELPERS = 500;
const EMPTY: CrewLog = { steps: [], done: 0, failed: 0, said: '', seconds: 0 };

/** The log after one more record of the same helper. The same record twice changes nothing. */
export function followSteps(log: CrewLog | undefined, p: HelperProgress | null | undefined): CrewLog {
  const was = log ?? EMPTY;
  // A finished helper has no record any more; one that waits for its turn has an empty one.
  if (!p || p.phase === 'queued' || p.phase === 'lane_starting' || p.phase === 'lane_failed') return was;
  const done = p.steps_done ?? 0;
  const again = done < was.done || (p.elapsed_s ?? 0) + 5 < was.seconds;
  const base = again ? EMPTY : was;
  const last = p.last_steps ?? [];
  const more = Math.min(done - base.done, last.length);
  const said = p.last_said?.trim() || base.said;
  const seconds = p.elapsed_s ?? base.seconds;
  if (!again && !more && said === was.said && seconds === was.seconds && (p.steps_failed ?? 0) === was.failed) return was;
  return { steps: more > 0 ? [...base.steps, ...last.slice(-more)].slice(-MOST_STEPS) : base.steps, done, failed: p.steps_failed ?? base.failed, said, seconds };
}

const logs = new Map<number, CrewLog>();
/** Reads the newest list into the logs; called wherever the list is drawn, however often. */
export function followCrew(helpers: Helper[]): ReadonlyMap<number, CrewLog> {
  const retained = helpers.slice(-MOST_HELPERS);
  const present = new Set(retained.map(h => h.chat_id));
  for (const id of logs.keys()) if (!present.has(id)) logs.delete(id);
  for (const h of retained) logs.set(h.chat_id, followSteps(logs.get(h.chat_id), h.progress));
  return logs;
}
export const resetCrewLogsForTests = () => logs.clear();

/** A finished step in words: the same names as while it ran, in the past. */
export interface Did { key: TKey; values?: Doing['values']; ok: boolean; times: number }

export function didOf(steps: { tool: string; target?: string | null; args?: unknown; ok?: boolean }[]): Did[] {
  const out: Did[] = [];
  for (const s of steps) {
    const { key, values } = stepDoing(s.tool, s.args, s.target ?? '');
    const did: Did = { key: key.replace(/^now\./, 'did.') as TKey, values, ok: s.ok !== false, times: 1 };
    const last = out[out.length - 1];
    if (last && last.key === did.key && last.values?.ad === did.values?.ad && last.ok === did.ok) last.times++;
    else out.push(did);
  }
  return out;
}

/**
 * The notes the backend puts under a brief for the helper's own ears, word for word (`agentic/subagents.py`:
 * RESULT_CONTRACT, SHARED_EDITOR_NOTE, LANE_NOTE, EDITORLESS_NOTE; a test holds the two together). Only these,
 * whole and at the very end, are taken for them: a brief that merely speaks like one hides nothing.
 */
export const ADDED = {
  contract: '[GAMACHINE SUB-AGENT] You are a sub-agent: the AI of another Gamachine chat (the main agent) started you with the brief above; the user may not be watching this chat. Work only on the brief, in the same project folder. You cannot start sub-agents. End your turn with a self-contained report (what you did, what you found, what you did not check): your last message is sent to the main agent as your result.',
  shared: 'In the main editor, edit only your assigned scenes through scene_visit. Script changes in a lane need the main agent\'s lane_merge first. Play only your own scene with play_session(scene=...) and stop it when finished.',
  lane: 'You work in a Unity lane: this folder is a git worktree on branch gamachine/{name} with its own Unity editor (batch mode, no window). Change only the scenes and prefabs the brief gives you. Save every scene and prefab you change, then commit your work on this branch before your final report.',
  editorless: 'You work in an editorless Unity worktree on gamachine/{name}. Only edit files here. Use compile_check() against the main project\'s cached Unity state and report the verdict and diagnostics. Fix errors first and commit your file changes here. Do not open a second Unity editor. ',
} as const;
const literal = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace('\\{name\\}', '[a-z][a-z0-9-]{0,31}');
const AT_THE_END = new RegExp(`\\n\\n(?:${literal(ADDED.shared)}|(?:${literal(ADDED.lane)}|${literal(ADDED.editorless + ADDED.shared)})(?: Your reserved files: [^\\n]*\\.)?)\\n\\n${literal(ADDED.contract)}$`);

/** A brief as the main agent wrote it, and apart from it what the backend put under it. */
export function briefOf(told: string): { brief: string; added: string } {
  const at = told.search(AT_THE_END);
  return at < 0 ? { brief: told, added: '' } : { brief: told.slice(0, at), added: told.slice(at).trim() };
}

const JOB_CHARS = 180;

const plain = (line: string) => stripBidi(line).replace(/^\s*(?:#{1,6}|[-*+]|\d+[.)])\s+/, '').replace(/\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[*`]+/g, '').trim();

/** The job in one sentence: the brief's own first one, not a summary. `more`: there is more to read than that. */
export function jobOf(brief: string | null | undefined): { line: string; whole: string; added: string; more: boolean } | null {
  const { brief: own, added } = briefOf(brief ?? '');
  const whole = stripBidi(own).trim();
  const first = whole.split('\n').map(plain).find(Boolean);
  if (!first) return null;
  const end = /[.!?…](?=\s|$)/.exec(first.slice(8));
  let line = end ? first.slice(0, 8 + end.index + 1) : first;
  if (line.length > JOB_CHARS) line = `${line.slice(0, JOB_CHARS).replace(/\s+\S*$/, '')}…`;
  const hasLink = /\[[^\]]*\]\([^)]*\)|\[[^\]]+\]\[[^\]]*\]|<https?:\/\/[^>]+>/i.test(whole);
  return { line, whole, added, more: !!added || hasLink || plain(whole) !== line };
}
