/**
 * The helpers strip opens from its pill and closes back to it; the choice is one global
 * localStorage key, read on mount, and the closed pill never pushes the thread down.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import React from 'react'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'

import { HelperStrip, STRIP_OPEN_KEY } from '../renderer/components/home/HelperStrip'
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
  render(<HelperStrip helpers={helpers} fetchedAt={NOW} onOpen={() => {}} onStop={() => {}} onStopAll={() => {}} onClear={() => {}} {...extra} />)

const two = () => [helper({ name: 'level-designer' }), helper({ name: 'art', status: 'done', progress: null })]
const closeStrip = () => fireEvent.click(screen.getByRole('button', { name: 'Close' }))
const openStrip = () => fireEvent.click(screen.getByTestId('helper-strip'))

beforeEach(() => { localStorage.clear(); aktifDilAyarla('en'); vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); localStorage.clear(); aktifDilAyarla('tr') })

describe('helper strip collapse', () => {
  it('is closed by default as a pill; clicking opens the strip', () => {
    strip(two())
    const pill = screen.getByTestId('helper-strip')
    expect(pill.className).toContain('crew-pill')
    expect(pill.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByTestId('helper-chip-level-designer')).toBeNull()
    openStrip()
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Close' }).getAttribute('aria-expanded')).toBe('true')
  })

  it('closing hides the chips, the list and the stop-all footer and returns to the pill', () => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    strip(two())
    fireEvent.click(screen.getByRole('button', { name: 'All' }))
    expect(screen.getByTestId('helper-list')).toBeTruthy()
    closeStrip()
    expect(screen.queryByTestId('helper-chip-level-designer')).toBeNull()
    expect(screen.queryByTestId('helper-chip-art')).toBeNull()
    expect(screen.queryByTestId('helper-list')).toBeNull()
    expect(screen.queryByRole('button', { name: /Stop all/i })).toBeNull()
    expect(screen.queryByRole('button', { name: 'All' })).toBeNull()
    const pill = screen.getByTestId('helper-strip')
    expect(pill.className).toContain('crew-pill')
    expect(pill.textContent).toBe('2 helpers')
    expect(pill.getAttribute('aria-expanded')).toBe('false')
  })

  it('reopening restores the chips without bringing back the full list', () => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    strip(two())
    fireEvent.click(screen.getByRole('button', { name: 'All' }))
    expect(screen.getByTestId('helper-list')).toBeTruthy()
    closeStrip()
    openStrip()
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
    expect(screen.getByTestId('helper-chip-art')).toBeTruthy()
    expect(screen.queryByTestId('helper-list')).toBeNull()
  })

  it('remembers the choice across a remount, in one global key', () => {
    const first = strip(two())
    openStrip()
    expect(localStorage.getItem(STRIP_OPEN_KEY)).toBe('1')
    first.unmount()
    const second = strip([helper({ name: 'other-chat', chat_id: 99 })])
    expect(screen.getByTestId('helper-chip-other-chat')).toBeTruthy()
    closeStrip()
    expect(localStorage.getItem(STRIP_OPEN_KEY)).toBe('0')
    second.unmount()
    strip(two())
    expect(screen.getByTestId('helper-strip').className).toContain('crew-pill')
    expect(screen.queryByTestId('helper-chip-level-designer')).toBeNull()
  })

  it('a many-helper strip closes too, from the summary row', () => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    strip(Array.from({ length: 6 }, (_, i) => helper({ name: `h${i}` })))
    expect(screen.getByTestId('helper-summary').textContent).toBe('6 helpers·6 working')
    closeStrip()
    expect(screen.getByTestId('helper-strip').className).toContain('crew-pill')
    expect(screen.getByTestId('helper-strip').textContent).toBe('6 working')
    expect(screen.queryByRole('button', { name: 'Show all' })).toBeNull()
  })

  it.each([1, 5])('keeps focus on the disclosure when toggling a %i-helper strip', count => {
    strip(Array.from({ length: count }, (_, i) => helper({ name: `h${i}` })))
    const pill = screen.getByTestId('helper-strip')
    pill.focus()
    openStrip()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close' }))

    closeStrip()
    expect(document.activeElement).toBe(screen.getByTestId('helper-strip'))
  })

  it.each([['en', '2 waiting for you'], ['tr', '2 yardımcı sizi bekliyor']] as const)
    ('counts helpers waiting in the collapsed pill in %s', (lang, label) => {
      aktifDilAyarla(lang)
      const waiting = helper({ name: 'builder', chat_id: 42 })
      const fromProgress = helper({ name: 'reviewer', chat_id: 43 })
      fromProgress.progress = { ...fromProgress.progress!, phase: 'waiting_approval' }
      strip([waiting, fromProgress, helper({ name: 'reader', chat_id: 44 })], { asking: new Set([42]) })
      const pill = screen.getByTestId('helper-strip')
      expect(pill.textContent).toBe(label)
      expect(pill.getAttribute('data-attn')).toBe('1')
    })

  it('renders and still toggles when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('denied') })
    strip(two())
    expect(screen.getByTestId('helper-strip').className).toContain('crew-pill')
    openStrip()
    expect(screen.getByTestId('helper-chip-level-designer')).toBeTruthy()
    closeStrip()
    expect(screen.getByTestId('helper-strip').className).toContain('crew-pill')
  })

  it('renders the expanded summary without a boolean mode selector', () => {
    const source = readFileSync(join(__dirname, '../renderer/components/home/HelperStrip.tsx'), 'utf8')
    expect(/\bsummary\s*\(\s*(?:true|false)\s*\)/.test(source)).toBe(false)
  })
})
