import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import React from 'react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { render, screen, cleanup, fireEvent, renderHook } from '@testing-library/react'

import { QueuedMessages, ordinal } from '../renderer/components/home/QueuedMessages'
import { useTurnQueue, parseServerQueue, type QueuedView } from '../renderer/hooks/home/useTurnQueue'
import { aktifDilAyarla } from '../renderer/lib/i18n'
import axios from 'axios'

vi.mock('axios', () => ({ default: { get: vi.fn(), delete: vi.fn() } }))
const row = (id: number, text = 'test'): QueuedView => ({ id, client_id: String(id), text, state: 'waiting' })

beforeEach(() => aktifDilAyarla('en'))
afterEach(() => { cleanup(); vi.useRealTimers(); aktifDilAyarla('tr') })

describe('the queue in the flow', () => {
  it('draws each waiting message as a dimmed bubble with its place in line', () => {
    const items = [row(1, 'Also make the arena floor darker.'), row(2, 'And put a checkpoint before the boss door.')]
    render(<QueuedMessages items={items} onRemove={() => {}} />)
    const bubbles = screen.getAllByTestId('queued-message')
    expect(bubbles.map(b => b.className)).toEqual(['msg msg-user is-queued', 'msg msg-user is-queued'])
    const tags = screen.getAllByTestId('queued-tag').map(t => t.textContent)
    expect(tags[0]).toBe('Queued · 1stRemove from queue')
    expect(tags[1]).toBe('Queued · 2ndRemove from queue')
  })

  it('offers no edit and no "send now": withdraw only', () => {
    render(<QueuedMessages items={[row(1, 'x')]} onRemove={() => {}} />)
    expect(screen.getAllByRole('button').map(b => b.textContent)).toEqual(['Remove from queue'])
  })

  it('keeps handed messages dim without a delivery claim or a remove button', () => {
    render(<QueuedMessages items={[{ ...row(1), state: 'handed' }]} onRemove={vi.fn()} />)
    expect(screen.getByTestId('queued-tag').textContent).toBe('Queued')
    expect(screen.getByTestId('queued-message').className).toContain('is-queued')
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('removes only the selected row even when two messages are identical', () => {
    const remove = vi.fn()
    render(<QueuedMessages items={[row(1), row(2)]} onRemove={remove} />)
    fireEvent.click(screen.getAllByTestId('queued-remove')[1])
    expect(remove.mock.calls).toEqual([[row(2)]])
  })

  it('writes English ordinals and the Turkish "1."', () => {
    expect([1, 2, 3, 4, 11, 12, 13, 21, 22].map(n => ordinal(n, 'en'))).toEqual(['1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '22nd'])
    expect(ordinal(2, 'tr')).toBe('2.')
  })

  it('the composer no longer gets the tray: home passes it no queue', () => {
    const home = readFileSync(resolve(__dirname, '../renderer/pages/home.tsx'), 'utf8')
    expect(home).not.toMatch(/queue=\{\{/)
    expect(home).not.toContain('sendQueuedNow')
    expect(home).toContain('queued: chat.queue')
  })
})

describe('useTurnQueue', () => {
  function mount() {
    const chat = { queue: [] as QueuedView[] }
    const read = () => chat
    const patch = (_: number, change: (r: typeof chat) => typeof chat) => Object.assign(chat, change(chat))
    const toast = vi.fn()
    const { result } = renderHook(() => useTurnQueue('/api', 'tok', read, patch, toast))
    return { chat, toast, ...result.current }
  }
  const get = vi.mocked(axios.get)
  const del = vi.mocked(axios.delete)

  it('merges in-flight requests by client id, respecting server order', async () => {
    const { chat, begin, refresh } = mount()
    begin(1, { ...row(5), state: 'posting' })
    begin(1, { ...row(6), state: 'posting' })
    get.mockResolvedValueOnce({ data: { items: [row(9), row(5)] } })
    await refresh(1)
    expect(chat.queue.map(i => [i.id, i.state])).toEqual([[9, 'waiting'], [5, 'waiting'], [6, 'posting']])
  })

  it('deletes a single row with credentials and fences stale reads', async () => {
    const { chat, refresh, withdraw } = mount()
    chat.queue = [row(1)]
    let land!: (data: any) => void
    get.mockImplementationOnce(() => new Promise(resolve => { land = resolve }))
    const pending = refresh(1)
    del.mockResolvedValueOnce({ data: { item: row(1) } })
    await withdraw(1, row(1))
    expect(del).toHaveBeenCalledWith('/api/conversations/1/queue/1', { headers: { 'X-Session-Token': 'tok' } })
    land({ data: { items: [row(1)] } })
    await pending
    expect(chat.queue).toEqual([])
  })

  it('a 409 leaves the row alone without an error or a second remove', async () => {
    const { chat, toast, withdraw } = mount()
    chat.queue = [row(1)]
    get.mockResolvedValueOnce({ data: { items: [{ ...row(1), state: 'handed' }] } })
    del.mockRejectedValueOnce({ response: { status: 409, data: { code: 'claimed' } } })
    expect(await withdraw(1, row(1))).toEqual([])
    expect(chat.queue[0].state).toBe('handed')
    expect(toast).not.toHaveBeenCalled()
  })

  it('keeps the row and reports an actual delete failure', async () => {
    const { chat, toast, withdraw } = mount()
    chat.queue = [row(1)]
    del.mockRejectedValueOnce(new Error('offline'))
    await withdraw(1, row(1))
    expect(chat.queue).toEqual([row(1)])
    expect(toast).toHaveBeenCalledWith(expect.any(String), 'error')
  })

  it('ignores an older read landing after a newer one', async () => {
    const { chat, refresh } = mount()
    let land!: (data: any) => void
    get.mockImplementationOnce(() => new Promise(resolve => { land = resolve }))
    const pending = refresh(1)
    get.mockResolvedValueOnce({ data: { items: [row(2)] } })
    await refresh(1)
    land({ data: { items: [row(1)] } })
    await pending
    expect(chat.queue.map(i => i.id)).toEqual([2])
  })

  it('accepts the bare list too and drops malformed rows', () => {
    expect(parseServerQueue([{ id: 1, text: 'a' }, { id: 2 }, null]).map(r => r.id)).toEqual([1])
  })
})
