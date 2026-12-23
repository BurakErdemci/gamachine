import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { CREW_ROWS, CrewStore, crewChoice, crewLine, crewRows, crewShape, saveCrewChoice, withCrew } from '../renderer/lib/crewTree'
import { useCrewTree } from '../renderer/hooks/home/useCrewTree'
import type { Helper } from '../renderer/hooks/home/useHelpers'

const h = (id: number, over: Partial<Helper> = {}): Helper => ({ agent_id: String(id), chat_id: 1000 + id, parent_conv: 1, name: `h${id}`, model_name: 'gpt-6-luna', provider_type: 'subscription', status: 'running', progress: { phase: 'thinking', idle_s: 0 }, ...over })
afterEach(() => { localStorage.clear(); vi.useRealTimers() })

describe('the store', () => {
  it('a read without news changes nothing and calls nobody; news change only their own row', () => {
    const s = new CrewStore(); const heard = vi.fn(); s.subscribe(heard)
    s.put(1, [h(1), h(2)])
    const first = s.get(1)
    s.put(1, [h(1, { progress: { phase: 'thinking', idle_s: 2, elapsed_s: 40 } }), h(2)])
    expect(s.get(1)).toBe(first)
    expect(heard).toHaveBeenCalledTimes(1)
    s.put(1, [h(1), h(2, { progress: { phase: 'running_tool', step: { tool: 'Bash', target: 'npm test' } } })])
    expect(s.get(1)[0]).toBe(first[0])
    expect(s.get(1)[1]).not.toBe(first[1])
    expect(heard).toHaveBeenCalledTimes(2)
  })
  it('the read of all chats leaves the chat on screen to its own read, and empties chats that are gone', () => {
    const s = new CrewStore()
    s.own(1); s.put(1, [h(1)]); s.put(2, [h(5, { parent_conv: 2 })])
    s.putAll([h(1, { status: 'done' }), h(7, { parent_conv: 3 })])
    expect(s.get(1)[0].status).toBe('running')
    expect(s.get(2)).toHaveLength(0)
    expect(s.get(3)).toHaveLength(1)
  })
  it('leaves out the ones the user cleared away, and keeps one set of working chats while it holds', () => {
    const s = new CrewStore()
    s.put(1, [h(1, { status: 'done', dismissed: true }), h(2)])
    expect(s.get(1).map(x => x.agent_id)).toEqual(['2'])
    const at = s.working(); s.put(1, [h(2), h(3)])
    expect(s.working()).toBe(at)
    s.put(1, [h(2, { status: 'done' }), h(3, { status: 'error' })])
    expect([...s.working()]).toEqual([])
  })
})

describe('a chat whose helpers still work', () => {
  it('stays running after its own turn, also over "finished, unread", and never hides a waiting card', () => {
    const own = { 2: 'unread', 3: 'awaiting' } as const
    expect(withCrew(own, new Set([1, 2, 3]))).toEqual({ 1: 'running', 2: 'running', 3: 'awaiting' })
    expect(withCrew(own, new Set())).toBe(own)
  })
})

describe('open or folded', () => {
  const base = { count: 3, choice: null, auto: false, here: false, working: false, touched: false } as const
  it('opens by itself, folds to a line on screen and to nothing under an old chat; the choice wins', () => {
    expect(crewShape({ ...base, auto: true })).toBe('open')
    expect(crewShape({ ...base, here: true })).toBe('line')
    expect(crewShape({ ...base, working: true })).toBe('line')
    expect(crewShape(base)).toBe('none')
    expect(crewShape({ ...base, choice: 'open' })).toBe('open')
    expect(crewShape({ ...base, auto: true, here: true, choice: 'shut' })).toBe('line')
    expect(crewShape({ ...base, count: 0, choice: 'open' })).toBe('none')
  })
  it('remembers the choice of each chat, forgets it with null and does not grow without end', () => {
    saveCrewChoice(1, 'shut'); saveCrewChoice(2, 'open')
    expect([crewChoice(1), crewChoice(2), crewChoice(3)]).toEqual(['shut', 'open', null])
    saveCrewChoice(1, null)
    expect(crewChoice(1)).toBeNull()
    for (let i = 10; i < 400; i++) saveCrewChoice(i, 'open')
    expect(JSON.parse(localStorage.getItem('gm.crewTree')!)).toHaveLength(200)
    localStorage.setItem('gm.crewTree', '{broken'); expect(crewChoice(399)).toBeNull()
  })
  it('the folded line names who waits before it counts who works', () => {
    const done = h(3, { status: 'done' })
    expect(crewLine([h(1), h(2), done], false, new Set([1002]))).toEqual({ key: 'asksOne', n: 1, name: 'h2' })
    expect(crewLine([h(1), h(2), done], false)).toEqual({ key: 'works', n: 2 })
    expect(crewLine([done, h(4, { status: 'error' })], false)).toEqual({ key: 'failed', n: 2, f: 1 })
    expect(crewLine([done], false)).toEqual({ key: 'doneOne', n: 1 })
    expect(crewLine([h(1), done], true)).toEqual({ key: 'count', n: 2 })
  })
  it('a very large crew keeps everybody who works, in the same order', () => {
    const crew = Array.from({ length: 14 }, (_, i) => h(i + 1, { status: i >= 11 ? 'running' : 'done' }))
    const { rows, more } = crewRows(crew, false, x => x.status === 'running')
    expect(rows).toHaveLength(CREW_ROWS); expect(more).toBe(6)
    expect(rows.map(r => r.agent_id)).toEqual(['1', '2', '3', '4', '5', '12', '13', '14'])
    expect(crewRows(crew.slice(0, 9), false, () => false).more).toBe(0)
  })
})

describe('reading all chats', () => {
  const flush = () => act(async () => { for (let i = 0; i < 6; i++) await Promise.resolve() })
  const row = (id: number, parent: number, status = 'running') => ({ id, parent_conv: parent, child_conv: 1000 + id, name: `h${id}`, status })
  it('has a timer only while another chat works', async () => {
    vi.useFakeTimers()
    let agents = [row(1, 1)]
    const http = { get: vi.fn(async () => ({ data: { agents } })) }
    const { result } = renderHook(() => useCrewTree({ API: 'x', token: 't', chat: 1, status: {}, chats: 2, http }))
    await flush()
    expect(http.get).toHaveBeenCalledTimes(1)
    await act(async () => { vi.advanceTimersByTime(20_000) }); expect(http.get).toHaveBeenCalledTimes(1)
    act(() => result.current.store.put(2, [h(9, { parent_conv: 2 })]))
    agents = [row(1, 1), row(9, 2, 'done')]
    await act(async () => { vi.advanceTimersByTime(2500) }); await flush()
    expect(http.get).toHaveBeenCalledTimes(2)
    expect(result.current.working.has(2)).toBe(false)
    await act(async () => { vi.advanceTimersByTime(20_000) }); expect(http.get).toHaveBeenCalledTimes(2)
  })
  it('stops asking a backend that does not know the read', async () => {
    vi.useFakeTimers()
    const http = { get: vi.fn(async () => { throw { response: { status: 404 } } }) }
    const { rerender } = renderHook(({ chats }) => useCrewTree({ API: 'x', token: 't', chat: 1, status: { 2: 'running' }, chats, http }), { initialProps: { chats: 1 } })
    await flush(); rerender({ chats: 2 }); await act(async () => { vi.advanceTimersByTime(20_000) })
    expect(http.get).toHaveBeenCalledTimes(1)
  })
})
