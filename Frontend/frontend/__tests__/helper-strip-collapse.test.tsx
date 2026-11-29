/**
 * The helpers strip folds to one quiet row and opens again; the choice is one global
 * localStorage key, read on mount, and a helper that needs a look stays visible while folded.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'

import { HelperStrip, STRIP_FOLD_KEY } from '../renderer/components/home/HelperStrip'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import { aktifDilAyarla } from '../renderer/lib/i18n'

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

const strip = (helpers: Helper[], extra: Partial<React.ComponentProps<typeof HelperStrip>> = {}) =>
  render(<HelperStrip helpers={helpers} fetchedAt={NOW} onOpen={() => {}} onStop={() => {}} onStopAll={() => {}} {...extra} />)

const two = () => [helper({ name: 'level-designer' }), helper({ name: 'art', status: 'done', progress: null })]
const collapse = () => fireEvent.click(screen.getByRole('button', { name: 'Collapse helpers' }))
const expand = () => fireEvent.click(screen.getByRole('button', { name: 'Expand helpers' }))

beforeEach(() => { localStorage.clear(); aktifDilAyarla('en'); vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); localStorage.clear(); aktifDilAyarla('tr') })

describe('helper strip collapse', () => {
  it('is open by default with a collapse button that says so', () => {
    strip(two())
    const btn = screen.getByRole('button', { name: 'Collapse helpers' })
    expect(btn.getAttribute('aria-expanded')).toBe('true')
    expect(btn.getAttribute('title')).toBe('Collapse helpers')
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
  })

  it('collapsing hides the chips, the list and the stop-all footer and shows one summary row', () => {
    strip(two())
    fireEvent.click(screen.getByRole('button', { name: 'All' }))
    expect(screen.getByTestId('helper-list')).toBeTruthy()
    collapse()
    expect(screen.queryByTestId('helper-chip-level-designer')).toBeNull()
    expect(screen.queryByTestId('helper-chip-art')).toBeNull()
    expect(screen.queryByTestId('helper-list')).toBeNull()
    expect(screen.queryByRole('button', { name: /Stop all/i })).toBeNull()
    expect(screen.queryByRole('button', { name: 'All' })).toBeNull()
    const s = screen.getByTestId('helper-strip')
    expect(s.className).toContain('is-folded')
    expect(s.className).not.toContain('is-expanded')
    expect(s.textContent).toContain('Helpers')
    expect(screen.getByTestId('helper-summary').textContent).toBe('2 helpers·1 working·1 done')
    const btn = screen.getByRole('button', { name: 'Expand helpers' })
    expect(btn.getAttribute('aria-expanded')).toBe('false')
  })

  it('keeps an asking or failed helper visible as a chip while collapsed', () => {
    strip([
      helper({ name: 'level-designer' }),
      helper({ name: 'asker', chat_id: 41 }),
      helper({ name: 'broken', status: 'error', progress: null, last_result: 'Compile failed' }),
    ], { asking: new Set([41]) })
    collapse()
    expect(screen.queryByTestId('helper-chip-level-designer')).toBeNull()
    expect(screen.getByTestId('helper-chip-asker').getAttribute('data-s')).toBe('asks')
    expect(screen.getByTestId('helper-chip-broken').getAttribute('data-s')).toBe('error')
  })

  it('folded chips are one line: name and lamp, no doing line, no stop button; a click still opens the conversation', () => {
    const opened: string[] = []
    strip([helper({ name: 'level-designer' }), helper({ name: 'asker', chat_id: 41 })],
      { asking: new Set([41]), onOpen: h => opened.push(h.agent_id) })
    // Open, the asking chip carries its second line and its stop button.
    expect(screen.getByTestId('helper-chip-asker').querySelector('[data-testid="helper-doing"]')).not.toBeNull()
    collapse()
    const chip = screen.getByTestId('helper-chip-asker')
    expect(chip.className).toContain('is-compact')
    expect(chip.querySelector('[data-testid="helper-doing"]')).toBeNull()
    expect(chip.querySelector('.crew-x')).toBeNull()
    expect(chip.querySelector('.nm')!.textContent).toBe('asker')
    expect(chip.querySelector('[data-testid="helper-status"]')!.textContent).toBe('Needs you')
    fireEvent.click(chip.querySelector('.crew-chip-top')!)
    expect(opened).toEqual(['asker'])
  })

  it('the folded summary leaves out the counts its chips already show and keeps total, working, done, paused', () => {
    strip([
      helper({ name: 'level-designer' }),
      helper({ name: 'art', status: 'done', progress: null }),
      helper({ name: 'asker', chat_id: 41 }),
      helper({ name: 'broken', status: 'error', progress: null, last_result: 'Compile failed' }),
    ], { asking: new Set([41]), fuse: { tripped: true, held: 1 } })
    collapse()
    const sum = screen.getByTestId('helper-summary').textContent
    expect(sum).toBe('4 helpers·1 working·1 done·Paused, waiting for you')
    expect(sum).not.toContain('waiting for you·')
    expect(sum).not.toContain('error')
  })

  it('reopening restores the chips', () => {
    strip(two())
    collapse()
    expand()
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
    expect(screen.getByTestId('helper-chip-art')).toBeTruthy()
    expect(screen.getByTestId('helper-strip').className).not.toContain('is-folded')
    // Reopening does not bring the full list back with it.
    expect(screen.queryByTestId('helper-list')).toBeNull()
  })

  it('remembers the choice across a remount, in one global key', () => {
    const first = strip(two())
    collapse()
    expect(localStorage.getItem(STRIP_FOLD_KEY)).toBe('1')
    first.unmount()
    const second = strip([helper({ name: 'other-chat', chat_id: 99 })])
    expect(screen.getByTestId('helper-strip').className).toContain('is-folded')
    expect(screen.queryByTestId('helper-chip-other-chat')).toBeNull()
    expand()
    expect(localStorage.getItem(STRIP_FOLD_KEY)).toBe('0')
    second.unmount()
    strip(two())
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
  })

  it('a many-helper strip folds too, from the summary row', () => {
    strip(Array.from({ length: 6 }, (_, i) => helper({ name: `h${i}` })))
    collapse()
    expect(screen.getByTestId('helper-strip').className).toContain('is-folded')
    expect(screen.getByTestId('helper-summary').textContent).toBe('6 helpers·6 working')
    expect(screen.queryByRole('button', { name: 'Show all' })).toBeNull()
  })

  it('renders and still folds when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('denied') })
    strip(two())
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
    collapse()
    expect(screen.getByTestId('helper-strip').className).toContain('is-folded')
    expand()
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
  })
})
