/**
 * What the agent's own play tests say about themselves (unity-mcp: play_session, play_step, play_run,
 * play_capture, run_playtest, and programs that call them). Only facts that reached the page are read; nothing here guesses.
 *
 * The reply is the tool's JSON, but it seldom arrives whole: Claude and Codex cut it at 3000 characters
 * and Codex wraps it in its own result object. `readJson` therefore reads as far as the text goes and
 * drops the piece it was cut in, and `cut` says that something is missing.
 */
import type { ToolCallEntry } from '../components/home/types';
import { asObject, captureShots, picturePath, readMotion, type MotionFault, type MotionReport } from './playtest-motion';
import { readJson } from './playtest-json';
import { scriptPlay, type ScriptPlay, type Shot } from './playtest-script';

export { readJson } from './playtest-json';

const PLAY = /(?:^|[_./:])(play_session|play_step|play_run|play_capture|run_playtest|execute_code)$/;
export type PlayTool = 'play_session' | 'play_step' | 'play_run' | 'play_capture' | 'run_playtest' | 'execute_code' | 'run_script';

export interface PlayCall { tool: PlayTool; args: Record<string, unknown>; entry: ToolCallEntry; /** The reply came out of a program (`openScript`), read already. */ handed?: ReturnType<typeof readJson> }

export function playCall(entry: ToolCallEntry): PlayCall | null {
  const args = asObject(entry.args);
  if (scriptPlay(entry)) return { tool: 'run_script', args, entry };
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

interface Reply { ok: boolean; error?: string; data: Record<string, any>; capture: Record<string, unknown>; cut: boolean; open: Set<unknown> }

function readReply(entry: ToolCallEntry): Reply | null {
  // agy puts the whole reply in `summary`; the others keep one line of it there.
  const output = entry.output || entry.summary;
  const raw = (typeof output === 'string' ? output : '').replace(/\n… \[[^\]]*\]\s*$/, '')
    // Claude Code keeps a long reply in a file and hands on its first 2 KB in this wrapper.
    .replace(/^<persisted-output>[\s\S]*?\nPreview \([^\n]*\n/, '').replace(/\n\.\.\.\n<\/persisted-output>\s*$/, '');
  const start = raw.indexOf('{');
  if (start < 0) return null;
  let read = readJson(raw.slice(start));
  const wrapped = asObject(read.value).content;
  if (Array.isArray(wrapped)) {
    const text = wrapped.map(part => asObject(part).text).find(part => typeof part === 'string' && part.includes('{'));
    if (!text) return null;
    read = readJson(text.slice(text.indexOf('{')));
  }
  return toReply(read);
}

function toReply(read: ReturnType<typeof readJson>): Reply | null {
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
  /** Every picture of the game in the order it came, `shot` and `moreShots` among them. */
  reel: Shot[];
  /** Programs that played (run_script): how, and for how many seconds of the user's time. */
  scripted: { stepped: boolean; ran: boolean; looked: boolean; seconds: number } | null;
  /** Runs whose job said it is over, with or without their rows; and runs a program only set going. */
  finished: number;
  launched: number;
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
  over: boolean;
  /** A program started it and handed its reply on. */
  handed: boolean;
}

function newJob(call?: PlayCall): PlayJob {
  return {
    runs: [], motion: [], cut: false, over: false, handed: false,
    asked: Array.isArray(call?.args.seeds) ? call.args.seeds.length : 1,
    until: asObject(call?.args.until),
  };
}

/** A program that returned a play_run reply as it was: that reply counts like a direct one, after the program itself. */
function openScript(call: PlayCall): PlayCall[] {
  const handed = call.tool === 'run_script' ? scriptPlay(call.entry)?.handed : null;
  if (!handed) return [call];
  return [call, { tool: 'play_run', args: { action: 'start' }, handed, entry: { tool: 'play_run', success: true } }];
}

/** Errors a finished program reported: null for every play call in it that is not known to have been without. */
function scriptErrors({ reply, tools, handed }: ScriptPlay, progress: ToolCallEntry['progress']): (number | null)[] {
  const calls = reply?.calls ?? [];
  const ran = calls.filter(c => /^(?:play_run|run_playtest)$/.test(c.tool)).length;
  const out: (number | null)[] = [];
  // A shortened list may leave out a run, or a step that failed.
  if (reply?.shortened || calls.some(c => PLAY.test(c.tool) && c.status !== 'ok')) out.push(null);
  // The backend counts what play_step says on the way; the reply itself does not hold it.
  if (tools.includes('play_step')) out.push(progress?.errors ?? null);
  // One play_run whose reply was handed on is read like a direct one. Of any other nobody said.
  if (ran && !(handed && ran === 1)) out.push(null);
  return out;
}

/** `earlier`: the test's calls before a word was said in between; they started the runs these calls report. */
export function playFacts(given: PlayCall[], before: PlayCall[] = []): PlayFacts {
  const calls = given.flatMap(openScript);
  const earlier = before.flatMap(openScript);
  const facts: PlayFacts = {
    calls: given.length,
    // Closing the game or asking about it is not playing.
    busy: calls.some(c => c.entry.success === undefined && !(c.tool === 'play_session' && c.args.action !== 'start')),
    runs: [], asked: 0, cut: false, frames: 0, errors: null, state: [], moreShots: [], reel: [], scripted: null, finished: 0, launched: 0, motionFaults: [], bench: false,
  };
  const reel = new Map<string, Shot>();
  const film = (path: unknown, frame?: unknown) => {
    if (picturePath(path) && !reel.has(path)) reel.set(path, typeof frame === 'number' ? { path, frame } : { path });
  };
  const jobs = new Set<PlayJob>();
  const replyOf = (call: PlayCall) => call.handed ? toReply(call.handed) : readReply(call.entry);
  const acceptedStart = (call: PlayCall, reply = replyOf(call)) =>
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
    paths.forEach(path => film(path));
  };
  const seeShot = (path: unknown) => { if (picturePath(path)) seeShots([path]); };

  for (const call of calls) {
    if (call.tool === 'run_script') {
      const play = scriptPlay(call.entry)!;
      const how = facts.scripted ??= { stepped: false, ran: false, looked: false, seconds: 0 };
      how.stepped ||= play.tools.includes('play_step');
      how.ran ||= play.tools.includes('play_run') || play.tools.includes('run_playtest');
      how.looked ||= play.tools.includes('play_capture');
      how.seconds += play.reply?.seconds ?? 0;
      play.shots.forEach(shot => film(shot.path, shot.frame));
      const last = play.shots[play.shots.length - 1];
      if (last) { facts.shot = last.path; facts.moreShots = []; }
      const { progress } = call.entry;
      if (play.running) { if (progress?.errors) stepErrors.push(progress.errors); }
      else stepErrors.push(...scriptErrors(play, progress));
      if (progress?.frames) {
        facts.frames = facts.frames === null ? null : facts.frames + progress.frames;
      } else if (how.stepped && !facts.frames) facts.frames = null;
      if (!play.running) {
        facts.failed = undefined;
        // Its steps are over: the game stands still until the next call, however long the session stays open.
        playing = false;
      }
      continue;
    }
    const reply = replyOf(call);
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
      now.over = data.status === 'done';
      now.handed = !!call.handed;
      if (data.headless === true) facts.bench = true;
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
            const { why, path, frame, error } = asObject(c);
            if (error == null) film(path, frame);
            if (why !== 'fault' && picturePath(path)) lastShot = path;
          }
        }
      } else if (reply.cut && now.runs.length < now.asked) now.cut = true;
      film(data.sheet_path);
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
      for (const c of Array.isArray(data.captures) ? data.captures : []) { film(asObject(c).path, asObject(c).frame); seeShot(asObject(c).path); }
      seeShot(asObject(data.image).path);
    } else if (call.tool === 'play_capture' || call.tool === 'execute_code') {
      seeShots(captureShots(call.tool === 'play_capture' ? data : reply.capture, reply.open));
    } else if (call.tool === 'run_playtest' && (reply.cut || typeof data.passed === 'number' || typeof data.failed === 'number')) {
      const missing = reply.cut ? null : 0;
      facts.scenarios = { passed: replyCount(data.passed, missing), failed: replyCount(data.failed, missing) };
    }
  }
  facts.busy ||= playing;
  facts.reel = [...reel.values()];
  for (const job of jobs) {
    facts.runs.push(...job.runs);
    facts.motionFaults.push(...job.motion.flatMap(report => report.faults));
    facts.asked += job.asked;
    facts.cut ||= job.cut;
    if (job.over) facts.finished += Math.max(job.asked, job.runs.length);
    else if (job.handed && !job.runs.length) facts.launched += job.asked;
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

/** The agent has the game in its own hands right now, step by step. A run it only started plays without it. */
export function playsByHand(steps: ToolCallEntry[] | undefined): boolean {
  const last = steps?.[steps.length - 1];
  const call = last && last.success === undefined ? playCall(last) : null;
  if (!call) return false;
  return call.tool === 'run_script' ? (last!.progress?.frames ?? 0) > 0 : call.tool === 'play_step' || call.tool === 'play_session' && call.args.action !== 'stop';
}

/** Something was really played or seen, so it is worth more than a line in the step list. */
export const playShows = (f: PlayFacts): boolean => f.runs.length > 0 || f.motionFaults.length > 0 || !!f.shot || (f.frames ?? 0) > 0 || !!f.scripted && (f.scripted.stepped || f.scripted.ran || f.scripted.looked) || !!f.scenarios || f.asked > 0 && !f.failed;
