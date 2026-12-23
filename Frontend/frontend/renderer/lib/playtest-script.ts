/**
 * A run_script program that plays the game (Backend/app/script_tool.py). Agents mostly play this way, and
 * the page then gets one call with a text reply instead of the play tools' own replies. What the reply
 * holds is read here: which play tools answered, and the captures the program returned. While it runs, only
 * what the program names and what the backend reported on the way (`progress`) is known.
 */
import type { ToolCallEntry } from '../components/home/types';
import { asObject, picturePath } from './playtest-motion';
import { readJson } from './playtest-json';
import { isScriptTool, parseScriptReply, type ScriptReply } from './scriptReply';

export interface Shot { path: string; /** The game's own frame number. */ frame?: number }

/** Tools that move or look at the game. Opening and closing it (play_session) alone is not playing. */
const PLAYS = /^(?:play_step|play_run|play_capture|run_playtest)$/;
const PLAYS_IN_CODE = /\b(?:play_step|play_run|play_capture|run_playtest)\b/;
/** The folder every play tool writes its pictures to; any other picture in a returned value is not a look at the game. */
const CAPTURE = /[\\/]GamachineCaptures[\\/]/i;
const MOST = 80;
const MOST_VALUES = 4000;

/** The captures inside a returned value, in its order. */
export function gameShots(value: unknown, most = MOST): Shot[] {
  const found = new Map<string, Shot>();
  let left = MOST_VALUES;
  const look = (v: unknown, depth: number, frame?: number) => {
    if (found.size >= most || depth > 8 || --left < 0) return;
    if (typeof v === 'string') {
      if (picturePath(v) && CAPTURE.test(v) && !found.has(v)) found.set(v, frame === undefined ? { path: v } : { path: v, frame });
    } else if (Array.isArray(v)) { for (const item of v) { if (left <= 0) return; look(item, depth + 1); } }
    else if (v && typeof v === 'object') {
      const o = asObject(v);
      if (o.error != null && picturePath(o.path)) return;
      const n = typeof o.frame === 'number' ? o.frame : undefined;
      for (const [key, item] of Object.entries(o)) {
        if (left <= 0) return;
        // Thousands of sampled values and no pictures, before the captures.
        if (key !== 'timeline') look(item, depth + 1, typeof item === 'string' ? n : undefined);
      }
    }
  };
  look(value, 0);
  return [...found.values()];
}

export interface ScriptPlay {
  /** No answer yet. */
  running: boolean;
  reply: ScriptReply | null;
  /** Play tools that answered, each once. While it runs: empty. */
  tools: string[];
  shots: Shot[];
  /** The reply of a play tool, when that is what the program returned, with what is known of where it was cut. */
  handed: ReturnType<typeof readJson> | null;
}

/** Codex keeps the tool's name and arguments inside its own call, and the reply inside `content`. */
const scriptArgs = (entry: ToolCallEntry): Record<string, any> | null => {
  const args = asObject(entry.args);
  if (isScriptTool(entry.tool)) return args;
  if (typeof args.tool !== 'string' || !isScriptTool(args.tool)) return null;
  return asObject(typeof args.arguments === 'string' ? readJson(args.arguments).value : args.arguments);
};
const replyText = (output: string): string => {
  if (!output.startsWith('{')) return output;
  const parts = asObject(readJson(output).value).content;
  return Array.isArray(parts) ? parts.map(part => asObject(part).text).find(text => typeof text === 'string') ?? output : output;
};

const read = new WeakMap<ToolCallEntry, { output?: string; success?: boolean; progress?: unknown; play: ScriptPlay | null }>();

/** Null: not a script, or one that did not play. */
export function scriptPlay(entry: ToolCallEntry): ScriptPlay | null {
  // The stream fills an entry in place, so what was read of it is only as good as what it held then.
  const known = read.get(entry);
  if (known && known.output === entry.output && known.success === entry.success && known.progress === entry.progress) return known.play;
  const play = readPlay(entry);
  read.set(entry, { output: entry.output, success: entry.success, progress: entry.progress, play });
  return play;
}

function readPlay(entry: ToolCallEntry): ScriptPlay | null {
  const args = scriptArgs(entry);
  if (!args) return null;
  const seen = entry.progress?.shots ?? [];
  if (entry.success === undefined && !entry.output) {
    if (!entry.progress && !(typeof args.code === 'string' && PLAYS_IN_CODE.test(args.code))) return null;
    return { running: true, reply: null, tools: [], shots: seen, handed: null };
  }
  const reply = parseScriptReply(replyText(entry.output || ''));
  if (!reply) return null;
  const tools = [...new Set(reply.calls.filter(c => c.status === 'ok' && PLAYS.test(c.tool)).map(c => c.tool))];
  if (!tools.length) return null;
  const text = (reply.result ?? '').replace(/\n… \[[^\]]*\]\s*$/, '');
  const result = /^\s*[[{"]/.test(text) ? readJson(text, { whole: true }) : null;
  const shots = new Map([...seen, ...gameShots(result?.value)].map(shot => [shot.path, shot]));
  const top = asObject(result?.value);
  const handed = tools.includes('play_run') && 'success' in top && 'job_id' in asObject(top.data) ? result : null;
  return { running: false, reply, tools, shots: [...shots.values()], handed };
}
