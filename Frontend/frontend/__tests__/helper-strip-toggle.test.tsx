/**
 * Helper strip open/closed pill toggle and clear-list behaviour: closed by default to a small
 * top-right pill, opens on click, hides dismissed helpers, disables Clear when all visible run,
 * and shows an attention dot/label when a visible helper asks or errors.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, fireEvent, renderHook, act } from '@testing-library/react'

import { HelperStrip, STRIP_OPEN_KEY } from '../renderer/components/home/HelperStrip'
import { parseHelperList, useHelpers, type Helper } from '../renderer/hooks/home/useHelpers'
import { aktifDilAyarla } from '../renderer/lib/i18n'

const NOW = 1_764_090_000_000

const helper = (over: Partial<Helper> & { name: string }): Helper => ({
  agent_id: over.name, chat_id: 40, model_name: 'gpt-6.2-sol', provider_type: 'subscription', effort: 'medium',
  status: 'running', last_result: null, progress: null,
  ...over,
})

const strip = (helpers: Helper[], extra: Partial<React.ComponentProps<typeof HelperStrip>> = {}) => {
  const onClear = vi.fn()
  const view = render(
    <HelperStrip helpers={helpers} fetchedAt={NOW} onOpen={() => {}} onStop={() => {}}
      onStopAll={() => {}} onClear={onClear} {...extra} />,
  )
  return { ...view, onClear }
}

beforeEach(() => { localStorage.clear(); aktifDilAyarla('en'); vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
afterEach(() => { cleanup(); vi.useRealTimers(); localStorage.clear(); aktifDilAyarla('tr') })

describe('helper strip pill toggle & dismiss', () => {
  it('is closed by default: renders the small pill and no chips', () => {
    strip([
      helper({ name: 'a' }),
      helper({ name: 'b' }),
      helper({ name: 'c', status: 'done' }),
      helper({ name: 'hidden', status: 'done', dismissed: true }),
    ])
    const pill = screen.getByTestId('helper-strip')
    expect(pill.tagName).toBe('BUTTON')
    expect(pill.className).toContain('crew-pill')
    expect(pill.textContent).toBe('3 helpers')
    expect(pill.getAttribute('aria-expanded')).toBe('false')
    expect(pill.getAttribute('data-attn')).toBeNull()
    expect(screen.queryByTestId('helper-chip-a')).toBeNull()
    expect(screen.queryByTestId('helper-summary')).toBeNull()
  })

  it('ignores the old gm.helperStrip.collapsed key and defaults closed', () => {
    localStorage.setItem('gm.helperStrip.collapsed', '0')
    strip([helper({ name: 'a' })])
    expect(screen.getByTestId('helper-strip').className).toContain('crew-pill')
    expect(screen.queryByTestId('helper-chip-a')).toBeNull()
  })

  it('shows visible count on the pill when none are running', () => {
    strip([
      helper({ name: 'a', status: 'done' }),
      helper({ name: 'b', status: 'stopped' }),
      helper({ name: 'c', status: 'done', dismissed: true }),
    ])
    expect(screen.getByTestId('helper-strip').textContent).toBe('2 helpers')
  })

  it('click opens the strip and Close returns to the pill', () => {
    strip([helper({ name: 'a' }), helper({ name: 'b', status: 'done' })])
    fireEvent.click(screen.getByTestId('helper-strip'))
    expect(localStorage.getItem(STRIP_OPEN_KEY)).toBe('1')
    expect(screen.getByTestId('helper-strip').className).toContain('crew')
    expect(screen.getByTestId('helper-chip-a')).toBeTruthy()
    expect(screen.getByTestId('helper-chip-b')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(localStorage.getItem(STRIP_OPEN_KEY)).toBe('0')
    expect(screen.getByTestId('helper-strip').className).toContain('crew-pill')
    expect(screen.queryByTestId('helper-chip-a')).toBeNull()
  })

  it('does not count dismissed helpers and renders nothing when all are dismissed', () => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    const { container, rerender } = strip([
      helper({ name: 'vis', status: 'done' }),
      helper({ name: 'hid-1', status: 'done', dismissed: true }),
      helper({ name: 'hid-2', status: 'stopped', dismissed: true }),
    ])
    expect(screen.getByTestId('helper-chip-vis')).toBeTruthy()
    expect(screen.queryByTestId('helper-chip-hid-1')).toBeNull()
    expect(screen.queryByTestId('helper-chip-hid-2')).toBeNull()

    rerender(
      <HelperStrip
        helpers={[helper({ name: 'hid-1', status: 'done', dismissed: true })]}
        fetchedAt={NOW} onOpen={() => {}} onStop={() => {}} onStopAll={() => {}} onClear={() => {}}
      />,
    )
    expect(container.innerHTML).toBe('')
  })

  it('shows attention dot, data-attn="1" and label when a visible helper asks or errors', () => {
    const { rerender } = strip([
      helper({ name: 'asker', chat_id: 41 }),
      helper({ name: 'quiet', status: 'done', dismissed: true }),
    ], { asking: new Set([41]) })
    const pill = screen.getByTestId('helper-strip')
    expect(pill.getAttribute('data-attn')).toBe('1')
    expect(pill.querySelector('.crew-pill-dot')).toBeTruthy()
    expect(pill.getAttribute('aria-label')).toContain('needs attention')

    // A dismissed error helper must not trigger attention on the pill.
    rerender(
      <HelperStrip
        helpers={[
          helper({ name: 'ok', status: 'running' }),
          helper({ name: 'old-err', status: 'error', dismissed: true }),
        ]}
        fetchedAt={NOW} onOpen={() => {}} onStop={() => {}} onStopAll={() => {}} onClear={() => {}}
      />,
    )
    const quietPill = screen.getByTestId('helper-strip')
    expect(quietPill.getAttribute('data-attn')).toBeNull()
    expect(quietPill.querySelector('.crew-pill-dot')).toBeNull()
  })

  it('Clear list calls onClear and is disabled when all visible helpers are running', () => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    const { onClear, rerender } = strip([helper({ name: 'r1' }), helper({ name: 'r2' })])
    const clearBtn = screen.getByRole('button', { name: 'Clear list' }) as HTMLButtonElement
    expect(clearBtn.disabled).toBe(true)
    fireEvent.click(clearBtn)
    expect(onClear).not.toHaveBeenCalled()

    rerender(
      <HelperStrip
        helpers={[helper({ name: 'r1' }), helper({ name: 'd1', status: 'done' })]}
        fetchedAt={NOW} onOpen={() => {}} onStop={() => {}} onStopAll={() => {}} onClear={onClear}
      />,
    )
    const enabled = screen.getByRole('button', { name: 'Clear list' }) as HTMLButtonElement
    expect(enabled.disabled).toBe(false)
    fireEvent.click(enabled)
    expect(onClear).toHaveBeenCalledTimes(1)
  })
})

describe('useHelpers dismissFinished & dismissed flag', () => {
  it('shows a dismissed helper again during the same parent turn', async () => {
    vi.useRealTimers()
    vi.useFakeTimers()
    const pollMs = 40
    let row = { id: 1, child_conv: 10, name: 'Resumed', status: 'done', dismissed: true }
    const http = {
      get: vi.fn(async () => ({ data: { agents: [row] } })),
      post: vi.fn(),
    }
    const advancePoll = () => act(async () => { await vi.advanceTimersByTimeAsync(pollMs) })

    function Parent({ loading }: { loading: boolean }) {
      const state = useHelpers({ API: 'http://x', conversationId: 12, http, nudge: `12:${loading}:3`, pollMs })
      return <HelperStrip {...state} onOpen={() => {}} onStop={() => {}} onStopAll={() => {}} onClear={() => {}} />
    }

    const { rerender } = render(<Parent loading={false} />)
    await act(async () => {})
    expect(http.get).toHaveBeenCalled()
    expect(screen.queryByTestId('helper-strip')).toBeNull()
    const beforeTurn = http.get.mock.calls.length
    await advancePoll()
    expect(http.get).toHaveBeenCalledTimes(beforeTurn)

    await act(async () => { rerender(<Parent loading />) })
    expect(screen.queryByTestId('helper-strip')).toBeNull()
    row = { ...row, status: 'running', dismissed: false }
    await advancePoll()
    expect(screen.getByTestId('helper-strip').textContent).toBe('1 working')
    row = { ...row, status: 'done' }
    await advancePoll()
    expect(screen.getByTestId('helper-strip').textContent).toBe('1 helper')
  })

  it('defaults missing dismissed to false and preserves true', () => {
    const { helpers } = parseHelperList({
      agents: [
        { id: 1, child_conv: 10, name: 'a', status: 'done' },
        { id: 2, child_conv: 11, name: 'b', status: 'done', dismissed: true },
      ],
    })
    expect(helpers.map(h => h.dismissed)).toEqual([false, true])
  })

  it('dismissFinished posts /subagents/dismiss and refreshes', async () => {
    let dismissed = false
    const http = {
      get: vi.fn(async () => ({
        data: { agents: [{ id: 1, child_conv: 10, name: 'a', status: 'done', dismissed }] },
      })),
      post: vi.fn(async () => { dismissed = true; return { data: { dismissed: 1 } } }),
    }
    const { result } = renderHook(() => useHelpers({ API: 'http://x', conversationId: 12, http, token: 'tok' }))
    await act(async () => { await Promise.resolve() })
    expect(result.current.helpers[0].dismissed).toBe(false)

    await act(async () => { await result.current.dismissFinished() })
    expect(http.post).toHaveBeenCalledWith(
      'http://x/subagents/dismiss',
      { conversation_id: 12 },
      { headers: { 'X-Session-Token': 'tok' } },
    )
    expect(result.current.helpers[0].dismissed).toBe(true)
  })
})
