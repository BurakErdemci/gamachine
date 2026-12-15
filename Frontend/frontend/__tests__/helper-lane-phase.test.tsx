/**
 * The helper strip reads the backend lane's phases (a helper whose worker lane is opening or failed to
 * open) and does not blank the line for a phase it does not know.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup } from '@testing-library/react'

import { HelperStrip, STRIP_OPEN_KEY, doingLine } from '../renderer/components/home/HelperStrip'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'

const base: Helper = {
  agent_id: 'unity-1', chat_id: 9, name: 'UNITY-1', model_name: 'gpt-6.2-sol', provider_type: 'subscription',
  effort: 'medium', status: 'running', last_result: null, progress: null,
}
const withProgress = (progress: any): Helper => ({ ...base, progress })
const line = (h: Helper) => doingLine(h, cevir as any)

afterEach(() => { cleanup(); localStorage.clear(); aktifDilAyarla('tr') })
beforeEach(() => aktifDilAyarla('tr'))

describe('doingLine and the lane phases', () => {
  it('lane_starting names the lane and the minutes, in both languages', () => {
    const h = withProgress({ phase: 'lane_starting', lane: { name: 'Unity', state: 'starting', elapsed_s: 240 } })
    expect(line(h)).toEqual({ text: 'Şerit açılıyor (Unity), 4 dk' })
    aktifDilAyarla('en')
    expect(line(h)).toEqual({ text: 'Lane starting (Unity), 4 min' })
  })

  it('lane_starting without a lane name still reads', () => {
    expect(line(withProgress({ phase: 'lane_starting', lane: { elapsed_s: 30 } }))?.text).toBe('Şerit açılıyor, 1 dk')
  })

  it('lane_starting shows ahead of the idle warning', () => {
    const h = withProgress({ phase: 'lane_starting', idle_s: 400, lane: { name: 'Unity', elapsed_s: 120 } })
    expect(line(h)?.text).toBe('Şerit açılıyor (Unity), 2 dk')
  })

  it('lane_failed says why, tone bad', () => {
    const h = withProgress({ phase: 'lane_failed', lane: { name: 'Unity', state: 'failed', reason: 'Unity is not open' } })
    expect(line(h)).toEqual({ text: 'Şerit açılamadı: Unity is not open', tone: 'bad' })
    aktifDilAyarla('en')
    expect(line(h)).toEqual({ text: 'Lane failed: Unity is not open', tone: 'bad' })
  })

  it('lane_failed without a reason still says it failed', () => {
    expect(line(withProgress({ phase: 'lane_failed', lane: {} }))).toEqual({ text: 'Şerit açılamadı', tone: 'bad' })
  })

  it('an unknown phase falls back to the generic running line, not to nothing', () => {
    expect(line(withProgress({ phase: 'compiling_something_new' }))).toEqual({ text: 'Çalışıyor' })
    aktifDilAyarla('en')
    expect(line(withProgress({ phase: 'compiling_something_new' }))).toEqual({ text: 'Working' })
  })

  it('a known phase and an unreported list change nothing else', () => {
    expect(line(withProgress({ phase: 'thinking', step: { seconds: 3 }, unreported: ['manage_scene'] }))?.text).toBe('düşünüyor · 3.0 s')
    expect(line(withProgress({ phase: 'waiting_approval' }))?.tone).toBe('asks')
    expect(line(withProgress({ phase: 'writing' }))?.text).toBe('yazıyor')
  })
})

describe('the strip draws the lane phases', () => {
  const draw = (h: Helper) => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    return render(<HelperStrip helpers={[h]} fetchedAt={Date.now()}
      onOpen={vi.fn()} onStop={vi.fn()} onStopAll={vi.fn()} onClear={vi.fn()} />)
  }

  it('a starting lane shows on the chip', () => {
    aktifDilAyarla('en')
    draw(withProgress({ phase: 'lane_starting', lane: { name: 'Unity', elapsed_s: 240 } }))
    expect(screen.getByTestId('helper-doing').textContent).toBe('Lane starting (Unity), 4 min')
  })

  it('a failed lane shows in the bad tone', () => {
    aktifDilAyarla('en')
    draw(withProgress({ phase: 'lane_failed', lane: { reason: 'no editor' } }))
    const el = screen.getByTestId('helper-doing')
    expect(el.textContent).toBe('Lane failed: no editor')
    expect(el.getAttribute('data-tone')).toBe('bad')
  })
})
