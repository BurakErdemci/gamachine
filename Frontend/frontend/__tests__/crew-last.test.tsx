import React from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { CrewScreen, type CrewScreenProps } from '../renderer/components/crew/CrewScreen'
import { HelperRoom } from '../renderer/components/home/HelperRoom'
import { useHelpers, type Helper } from '../renderer/hooks/home/useHelpers'
import { resetCrewLogsForTests } from '../renderer/lib/crewLog'
import { cevir } from '../renderer/lib/i18n'

const helper: Helper = {
  agent_id: '1', chat_id: 41, name: 'Builder', status: 'running',
  progress: { phase: 'thinking', steps_done: 1, last_steps: [{ tool: 'Read', target: 'Assets/Old.cs', ok: true }] },
}
const props: CrewScreenProps = {
  API: 'http://test', chat: 7, first: helper.agent_id, opener: null, helpers: [helper],
  lead: { cast: 'claude', name: 'Claude', model: null, phase: 'wait', text: '', asked: '', steps: [], pictures: [], since: null },
  http: { get: async () => ({ data: [] }) },
  onStop: vi.fn(), onStopAll: vi.fn(), onClear: vi.fn(), onSend: vi.fn(), onTalk: vi.fn(), onClose: vi.fn(),
}

afterEach(() => { cleanup(); resetCrewLogsForTests() })

it('C1 restores Stop after a failed POST and sends another request on retry', async () => {
  const http = {
    get: vi.fn(async () => ({ data: { agents: [helper] } })),
    post: vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ data: {} }),
  }
  function Page() {
    const helpers = useHelpers({ API: props.API, conversationId: props.chat, http })
    return helpers.helpers.length > 0
      ? <CrewScreen {...props} helpers={helpers.helpers} onStop={helpers.stop} />
      : null
  }

  render(<Page />)
  const stop = await screen.findByTestId<HTMLButtonElement>('crew-stop')
  fireEvent.click(stop)
  expect(stop.disabled).toBe(true)
  await waitFor(() => expect(stop.disabled).toBe(false))
  expect(stop.textContent).toBe(cevir('helper.stop'))

  await act(async () => { fireEvent.click(stop) })
  expect(http.post).toHaveBeenCalledTimes(2)
  expect(http.post).toHaveBeenLastCalledWith('http://test/subagents/stop', { conversation_id: 7, agent_id: 1 }, undefined)
  expect(stop.disabled).toBe(true)
})

it('keeps an individual Stop pending if a concurrent Stop all fails', async () => {
  let finishStop!: (ok: boolean) => void
  const onStop = () => new Promise<boolean>(resolve => { finishStop = resolve })
  const onStopAll = vi.fn().mockResolvedValue(false)
  render(<CrewScreen {...props} helpers={[helper, { ...helper, agent_id: '2', chat_id: 42 }]}
    onStop={onStop} onStopAll={onStopAll} />)
  const stop = screen.getByTestId<HTMLButtonElement>('crew-stop')
  fireEvent.click(stop)
  await act(async () => { fireEvent.click(screen.getByText(cevir('crewView.stopAll'))) })
  expect(onStopAll).toHaveBeenCalledOnce()
  expect(stop.disabled).toBe(true)

  await act(async () => { finishStop(false) })
  expect(stop.disabled).toBe(false)
})

it('C3 uses the live log until history arrives, then uses the finished helper’s latest stored turn', async () => {
  let finishRead!: (history: { data: unknown[] }) => void
  const history = new Promise<{ data: unknown[] }>(resolve => { finishRead = resolve })
  const http = { get: vi.fn(() => history) }
  const view = render(<CrewScreen {...props} http={http} />)
  expect(screen.getByTestId('crew-steps').textContent).toContain('Old.cs')

  const done: Helper = { ...helper, status: 'done', progress: null, last_result: 'Second turn done' }
  view.rerender(<CrewScreen {...props} http={http} helpers={[done]} />)
  expect(screen.getByTestId('crew-steps').textContent).toContain('Old.cs')

  finishRead({ data: [
    { role: 'user', content: 'First task' },
    { role: 'assistant', tool_calls: [{ tool: 'Read', args: { file_path: 'Assets/Old.cs' }, success: true }] },
    { role: 'user', content: 'Second task' },
    { role: 'assistant', tool_calls: [{ tool: 'Write', args: { file_path: 'Assets/Second.cs' }, success: true }] },
  ] })
  await waitFor(() => expect(screen.getByTestId('crew-steps').textContent).toContain('Second.cs'))
  expect(screen.getByTestId('crew-steps').textContent).not.toContain('Old.cs')
})

it('uses successfully read empty history for a finished helper', async () => {
  const view = render(<CrewScreen {...props} />)
  expect(screen.getByTestId('crew-steps').textContent).toContain('Old.cs')
  const done: Helper = { ...helper, status: 'done', progress: null, last_result: 'No tool calls' }
  view.rerender(<CrewScreen {...props} helpers={[done]} />)
  await waitFor(() => expect(screen.queryByTestId('crew-steps')).toBeNull())
})

function showRoom(onBack = vi.fn()) {
  return render(<HelperRoom helper={helper} parentId={7} parentTitle="Main" parentWaits={false}
    onAskApproval={vi.fn()} onBack={onBack} onWrite={vi.fn()} onStop={vi.fn()} />)
}

it('R1 leaves the helper room from the page and detaches its listener on unmount', () => {
  const onBack = vi.fn()
  const room = showRoom(onBack)
  fireEvent.keyDown(document.body, { key: 'Escape' })
  expect(onBack).toHaveBeenCalledOnce()
  room.unmount()
  fireEvent.keyDown(document.body, { key: 'Escape' })
  expect(onBack).toHaveBeenCalledOnce()
})

it('lets the dialog, menu, lightbox and editable field handle Escape before leaving the room', () => {
  const onBack = vi.fn()
  const closeMenu = vi.fn()
  function RoomWithMenu() {
    const [open, setOpen] = React.useState(true)
    React.useEffect(() => {
      if (!open) return
      const onKey = (event: KeyboardEvent) => {
        if (event.key !== 'Escape') return
        event.preventDefault()
        closeMenu()
        setOpen(false)
      }
      document.addEventListener('keydown', onKey)
      return () => document.removeEventListener('keydown', onKey)
    }, [open])
    return open ? <div role="menu" /> : null
  }
  const room = showRoom(onBack)
  render(<RoomWithMenu />)

  fireEvent.keyDown(document.body, { key: 'Escape' })
  expect(closeMenu).toHaveBeenCalledOnce()
  expect(onBack).not.toHaveBeenCalled()

  const overlays = render(<>
    <div role="dialog" />
    <div className="chat-img-lightbox" />
  </>)
  fireEvent.keyDown(document.body, { key: 'Escape' })
  overlays.rerender(<div className="chat-img-lightbox" />)
  fireEvent.keyDown(document.body, { key: 'Escape' })
  overlays.rerender(<><div role="dialog" hidden /><input aria-label="other field" /></>)
  fireEvent.keyDown(screen.getByLabelText('other field'), { key: 'Escape' })
  const handled = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
  handled.preventDefault()
  fireEvent(document.body, handled)
  expect(onBack).not.toHaveBeenCalled()

  fireEvent.keyDown(room.getByTestId('helper-room-back'), { key: 'Escape' })
  expect(onBack).toHaveBeenCalledOnce()
  // The message box keeps its words, so it does not hold the user.
  fireEvent.keyDown(room.container.querySelector('.helper-write textarea')!, { key: 'Escape' })
  expect(onBack).toHaveBeenCalledTimes(2)
})

it('asks again for the helpers when the first read of a chat fails, and never of a backend without them', async () => {
  vi.useFakeTimers()
  try {
    const row = { id: 1, child_conv: 41, parent_conv: 7, name: 'Builder', status: 'running' }
    const get = vi.fn().mockRejectedValueOnce(new Error('not up yet')).mockResolvedValue({ data: { agents: [row] } })
    const http = { get, post: vi.fn() }
    const first = renderHook(() => useHelpers({ API: 'http://x', conversationId: 7, http }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(first.result.current.helpers).toHaveLength(0)
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    expect(first.result.current.helpers.map(h => h.name)).toEqual(['Builder'])
    first.unmount()

    const none = vi.fn().mockRejectedValue({ response: { status: 404 } })
    const old = { get: none, post: vi.fn() }
    renderHook(() => useHelpers({ API: 'http://x', conversationId: 7, http: old }))
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(none).toHaveBeenCalledTimes(1)
  } finally { vi.useRealTimers() }
})
