/** The play test card says only what the tools said, from whichever provider and however short the reply was cut. */
import { describe, it, expect, afterEach, vi } from 'vitest'
import React from 'react'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { playHeadline } from '../renderer/components/home/PlaytestCard'
import { ToolGroup } from '../renderer/components/home/ToolGroup'
import { ResultLine } from '../renderer/components/home/ResultLine'
import { LangContext, cevir, ceviriUygula } from '../renderer/lib/i18n'
import { playCall, playFacts, playGoing, readJson, type PlayCall } from '../renderer/lib/playtest'
import { NewsContext } from '../renderer/lib/arrival'
import { answerFlow, keepPlaces } from '../renderer/lib/answerFlow'
import type { ToolCallEntry } from '../renderer/components/home/types'

afterEach(() => { cleanup(); delete (window as any).ipc })

const run = (seed: number, more: Record<string, unknown> = {}) => ({
  index: 0, seed, errors: 0, warnings: 0, first_errors: [], stopped_by: 'until', frames: 3600, game_seconds: 60,
  final_state: { 'boss.hp': 0, won: true }, captures: [{ frame: 3600, why: 'end', path: `C:\\G\\Library\\GamachineCaptures\\end_${seed}.png` }], ...more,
})
const done = (rows: unknown[], more = {}) => JSON.stringify({ success: true, data: { job_id: 'j', status: 'done', run_index: 2, runs: rows.length, results: rows, ...more } })
const START = { action: 'start', seeds: [1, 2, 3], until: { hook: 'won', op: '==', value: true } }
const call = (tool: string, args: unknown, output?: string, more: Partial<ToolCallEntry> = {}): ToolCallEntry =>
  ({ tool: `mcp__unityMCP__${tool}`, args, output, success: output === undefined ? undefined : true, id: `${tool}${JSON.stringify(args)}`, ...more })
const facts = (...entries: ToolCallEntry[]) => playFacts(entries.map(playCall).filter((c): c is PlayCall => !!c))

describe('reading the replies', () => {
  it('counts wins only when the game said so', () => {
    const f = facts(call('play_run', START, '{"success":true,"data":{"status":"running"}}'),
      call('play_run', { action: 'wait' }, done([run(1), run(2, { final_state: { won: false }, stopped_by: 'seconds' }), run(3)])))
    expect(f.runs.map(r => r.outcome)).toEqual(['won', 'lost', 'won'])
    expect([f.errors, f.busy, f.state]).toEqual([0, false, [['boss.hp', '0']]])
    const goal = facts(call('play_run', { action: 'start', until: { hook: 'wave', op: '>=', value: 3 } }, done([run(1, { final_state: { wave: 3 } })])))
    expect(goal.runs[0].outcome).toBe('goal')
  })

  it('a reply cut at 3000 characters gives the whole runs only and says that some are missing', () => {
    const text = done([run(1), run(2), run(3)])
    const f = facts(call('play_run', START, '{"success":true,"data":{"status":"running"}}'),
      call('play_run', { action: 'wait' }, text.slice(0, text.indexOf('"seed":3') + 40) + '\n… [çıktı kırpıldı]'))
    expect([f.runs.length, f.asked, f.cut]).toEqual([2, 3, true])
  })

  it('reads Codex (tool inside the arguments, reply inside content) and agy (reply in the summary)', () => {
    const reply = done([run(7)])
    const codex = JSON.stringify({ content: [{ type: 'text', text: reply }, { type: 'image', data: 'x'.repeat(5000) }] }, null, 2).slice(0, reply.length + 400)
    expect(facts({ tool: 'mcpToolCall', args: { server: 'unityMCP', tool: 'play_run', arguments: JSON.stringify({ action: 'start', seeds: [7] }) }, success: true, output: codex }).runs[0]).toMatchObject({ seed: 7, outcome: 'won' })
    expect(facts({ tool: 'mcp_unityMCP_play_run', args: { action: 'start' }, success: true, summary: reply }).runs).toHaveLength(1)
  })

  it('errors, a refused start and a run still going', () => {
    expect(facts(call('play_run', START, done([run(1, { stopped_by: 'error', errors: 2, first_errors: [{ message: 'NullReference\n at X' }] })]))))
      .toMatchObject({ errors: 2, firstError: 'NullReference', runs: [{ outcome: 'error' }] })
    expect(facts(call('play_session', { action: 'start' }, '{"success":false,"error":"scene has unsaved changes"}', { success: false })).failed).toBe('scene has unsaved changes')
    expect(facts(call('play_run', START, '{"success":true,"data":{"status":"running","runs":3}}')).busy).toBe(true)
    expect(facts(call('play_session', { action: 'stop' })).busy).toBe(false)
  })

  it('remembers a cut on each job until that job sends its full results', () => {
    const rows = [run(1), run(2)]
    const complete = done(rows, { job_id: 'first' })
    const cut = complete.slice(0, complete.indexOf('{"index":0,"seed":2') + 8)
    const first = call('play_run', { action: 'start', seeds: [1, 2] }, cut)
    const second = call('play_run', { action: 'start', seeds: [3] }, done([run(3)], { job_id: 'second' }))
    const recovered = call('play_run', { action: 'status' }, complete)
    expect(facts(first, second)).toMatchObject({ cut: true, asked: 3 })
    const combined = facts(first, second, recovered)
    expect(combined.cut).toBe(false)
    expect(combined.runs.map(r => r.seed)).toEqual([1, 2, 3])
  })

  it('keeps deaths and completions of other objects as state, including an until hook', () => {
    const observed = { 'Boss.IsDead': true, 'Tutorial.IsCompleted': true }
    const rows = [
      run(1, { final_state: observed }),
      run(2, { final_state: { 'PlayerHealth.IsDead': true } }),
      run(3, { final_state: { 'LevelManager.IsCleared': true } }),
      run(4, { final_state: { 'Rules.GameOver': true } }),
    ]
    const reply = facts(call('play_run', { action: 'start', until: { hook: 'Tutorial.IsCompleted', op: '==', value: true } }, done(rows)))
    expect(reply.state).toEqual([['Boss.IsDead', 'true'], ['Tutorial.IsCompleted', 'true']])
    expect(reply.runs.map(r => r.outcome)).toEqual(['goal', 'lost', 'won', 'lost'])
    const playerUntil = facts(call('play_run', { action: 'start', until: { hook: 'Hero.HasDied', op: '==', value: true } },
      done([run(1, { final_state: {} })])))
    expect(playerUntil.runs[0].outcome).toBe('lost')
  })

  it.each([
    ['gameWon', 'won'], ['isGameWon', 'won'], ['matchWon', 'won'],
    ['levelCompleted', 'won'], ['playerDied', 'lost'], ['hasWon', 'won'],
    ['GameOver', 'lost'], ['game_over', 'lost'], ['gameover', 'lost'], ['isgame_over', 'lost'],
    ['player.isDead', 'lost'], ['game.level.cleared', 'won'], ['GameManager.IsGameOver', 'lost'],
    ['isCompleted', 'won'], ['hasDied', 'lost'], ['hasdied', 'lost'], ['Player Health.Dead', 'lost'],
    ['bossDied', 'time'], ['tutorialCompleted', 'time'], ['wonderful', 'time'], ['window', 'time'],
    ['player.Boss.Died', 'time'], ['game.tutorial.Completed', 'time'],
    ['won', 'won'], ['isWon', 'won'], ['playerWon', 'won'], ['roundWon', 'won'], ['victory', 'won'],
    ['game.won', 'won'], ['level.completed', 'won'], ['levelComplete', 'won'], ['level_complete', 'won'],
    ['isLevelComplete', 'won'], ['run.complete', 'won'], ['stageCleared', 'won'], ['completed', 'won'], ['complete', 'won'],
    ['lost', 'lost'], ['isGameOver', 'lost'], ['gameOver', 'lost'], ['game.over', 'lost'], ['game.isOver', 'lost'],
    ['playerLost', 'lost'], ['playerDead', 'lost'], ['PlayerHealth.isDead', 'lost'], ['hero.died', 'lost'],
    ['isDead', 'lost'], ['dead', 'lost'],
    ['levelLoader.isComplete', 'time'], ['levelLoader.complete', 'time'], ['levelLoad.completed', 'time'],
    ['gameAssets.complete', 'time'], ['runAnimation.complete', 'time'], ['stageTransition.complete', 'time'],
    ['enemy.isDead', 'time'], ['enemyDead', 'time'], ['playerBullet.isDead', 'time'], ['bossDefeated', 'time'],
    ['livesLost', 'time'], ['connectionLost', 'time'], ['round.over', 'time'], ['match.over', 'time'],
    ['GameManager.won', 'won'], ['GameManager.hasWon', 'won'], ['GameManager.Instance.won', 'won'],
    ['GameState.won', 'won'], ['game.state.won', 'won'], ['GameController.isWon', 'won'],
    ['MatchManager.won', 'won'], ['PlayerController.hasWon', 'won'], ['playerState.won', 'won'],
    ['GameFlow.victory', 'won'], ['LevelState.completed', 'won'], ['raceWon', 'won'], ['battleWon', 'won'],
    ['youWin', 'won'], ['levelWasCompleted', 'won'], ['LevelManager.isComplete', 'won'],
    ['gameState.levelComplete', 'won'], ['state.won', 'won'],
    ['GameManager.lost', 'lost'], ['GameManager.isOver', 'lost'], ['GameManager.isGameOver', 'lost'],
    ['PlayerController.isDead', 'lost'], ['EnemyManager.won', 'time'], ['EnemyState.isDead', 'time'],
    ['BossController.isDead', 'time'], ['LevelLoader.isComplete', 'time'], ['tutorialState.completed', 'time'],
    ['missionCleared', 'won'], ['playerGameWon', 'won'], ['game.gameover', 'lost'], ['enemy.gameover', 'time'],
    ['game.current.status.isOver', 'lost'], ['enemy.state.won', 'time'], ['enemy.health.isDead', 'time'],
    ['playerStats.isDead', 'lost'], ['GameStats.won', 'won'], ['EnemyStats.isDead', 'time'], ['player.health.isDead', 'lost'], ['player.health.won', 'time'],
  ])('classifies the outcome hook %s as %s', (key, outcome) => {
    const f = facts(call('play_run', { action: 'start' }, done([
      run(1, { stopped_by: 'seconds', final_state: { [key]: true } }),
    ])))
    expect(f.runs[0].outcome).toBe(outcome)
    expect(f.state).toEqual(outcome === 'time' ? [[key, 'true']] : [])
  })

  it('distinguishes player and game outcomes from object counters and other owners', () => {
    const groups = {
      won: ['gameWon', 'playerWon', 'player1_won', 'level_complete', 'levelComplete', 'level1_completed', 'level1Completed', 'IsLevelComplete', 'LevelManager.IsComplete'],
      lost: ['matchLost', 'player1HasDied', 'PlayerHealth.IsDead'],
      time: ['coinsLost', 'lives_lost', 'rounds_won', 'enemies_defeated', 'bossDied', 'playerBullet.isDead', 'Tutorial.IsComplete'],
    }
    const states = Object.entries(groups).flatMap(([outcome, keys]) => keys.map(key => ({ key, outcome })))
    const rows = states.map(({ key }, i) => run(i, { stopped_by: 'seconds', final_state: { [key]: 1 } }))
    const result = facts(call('play_run', START, done([...rows, run(99, { final_state: { is_won: true, lives_lost: 1 } })])))
    expect(result.runs.map(r => r.outcome)).toEqual([...states.map(s => s.outcome), 'won'])
  })

  it('uses a completed level as the until outcome', () => {
    const start = { ...START, until: { ...START.until, hook: 'levelComplete' } }
    expect(facts(call('play_run', start, done([run(1, { final_state: {} })]))).runs[0].outcome).toBe('won')
  })

  it('counts only accepted starts and keeps the refusal headline when nothing ran', () => {
    const denied = call('play_run', START, '{"success":false,"error":"No session"}', { success: false })
    const only = facts(denied)
    expect([only.asked, playHeadline(only, cevir)]).toEqual([0, cevir('play.failed')])
    const result = facts(denied, call('play_run', START, done([run(1), run(2), run(3)])))
    expect([result.asked, playHeadline(result, cevir)]).toEqual([3, cevir('play.wonAll', { n: 3 })])
  })

  it('preserves a running job across a refused start', () => {
    const result = facts(
      call('play_run', START, done([], { status: 'running', runs: 3 })),
      call('play_run', START, '{"success":false,"error":"Already running"}'),
      call('play_run', { action: 'status' }, done([run(1), run(2), run(3)])))
    expect(result.asked).toBe(3)
  })

  it('readJson drops the number it was cut in', () => {
    expect(readJson('{"a":1,"b":[1,2,3').value).toEqual({ a: 1, b: [1, 2] })
    expect(readJson('not json').value).toBeUndefined()
  })
})

describe('the card', () => {
  const steps = [call('play_session', { action: 'start' }, '{"success":true,"data":{"playing":true,"scene":"Assets/Scenes/Hall.unity"}}'),
    call('play_run', START, '{"success":true,"data":{"status":"running","runs":3}}'), call('play_run', { action: 'wait' }, done([run(1), run(2), run(3)]))]

  it('shows a stopped run as stopped even if the last observed state said it had won', () => {
    const tools = [call('play_run', START, done([
      run(1, { stopped_by: 'stopped', captures: [] }),
      run(2, { captures: [] }),
    ]))]
    render(<ToolGroup tools={tools} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelectorAll('.play-pips li[data-o=stopped]')).toHaveLength(1)
    expect(card.querySelectorAll('.play-pips li[data-o=won]')).toHaveLength(1)
    expect(card.textContent).toContain(cevir('play.wonSome', { n: 2, k: 1 }))
  })

  it.each([
    ['tr', 'start', 'Oyun yarıda durduruldu'],
    ['en', 'start', 'The run was stopped early'],
    ['tr', 'play_bench', 'Hız testi yarıda durduruldu'],
    ['en', 'play_bench', 'The speed test was stopped early'],
  ] as const)('names an early stop in %s for %s without marking it as a failure', (lang, action, headline) => {
    const tools = [call('play_run', { action, seconds: 60 }, done([
      run(1, { stopped_by: 'stopped', game_seconds: 4, captures: [] }),
    ]))]
    render(
      <LangContext.Provider value={{ lang, setLang: () => {}, t: (key, values) => ceviriUygula(lang, key, values) }}>
        <ToolGroup tools={tools} />
        <ResultLine msg={{ id: 1, role: 'assistant', content: '', timestamp: '', smells: [], took_ms: 8000, tool_calls: tools }} />
      </LangContext.Provider>
    )
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelector('.play-title')?.textContent).toBe(headline)
    expect(card.hasAttribute('data-bad')).toBe(false)
    expect(screen.getByTestId('result-line').textContent).toContain(headline)
  })

  it('names the stops, wins and losses in several runs', () => {
    const tools = [call('play_run', START, done([
      run(1, { stopped_by: 'stopped', captures: [] }),
      run(2, { stopped_by: 'seconds', final_state: { won: false }, captures: [] }),
      run(3, { captures: [] }),
    ]))]
    render(<ToolGroup tools={tools} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelector('.play-title')?.textContent).toBe('3 turun 1 tanesi yarıda durduruldu · 3 turda 1 galibiyet · 1 mağlubiyet')
    expect(card.hasAttribute('data-bad')).toBe(false)
  })

  it('gives a run that stopped on an error priority over an early stop in a partial result', () => {
    const tools = [call('play_run', START, done([
      run(1, { stopped_by: 'stopped', captures: [] }),
      run(2, { stopped_by: 'error', errors: 1, captures: [] }),
    ], { runs: 3 }))]
    render(<ToolGroup tools={tools} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelector('.play-title')?.textContent).toBe('2 turun 1 tanesi hatayla durdu · 3 turdan 2 tanesinin sonucu geldi')
    expect(card.hasAttribute('data-bad')).toBe(true)
  })

  it('shows partial results in the card and done line when the turn ended before the runs', () => {
    const tools = [call('play_run', START, done([run(1, { captures: [] })], { status: 'running', runs: 3 }))]
    render(<>
      <ToolGroup tools={tools} />
      <ResultLine msg={{ id: 1, role: 'assistant', content: '', timestamp: '', smells: [], took_ms: 8000, tool_calls: tools }} />
    </>)
    const headline = cevir('play.partialWins', { n: 3, k: 1, w: 1 })
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelector('.play-title')?.textContent).toBe(headline)
    expect(card.textContent).not.toContain(cevir('play.cut', { k: 1, n: 3 }))
    expect(card.textContent).not.toContain(cevir('play.clean'))
    expect(screen.getByTestId('result-line').textContent).toContain(headline)
  })

  const unfinishedRun = call('play_run', { action: 'start' }, done([], { status: 'running', runs: 1 }))

  it('says plainly when a run returned no result', () => {
    const tools = [unfinishedRun]
    render(<>
      <ToolGroup tools={tools} />
      <ResultLine msg={{ id: 1, role: 'assistant', content: '', timestamp: '', smells: [], took_ms: 8000, tool_calls: tools }} />
    </>)
    const card = screen.getByTestId('playtest-card')
    const headline = 'Oyun turunun sonucu gelmedi'
    expect(card.querySelector('.play-title')?.textContent).toBe(headline)
    expect(card.textContent).not.toContain(cevir('play.cut', { k: 0, n: 1 }))
    expect(screen.getByTestId('result-line').textContent).toContain(headline)
  })

  it.each([
    [call('play_step', {}, '{"success":true,"data":{"frames_stepped":4,"errors":0}}'), cevir('play.stepped')],
    [call('play_capture', {}, '{"success":true,"data":{"path":"frame.png"}}'), cevir('play.looked')],
  ])('keeps an observed step or picture in the headline when no run result arrived (%#)', (observed, headline) => {
    render(<ToolGroup tools={[unfinishedRun, observed]} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelector('.play-title')?.textContent).toBe(headline)
    expect(card.querySelector('.play-small')?.textContent).toContain(cevir('play.cut', { k: 0, n: 1 }))
    expect(card.textContent).not.toContain(cevir('play.clean'))
  })

  it('shows the runs and the frame, read only through the guarded channel', async () => {
    const invoke = vi.fn().mockResolvedValue({ data: new Uint8Array([1]) })
    ;(window as any).ipc = { invoke }
    URL.createObjectURL = vi.fn(() => 'blob:frame'); URL.revokeObjectURL = vi.fn()
    render(<ToolGroup tools={steps} workspacePath="C:\G" />)
    const card = screen.getByTestId('playtest-card')
    expect(card.textContent).toContain('3 turun hepsini kazandı')
    expect(card.textContent).toContain('Oyunda 3 dk')
    expect(card.querySelectorAll('.play-pips li[data-o=won]')).toHaveLength(3)
    await waitFor(() => expect(card.querySelector('img')?.getAttribute('src')).toBe('blob:frame'))
    expect(invoke).toHaveBeenCalledWith('read-image-file', 'C:\\G\\Library\\GamachineCaptures\\end_3.png', 'C:\\G')
    expect(screen.queryByTestId('tool-row')).toBeNull()
  })

  it('stays a line until its picture is in hand, then is a card with it; a slow picture is not waited for', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:frame'); URL.revokeObjectURL = vi.fn()
    const live = (path: string) => (
      <NewsContext.Provider value={{ current: true }}>
        <ToolGroup key={path} live tools={[steps[0], steps[1], call('play_run', { action: 'wait' }, done([run(1)], { status: 'running', runs: 3 }))]} workspacePath={path} />
      </NewsContext.Provider>
    )
    const card = () => screen.getByTestId('playtest-card')
    let arrive = (_: unknown) => {}
    ;(window as any).ipc = { invoke: () => new Promise(r => { arrive = r }) }
    const view = render(live('C:\\G'))
    expect(card().hasAttribute('data-full')).toBe(false)
    await act(async () => { arrive({ data: new Uint8Array([1]) }) })
    await waitFor(() => expect(card().hasAttribute('data-full')).toBe(true))
    expect(card().querySelector('.play-shot img')).toBeTruthy()
    view.rerender(live('C:\\Slow'))
    expect(card().hasAttribute('data-full')).toBe(false)
    await waitFor(() => expect(card().hasAttribute('data-full')).toBe(true), { timeout: 1500 })
    expect(card().querySelector('.play-shot')).toBeNull()
  })

  it('takes the marks, the time and the number of steps along when the line becomes a card', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:frame'); URL.revokeObjectURL = vi.fn()
    const played: { el: Element; frames: any[] }[] = []
    ;(Element.prototype as any).animate = function (frames: any[], options: any) { played.push({ el: this, frames }); return { effect: { getTiming: () => options } } }
    ;(Element.prototype as any).getAnimations = () => []
    // jsdom has no layout: a line is 42 px tall, a card 200.
    const tall = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.closest('.play-slot')?.querySelector('[data-full]') ? 200 : 42 })
    try {
      let arrive = (_: unknown) => {}
      ;(window as any).ipc = { invoke: () => new Promise(r => { arrive = r }) }
      render(
        <NewsContext.Provider value={{ current: true }}>
          <ToolGroup live tools={[steps[0], steps[1], call('play_run', { action: 'wait' }, done([run(1)], { status: 'running', runs: 3 }))]} workspacePath="C:\\G" />
        </NewsContext.Provider>
      )
      played.length = 0
      await act(async () => { arrive({ data: new Uint8Array([1]) }) })
      await waitFor(() => expect(screen.getByTestId('playtest-card').hasAttribute('data-full')).toBe(true))
      for (const part of ['play-pips', 'play-small', 'play-steps']) {
        const own = played.filter(a => a.el.classList.contains(part))
        expect(own.some(a => 'transform' in a.frames[0]), part).toBe(true)
        expect(own.some(a => a.frames.some(f => 'opacity' in f)), part).toBe(false)
      }
    } finally { tall.mockRestore(); delete (Element.prototype as any).animate; delete (Element.prototype as any).getAnimations }
  })

  it('knows when the card at the end of the answer already says that the game is being played', () => {
    const playing = [call('play_run', START, '{"success":true,"data":{"status":"running","runs":3}}', { at: 5 })]
    expect(playGoing(playing, 'Oynuyorum'.slice(0, 5))?.asked).toBe(3)
    expect(playGoing(playing, 'Oyna\n ve bir söz daha')).toBeNull()
    expect(playGoing([...playing, ...steps.slice(2).map(s => ({ ...s, at: 5 }))], 'Oyna\n')).toBeNull()
    expect(playGoing([{ tool: 'Read', at: 0 }], '')).toBeNull()
  })

  it('closing the session alone is an ordinary step, and other steps keep their own line', () => {
    const { rerender } = render(<ToolGroup tools={[call('play_session', { action: 'stop' }, '{"success":true,"data":{"playing":false}}')]} />)
    expect(screen.queryByTestId('playtest-card')).toBeNull()
    expect(screen.getByTestId('tool-row')).toBeTruthy()
    rerender(<ToolGroup tools={[{ tool: 'Read', args: { file_path: 'A.cs' }, success: true }, ...steps]} />)
    expect(screen.getByTestId('tool-summary').textContent).toBe('A.cs okudu')
    expect(screen.getByTestId('playtest-card')).toBeTruthy()
  })
})

describe('the order inside an answer', () => {
  const step = (id: string, at?: number): ToolCallEntry => ({ tool: 'Read', id, at, success: true })
  const kinds = (...a: Parameters<typeof answerFlow>) => answerFlow(...a).map(p => p.kind === 'text' ? p.text.trim() : p.kind === 'steps' ? p.steps.map(s => s.id).join('+') : p.decision.what)

  it('text, steps and decisions in turn; steps without a place stay at the top', () => {
    const d = { key: 'g', verdict: 'approved' as const, what: 'onay', at: 6, steps: 1 }
    expect(kinds('Bir. \n\nİki.', [step('a', 6), step('b', 7), step('c', 99)], [d])).toEqual(['Bir.', 'a', 'onay', 'b', 'İki.', 'c'])
    expect(kinds('Bir. \n\nİki.', [step('a'), step('b')])).toEqual(['a+b', 'Bir. \n\nİki.'])
  })
  it('never cuts a code block', () => {
    const text = 'Kod:\n```cs\nint a;\n```\nson'
    expect(kinds(text, [step('a', 12)])).toEqual(['Kod:\n```cs\nint a;\n```', 'a', 'son'])
  })
  it('a final text that differs sends the steps back to the top', () => {
    expect(keepPlaces('abc', 'abcd', [step('a', 3)])![0].at).toBe(3)
    expect(keepPlaces('abc', 'xyz', [step('a', 3)])![0].at).toBe(0)
  })
})
