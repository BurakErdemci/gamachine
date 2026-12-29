import type { Helper, HelperLastStep, HelperWait } from '../hooks/home/useHelpers';
import type { ToolCallEntry } from '../components/home/types';
import type { TKey } from './i18n';
import { CLI_GROUPS } from '../components/home/providerGroups';
import { asObject, picturePath } from './playtest-motion';
import { stripBidi } from './modelText';

/**
 * What a robot is doing, worked out from what really happened and nothing else: the one place that turns a
 * tool, an answer being written or a helper's record into a phase. The chat's small robots and any larger
 * stage draw from here, so they cannot tell two stories about one agent. Pure: no React, no clock of its own.
 */

// ---- who ----

/** The character belongs to the program that runs, not to the model in it. `other`: an API key or a local model. */
export type Cast = 'claude' | 'codex' | 'antigravity' | 'copilot' | 'cursor' | 'opencode' | 'kimi' | 'other';

const CAST: Record<string, Cast> = { claude: 'claude', codex: 'codex', gemini: 'antigravity', copilot: 'copilot', cursor: 'cursor', opencode: 'opencode', kimi: 'kimi' };

/** `provider` as a message stores it (a CLI key, or `api-…`), or `subscription` with a model id as a helper has it. */
export function castOf(provider?: string | null, model?: string | null): Cast {
  const p = (provider ?? '').toLowerCase();
  const byKey = CLI_GROUPS.find(g => g.availKey === p || g.key === p);
  if (byKey) return CAST[byKey.key] ?? 'other';
  if (p && p !== 'subscription') return 'other';
  const byModel = CLI_GROUPS.find(g => g.matches((model ?? '').toLowerCase()));
  return byModel ? CAST[byModel.key] ?? 'other' : 'other';
}

const order = (h: Pick<Helper, 'agent_id'>) => Number(h.agent_id);
/** The number on a robot: only where the helpers have more than one of its kind, each of them then has its own. */
export function numbersOf(helpers: Pick<Helper, 'agent_id' | 'provider_type' | 'model_name'>[]): Map<string, number | undefined> {
  const kinds = new Map<Cast, string[]>();
  for (const h of [...helpers].sort((a, b) => (order(a) - order(b)) || 0)) {
    const cast = castOf(h.provider_type, h.model_name);
    kinds.set(cast, [...(kinds.get(cast) ?? []), h.agent_id]);
  }
  return new Map([...kinds.values()].flatMap(ids => ids.map((id, i): [string, number | undefined] => [id, ids.length > 1 ? i + 1 : undefined])));
}

// ---- what ----

export type RobotPhase =
  /** Alive, and nobody says at what. */
  | 'idle'
  | 'think' | 'say' | 'read' | 'write' | 'run' | 'play' | 'browse' | 'lead' | 'wait'
  | 'ask' | 'done' | 'fail' | 'stop';

/** A phase and the words for it, which always change together. */
export interface Doing { phase: RobotPhase; key: TKey; values?: Record<string, string | number> }

const bare = (tool: string) => tool.split('__').pop()!.split(/[./:]/).pop()!;
/** Codex and agy put a server's tool inside one call of their own. */
const WRAPPED = /^(?:mcpToolCall|call_mcp_tool|mcp_tool)$/;

function realTool(tool: string, args: unknown, target: string): { tool: string; target: string } {
  if (!WRAPPED.test(tool)) return { tool, target };
  const outer = asObject(args);
  const inner = outer.tool ?? outer.ToolName;
  if (typeof inner === 'string' && inner) return { tool: inner, target };
  // A helper's record keeps "server · tool" where the arguments were.
  const said = /^\S+ · (\w+)$/.exec(target);
  return said ? { tool: said[1], target: '' } : { tool, target };
}

const PLAY = /^(?:play_(?:session|step|run|capture|bench)|run_playtest|game_hooks)$/;
const BROWSE = /^(?:browser_\w+|WebSearch|WebFetch|web_?search|web_?fetch|search_web|read_url_content)$/i;
const COMPUTER = /^(?:computer_\w+|desktop_\w+)$/;
const WRITE = /^(?:Write|WriteFile|write_file|write_to_file|save_file|create_file|create_script|delete_file|fileChange)$/i;
const EDIT = /^(?:Edit|MultiEdit|NotebookEdit|edit_file|apply_patch|str_replace\w*|StrReplaceFile|(?:multi_)?replace_file_content|script_apply_edits|apply_text_edits)$/i;
const READ = /^(?:Read|NotebookRead|read_\w+|ReadFile|view|view_\w+|show_image|Glob|Grep|GrepSearch|grep_search|search_\w+|find_\w+|list_\w+|harness_\w+|unity_window_capture|get_\w+|ReadMediaFile)$/i;
const RUN = /^(?:Bash|BashOutput|Shell|powershell|commandExecution|run_command|run_terminal_command|run_shell_command|execute_command)$/i;
const LEAD = /^(?:agent_(?:start|send|message|stop|close|list|models)|Task|Agent|Subagent|TodoWrite|todo_write|update_plan)$/;
const AWAIT = /^agent_(?:result|wait)$/;

const LOOKS_ONLY = /^(?:cat|type|less|head|tail|ls|dir|tree|pwd|wc|file|stat|rg|grep|findstr|find|fd|Get-Content|Get-ChildItem|Get-Item|Select-String|Test-Path|Resolve-Path|cd|git (?:status|log|diff|show|ls-files|branch))(?=\s|$)/i;
/** A command that only looks around. One that was cut may do more in the part nobody sees. */
function onlyLooks(command: string): boolean {
  const text = command.trim();
  if (!text || /…$|[>`]|\$\(|-(?:delete|exec)\b/.test(text)) return false;
  const parts = text.split(/\s*(?:&&|\|\||[;|\n])\s*/).filter(Boolean);
  return parts.length > 0 && parts.every(part => LOOKS_ONLY.test(part));
}

/** The name of the file a step is at, when what we were given is a path that was not cut in the middle. */
function fileName(target: string): string | null {
  const t = target.trim();
  if (!t || t.length > 260 || /[\n…*?<>|"{}]/.test(t)) return null;
  const name = t.split(/[\\/]/).filter(Boolean).pop() ?? '';
  return /^[^\s].*\.[A-Za-z0-9]{1,8}$/.test(name) && (/[\\/]/.test(t) || !/\s/.test(t)) ? stripBidi(name) : null;
}

const pathIn = (args: unknown): string => {
  const a = asObject(args);
  for (const k of ['file_path', 'path', 'notebook_path', 'Path', 'AbsolutePath', 'TargetFile']) if (typeof a[k] === 'string' && a[k]) return a[k] as string;
  return '';
};
const commandIn = (args: unknown): string => {
  const a = asObject(args);
  const c = a.command ?? a.CommandLine;
  return typeof c === 'string' ? c : Array.isArray(c) ? c.join(' ') : '';
};

/** A step by its tool name, with its arguments (the chat's own agent) or the short target a helper's record keeps. */
export function stepDoing(tool: string, args?: unknown, target = ''): Doing {
  const real = realTool(tool, args, target);
  const name = bare(real.tool);
  const file = fileName(pathIn(args) || real.target);
  const named = (one: TKey, many: TKey, phase: RobotPhase): Doing => (file ? { phase, key: one, values: { ad: file } } : { phase, key: many });
  if (PLAY.test(name)) return { phase: 'play', key: 'now.play' };
  if (BROWSE.test(name)) return { phase: 'browse', key: /^browser_/.test(name) ? 'now.browser' : 'now.web' };
  if (COMPUTER.test(name) || real.tool.startsWith('mcp__gamachineComputer__')) return { phase: 'browse', key: 'now.computer' };
  if (AWAIT.test(name)) return { phase: 'wait', key: 'now.crew' };
  const unity = /^mcp__unity-?mcp__|^unity-?mcp\./i.test(real.tool);
  if (name === 'team_board') return { phase: 'read', key: 'now.board' };
  if (LEAD.test(name)) return { phase: 'lead', key: /^agent_(?:start|send|message)$|^Task$|^Agent$|^Subagent$/.test(name) ? 'now.handOut' : 'now.plan' };
  if (WRITE.test(name)) return named('now.writeOne', 'now.write', 'write');
  if (RUN.test(name)) return onlyLooks(commandIn(args) || real.target) ? { phase: 'read', key: 'now.search' } : { phase: 'run', key: 'now.run' };
  if (EDIT.test(name)) return named('now.editOne', 'now.edit', 'write');
  if (unity) return { phase: READ.test(name) ? 'read' : 'run', key: 'now.unity' };
  if (READ.test(name)) {
    if (file && picturePath(pathIn(args) || real.target)) return { phase: 'read', key: 'now.look', values: { ad: file } };
    return /^(?:Glob|Grep|search_|find_|list_|harness_search)/i.test(name) ? { phase: 'read', key: 'now.search' } : named('now.readOne', 'now.read', 'read');
  }
  if (name === 'run_script') return { phase: 'run', key: 'now.unity' };
  // A tool nobody here has heard of: that it runs is all we know.
  return { phase: 'run', key: 'now.tool' };
}

/** The chat's own agent. Its words come from `nowText` (NowLine), which knows its provider's own lines too. */
export function leadPhase({ waiting, playing, writing, detail, running }: {
  /** A card stands there for the user. */
  waiting?: boolean;
  /** The game plays by itself and the agent waits for how it ends. */
  playing?: boolean;
  /** Words of the answer are coming. */
  writing?: boolean;
  /** The provider's own status line, if any. */
  detail?: string | null;
  /** The newest step, while it has no result. */
  running?: ToolCallEntry | null;
}): RobotPhase {
  if (waiting) return 'ask';
  if (playing) return 'wait';
  if (running) return running.progress?.frames || (running.progress?.shots?.length ?? 0) > 0 ? 'play' : stepDoing(running.tool, running.args, running.summary).phase;
  if (writing) return 'say';
  // Its own status line says something else than thinking, and not in a form that could be acted.
  return detail ? 'idle' : 'think';
}

/** Silent for this long outside a step: "thinking" would be a guess. */
export const SILENT_S = 90;

const WAIT_WORD: Record<HelperWait['for'], TKey> = {
  play: 'helper.wait.play',
  scene_visit: 'helper.wait.scene',
  memory: 'helper.wait.memory',
};

/** The holder's time is the elapsed editor use reported by the backend. */
export function helperWaitText(wait: HelperWait | null | undefined, t: (key: TKey, values?: Doing['values']) => string): string | null {
  if (!wait) return null;
  const kind = wait.for;
  if (kind === 'memory') return t(WAIT_WORD.memory);
  if (kind !== 'play' && kind !== 'scene_visit') return null;

  const position = wait.position ?? 0;
  const key = position <= 0 ? WAIT_WORD[kind] : kind === 'play' ? 'helper.wait.playQueue' : 'helper.wait.sceneQueue';
  const parts = [t(key, { n: position })];
  const holder = stripBidi(wait.holder ?? '').trim();
  if (holder) {
    parts.push(t('helper.wait.holder', { name: holder }));
    if (typeof wait.held_s === 'number' && wait.held_s >= 0) {
      parts.push(wait.held_s < 60 ? t('helper.wait.seconds', { n: Math.floor(wait.held_s) })
        : t('time.m', { m: Math.floor(wait.held_s / 60) }));
    }
  }
  return parts.join(' · ');
}

/** One helper, from the record the backend keeps of it. */
export function helperDoing(h: Pick<Helper, 'status' | 'chat_id' | 'progress' | 'stale'>, asking?: ReadonlySet<number>): Doing {
  if (h.stale) return { phase: 'idle', key: 'helper.st.stale' };
  if (h.status === 'done') return { phase: 'done', key: 'crew.done' };
  if (h.status === 'error') return { phase: 'fail', key: 'crew.failed' };
  if (h.status === 'stopped') return { phase: 'stop', key: 'crew.stopped' };
  if (h.status === 'interrupted') return { phase: 'stop', key: 'crew.cut' };
  const p = h.progress;
  if (asking?.has(h.chat_id) || p?.phase === 'waiting_approval') return { phase: 'ask', key: 'crew.asks' };
  if (h.status === 'idle') return p?.phase === 'queued' ? { phase: 'wait', key: 'crew.queued' } : { phase: 'idle', key: 'helper.st.idle' };
  const resource = p?.wait?.for;
  if (resource === 'play' || resource === 'scene_visit' || resource === 'memory') {
    return { phase: 'wait', key: WAIT_WORD[resource] };
  }
  switch (p?.phase) {
    case 'queued': return { phase: 'wait', key: 'crew.queued' };
    case 'waiting_background': return { phase: 'wait', key: 'helper.doing.background' };
    case 'lane_starting': return { phase: 'wait', key: 'crew.lane' };
    case 'lane_failed': return { phase: 'fail', key: 'crew.laneFailed' };
    case 'running_tool': return p.step ? stepDoing(p.step.tool, undefined, p.step.target ?? '') : { phase: 'run', key: 'now.tool' };
    case 'thinking':
    case 'writing':
      if ((p.idle_s ?? 0) >= SILENT_S) return { phase: 'idle', key: 'crew.silent', values: { n: Math.round(p.idle_s! / 60) } };
      return p.phase === 'writing' ? { phase: 'say', key: 'crew.says' } : { phase: 'think', key: 'now.think' };
    default: return { phase: 'idle', key: p?.phase ? 'crew.works' : 'crew.started' };
  }
}

/** Steps that began and ended between two reads of a helper's record, oldest first. */
export function missedSteps(before: Helper['progress'], now: Helper['progress']): Doing[] {
  const last: HelperLastStep[] = now?.last_steps ?? [];
  // A record seen for the first time is no news.
  if (!before) return [];
  const done = now?.steps_done ?? 0;
  const more = done - (before.steps_done ?? 0);
  // Fewer than before: it began another turn, and everything in the list belongs to that one.
  const fresh = Math.min(more < 0 ? done : more, last.length);
  return fresh ? last.slice(-fresh).map(s => stepDoing(s.tool, undefined, s.target ?? '')) : [];
}

// ---- when ----

/** A pose lasts at least this long. Real steps are mostly shorter; followed one to one they are a flicker. */
export const HOLD_MS = 1900;

const AT_ONCE: ReadonlySet<RobotPhase> = new Set(['ask', 'done', 'fail', 'stop']);
const isWork = (p: RobotPhase) => !AT_ONCE.has(p) && p !== 'think' && p !== 'say' && p !== 'idle';

/**
 * Follows the truth at a speed the eye can take. What is shown stays for `HOLD_MS`; a step that came and went
 * meanwhile is shown next instead of being lost, but never more than the newest one, so the robot is at most
 * one pose behind. Asking the user and ending are shown at once, and an answered question is over at once.
 * Handing out work comes soon: the helper that sets off a moment later is the other half of the same picture.
 */
export function createPacer<T extends { phase: RobotPhase }>(first: T, now: number, hold = HOLD_MS) {
  let shown = first;
  let truth = first;
  let since = now;
  let owed: T | null = null;
  const show = (next: T, at: number) => { if (next.phase !== shown.phase) since = at; shown = next; if (owed?.phase === next.phase) owed = null; };
  const until = () => since + ((owed ?? truth).phase === 'lead' ? hold * 0.35 : hold);
  const step = (at: number) => {
    if (AT_ONCE.has(truth.phase)) { owed = null; show(truth, at); return; }
    if (truth.phase === shown.phase) { shown = truth; if (owed?.phase === shown.phase) owed = null; }
    if (at < until() && shown.phase !== 'ask') return;
    const next = owed ?? truth;
    owed = null;
    if (next.phase !== shown.phase) show(next, at);
    else shown = next;
  };
  return {
    /** `passed`: steps that are over already and were never told before. */
    tell(next: T, at: number, passed: T[] = []): T {
      truth = next;
      for (const p of [...passed, next]) if (isWork(p.phase) && p.phase !== shown.phase) owed = p;
      step(at);
      return shown;
    },
    at(now: number): T { step(now); return shown; },
    /** When there will be something else to show; null: nothing is waiting. */
    due: (): number | null => (owed || truth.phase !== shown.phase ? until() : null),
  };
}
