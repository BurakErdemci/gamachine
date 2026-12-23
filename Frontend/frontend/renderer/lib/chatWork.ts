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

// The extra line lets lineDelta distinguish one blank line from an empty file.
const withEnd = (text: string) => text ? text.replace(/\r?\n$/, '') + '\n\0' : '\0';
/** Lines that came and went. A final terminator belongs to the preceding line. */
export const sizeOf = (before: string, after: string) => lineDelta(withEnd(before), withEnd(after));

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

type ChangeText = { edits: TextEdit[] } | { whole: string };

const wholeLine = (text: string) => !text || text.endsWith('\n');

function editSize(source: readonly TextEdit[]): WorkFile['size'] {
  const edits: TextEdit[] = [];
  for (const edit of source) {
    const last = edits.at(-1);
    if (last && last.next && last.next === edit.old) edits[edits.length - 1] = { ...edit, old: last.old };
    else edits.push(edit);
  }
  if (edits.every(e => wholeLine(e.old) && wholeLine(e.next))) {
    return sizeOf(edits.map(e => e.old).join(''), edits.map(e => e.next).join(''));
  }
  // Unrelated fragments may be on the same line. Their counts cannot be added.
  if (edits.length !== 1) return undefined;
  const { old, next } = edits[0];
  if (!old || !next) return undefined;
  return lineDelta(old, next);
}

function nextText(known: ChangeText, edits: readonly TextEdit[]): ChangeText | null {
  if ('edits' in known) {
    for (const edit of edits) known.edits.push(edit);
    return known;
  }
  let whole = known.whole;
  for (const { old, next } of edits) {
    const at = whole.indexOf(old);
    if (!old || at < 0 || whole.indexOf(old, at + 1) >= 0) return null;
    whole = whole.slice(0, at) + next + whole.slice(at + old.length);
  }
  return { whole };
}

/** Files this list of steps changed. `now`: the one being written at this moment. */
export function touched(steps: readonly ToolCallEntry[], project: string | null): { files: WorkFile[]; now: string | null } {
  const files = new Map<string, WorkFile>();
  const sides = new Map<string, ChangeText | null>();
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
    const known = sides.has(key) ? sides.get(key) ?? null : { edits: [] };
    if (!text) sides.set(key, null);
    else if ('whole' in text) sides.set(key, fresh ? text : null);
    else sides.set(key, known && !text.edits.some(e => e.all) ? nextText(known, text.edits) : null);
  }
  for (const [key, side] of sides) {
    if (!side) continue;
    const size = 'whole' in side ? sizeOf('', side.whole) : editSize(side.edits);
    if (size) files.set(key, { ...files.get(key)!, size });
  }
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

interface HelperTouch {
  agent: string;
  step: string;
  done?: number;
  elapsed?: number;
  running: boolean;
}
type ReportedFile = WorkFile & { touch?: HelperTouch };
interface HelperCursor {
  last: HelperTouch;
  seen: Set<string>;
}

/** The files in the helper's rolling list of completed steps. */
export function helperFiles(h: Helper, project: string | null): ReportedFile[] {
  const progress = h.progress;
  if (progress?.phase === 'queued') return [];
  const by = { name: h.name, cast: castOf(h.provider_type, h.model_name) };
  const steps = progress?.last_steps ?? [];
  const done = progress?.steps_done;
  const offset = Math.max(0, (done ?? steps.length) - steps.length);
  return steps.flatMap((s, i) => {
    const path = s.ok === false ? null : writes({ tool: s.tool, summary: s.target ?? '' }, project);
    if (!path) return [];
    return [{ path, by, touch: {
      agent: h.agent_id, step: JSON.stringify([offset + i, s.tool, s.target, s.seconds]),
      done, elapsed: progress?.elapsed_s, running: h.status === 'running',
    } }];
  });
}
export const helperNow = (h: Helper, project: string | null): string | null =>
  (h.status === 'running' && h.progress?.phase === 'running_tool' && h.progress.step
    ? writes({ tool: h.progress.step.tool, summary: h.progress.step.target ?? '' }, project) : null);

export const FILES_MOST = 60;
export const SHOTS_MOST = 24;
const CHATS_MOST = 150;
const STORAGE_CHARS_MOST = 2_000_000;
const HELPER_HISTORY_MOST = 20;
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
  private steps = new Map<number, { project: string; entries: Map<string, ToolCallEntry> }>();
  private heavy = new Set<number>();
  private helperCursors = new Map<number, Map<string, HelperCursor>>();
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
            files: w.files.filter((f: any) => typeof f?.path === 'string').slice(-FILES_MOST).map(({ n: _n, ...f }: WorkFile) => f), shots: w.shots.filter((s: unknown) => typeof s === 'string').slice(-SHOTS_MOST),
          });
        }
      }
    } catch { /* No storage: the records live as long as the window. */ }
    this.of.forEach((w, id) => {
      if (w.files.length || w.shots.length) {
        this.base.set(id, w);
        this.heavy.add(id);
      }
    });
    this.trim();
    return this.of;
  }
  get = (chat: number): ChatWork | null => this.all().get(chat) ?? null;

  private write(chat: number, next: ChatWork) {
    const all = this.all();
    all.delete(chat);
    all.set(chat, next);
    this.heavy.delete(chat);
    if (next.files.length || next.shots.length) this.heavy.add(chat);
    else this.clearHeavy(chat);
    this.trim();
    this.save();
  }
  private clearHeavy(chat: number) {
    this.heavy.delete(chat);
    this.base.delete(chat);
    this.steps.delete(chat);
    this.helperCursors.delete(chat);
  }
  private drop(chat: number) {
    this.all().delete(chat);
    this.clearHeavy(chat);
  }
  private trimOldest() {
    const chat = this.heavy.values().next().value;
    if (chat === undefined) return;
    const { at, end } = this.all().get(chat)!;
    this.all().set(chat, { ...EMPTY, at, end });
    this.clearHeavy(chat);
  }
  private trim() {
    while (this.heavy.size > CHATS_MOST) this.trimOldest();
  }
  private save() {
    try {
      let text = JSON.stringify([...this.all()]);
      while (text.length > STORAGE_CHARS_MOST && this.heavy.size) {
        this.trimOldest();
        text = JSON.stringify([...this.all()]);
      }
      localStorage.setItem(CHAT_WORK_KEY, text);
    } catch { /* The in-memory record is still available. */ }
    this.listeners.forEach(fn => fn());
  }

  /** The steps of this window, with `more` that are not written down yet. */
  stepsOf(chat: number, more: readonly ToolCallEntry[] = [], project?: string): ToolCallEntry[] {
    const known = this.steps.get(chat);
    const entries = known && (project === undefined || fileKey(known.project) === fileKey(project)) ? known.entries : null;
    const persisted = [...(entries?.values() ?? [])];
    if (!entries || !more.length) return [...persisted, ...more];
    const saved = new Set(persisted);
    return [...persisted, ...more.filter(step => step.id ? !entries.has(step.id) : !saved.has(step))];
  }

  /** What `chat` left in `project`, a turn that still runs (`live`: its steps) included. */
  lay(chat: number, project: string, live: readonly ToolCallEntry[] = []): Pick<ChatWork, 'files' | 'shots'> & { now: string | null } {
    this.all();
    const base = this.base.get(chat);
    const mine = base && fileKey(base.project) === fileKey(project) ? base : EMPTY;
    const steps = this.stepsOf(chat, live, project);
    const { files, now } = touched(steps, project);
    const joined = joinFiles(mine.files, files);
    const previous = this.get(chat);
    if (!previous || !previous.files.length || fileKey(previous.project) !== fileKey(project)) {
      return { files: joined, shots: joinShots(mine.shots, gameShots(steps, project)), now };
    }
    const order = new Map(previous.files.map((f, i) => [fileKey(f.path), i]));
    return {
      files: [...joined].sort((a, b) => (order.get(fileKey(a.path)) ?? Infinity) - (order.get(fileKey(b.path)) ?? Infinity)),
      shots: joinShots(mine.shots, gameShots(steps, project)), now,
    };
  }

  /** A turn of `chat` is over. All its steps may be given again: a known one is not counted twice. */
  turnOver(chat: number, messages: readonly Message[], project: string | null, end: WorkEnd, at = Date.now()) {
    const was = this.get(chat);
    if (!project) {
      this.write(chat, { ...(was ?? EMPTY), end, at });
      return;
    }
    const known = this.steps.get(chat);
    const scope = known && fileKey(known.project) === fileKey(project) ? known : { project, entries: new Map<string, ToolCallEntry>() };
    for (const m of messages) if (m.role === 'assistant') m.tool_calls?.forEach((step, i) => {
      if (step.success !== undefined && ((step.success && writes(step, project)) || playCall(step))) scope.entries.set(step.id ?? `${m.id}:${i}`, step);
    });
    if (scope !== known && !scope.entries.size && was && fileKey(was.project) !== fileKey(project)) {
      this.write(chat, { ...was, end, at });
      return;
    }
    if (scope !== known && was && was.project && fileKey(was.project) !== fileKey(project)) this.clearHeavy(chat);
    this.steps.set(chat, scope);
    const { files, shots } = this.lay(chat, project);
    this.write(chat, { files, shots, end, at, project });
  }

  private newHelperTouch(chat: number, touch: HelperTouch): boolean {
    let cursors = this.helperCursors.get(chat);
    if (!cursors) this.helperCursors.set(chat, cursors = new Map());
    let cursor = cursors.get(touch.agent);
    const last = cursor?.last;
    if (!cursor || (last && (
      (!last.running && touch.running) ||
      (touch.done !== undefined && last.done !== undefined && touch.done < last.done) ||
      (touch.elapsed !== undefined && last.elapsed !== undefined && touch.elapsed < last.elapsed)
    ))) {
      cursor = { last: touch, seen: new Set() };
      cursors.set(touch.agent, cursor);
      if (cursors.size > FILES_MOST) cursors.delete(cursors.keys().next().value!);
    }
    cursor.last = touch;
    if (cursor.seen.has(touch.step)) return false;
    cursor.seen.add(touch.step);
    if (cursor.seen.size > HELPER_HISTORY_MOST) cursor.seen.delete(cursor.seen.values().next().value!);
    return true;
  }

  /** What helpers of `chat` left, whenever their records say something new. */
  add(chat: number, project: string | null, files: readonly ReportedFile[], shots: readonly string[]) {
    if (!project || (!files.length && !shots.length)) return;
    const kept = this.get(chat);
    const was = kept?.project ? kept : { ...(kept ?? EMPTY), project };
    if (fileKey(was.project) !== fileKey(project)) return;
    const known = new Map(was.files.map(f => [fileKey(f.path), f]));
    const additions = files.flatMap(({ touch, by, ...file }): WorkFile[] => {
      if (touch && !this.newHelperTouch(chat, touch)) return [];
      const first = known.get(fileKey(file.path));
      const author = first ? first.by : by;
      return [{ ...file, ...(author ? { by: author } : {}), ...(by ? { n: 1 } : {}) }];
    });
    const next = { ...was, files: joinFiles(was.files, additions), shots: joinShots(was.shots, shots) };
    if (next.files === was.files && next.shots === was.shots) return;
    const base = this.base.get(chat) ?? { ...EMPTY, project };
    this.base.set(chat, { ...base, files: joinFiles(base.files, additions), shots: joinShots(base.shots, shots) });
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
