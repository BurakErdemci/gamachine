/**
 * The helpers strip (4.1.0 design D1, D6): chips up to four, a summary from five on, the "what is
 * it doing" line, the soft "no activity" warning, "Needs you" while a card waits; the list rows as
 * GET /subagents/list sends them (Backend/app/routes/SUBAGENTS_API.md), polled only while one runs.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, fireEvent, renderHook, act } from '@testing-library/react'

import { HelperStrip, STRIP_OPEN_KEY, doingLine } from '../renderer/components/home/HelperStrip'
import { parseHelperList, useHelpers, type Helper } from '../renderer/hooks/home/useHelpers'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'
import { helperWaitText } from '../renderer/lib/robotPhase'

const NOW = 1_764_090_000_000

const helper = (over: Partial<Helper> & { name: string }): Helper => ({
  agent_id: over.name, chat_id: 40, model_name: 'gpt-6.2-sol', provider_type: 'subscription', effort: 'medium',
  status: 'running', last_result: null,
  progress: {
    phase: 'running_tool', step: { tool: 'Read', target: 'Assets/Scenes/Room2/Layout.prefab', seconds: 40 },
    steps_done: 12, steps_failed: 0, elapsed_s: 370, last_said: 'Blocking out the arena.', idle_s: 2, card: null, last_steps: [],
  },
  ...over,
})

const strip = (helpers: Helper[], extra: Partial<React.ComponentProps<typeof HelperStrip>> = {}) => {
  const calls = { open: [] as string[], stop: [] as string[], stopAll: 0 }
  const view = render(
    <HelperStrip helpers={helpers} fetchedAt={NOW} onOpen={h => calls.open.push(h.agent_id)}
      onStop={id => calls.stop.push(id)} onStopAll={() => { calls.stopAll++ }} onClear={() => {}} {...extra} />,
  )
  return { ...view, calls }
}

beforeEach(() => { localStorage.setItem(STRIP_OPEN_KEY, '1'); aktifDilAyarla('en'); vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
afterEach(() => { cleanup(); vi.useRealTimers(); localStorage.clear(); aktifDilAyarla('tr') })

describe('helper strip', () => {
  it('is absent for a chat without helpers', () => {
    const { container } = strip([])
    expect(container.innerHTML).toBe('')
  })

  it('1-4 helpers: one chip each, name, status word and what it is doing', () => {
    strip([
      helper({ name: 'level-designer' }),
      helper({ name: 'art', status: 'done', progress: null }),
    ])
    const chip = screen.getByTestId('helper-chip-level-designer')
    expect(chip.textContent).toContain('level-designer')
    expect(chip.querySelector('[data-testid="helper-status"]')!.textContent).toBe('Working')
    expect(chip.querySelector('[data-testid="helper-doing"]')!.textContent).toBe('Read Assets/Scenes/Room2/Layout.prefab · 40 s · 12 steps')
    const done = screen.getByTestId('helper-chip-art')
    expect(done.querySelector('[data-testid="helper-status"]')!.textContent).toBe('Done')
    // A finished helper's chip is quiet: no line, no stop button.
    expect(done.querySelector('[data-testid="helper-doing"]')).toBeNull()
    expect(done.querySelector('.crew-x')).toBeNull()
    expect(screen.queryByTestId('helper-summary')).toBeNull()
  })

  it('a click opens the conversation, the square stops that helper only', () => {
    const { calls } = strip([helper({ name: 'tester' })])
    fireEvent.click(screen.getByTestId('helper-chip-tester').querySelector('.crew-chip-top')!)
    fireEvent.click(screen.getByTestId('helper-chip-tester').querySelector('.crew-x')!)
    expect(calls.open).toEqual(['tester'])
    expect(calls.stop).toEqual(['tester'])
  })

  it('idle for 90 s or more: "no activity for N min", muted warning', () => {
    strip([helper({ name: 'lighting', progress: { ...helper({ name: 'x' }).progress!, idle_s: 125 } })])
    const line = screen.getByTestId('helper-doing')
    expect(line.textContent).toBe('no activity for 2 min')
    expect(line.dataset.tone).toBe('stale')
    expect(line.querySelector('svg')).toBeTruthy()
  })

  it('shows a background wait even after the idle threshold', () => {
    strip([helper({ name: 'builder', progress: { phase: 'waiting_background', idle_s: 180 } })])
    expect(screen.getByTestId('helper-doing').textContent).toBe('waiting for its background work')
    expect(screen.getByTestId('helper-chip-builder').querySelector('.crew-x')).toBeTruthy()
  })

  it('waiting on an approval: "Needs you" and the wait in m:ss', () => {
    strip([helper({ name: 'tester', progress: { ...helper({ name: 'x' }).progress!, phase: 'waiting_approval', step: null, card: { title: 'Run a command', waiting_s: 14 } } })])
    const chip = screen.getByTestId('helper-chip-tester')
    expect(chip.dataset.s).toBe('asks')
    expect(chip.querySelector('[data-testid="helper-status"]')!.textContent).toBe('Needs you')
    expect(chip.querySelector('[data-testid="helper-doing"]')!.textContent).toBe('waiting for your approval · 0:14')
  })

  it('a card of the helper on the parent screen also makes it "Needs you"', () => {
    strip([helper({ name: 'tester', chat_id: 41 })], { asking: new Set([41]) })
    expect(screen.getByTestId('helper-chip-tester').dataset.s).toBe('asks')
  })

  it('5 or more: one summary sentence, only the problem helpers stay chips, "Show all" lists everyone', () => {
    const many = [
      helper({ name: 'tester', progress: { ...helper({ name: 'x' }).progress!, phase: 'waiting_approval', card: { title: 'x', waiting_s: 14 } } }),
      helper({ name: 'perf-check', status: 'error', progress: null, last_result: 'error: batch mode has no Profiler window' }),
      helper({ name: 'room-2' }),
      helper({ name: 'room-3' }),
      helper({ name: 'art', status: 'done', progress: null }),
      helper({ name: 'vfx', status: 'stopped', progress: null }),
    ]
    const { calls } = strip(many, { fuse: { tripped: true, held: 2 } })
    expect(screen.getAllByTestId(/^helper-chip-/).map(el => el.dataset.testid)).toEqual(['helper-chip-tester', 'helper-chip-perf-check'])
    expect(screen.getByTestId('helper-summary').textContent).toBe(
      '6 helpers·2 working·1 done·1 error·1 waiting for you·1 idle or stopped·Paused, waiting for you')
    expect(screen.queryByTestId('helper-list')).toBeNull()
    fireEvent.click(screen.getByText('Show all'))
    const list = screen.getByTestId('helper-list')
    expect(list.querySelectorAll('[data-testid^="helper-row-"]')).toHaveLength(6)
    expect(screen.getByTestId('helper-row-room-2').textContent).toContain('“Blocking out the arena.”')
    expect(screen.getByTestId('helper-row-perf-check').textContent).toContain('error: batch mode has no Profiler window')
    expect(screen.getByTestId('helper-strip').className).toContain('is-expanded')
    fireEvent.click(screen.getByText('Stop all'))
    expect(calls.stopAll).toBe(1)
  })

  it('the hover card carries the whole record and its own Open / Stop', () => {
    const { calls } = strip([helper({ name: 'tester' })])
    fireEvent.mouseEnter(screen.getByTestId('helper-chip-tester'))
    const pop = screen.getByTestId('helper-pop')
    for (const k of ['Now', 'Steps', 'Elapsed', 'Last said', 'Last activity']) expect(pop.textContent).toContain(k)
    expect(pop.textContent).toContain('12 done · 0 failed')
    expect(pop.textContent).toContain('6:10')
    fireEvent.click(screen.getByText('Open conversation'))
    expect(calls.open).toEqual(['tester'])
  })

  it('counters keep ticking between reads', () => {
    const line = doingLine(helper({ name: 'a' }), cevir as any, 5)
    expect(line?.text).toBe('Read Assets/Scenes/Room2/Layout.prefab · 45 s · 12 steps')
  })
})

describe('helper list from the backend', () => {
  it('reads SUBAGENTS_API.md rows (id, child_conv) and the fuse', () => {
    const { helpers, fuse } = parseHelperList({
      agents: [{ id: 3, parent_conv: 12, child_conv: 40, name: 'tests', provider_type: 'subscription', model_name: 'gpt-6-luna', effort: 'high', status: 'running', progress: null }],
      fuse: { tripped: false, count: 2, limit: 10, paused: false, held: 0 },
    })
    expect(helpers[0]).toMatchObject({ agent_id: '3', chat_id: 40, name: 'tests', status: 'running' })
    expect(fuse).toEqual({ tripped: false, paused: false, held: 0, count: 2, limit: 10 })
  })

  it('polls every 2 s only while a helper runs, and stops when none does', async () => {
    vi.useRealTimers()
    vi.useFakeTimers()
    let status = 'running'
    const http = {
      get: vi.fn(async () => ({ data: { agents: [{ id: 1, child_conv: 40, name: 'a', status }], fuse: null } })),
      post: vi.fn(async () => ({ data: {} })),
    }
    renderHook(() => useHelpers({ API: 'http://x', conversationId: 12, http }))
    await act(async () => { await Promise.resolve() })
    expect(http.get).toHaveBeenCalledWith('http://x/subagents/list?conversation_id=12', undefined)
    const first = http.get.mock.calls.length
    await act(async () => { vi.advanceTimersByTime(2000); await Promise.resolve() })
    expect(http.get.mock.calls.length).toBe(first + 1)
    status = 'done'
    await act(async () => { vi.advanceTimersByTime(2000); await Promise.resolve() })
    const settled = http.get.mock.calls.length
    await act(async () => { vi.advanceTimersByTime(10000); await Promise.resolve() })
    expect(http.get.mock.calls.length).toBe(settled)
  })

  it('a chat without helpers is read once and never polled', async () => {
    vi.useRealTimers()
    vi.useFakeTimers()
    const http = { get: vi.fn(async () => ({ data: { agents: [], fuse: null } })), post: vi.fn() }
    renderHook(() => useHelpers({ API: 'http://x', conversationId: 12, http }))
    await act(async () => { await Promise.resolve() })
    await act(async () => { vi.advanceTimersByTime(20000); await Promise.resolve() })
    expect(http.get).toHaveBeenCalledTimes(1)
  })

  it('Stop sends the helper and its parent chat', async () => {
    const http = { get: vi.fn(async () => ({ data: { agents: [] } })), post: vi.fn(async () => ({ data: {} })) }
    const { result } = renderHook(() => useHelpers({ API: 'http://x', conversationId: 12, http, token: 'tok' }))
    await act(async () => { await result.current.stop('3') })
    // Audit F2: the backend's helper id is a number.
    expect(http.post).toHaveBeenCalledWith('http://x/subagents/stop', { conversation_id: 12, agent_id: 3 }, { headers: { 'X-Session-Token': 'tok' } })
  })

  it('a list read that left before Stop and lands after it does not bring the helper back (audit F1)', async () => {
    let stopped = false
    let hold: ((v: any) => void) | null = null
    const row = (status: string) => ({ data: { agents: [{ id: 3, child_conv: 4, name: 'tester', status }] } })
    const http = {
      get: vi.fn(() => hold === null && !stopped && http.get.mock.calls.length === 2
        ? new Promise(res => { hold = res })
        : Promise.resolve(row(stopped ? 'stopped' : 'running'))),
      post: vi.fn(async () => { stopped = true; return { data: {} } }),
    }
    const { result } = renderHook(() => useHelpers({ API: 'http://x', conversationId: 1, http, pollMs: 60000 }))
    await act(async () => { await Promise.resolve() })
    expect(result.current.helpers[0].status).toBe('running')
    let older!: Promise<void>
    act(() => { older = result.current.refresh() })
    expect(hold).not.toBeNull()
    await act(async () => { await result.current.stop('3') })
    expect(result.current.helpers[0].status).toBe('stopped')
    await act(async () => { hold!(row('running')); await older })
    expect(result.current.helpers[0].status).toBe('stopped')
  })

  it('no timer when nothing runs and nothing is held, even with the fuse tripped (audit F4)', async () => {
    vi.useRealTimers()
    vi.useFakeTimers()
    let fuse = { tripped: false, held: 1, paused: true }
    const http = { get: vi.fn(async () => ({ data: { agents: [{ id: 3, child_conv: 4, name: 'a', status: 'done' }], fuse } })), post: vi.fn() }
    const { result } = renderHook(() => useHelpers({ API: 'http://x', conversationId: 12, http }))
    await act(async () => { await Promise.resolve() })
    const held = http.get.mock.calls.length
    await act(async () => { vi.advanceTimersByTime(2000); await Promise.resolve() })
    expect(http.get.mock.calls.length).toBe(held + 1)
    fuse = { tripped: true, held: 0, paused: false }
    await act(async () => { await result.current.refresh(); await Promise.resolve() })
    // the poll ending makes one last read to settle the state, then nothing
    const settled = http.get.mock.calls.length
    await act(async () => { vi.advanceTimersByTime(20000); await Promise.resolve() })
    expect(http.get.mock.calls.length).toBe(settled)
    expect(result.current.fuse).toMatchObject({ tripped: true, held: 0 })
  })

  it('the poll ending reads once more to settle (audit F1)', async () => {
    vi.useRealTimers()
    vi.useFakeTimers()
    let status = 'running'
    const http = { get: vi.fn(async () => ({ data: { agents: [{ id: 1, child_conv: 4, name: 'a', status }] } })), post: vi.fn() }
    const { result } = renderHook(() => useHelpers({ API: 'http://x', conversationId: 12, http }))
    await act(async () => { await Promise.resolve() })
    const mounted = http.get.mock.calls.length
    status = 'done'
    // the tick reads "done"; the poll ends and reads once more to settle; then nothing
    await act(async () => { vi.advanceTimersByTime(2000); await Promise.resolve(); await Promise.resolve() })
    expect(result.current.helpers[0].status).toBe('done')
    expect(http.get.mock.calls.length).toBe(mounted + 2)
    await act(async () => { vi.advanceTimersByTime(20000); await Promise.resolve() })
    expect(http.get.mock.calls.length).toBe(mounted + 2)
  })
})

describe('helper memory and resource waits', () => {
  it('shows measured memory only and warns at 85%', () => {
    const rows = parseHelperList({ agents: [
      helper({ name: 'Ada', context: { percent: 85, used: 8500, window: 10000 } }),
      helper({ name: 'Ece', context: null }),
      helper({ name: 'Can' }),
    ] }).helpers
    strip(rows)
    const gauge = screen.getByTestId('helper-context')
    expect(gauge.textContent).toBe('Memory85%')
    expect(gauge.querySelector('[data-should-compact]')).not.toBeNull()
    expect(screen.getByTestId('helper-chip-Ece').querySelector('[data-testid="helper-context"]')).toBeNull()
    expect(screen.getByTestId('helper-chip-Can').querySelector('[data-testid="helper-context"]')).toBeNull()
  })

  it.each([
    ['play', 'Unity queue #2 · Ada is using it · 40 s', 'Unity sırası 2. · Ada kullanıyor · 40 sn'],
    ['scene_visit', 'Waiting to visit the scene · queue #2 · Ada is using it · 40 s', 'Sahne ziyareti bekliyor · sıra 2. · Ada kullanıyor · 40 sn'],
    ['memory', 'Waiting for memory to free up', 'Bellek boşalmasını bekliyor'],
  ] as const)('names a %s wait in both languages without an idle warning', (kind, en, tr) => {
    const h = helper({ name: 'Bekleyen', progress: { phase: 'running_tool', idle_s: 180,
      wait: { for: kind, position: 2, holder: 'Ada', held_s: 40, remaining_s: 300 } } })
    const view = strip([h])
    expect(screen.getByTestId('helper-doing').textContent).toBe(en)
    expect(screen.getByTestId('helper-doing').dataset.tone).toBeUndefined()
    view.unmount()
    aktifDilAyarla('tr')
    strip([h])
    expect(screen.getByTestId('helper-doing').textContent).toBe(tr)
  })
})

it('counts a long hold of the editor in minutes', () => {
  const words = (key: string, v?: Record<string, unknown>) => `${key}${v ? JSON.stringify(v) : ''}`
  expect(helperWaitText({ for: 'play', position: 1, holder: 'Ada', held_s: 245 }, words as never)).toContain('time.m{"m":4}')
  expect(helperWaitText({ for: 'play', position: 1, holder: 'Ada', held_s: 59 }, words as never)).toContain('helper.wait.seconds{"n":59}')
})
