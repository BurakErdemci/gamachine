/** What a robot does comes only from what happened, at a pace the eye can follow (lib/robotPhase.ts). */
import { describe, expect, it } from 'vitest'
import { castOf, createPacer, helperDoing, HOLD_MS, leadPhase, missedSteps, numbersOf, stepDoing, type RobotPhase } from '../renderer/lib/robotPhase'
import type { Helper, HelperProgress } from '../renderer/hooks/home/useHelpers'

const helper = (over: Partial<Helper> = {}): Helper => ({ agent_id: '1', chat_id: 41, name: 'a', status: 'running', provider_type: 'subscription', ...over })
const at = (progress: HelperProgress, over: Partial<Helper> = {}) => helperDoing(helper({ progress, ...over }))
const step = (tool: string, target = '') => ({ phase: 'running_tool' as const, step: { tool, target } })

describe('who it is', () => {
  it('is the program that runs, not the model in it', () => {
    expect(castOf('claude', 'claude-opus-5-6')).toBe('claude')
    expect(castOf('agy', 'claude-opus-5-6')).toBe('antigravity')
    expect(['claude-sonnet-5-6', 'gpt-6-luna', 'gemini-helium', 'copilot-gpt-6', 'cursor-auto', 'opencode:x/y', 'kimi-k3'].map(m => castOf('subscription', m)))
      .toEqual(['claude', 'codex', 'antigravity', 'copilot', 'cursor', 'opencode', 'kimi'])
  })
  it('an API key and a local model share one robot, whatever the model is called', () => {
    expect(castOf('api-anthropic', 'claude-opus-5-6')).toBe('other')
    expect(castOf('api-ollama', 'qwen')).toBe('other')
    expect(castOf(null, null)).toBe('other')
  })
  it('numbers helpers of one kind and nobody else; the main agent does not count', () => {
    const h = (id: string, model_name: string) => ({ agent_id: id, provider_type: 'subscription', model_name })
    const one = [h('2', 'gpt-6-luna')]
    expect([...numbersOf(one)]).toEqual([['2', undefined]])
    expect(Object.fromEntries(numbersOf([h('10', 'gpt-6-luna'), h('3', 'claude-opus-5-6'), ...one]))).toEqual({ 2: 1, 10: 2, 3: undefined })
  })
})

describe('what a step is', () => {
  // Tool names as the seven CLIs really report them (recorded runs, 22 and 23 Dec 2026).
  it.each<[string, unknown, string, RobotPhase, string]>([
    ['Read', { file_path: 'C:\\g\\Assets\\Room.cs' }, '', 'read', 'now.readOne'],
    ['Read', { file_path: 'C:\\g\\Library\\GamachineCaptures\\a.png' }, '', 'read', 'now.look'],
    ['Write', { file_path: 'C:\\g\\a.md' }, '', 'write', 'now.writeOne'],
    ['Edit', { file_path: 'Assets/a.cs' }, '', 'write', 'now.editOne'],
    ['fileChange', {}, '', 'write', 'now.write'],
    ['unityai.read_file', undefined, 'Assets/Scripts/HitStop.cs', 'read', 'now.readOne'],
    ['mcpToolCall', undefined, 'unityai · save_file', 'write', 'now.write'],
    ['mcpToolCall', { tool: 'play_step', arguments: '{}' }, '', 'play', 'now.play'],
    ['call_mcp_tool', { ToolName: 'play_run' }, '', 'play', 'now.play'],
    ['mcp__unityMCP__play_session', { action: 'start' }, '', 'play', 'now.play'],
    ['mcp__unityMCP__execute_code', { code: 'return 1;' }, '', 'run', 'now.unity'],
    ['mcp__unityMCP__read_console', {}, '', 'read', 'now.unity'],
    ['mcp__gamachineBrowser__browser_click', {}, '', 'browse', 'now.browser'],
    ['WebSearch', {}, '', 'browse', 'now.web'],
    ['mcp__gamachineComputer__click', {}, '', 'browse', 'now.computer'],
    ['mcp__gamachine__agent_start', {}, '', 'lead', 'now.handOut'],
    ['mcp__gamachine__agent_result', {}, '', 'wait', 'now.crew'],
    ['TodoWrite', {}, '', 'lead', 'now.plan'],
    ['mcp__gamachineScript__run_script', { code: 'x' }, '', 'run', 'now.unity'],
    ['mcp__someone__does_things', {}, '', 'run', 'now.tool'],
  ])('%s', (tool, args, target, phase, key) => { expect(stepDoing(tool, args, target)).toMatchObject({ phase, key }) })

  it('a command that only looks around is reading; one that was cut or does more is a command', () => {
    expect(stepDoing('commandExecution', undefined, 'Get-Content Assets/A.cs; rg -n "x" Assets').phase).toBe('read')
    expect(stepDoing('Bash', { command: 'git status --short; git ls-files Assets' }).phase).toBe('read')
    expect(stepDoing('commandExecution', undefined, "Get-ChildItem -Force; rg --files -g 'BossStagger.cs' -g 'AGENT…").phase).toBe('run')
    expect(stepDoing('Bash', { command: 'rm Assets/Old.cs && git status --short' }).phase).toBe('run')
    expect(stepDoing('Bash', { command: 'cat a > b' }).phase).toBe('run')
    expect(stepDoing('Bash', { command: 'find . -name x -delete' }).phase).toBe('run')
  })
  it('names a file only when it was given whole', () => {
    expect(stepDoing('Read', undefined, 'C:\\Users\\b\\Documents\\ooc-3d\\Assets\\PixelTest\\Scri…')).toEqual({ phase: 'read', key: 'now.read' })
    expect(stepDoing('Glob', undefined, 'Assets/**/*')).toEqual({ phase: 'read', key: 'now.search' })
    expect(stepDoing('Edit', undefined, 'Assets/Room\u202E.cs').values).toEqual({ ad: 'Room.cs' })
  })
})

describe('the chat\'s own agent', () => {
  it('waits for the user first, then does its step, then writes, then thinks', () => {
    const running = { tool: 'Bash', args: { command: 'npm test' } }
    expect(leadPhase({ waiting: true, running, writing: true })).toBe('ask')
    expect(leadPhase({ running, writing: true })).toBe('run')
    expect(leadPhase({ writing: true, detail: 'x' })).toBe('say')
    expect(leadPhase({})).toBe('think')
    expect(leadPhase({ playing: true })).toBe('wait')
  })
  it('a line of the provider nobody can act out is not acted out', () => { expect(leadPhase({ detail: 'Bağlantı yeniden kuruluyor' })).toBe('idle') })
  it('a script that plays is playing once it has touched the game', () => {
    const running = { tool: 'mcp__gamachineScript__run_script', args: { code: 'x' } }
    expect(leadPhase({ running })).toBe('run')
    expect(leadPhase({ running: { ...running, progress: { calls: 2, frames: 30, errors: 0, shots: [] } } })).toBe('play')
  })
})

describe('a helper', () => {
  it('says what its record says', () => {
    expect(at({ phase: 'thinking', idle_s: 3 })).toEqual({ phase: 'think', key: 'now.think' })
    expect(at({ phase: 'writing' }).phase).toBe('say')
    expect(at(step('mcp__unityMCP__play_step'))).toEqual({ phase: 'play', key: 'now.play' })
    expect(at({ phase: 'waiting_approval', ...{ step: { tool: 'Bash' } } }).phase).toBe('ask')
    expect(helperDoing(helper({ progress: { phase: 'thinking' } }), new Set([41])).phase).toBe('ask')
    expect(at({ phase: 'queued' }).phase).toBe('wait')
    expect(at({ phase: 'lane_failed' }).phase).toBe('fail')
    expect((['done', 'error', 'stopped', 'interrupted'] as const).map(status => helperDoing(helper({ status })).phase)).toEqual(['done', 'fail', 'stop', 'stop'])
  })
  it('uses a neutral status for unreported progress and shows a long silence', () => {
    expect(at({ phase: 'from_a_newer_backend' as any })).toEqual({ phase: 'idle', key: 'crew.works' })
    expect(at({ phase: 'thinking', idle_s: 190 })).toEqual({ phase: 'idle', key: 'crew.silent', values: { n: 3 } })
    // A long step is not silence.
    expect(at({ ...step('Bash', 'npm test'), idle_s: 190 }).phase).toBe('run')
  })
  it('has a neutral status until a phase is reported', () => {
    expect(helperDoing(helper({ progress: null }))).toEqual({ phase: 'idle', key: 'crew.started' })
    expect(at({ steps_done: 0 })).toEqual({ phase: 'idle', key: 'crew.started' })
  })
  it('tells the steps that began and ended between two reads', () => {
    const list = [{ tool: 'Read', target: 'a/A.cs' }, { tool: 'Bash', target: 'npm test' }, { tool: 'Write', target: 'a/B.cs' }]
    expect(missedSteps({ steps_done: 4 }, { steps_done: 6, last_steps: list }).map(d => d.phase)).toEqual(['run', 'write'])
    expect(missedSteps({ steps_done: 6 }, { steps_done: 6, last_steps: list })).toEqual([])
    // It was already at work when the chat was opened: that is not news.
    expect(missedSteps(null, { steps_done: 6, last_steps: list })).toEqual([])
  })
})

describe('the pace', () => {
  const d = (phase: RobotPhase, note = '') => ({ phase, note })
  it('a pose stays long enough to be seen, and a step that was shorter comes next', () => {
    const p = createPacer(d('think'), 0)
    expect(p.tell(d('read'), 5000).phase).toBe('read')
    expect(p.tell(d('think'), 5080).phase).toBe('read')
    expect(p.tell(d('run'), 5200).phase).toBe('read')
    expect(p.tell(d('think'), 5400).phase).toBe('read')
    expect(p.due()).toBe(5000 + HOLD_MS)
    expect(p.at(5000 + HOLD_MS).phase).toBe('run')
    expect(p.at(5000 + 2 * HOLD_MS).phase).toBe('think')
    expect(p.due()).toBeNull()
  })
  it('is at most one pose behind', () => {
    const p = createPacer(d('think'), 0)
    p.tell(d('read'), 3000)
    for (const [i, phase] of (['run', 'write', 'browse', 'play'] as const).entries()) p.tell(d(phase), 3100 + i * 50)
    expect(p.at(3000 + HOLD_MS).phase).toBe('play')
    expect(p.due()).toBeNull()
  })
  it('the words may go on inside one pose', () => {
    const p = createPacer(d('read', 'A.cs'), 0)
    expect(p.tell(d('read', 'B.cs'), 100).note).toBe('B.cs')
  })
  it('a question to the user is there at once and gone at once, and so is the end', () => {
    const p = createPacer(d('read'), 0)
    expect(p.tell(d('ask'), 50).phase).toBe('ask')
    expect(p.tell(d('run'), 90).phase).toBe('run')
    expect(p.tell(d('done'), 120).phase).toBe('done')
  })
  it('handing out work comes soon, and stays as long as any pose', () => {
    const p = createPacer(d('say'), 0)
    expect(p.tell(d('lead'), 300).phase).toBe('say')
    expect(p.tell(d('think'), 360).phase).toBe('say')
    expect(p.at(HOLD_MS * 0.35).phase).toBe('lead')
    expect(p.due()).toBe(HOLD_MS * 1.35)
  })
  it('a real run keeps every pose for its time', () => {
    // The Claude helper of the recorded run: seconds of its steps, each over within 0.1 s.
    const p = createPacer(d('think'), 0)
    const poses: [RobotPhase, number][] = [['think', 0]]
    const see = (phase: RobotPhase, t: number) => { if (poses[poses.length - 1][0] !== phase) poses.push([phase, t]) }
    const events = [[4057, 'read'], [4135, 'think'], [4469, 'read'], [4513, 'think'], [6004, 'read'], [6034, 'think'], [6657, 'read'], [6674, 'think'], [9125, 'run'], [9842, 'think'], [14279, 'run'], [14351, 'ask'], [22557, 'run'], [22699, 'think']] as [number, RobotPhase][]
    for (let t = 0; t < 30000; t += 20) {
      for (const [when, phase] of events) if (when >= t && when < t + 20) see(p.tell(d(phase), t).phase, t)
      see(p.at(t).phase, t)
    }
    const lasted = poses.slice(1).map(([phase, t], i) => [phase, (poses[i + 2]?.[1] ?? 30000) - t] as const)
    expect(poses.map(x => x[0])).toEqual(['think', 'read', 'think', 'read', 'run', 'think', 'run', 'ask', 'run', 'think'])
    // Only what the user's own question cuts short is shorter.
    for (const [i, [phase, ms]] of lasted.entries()) if (lasted[i + 1]?.[0] !== 'ask') expect(ms, phase).toBeGreaterThanOrEqual(HOLD_MS)
  })
})
