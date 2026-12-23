import type { Message, ToolCallEntry } from '../components/home/types';
import type { Helper } from '../hooks/home/useHelpers';
import { toolTarget } from '../components/home/ToolBlock';
import { playCall, playFacts, type PlayCall } from './playtest';
import { castOf, stepDoing, type Cast } from './robotPhase';
import { asObject } from './playtest-motion';
import { lineDelta } from './pendingChange';

/**
 * What a chat has left behind: the project files it changed, the pictures of the game it saw and how its last
 * turn ended. The right panel lays this on the table for the chat on screen, the chat list shows the end of
 * every chat with it. Read from the steps that were really taken. The backend stores only an answer's words, so
 * a small record per chat is kept here (this machine, this window's storage) and survives a restart.
 */
export interface WorkFile {
  /** Absolute, as the step named it. */
  path: string;
  /** A step said that it did not exist before. */
  fresh?: boolean;
  /** The helper that touched it first; none: the chat's own agent. */
  by?: { name: string; cast: Cast };
  /** Lines that came and went, when every step said them; missing: at least one did not. */
  size?: { add: number; del: number };
  /** How often it was touched in this window: more than when somebody looked at it means it is news again. */
  n?: number;
}
export type WorkEnd = 'done' | 'fail' | 'stop';
export interface ChatWork {
  /** In the order they were first touched. */
  files: readonly WorkFile[];
  /** Pictures of the game, newest last. */
  shots: readonly string[];
  end: WorkEnd | null;
  /** When the last turn ended (ms). */
  at: number;
  /** The project it happened in: a picture or a path of another project cannot be opened here. */
  project: string;
}

export const slash = (p: string) => p.replace(/\\/g, '/');
export const fileKey = (p: string) => slash(p).toLowerCase();
const ABSOLUTE = /^(?:[A-Za-z]:[\\/]|\/|\\\\)/;

/** The path inside the project, or null: a scratch file in a temp folder is not part of the game. */
export function inProject(path: string, project: string | null): string | null {
  if (!project || !path || /[\n…]/.test(path)) return null;
  const root = project.replace(/[\\/]+$/, '');
  const whole = ABSOLUTE.test(path) ? path : `${root}${root.includes('\\') ? '\\' : '/'}${root.includes('\\') ? path.replace(/\//g, '\\') : path}`;
  return fileKey(whole).startsWith(`${fileKey(root)}/`) && !/(?:^|\/)\.\.(?:\/|$)/.test(slash(whole)) ? whole : null;
}

const DELETES = /delete|remove/i;
/** The file a step writes, when it says so. */
export function writes(step: Pick<ToolCallEntry, 'tool' | 'args' | 'summary'>, project: string | null): string | null {
  const args = asObject(step.args);
  const inner = args.tool ?? args.ToolName;
  if (DELETES.test(typeof inner === 'string' ? inner : step.tool.split('__').pop()!)) return null;
  if (stepDoing(step.tool, step.args, step.summary).phase !== 'write') return null;
  const named = toolTarget(step) ?? [args.Path, args.AbsolutePath, args.TargetFile].find(v => typeof v === 'string' && v) as string | undefined ?? step.summary;
  return named && /\.[A-Za-z0-9]{1,12}$/.test(named.trim()) ? inProject(named.trim(), project) : null;
}

const chop = (s: string) => s.replace(/\r?\n$/, '');
/** Lines that came and went. The end of the last line is not a line of its own. */
export const sizeOf = (before: string, after: string) => lineDelta(chop(before), chop(after));

export interface TextEdit { old: string; next: string; all: boolean }
/** What a step did to its file's text: single replacements, a whole new text, or null when its arguments do not say. */
export function textOf(step: Pick<ToolCallEntry, 'args'>): { edits: TextEdit[] } | { whole: string } | null {
  const a = asObject(step.args);
  const one = (e: Record<string, unknown>): TextEdit | null => (typeof e.old_string === 'string' && typeof e.new_string === 'string'
    ? { old: e.old_string, next: e.new_string, all: e.replace_all === true } : null);
  if (Array.isArray(a.edits)) {
    const edits = a.edits.map(e => one(asObject(e)));
    return edits.length && edits.every(e => e !== null) ? { edits: edits as TextEdit[] } : null;
  }
  const edit = one(a);
  if (edit) return { edits: [edit] };
  return typeof a.content === 'string' ? { whole: a.content } : null;
}

/** Files this list of steps changed. `now`: the one being written at this moment. */
export function touched(steps: readonly ToolCallEntry[], project: string | null): { files: WorkFile[]; now: string | null } {
  const files = new Map<string, WorkFile>();
  // Both sides of all edits of a file together: a line one step brought and the next one took away is not counted.
  const sides = new Map<string, { old: string[]; next: string[] } | null>();
  let now: string | null = null;
  for (const step of steps) {
    if (step.success === false) continue;
    const path = writes(step, project);
    if (!path) continue;
    if (step.success === undefined) { now = path; continue; }
    const key = fileKey(path);
    const fresh = files.get(key)?.fresh || /created successfully/i.test(step.output ?? '');
    files.set(key, { path, ...(fresh ? { fresh } : {}), n: (files.get(key)?.n ?? 0) + 1 });
    const text = textOf(step);
    const known = sides.has(key) ? sides.get(key)! : { old: [], next: [] };
    if (!text || !known || ('edits' in text && text.edits.some(e => e.all)) || ('whole' in text && !fresh)) sides.set(key, null);
    // A whole text replaces everything the steps before it brought.
    else if ('whole' in text) sides.set(key, { old: [], next: [text.whole] });
    else sides.set(key, { old: [...known.old, ...text.edits.map(e => e.old)], next: [...known.next, ...text.edits.map(e => e.next)] });
  }
  for (const [key, side] of sides) if (side) files.set(key, { ...files.get(key)!, size: sizeOf(side.old.filter(Boolean).map(chop).join('\n'), side.next.filter(Boolean).map(chop).join('\n')) });
  // A step that never got its answer is not "now" once another one came after it.
  const last = steps[steps.length - 1];
  return { files: [...files.values()], now: last && last.success === undefined ? now : null };
}

/** Pictures of the game, oldest first; those of a play that still runs are left to the chat's own card. */
export function gameShots(steps: readonly ToolCallEntry[], project: string | null): string[] {
  const plays = steps.filter(s => s.success !== undefined).map(playCall).filter((c): c is PlayCall => c !== null);
  return plays.length ? [...new Set(playFacts(plays).reel.map(s => s.path))].filter(p => inProject(p, project) !== null) : [];
}

/** How the turn whose runtime went from working to not working ended. */
export function endOf(messages: readonly Message[], failed: boolean): WorkEnd {
  const last = messages.filter(m => m.role === 'assistant').at(-1);
  if (last?.stopped || last?.notices?.some(n => n.kind === 'stopped')) return 'stop';
  return failed ? 'fail' : 'done';
}

/** The files a helper's record names. It keeps its last steps only, and a long path is cut: those are left out. */
export function helperFiles(h: Helper, project: string | null): WorkFile[] {
  const by = { name: h.name, cast: castOf(h.provider_type, h.model_name) };
  return (h.progress?.last_steps ?? []).filter(s => s.ok !== false).flatMap(s => {
    const path = writes({ tool: s.tool, summary: s.target ?? '' }, project);
    return path ? [{ path, by }] : [];
  });
}
export const helperNow = (h: Helper, project: string | null): string | null =>
  (h.status === 'running' && h.progress?.phase === 'running_tool' && h.progress.step
    ? writes({ tool: h.progress.step.tool, summary: h.progress.step.target ?? '' }, project) : null);

export const FILES_MOST = 60;
export const SHOTS_MOST = 24;
const CHATS_MOST = 150;
export const CHAT_WORK_KEY = 'gm.chatWork';

/** Files not known yet are added at the end; a known one keeps its place and whoever touched it first. The same array when nothing is new. */
export function joinFiles(was: readonly WorkFile[], next: readonly WorkFile[]): readonly WorkFile[] {
  const all = new Map(was.map(f => [fileKey(f.path), f]));
  let news = false;
  for (const f of next) {
    const key = fileKey(f.path);
    const old = all.get(key);
    if (old && !f.n && (old.fresh || !f.fresh)) continue;
    news = true;
    if (!old) { all.set(key, f); continue; }
    const { size: _size, ...rest } = old;
    const size = !f.n ? old.size : old.size && f.size ? { add: old.size.add + f.size.add, del: old.size.del + f.size.del } : undefined;
    all.set(key, { ...rest, ...(f.fresh || old.fresh ? { fresh: true } : {}), ...(size ? { size } : {}), n: (old.n ?? 0) + (f.n ?? 0) });
  }
  return news ? [...all.values()].slice(-FILES_MOST) : was;
}
/** New pictures after the known ones; the same array when there are none. */
export function joinShots(was: readonly string[], next: readonly string[]): readonly string[] {
  const known = new Set(was);
  const news = next.filter(p => !known.has(p));
  return news.length ? [...was, ...news].slice(-SHOTS_MOST) : was;
}

const EMPTY: ChatWork = { files: [], shots: [], end: null, at: 0, project: '' };

/** The records of all chats. Outside React: one chat's news redraws its own row and nothing else. */
export class WorkBook {
  private of: Map<number, ChatWork> | null = null;
  /** What was known of a chat apart from the steps below: from before this window, and from its helpers. */
  private base = new Map<number, ChatWork>();
  /** Every finished step of this window that touched a file or the game, each once. In memory only: their texts are what a change is shown from. */
  private steps = new Map<number, Map<string, ToolCallEntry>>();
  private listeners = new Set<() => void>();
  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };

  private all(): Map<number, ChatWork> {
    if (this.of) return this.of;
    this.of = new Map();
    try {
      const raw = JSON.parse(localStorage.getItem(CHAT_WORK_KEY) || '[]');
      if (Array.isArray(raw)) for (const e of raw) {
        const w = Array.isArray(e) && Number.isInteger(e[0]) ? e[1] : null;
        if (w && Array.isArray(w.files) && Array.isArray(w.shots) && typeof w.project === 'string' && typeof w.at === 'number') {
          this.of.set(e[0], {
            ...EMPTY, at: w.at, project: w.project, end: ['done', 'fail', 'stop'].includes(w.end) ? w.end : null,
            // `n` counts the touches of one window; what was looked at is not remembered over a restart.
            files: w.files.filter((f: any) => typeof f?.path === 'string').map(({ n: _n, ...f }: WorkFile) => f), shots: w.shots.filter((s: unknown) => typeof s === 'string'),
          });
        }
      }
    } catch { /* No storage: the records live as long as the window. */ }
    this.of.forEach((w, id) => this.base.set(id, w));
    return this.of;
  }
  get = (chat: number): ChatWork | null => this.all().get(chat) ?? null;

  private write(chat: number, next: ChatWork) {
    const all = this.all();
    all.delete(chat);
    all.set(chat, next);
    while (all.size > CHATS_MOST) this.drop(all.keys().next().value!);
    this.save();
  }
  private drop(chat: number) { this.all().delete(chat); this.base.delete(chat); this.steps.delete(chat); }
  private save() {
    try { localStorage.setItem(CHAT_WORK_KEY, JSON.stringify([...this.all()])); } catch { /* as above */ }
    this.listeners.forEach(fn => fn());
  }

  /** The steps of this window, with `more` that are not written down yet. */
  stepsOf(chat: number, more: readonly ToolCallEntry[] = []): ToolCallEntry[] { return [...(this.steps.get(chat)?.values() ?? []), ...more]; }

  /** What `chat` left in `project`, a turn that still runs (`live`: its steps) included. */
  lay(chat: number, project: string, live: readonly ToolCallEntry[] = []): Pick<ChatWork, 'files' | 'shots'> & { now: string | null } {
    this.all();
    const base = this.base.get(chat);
    const mine = base && fileKey(base.project) === fileKey(project) ? base : EMPTY;
    const steps = this.stepsOf(chat, live);
    const { files, now } = touched(steps, project);
    return { files: joinFiles(mine.files, files), shots: joinShots(mine.shots, gameShots(steps, project)), now };
  }

  /** A turn of `chat` is over. All its steps may be given again: a known one is not counted twice. */
  turnOver(chat: number, messages: readonly Message[], project: string | null, end: WorkEnd, at = Date.now()) {
    if (!project) return;
    const was = this.get(chat);
    const known = this.steps.get(chat) ?? new Map<string, ToolCallEntry>();
    this.steps.set(chat, known);
    for (const m of messages) if (m.role === 'assistant') m.tool_calls?.forEach((step, i) => {
      if (step.success !== undefined && (writes(step, project) || playCall(step))) known.set(step.id ?? `${m.id}:${i}`, step);
    });
    const { files, shots } = this.lay(chat, project);
    // The project on screen may have changed while the turn ran: nothing of this one is taken for the other's.
    if (was && fileKey(was.project) !== fileKey(project) && !files.length && !shots.length) { this.write(chat, { ...was, end, at }); return; }
    this.write(chat, { files, shots, end, at, project });
  }

  /** What helpers of `chat` left, whenever their records say something new. */
  add(chat: number, project: string | null, files: readonly WorkFile[], shots: readonly string[]) {
    if (!project || (!files.length && !shots.length)) return;
    const was = this.get(chat) ?? { ...EMPTY, project };
    if (fileKey(was.project) !== fileKey(project)) return;
    const next = { ...was, files: joinFiles(was.files, files), shots: joinShots(was.shots, shots) };
    if (next.files === was.files && next.shots === was.shots) return;
    const base = this.base.get(chat) ?? { ...EMPTY, project };
    const known = new Set(was.files.map(f => fileKey(f.path)));
    this.base.set(chat, { ...base, files: joinFiles(base.files, files.filter(f => !known.has(fileKey(f.path)))), shots: joinShots(base.shots, shots) });
    this.write(chat, next);
  }

  /** Chats that are gone take their record along. */
  keep(chats: Iterable<number>) {
    const left = new Set(chats);
    const gone = [...this.all().keys()].filter(id => !left.has(id));
    if (!gone.length) return;
    gone.forEach(id => this.drop(id));
    this.save();
  }

  /** The newest picture anybody saw of this project's game. */
  face = (project: string | null): string | null => {
    if (!project) return null;
    let best: ChatWork | null = null;
    for (const w of this.all().values()) if (w.shots.length && fileKey(w.project) === fileKey(project) && (!best || w.at >= best.at)) best = w;
    return best?.shots[best.shots.length - 1] ?? null;
  };
}

/** One book for the window. */
export const chatWork = new WorkBook();
