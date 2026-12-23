import React from 'react'
import axios from 'axios'
import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { HelperPane } from '../renderer/components/home/HelperPane'
import { HelperRoom } from '../renderer/components/home/HelperRoom'
import { useStored } from '../renderer/components/crew/CrewSheet'
import { useHelpers, type Helper } from '../renderer/hooks/home/useHelpers'
import { cevir } from '../renderer/lib/i18n'

const finished: Helper = { agent_id: '8', chat_id: 80, name: 'Derya', status: 'done', last_result: 'Old result' }
const incoming = (id: number, content: string, role = 'assistant') => ({ data: [{ id, role, content }] })
const pane = { API: 'http://test', parentId: 1, onStop: vi.fn() }
const room = { ...pane, parentTitle: 'Main', parentWaits: false, onAskApproval: vi.fn(), onBack: vi.fn(), onWrite: vi.fn() }

afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('reads a finished helper history once on mount', async () => {
  const http = { get: vi.fn(async () => incoming(1, 'Old answer')) }
  render(<HelperPane {...pane} helper={finished} http={http} />)
  await screen.findByText('Old answer')
  expect(http.get).toHaveBeenCalledTimes(1)
})

it('an older running history response cannot erase the final history', async () => {
  let resolve: (value: ReturnType<typeof incoming>) => void = () => {}
  const older = new Promise<ReturnType<typeof incoming>>(done => { resolve = done })
  const http = { get: vi.fn().mockReturnValueOnce(older).mockResolvedValue(incoming(2, 'Final answer')) }
  const view = render(<HelperPane {...pane} helper={{ ...finished, status: 'running' }} http={http} />)
  view.rerender(<HelperPane {...pane} helper={finished} http={http} />)
  await screen.findByText('Final answer')
  await act(async () => resolve(incoming(1, 'Earlier answer')))
  expect(screen.queryByText('Earlier answer')).toBeNull()
  expect(screen.getByText('Final answer')).toBeTruthy()
})

it('refreshes a revised completed helper result in the history and in the crew brief', async () => {
  const http = { get: vi.fn(async () => incoming(1, 'Old brief', 'user')) }
  const view = render(<HelperPane {...pane} helper={finished} http={http} />)
  const stored = renderHook(({ helper }) => useStored(pane.API, helper, http), { initialProps: { helper: finished } })
  await waitFor(() => expect(stored.result.current.brief).toBe('Old brief'))
  await screen.findByText('Old brief')
  http.get.mockResolvedValue(incoming(2, 'Revised brief', 'user'))
  const helper = { ...finished, last_result: 'Revised result' }
  view.rerender(<HelperPane {...pane} helper={helper} http={http} />)
  stored.rerender({ helper })
  await waitFor(() => expect(stored.result.current.brief).toBe('Revised brief'))
  expect(screen.getByText('Revised brief')).toBeTruthy()
})

it('shows stale helper state after three refresh failures and recovers on the next success', async () => {
  const live = { ...finished, status: 'running' as const, progress: { phase: 'writing' as const } }
  const success = { data: { agents: [live] } }
  const http = { get: vi.fn().mockResolvedValue(success), post: vi.fn() }
  vi.spyOn(axios, 'get').mockResolvedValue({ data: [] })
  let refresh = async () => {}
  const Page = () => {
    const state = useHelpers({ API: pane.API, conversationId: 1, http, pollMs: 60_000 })
    refresh = state.refresh
    return state.helpers[0] ? <HelperRoom {...room} helper={state.helpers[0]} /> : null
  }
  render(<Page />)
  await screen.findByText(cevir('crew.says'))
  http.get.mockRejectedValue(new Error('Offline'))
  for (let i = 0; i < 2; i++) await act(async () => refresh())
  expect(screen.getByText(cevir('crew.says'))).toBeTruthy()
  await act(async () => refresh())
  expect(screen.queryByText(cevir('crew.says'))).toBeNull()
  expect(screen.getByTestId('helper-status').textContent).toBe(cevir('helper.st.stale'))
  http.get.mockResolvedValue(success)
  await act(async () => refresh())
  expect(screen.getByText(cevir('crew.says'))).toBeTruthy()
})

it('shows a direct message immediately, guards repeat submits, and clears the waiting label when claimed', async () => {
  const helper = { ...finished, chat_id: 81, status: 'running' as const }
  const accepted = { message_id: 95, status: 'queued' as const }
  let acknowledge: (value: typeof accepted) => void = () => {}
  const onSay = vi.fn(() => new Promise<typeof accepted>(resolve => { acknowledge = resolve }))
  const history = vi.spyOn(axios, 'get').mockResolvedValue({ data: [] })
  const view = render(<HelperRoom {...room} helper={helper} onSay={onSay} />)
  const field = screen.getByRole('textbox') as HTMLTextAreaElement
  const send = screen.getByRole('button', { name: cevir('crewView.send') }) as HTMLButtonElement
  expect(send.disabled).toBe(true)
  expect(screen.getByText(cevir('helper.writeRunning'))).toBeTruthy()
  const words = '/note @Derya\nSecond line'
  fireEvent.change(field, { target: { value: words } })
  fireEvent.keyDown(field, { key: 'Enter', shiftKey: true })
  expect(onSay).not.toHaveBeenCalled()
  fireEvent.keyDown(field, { key: 'Enter' })
  fireEvent.submit(field.closest('form')!)
  expect(onSay).toHaveBeenCalledExactlyOnceWith('8', words)
  expect(send.disabled).toBe(true)
  await act(async () => acknowledge(accepted))
  expect(field.value).toBe('')
  expect(screen.getByText(cevir('helper.you'))).toBeTruthy()
  expect(screen.getByText(cevir('helper.messageWaiting'))).toBeTruthy()
  expect(screen.getByText('/note @Derya Second line').textContent).toBe(words)
  history.mockResolvedValue({ data: [{ id: 95, role: 'user', content: words, helper_user: true, helper_user_pending: false }] })
  view.rerender(<HelperRoom {...room} helper={{ ...helper, status: 'done', last_result: 'New result' }} onSay={onSay} />)
  await waitFor(() => expect(screen.queryByText(cevir('helper.messageWaiting'))).toBeNull())
  expect(screen.getAllByText('/note @Derya Second line')).toHaveLength(1)
  expect(screen.getByText(cevir('helper.writeResume'))).toBeTruthy()
})

it('explains why a compacted helper cannot be written to', () => {
  render(<HelperRoom {...room} API={undefined} helper={{ ...finished, compacted_at: 10 }} onSay={vi.fn()} />)
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.getByText(cevir('helper.writeCleaned'))).toBeTruthy()
  expect(screen.getByTestId('helper-room-write')).toBeTruthy()
})
