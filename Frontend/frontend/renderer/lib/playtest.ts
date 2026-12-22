/**
 * What the agent's own play tests say about themselves (unity-mcp: play_session, play_step, play_run,
 * play_capture, run_playtest). Only facts that reached the page are read; nothing here guesses.
 *
 * The reply is the tool's JSON, but it seldom arrives whole: Claude and Codex cut it at 3000 characters
 * and Codex wraps it in its own result object. `readJson` therefore reads as far as the text goes and
 * drops the piece it was cut in, and `cut` says that something is missing.
 */
import type { ToolCallEntry } from '../components/home/types';

const PLAY = /(?:^|[_./:])(play_session|play_step|play_run|play_capture|run_playtest)$/;
export type PlayTool = 'play_session' | 'play_step' | 'play_run' | 'play_capture' | 'run_playtest';

export interface PlayCall { tool: PlayTool; args: Record<string, unknown>; entry: ToolCallEntry }

const asObject = (v: unknown): Record<string, any> => (v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {});

export function playCall(entry: ToolCallEntry): PlayCall | null {
  const direct = PLAY.exec(entry.tool || '');
  if (direct) return { tool: direct[1] as PlayTool, args: asObject(entry.args), entry };
  // Codex names every MCP call the same and keeps the tool and its (JSON text) arguments inside.
  const args = asObject(entry.args);
  const inner = typeof args.tool === 'string' ? PLAY.exec(args.tool) : null;
  if (!inner) return null;
  const given = typeof args.arguments === 'string' ? readJson(args.arguments).value : args.arguments;
  return { tool: inner[1] as PlayTool, args: asObject(given), entry };
}

/** JSON as far as `text` goes. An object the text was cut in is in `open`; a number or word cut short is dropped. */
export function readJson(text: string): { value: unknown; cut: boolean; open: Set<unknown> } {
  let i = 0;
  let cut = false;
  const open = new Set<unknown>();
  const END = Symbol('end');
  const space = () => { while (i < text.length && ' \t\r\n'.includes(text[i])) i++; };
  const string = (): string => {
    let out = '';
    i++;
    while (i < text.length && text[i] !== '"') {
      if (text[i] === '\\') {
        const code = text[i + 1];
        if (code === 'u') {
          const n = parseInt(text.slice(i + 2, i + 6), 16);
          if (!Number.isNaN(n)) out += String.fromCharCode(n);
          i += 6;
        } else { out += ({ n: '\n', t: '\t', r: '\r', b: '\b', f: '\f' } as Record<string, string>)[code] ?? code ?? ''; i += 2; }
      } else out += text[i++];
    }
    if (i >= text.length) cut = true; else i++;
    return out;
  };
  const value = (): unknown => {
    space();
    if (i >= text.length) { cut = true; return END; }
    const c = text[i];
    if (c === '"') return string();
    if (c === '{' || c === '[') {
      const list = c === '[';
      const out: any = list ? [] : {};
      i++;
      for (;;) {
        space();
        if (i >= text.length) { cut = true; open.add(out); return out; }
        if (text[i] === (list ? ']' : '}')) { i++; return out; }
        if (text[i] === ',') { i++; continue; }
        let key = '';
        if (!list) {
          if (text[i] !== '"') throw new Error('not json');
          key = string();
          space();
          if (cut || i >= text.length) { cut = true; open.add(out); return out; }
          if (text[i++] !== ':') throw new Error('not json');
        }
        const v = value();
        if (v !== END) { if (list) out.push(v); else out[key] = v; }
        if (cut) { open.add(out); return out; }
      }
    }
    const word = /^[^,\]}\s]*/.exec(text.slice(i))![0];
    if (!word) throw new Error('not json');
    i += word.length;
    if (i >= text.length && !/^(true|false|null)$/.test(word)) { cut = true; return END; }
    if (word === 'true') return true;
    if (word === 'false') return false;
    if (word === 'null' || word === 'NaN') return null;
    const n = Number(word);
    if (Number.isNaN(n)) throw new Error('not json');
    return n;
  };
  try {
    const v = value();
    return { value: v === END ? undefined : v, cut, open };
  } catch { return { value: undefined, cut: false, open }; }
}

interface Reply { ok: boolean; error?: string; data: Record<string, any>; cut: boolean; open: Set<unknown> }

function readReply(entry: ToolCallEntry): Reply | null {
  // agy puts the whole reply in `summary`; the others keep one line of it there.
  const raw = (entry.output || entry.summary || '').replace(/\n… \[[^\]]*\]\s*$/, '');
  const start = raw.indexOf('{');
  if (start < 0) return null;
  let read = readJson(raw.slice(start));
  const wrapped = asObject(read.value).content;
  if (Array.isArray(wrapped)) {
    const text = wrapped.map(part => asObject(part).text).find(part => typeof part === 'string' && part.includes('{'));
    if (!text) return null;
    read = readJson(text.slice(text.indexOf('{')));
  }
  const top = asObject(read.value);
  if (!('success' in top) && !('data' in top)) return null;
  const error = top.error ?? asObject(top.data).error;
  return { ok: top.success !== false, error: typeof error === 'string' ? error : undefined, data: asObject(top.data), cut: read.cut, open: read.open };
}

/** `goal`: the condition the agent waited for came true, but nothing says it was a win. */
export type Outcome = 'won' | 'lost' | 'goal' | 'time' | 'error' | 'stopped';
export interface PlayRun { outcome: Outcome; seed: number | null; seconds: number | null; errors: number }

export interface PlayFacts {
  calls: number;
  /** A call has no answer yet, or the last reply said the game is still being played. */
  busy: boolean;
  scene?: string;
  runs: PlayRun[];
  /** Runs the agent asked for; more than `runs` while they play or when the reply was cut. */
  asked: number;
  cut: boolean;
  /** Frames stepped by hand (play_step). */
  frames: number;
  /** Null: no reply said. */
  errors: number | null;
  firstError?: string;
  /** The game's own state hooks as the last reply gave them. */
  state: [string, string][];
  /** Full-size picture on disk (Library/GamachineCaptures). */
  shot?: string;
  scenarios?: { passed: number; failed: number };
  /** Speed test only (no pictures). */
  bench: boolean;
  /** The game could not be played: the tool's own words. */
  failed?: string;
}

const WIN = /(?:^|[._])(?:is|has)?_?(?:won|win|victory|cleared|completed?)$/i;
const LOSS = /(?:^|[._])(?:is|has)?_?(?:lost|lose|defeat|dead|died|game_?over)$/i;
const yes = (v: unknown) => v === true || v === 1;

function outcomeOf(row: Record<string, any>, until: Record<string, any>): Outcome {
  const by = row.stopped_by;
  if (by === 'error') return 'error';
  if (by === 'aborted' || by === 'stopped' || by === 'wall_clock') return 'stopped';
  const state = Object.entries(asObject(row.final_state));
  if (state.some(([k, v]) => LOSS.test(k) && yes(v)) || state.some(([, v]) => /^(lost|defeat|game_?over)$/i.test(String(v)))) return 'lost';
  if (state.some(([k, v]) => WIN.test(k) && yes(v)) || state.some(([, v]) => /^(won|victory)$/i.test(String(v)))) return 'won';
  if (by === 'until') {
    const hook = String(until.hook ?? '');
    const asked = until.op === '==' && yes(until.value);
    return asked && WIN.test(hook) ? 'won' : asked && LOSS.test(hook) ? 'lost' : 'goal';
  }
  if (state.some(([k, v]) => WIN.test(k) && (v === false || v === 0))) return 'lost';
  return 'time';
}

const plain = (v: unknown): string | null =>
  typeof v === 'number' ? String(Math.round(v * 100) / 100)
    : typeof v === 'string' && v.length <= 24 ? v
      : typeof v === 'boolean' ? String(v) : null;

const startsRun = (call: PlayCall) => ['start', 'play_bench'].includes(String(call.args.action ?? 'start').toLowerCase());

/** `earlier`: the test's calls before a word was said in between; they started the runs these calls report. */
export function playFacts(calls: PlayCall[], earlier: PlayCall[] = []): PlayFacts {
  const facts: PlayFacts = {
    calls: calls.length,
    // Closing the game or asking about it is not playing.
    busy: calls.some(c => c.entry.success === undefined && !(c.tool === 'play_session' && c.args.action !== 'start')),
    runs: [], asked: 0, cut: false, frames: 0, errors: null, state: [], bench: false,
  };
  const jobs = new Map<string, { runs: PlayRun[]; asked: number; errors: number }>();
  let job = '';
  let until: Record<string, any> = {};
  let stepErrors: number | null = null;
  let playing = false;
  const begin = (call: PlayCall) => {
    until = asObject(call.args.until);
    facts.bench = call.args.action === 'play_bench' || call.args.headless === true;
    return Array.isArray(call.args.seeds) ? call.args.seeds.length : 1;
  };
  for (const call of earlier) if (call.tool === 'play_run' && startsRun(call)) begin(call);
  const seeState = (state: unknown) => {
    // Won or lost is said by the runs themselves.
    const list = Object.entries(asObject(state)).filter(([k]) => !WIN.test(k) && !LOSS.test(k)).map(([k, v]) => [k, plain(v)] as const).filter((e): e is [string, string] => e[1] !== null);
    if (list.length) facts.state = list;
  };
  const seeShot = (path: unknown) => { if (typeof path === 'string' && /\.(png|jpe?g)$/i.test(path)) facts.shot = path; };

  for (const call of calls) {
    if (call.tool === 'play_run' && startsRun(call)) {
      job = `call${jobs.size}`;
      jobs.set(job, { runs: [], asked: begin(call), errors: 0 });
    }
    const reply = readReply(call.entry);
    if (!reply) {
      if (call.entry.success === false) facts.failed = (call.entry.output || call.entry.summary || '').split('\n')[0].slice(0, 160) || facts.failed;
      continue;
    }
    if (!reply.ok) { facts.failed = reply.error?.split('\n')[0].slice(0, 160) ?? facts.failed; continue; }
    facts.failed = undefined;
    const { data } = reply;
    if (call.tool === 'play_session') playing = data.playing === true;
    if (call.tool === 'play_run') playing = data.status === 'running';
    if (typeof data.scene === 'string' && data.scene) facts.scene = data.scene.split('/').pop()!.replace(/\.unity$/, '');
    if (call.tool === 'play_run') {
      const now = jobs.get(job) ?? { runs: [], asked: 1, errors: 0 };
      jobs.set(job, now);
      if (typeof data.runs === 'number') now.asked = data.runs;
      const rows = Array.isArray(data.results) ? data.results : Array.isArray(data.completed_results) ? data.completed_results : null;
      if (rows) {
        const whole = rows.map(asObject).filter((_, i) => !reply.open.has(rows[i]));
        now.runs = whole.map(row => ({
          outcome: outcomeOf(row, until), seed: typeof row.seed === 'number' ? row.seed : null,
          seconds: typeof row.game_seconds === 'number' ? row.game_seconds : null, errors: Number(row.errors) || 0,
        }));
        now.errors = whole.reduce((n, row) => n + (Number(row.errors) || 0), 0);
        facts.cut = reply.cut && whole.length < now.asked;
        for (const row of whole) {
          seeState(row.final_state);
          const first = asObject(Array.isArray(row.first_errors) ? row.first_errors[0] : null).message;
          if (typeof first === 'string') facts.firstError ??= first.split('\n')[0].slice(0, 160);
          for (const c of Array.isArray(row.captures) ? row.captures : []) seeShot(asObject(c).path);
        }
      }
      seeShot(asObject(data.last_frame).path);
    } else if (call.tool === 'play_step') {
      facts.frames += Number(data.frames_stepped) || 0;
      if (typeof data.errors === 'number') stepErrors = (stepErrors ?? 0) + data.errors;
      if (Array.isArray(data.first_errors) && typeof data.first_errors[0] === 'string') facts.firstError ??= data.first_errors[0].split('\n')[0].slice(0, 160);
      seeState(data.state);
      for (const c of Array.isArray(data.captures) ? data.captures : []) seeShot(asObject(c).path);
      seeShot(asObject(data.image).path);
    } else if (call.tool === 'play_capture') seeShot(data.path);
    else if (call.tool === 'run_playtest' && (typeof data.passed === 'number' || typeof data.failed === 'number')) {
      facts.scenarios = { passed: Number(data.passed) || 0, failed: Number(data.failed) || 0 };
    }
  }
  facts.busy ||= playing;
  for (const j of jobs.values()) {
    facts.runs.push(...j.runs);
    facts.asked += j.asked;
  }
  const said = [...jobs.values()].filter(j => j.runs.length);
  if (said.length || stepErrors !== null) facts.errors = said.reduce((n, j) => n + j.errors, 0) + (stepErrors ?? 0);
  return facts;
}

/**
 * The game is being played right now and the card at the end of the answer says so. `text` is the answer,
 * `steps` its calls; the card is the one drawn from the calls after the last word.
 */
export function playGoing(steps: ToolCallEntry[] | undefined, text: string): PlayFacts | null {
  if (!steps?.length) return null;
  let first = steps.length;
  while (first > 0 && !text.slice(steps[first - 1].at ?? 0).trim()) first--;
  const plays = (list: ToolCallEntry[]) => list.map(playCall).filter((c): c is PlayCall => c !== null);
  const calls = plays(steps.slice(first));
  if (!calls.length) return null;
  const facts = playFacts(calls, plays(steps.slice(0, first)));
  return facts.busy ? facts : null;
}

/** Something was really played or seen, so it is worth more than a line in the step list. */
export const playShows = (f: PlayFacts): boolean => f.runs.length > 0 || !!f.shot || f.frames > 0 || !!f.scenarios;
