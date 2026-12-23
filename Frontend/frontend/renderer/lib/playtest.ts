/**
 * What the agent's own play tests say about themselves (unity-mcp: play_session, play_step, play_run,
 * play_capture, run_playtest). Only facts that reached the page are read; nothing here guesses.
 *
 * The reply is the tool's JSON, but it seldom arrives whole: Claude and Codex cut it at 3000 characters
 * and Codex wraps it in its own result object. `readJson` therefore reads as far as the text goes and
 * drops the piece it was cut in, and `cut` says that something is missing.
 */
import type { ToolCallEntry } from '../components/home/types';
import { asObject, captureShots, picturePath, readMotion, type MotionFault, type MotionReport } from './playtest-motion';

const PLAY = /(?:^|[_./:])(play_session|play_step|play_run|play_capture|run_playtest|execute_code)$/;
export type PlayTool = 'play_session' | 'play_step' | 'play_run' | 'play_capture' | 'run_playtest' | 'execute_code';

export interface PlayCall { tool: PlayTool; args: Record<string, unknown>; entry: ToolCallEntry }

export function playCall(entry: ToolCallEntry): PlayCall | null {
  const args = asObject(entry.args);
  const direct = PLAY.exec(typeof entry.tool === 'string' ? entry.tool : '');
  // Codex names every MCP call the same and keeps the tool and its (JSON text) arguments inside.
  const match = direct ?? (typeof args.tool === 'string' ? PLAY.exec(args.tool) : null);
  if (!match) return null;
  const tool = match[1] as PlayTool;
  if (tool === 'execute_code') {
    // Code execution stays a regular step unless its reply includes an actual look at the game.
    const reply = readReply(entry);
    if (!reply?.ok || !captureShots(reply.capture, reply.open).length) return null;
  }
  const given = direct ? args : typeof args.arguments === 'string' ? readJson(args.arguments).value : args.arguments;
  return { tool, args: asObject(given), entry };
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

interface Reply { ok: boolean; error?: string; data: Record<string, any>; capture: Record<string, unknown>; cut: boolean; open: Set<unknown> }

function readReply(entry: ToolCallEntry): Reply | null {
  // agy puts the whole reply in `summary`; the others keep one line of it there.
  const output = entry.output || entry.summary;
  const raw = (typeof output === 'string' ? output : '').replace(/\n… \[[^\]]*\]\s*$/, '');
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
  return { ok: top.success !== false, error: typeof error === 'string' ? error : undefined, data: asObject(top.data), capture: asObject(top.capture), cut: read.cut, open: read.open };
}

/** `goal`: the condition the agent waited for came true, but nothing says it was a win. */
export type Outcome = 'won' | 'lost' | 'goal' | 'time' | 'error' | 'stopped';
export interface PlayRun { outcome: Outcome; seed: number | null; seconds: number | null; errors: number | null }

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
  frames: number | null;
  /** Null: no reply said. */
  errors: number | null;
  firstError?: string;
  /** The game's own state hooks as the last reply gave them. */
  state: [string, string][];
  /** Full-size picture on disk (Library/GamachineCaptures). */
  shot?: string;
  moreShots: string[];
  motionFaults: MotionFault[];
  scenarios?: { passed: number | null; failed: number | null };
  /** Speed test only (no pictures). */
  bench: boolean;
  /** The game could not be played: the tool's own words. */
  failed?: string;
}

const GAME = /^(?:game|match|round|run|level|stage|session|race|battle|mission)$/;
const PLAYER = /^(?:player|hero)$/;
const FILLER = /^(?:manager|state|stats|controller|flow|instance|data|status|info|current|system|is|has|was|you|the)$/;

function outcomeKey(key: string): 'won' | 'lost' | null {
  const segments = key
    .replace(/([A-Z])([A-Z][a-z])/g, '$1_$2')
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .toLowerCase().split('.');
  const words = (part: string) => part.split(/[_\s\d]+/).map(w => w.replace(/^(?:is|has)/, '')).filter(Boolean);
  const parts = words(segments.pop()!);
  const word = parts.pop();
  const death = word === 'dead' || word === 'died';
  // A segment made entirely of filler leaves ownership to the next one up.
  const isOwner = (part: string) => !FILLER.test(part) && !(death && part === 'health');
  let owner = parts.filter(isOwner);
  while (!owner.length && segments.length) owner = words(segments.pop()!).filter(isOwner);

  if (word === 'over' || word === 'gameover') {
    const game = owner.length === 1 && owner[0] === 'game';
    return game || (word === 'gameover' && !owner.length) ? 'lost' : null;
  }
  if (death) return owner.every(part => PLAYER.test(part)) ? 'lost' : null;
  if (['complete', 'completed', 'cleared'].includes(word)) return owner.every(part => GAME.test(part)) ? 'won' : null;
  if (!owner.every(part => PLAYER.test(part) || GAME.test(part))) return null;
  if (['won', 'win', 'victory'].includes(word)) return 'won';
  if (['lost', 'lose', 'defeat'].includes(word)) return 'lost';
  return null;
}
const yes = (v: unknown) => v === true || v === 1;

function outcomeOf(row: Record<string, any>, until: Record<string, any>): Outcome {
  const by = row.stopped_by;
  if (by === 'error') return 'error';
  if (by === 'aborted' || by === 'stopped' || by === 'wall_clock') return 'stopped';
  const state = Object.entries(asObject(row.final_state)).map(([k, v]) => ({ outcome: outcomeKey(k), value: v }));
  if (state.some(s => s.outcome === 'lost' && yes(s.value) || /^(lost|defeat|game_?over)$/i.test(String(s.value)))) return 'lost';
  if (state.some(s => s.outcome === 'won' && yes(s.value) || /^(won|victory)$/i.test(String(s.value)))) return 'won';
  if (by === 'until') {
    const asked = until.op === '==' && yes(until.value);
    return (asked && outcomeKey(String(until.hook ?? ''))) || 'goal';
  }
  if (state.some(s => s.outcome === 'won' && (s.value === false || s.value === 0))) return 'lost';
  return 'time';
}

const plain = (v: unknown): string | null =>
  typeof v === 'number' ? String(Math.round(v * 100) / 100)
    : typeof v === 'string' && v.length <= 24 ? v
      : typeof v === 'boolean' ? String(v) : null;

const startsRun = (call: PlayCall) => ['start', 'play_bench'].includes(String(call.args.action ?? 'start').toLowerCase());

const replyCount = (value: unknown, missing: number | null) =>
  typeof value === 'number' && Number.isFinite(value) ? value : missing;

interface PlayJob {
  id?: string;
  runs: PlayRun[];
  asked: number;
  until: Record<string, unknown>;
  motion: MotionReport[];
  lastShot?: string;
  cut: boolean;
}

function newJob(call?: PlayCall): PlayJob {
  return {
    runs: [], motion: [], cut: false,
    asked: Array.isArray(call?.args.seeds) ? call.args.seeds.length : 1,
    until: asObject(call?.args.until),
  };
}

/** `earlier`: the test's calls before a word was said in between; they started the runs these calls report. */
export function playFacts(calls: PlayCall[], earlier: PlayCall[] = []): PlayFacts {
  const facts: PlayFacts = {
    calls: calls.length,
    // Closing the game or asking about it is not playing.
    busy: calls.some(c => c.entry.success === undefined && !(c.tool === 'play_session' && c.args.action !== 'start')),
    runs: [], asked: 0, cut: false, frames: 0, errors: null, state: [], moreShots: [], motionFaults: [], bench: false,
  };
  const jobs = new Set<PlayJob>();
  const acceptedStart = (call: PlayCall, reply = readReply(call.entry)) =>
    call.tool === 'play_run' && startsRun(call) && (reply?.ok ?? call.entry.success !== false);
  const earlierStart = earlier.findLast(call => acceptedStart(call));
  let current = newJob(earlierStart);
  const byId = new Map<string, PlayJob>();
  const setBench = (call: PlayCall) => { facts.bench = call.args.action === 'play_bench' || call.args.headless === true; };
  if (earlierStart) setBench(earlierStart);
  const stepErrors: (number | null)[] = [];
  let playing = false;
  const seeState = (state: unknown) => {
    // Won or lost is said by the runs themselves.
    const list = Object.entries(asObject(state)).filter(([k]) => !outcomeKey(k)).map(([k, v]) => [k, plain(v)] as const).filter((e): e is [string, string] => e[1] !== null);
    if (list.length) facts.state = list;
  };
  const seeShots = (paths: string[]) => {
    if (!paths.length) return;
    [facts.shot, ...facts.moreShots] = new Set(paths);
  };
  const seeShot = (path: unknown) => { if (picturePath(path)) seeShots([path]); };

  for (const call of calls) {
    const reply = readReply(call.entry);
    const starting = acceptedStart(call, reply);
    if (starting) {
      current = newJob(call);
      jobs.add(current);
      setBench(call);
    }
    if (!reply) {
      const output = call.entry.output || call.entry.summary;
      if (call.entry.success === false && typeof output === 'string') facts.failed = output.split('\n')[0].slice(0, 160) || facts.failed;
      continue;
    }
    if (!reply.ok) { facts.failed = reply.error?.split('\n')[0].slice(0, 160) ?? facts.failed; continue; }
    facts.failed = undefined;
    const { data } = reply;
    if (call.tool === 'play_session') playing = data.playing === true;
    if (call.tool === 'play_run') playing = data.status === 'running';
    if (typeof data.scene === 'string' && data.scene) facts.scene = data.scene.split('/').pop()!.replace(/\.unity$/, '');
    if (call.tool === 'play_run') {
      const id = typeof data.job_id === 'string' ? data.job_id : undefined;
      let now = current;
      if (!starting && id && current.id !== id) {
        now = byId.get(id) ?? (current.id ? newJob() : current);
      }
      if (id) {
        now.id = id;
        byId.set(id, now);
      }
      jobs.add(now);
      if (typeof data.runs === 'number') now.asked = data.runs;
      const rows = Array.isArray(data.results) ? data.results : Array.isArray(data.completed_results) ? data.completed_results : null;
      let lastShot: string | undefined;
      if (rows) {
        rows.forEach((row, i) => {
          const report = readMotion(asObject(row), reply.open);
          const previous = now.motion[i];
          // Compact and truncated replies can repeat a finished run with fewer details.
          now.motion[i] = {
            faults: previous && previous.faults.length > report.faults.length ? previous.faults : report.faults,
            shots: [...new Set([...(previous?.shots ?? []), ...report.shots])],
          };
        });
        const whole = rows.filter(row => !reply.open.has(row)).map(asObject);
        const arrived = whole.map(row => ({
          outcome: outcomeOf(row, now.until), seed: typeof row.seed === 'number' ? row.seed : null,
          seconds: typeof row.game_seconds === 'number' ? row.game_seconds : null, errors: replyCount(row.errors, reply.cut ? null : 0),
        }));
        // Status replies contain the same completed runs from the start of the job.
        // A shorter reply cannot take away a result that already arrived.
        arrived.forEach((run, i) => {
          now.runs[i] = run.errors === null && now.runs[i]?.errors != null ? { ...run, errors: now.runs[i].errors } : run;
        });
        now.cut = reply.cut && now.runs.length < now.asked;
        for (const row of whole) {
          seeState(row.final_state);
          const first = asObject(Array.isArray(row.first_errors) ? row.first_errors[0] : null).message;
          if (typeof first === 'string') facts.firstError ??= first.split('\n')[0].slice(0, 160);
          for (const c of Array.isArray(row.captures) ? row.captures : []) {
            const { why, path } = asObject(c);
            if (why !== 'fault' && picturePath(path)) lastShot = path;
          }
        }
      } else if (reply.cut && now.runs.length < now.asked) now.cut = true;
      const finalFrame = asObject(data.last_frame).path;
      if (picturePath(finalFrame)) lastShot = finalFrame;
      if (lastShot) now.lastShot = lastShot;
      const faultShots = now.motion.flatMap(report => report.shots);
      if (faultShots.length) seeShots(now.lastShot ? [...faultShots, now.lastShot] : faultShots);
      else seeShot(lastShot);
    } else if (call.tool === 'play_step') {
      const frames = replyCount(data.frames_stepped, reply.cut ? null : 0);
      facts.frames = facts.frames === null || frames === null ? null : facts.frames + frames;
      if (typeof data.errors === 'number' || reply.cut) stepErrors.push(replyCount(data.errors, null));
      if (Array.isArray(data.first_errors) && typeof data.first_errors[0] === 'string') facts.firstError ??= data.first_errors[0].split('\n')[0].slice(0, 160);
      seeState(data.state);
      for (const c of Array.isArray(data.captures) ? data.captures : []) seeShot(asObject(c).path);
      seeShot(asObject(data.image).path);
    } else if (call.tool === 'play_capture' || call.tool === 'execute_code') {
      seeShots(captureShots(call.tool === 'play_capture' ? data : reply.capture, reply.open));
    } else if (call.tool === 'run_playtest' && (reply.cut || typeof data.passed === 'number' || typeof data.failed === 'number')) {
      const missing = reply.cut ? null : 0;
      facts.scenarios = { passed: replyCount(data.passed, missing), failed: replyCount(data.failed, missing) };
    }
  }
  facts.busy ||= playing;
  for (const job of jobs) {
    facts.runs.push(...job.runs);
    facts.motionFaults.push(...job.motion.flatMap(report => report.faults));
    facts.asked += job.asked;
    facts.cut ||= job.cut;
  }
  const errors = [...stepErrors, ...facts.runs.map(run => run.errors)];
  if (errors.length && errors.every(n => n !== null)) facts.errors = errors.reduce((sum, n) => sum + (n ?? 0), 0);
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
export const playShows = (f: PlayFacts): boolean => f.runs.length > 0 || f.motionFaults.length > 0 || !!f.shot || (f.frames ?? 0) > 0 || !!f.scenarios || f.asked > 0 && !f.failed;
