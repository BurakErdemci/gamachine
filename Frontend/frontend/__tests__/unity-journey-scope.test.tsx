import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), defaults: { headers: { common: {} } } } }))
vi.mock('../renderer/lib/backendWorkspacePath', () => ({ backendWorkspacePath: async (path: string) => path }))

import axios from 'axios'
import { UnityMcpToggle } from '../renderer/components/home/UnityMcpToggle'
import { useAIConfig } from '../renderer/hooks/home/useAIConfig'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'
import { unityJourney, type JourneyFacts, type UnityAttempt } from '../renderer/lib/unityJourney'

const get = vi.mocked(axios.get)
const post = vi.mocked(axios.post)
const now = Date.now()
const attempt: UnityAttempt = {
  id: 1, firstTime: false, firstOpen: false, sent: true, wasOpen: false, launchedAt: null,
  seenAt: now, openSince: now, focusedAt: null, canLaunch: true, problem: null,
}
const facts: JourneyFacts = {
  status: 'connected', editorOpen: true, loadingSince: null, dialog: null,
  reasonCode: null, reasonLines: [], project: 'Game', now,
}
const status = (extra = {}) => ({ data: { status: 'off', editor_open: false, unity_project: true, ...extra } })
const prepared = (extra = {}) => ({ data: {
  status: 'started', generation: 7, server_started: true, editor: 'open', ...extra,
} })
const launch = vi.fn(async () => ({ opened: true as const }))
const showToast = vi.fn()

async function mount(path = 'D:/Game') {
  const launcher = { current: launch }
  const hook = renderHook(({ workspace }) => useAIConfig('http://backend', null, showToast, workspace, launcher),
    { initialProps: { workspace: path } })
  await waitFor(() => expect(hook.result.current.unityEditorOpen).not.toBeNull())
  return hook
}

const ui = (over: Partial<React.ComponentProps<typeof UnityMcpToggle>> = {}) => (
  <UnityMcpToggle status="running" reason={null} error={null} toggling={false} onToggle={vi.fn()}
    editorOpen={true} attempt={attempt} {...over} />
)

beforeEach(() => {
  aktifDilAyarla('en')
  get.mockReset().mockResolvedValue(status())
  post.mockReset().mockResolvedValue(prepared())
  launch.mockClear()
})
afterEach(() => cleanup())

it.each([undefined, false])('does not complete the card without measured workspace identity (%s)', workspaceConnected => {
  expect(unityJourney(attempt, { ...facts, workspaceConnected }).tone).not.toBe('done')
  expect(unityJourney(attempt, { ...facts, workspaceConnected: true }).tone).toBe('done')
})

it('cancels the accepted generation through the token used to start it', async () => {
  const { result } = await mount()
  await act(async () => { await result.current.toggleUnityMcp() })
  expect(result.current.unityAttempt?.sent).toBe(true)
  await act(async () => { await result.current.cancelUnityAttempt() })
  const initial = post.mock.calls[0][1] as { press_id: string }
  expect(initial.press_id).toBeTruthy()
  expect(post.mock.calls[1][1]).toMatchObject({
    enabled: false, workspace_path: 'D:/Game', generation: 7, press_id: initial.press_id,
  })
  expect(result.current.unityAttempt).toBeNull()
})

it('leaves the new workspace alone when a previous prepare finishes late', async () => {
  let answer!: (value: ReturnType<typeof prepared>) => void
  post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
  const { result, rerender } = await mount()
  let pressing!: Promise<boolean>
  await act(async () => { pressing = result.current.toggleUnityMcp() })
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  rerender({ workspace: 'D:/NewGame' })
  await waitFor(() => expect(result.current.unityEditorOpen).not.toBeNull())
  post.mockResolvedValue(prepared({ generation: 8 }))
  await act(async () => { await result.current.toggleUnityMcp() })
  await act(async () => { answer(prepared({ editor: 'closed' })); await pressing })
  expect(launch).not.toHaveBeenCalled()
  const old = post.mock.calls[0][1] as { press_id: string }
  const stops = post.mock.calls.map(call => call[1]).filter((body: any) => body?.enabled === false)
  expect(stops).toHaveLength(2)
  for (const stop of stops) expect(stop).toMatchObject({ workspace_path: 'D:/Game', press_id: old.press_id })
  expect(result.current.unityAttempt?.sent).toBe(true)
})

it('does not start the editor when the response cannot measure its state', async () => {
  post.mockResolvedValue(prepared({ editor: 'unknown' }))
  const { result } = await mount()
  await act(async () => { await result.current.toggleUnityMcp() })
  expect(launch).not.toHaveBeenCalled()
  expect(result.current.unityEditorOpen).toBeNull()
})

it('uses a neutral line even if an unknown poll still includes editor_open=false', () => {
  expect(unityJourney(attempt, { ...facts, status: 'unknown', editorOpen: false }))
    .toMatchObject({ title: 'uj.statusUnknown', action: null })
})

it.each(['starting', 'running', 'connected'])('clears a refused card on a %s poll', async serverStatus => {
  post.mockRejectedValue({ response: { status: 409, data: { detail: { reason_code: 'package_install_failed' } } } })
  const { result } = await mount()
  await act(async () => { await result.current.toggleUnityMcp() })
  expect(result.current.unityAttempt?.problem?.kind).toBe('refused')
  get.mockResolvedValue(status({ status: serverStatus }))
  await act(async () => { await result.current.refreshUnityMcpStatus() })
  expect(result.current.unityAttempt).toBeNull()
})

it('Try again only requests on while another project is connected', async () => {
  get.mockResolvedValue(status({ status: 'connected', workspace_connected: false }))
  const { result } = await mount()
  await act(async () => { await result.current.toggleUnityMcp({ retry: true }) })
  expect(post.mock.calls[0][1]).toMatchObject({ enabled: true })
  expect(result.current.unityAttempt?.sent).toBe(true)
})

it.each([false, true])('records focus only on a successful focus response (%s)', async focused => {
  post.mockResolvedValueOnce(prepared()).mockResolvedValueOnce({ data: { focused } })
  const { result } = await mount()
  await act(async () => { await result.current.toggleUnityMcp() })
  await act(async () => { await result.current.focusUnity() })
  expect(post.mock.calls[1]).toEqual(['http://backend/mcp/unity/focus', { workspace_path: 'D:/Game' }])
  expect(result.current.unityAttempt?.focusedAt !== null).toBe(focused)
})

it.each([true, false])('offers the Bring Unity forward button only with host focus access (%s)', canFocus => {
  const onAction = vi.fn()
  render(ui({ canFocus, onAction, attempt: { ...attempt, firstTime: true, wasOpen: true } }))
  const button = screen.queryByTestId('unity-journey-action')
  if (canFocus) {
    expect(button?.textContent).toBe(cevir('uj.actFocus'))
    fireEvent.click(button!)
    expect(onAction).toHaveBeenCalledWith('focus')
  } else {
    expect(button).toBeNull()
  }
})

it('the Open Unity card button dispatches the launch action', () => {
  const onAction = vi.fn()
  render(ui({ editorOpen: false, onAction }))
  const button = screen.getByTestId('unity-journey-action')
  expect(button.textContent).toBe(cevir('uj.actLaunch'))
  fireEvent.click(button)
  expect(onAction).toHaveBeenCalledWith('launch')
})

it('moves focus into the opened card and to the switch when its control disappears', () => {
  const { rerender } = render(ui())
  fireEvent.mouseDown(document.body)
  const chip = screen.getByTestId('unity-journey-chip')
  chip.focus()
  fireEvent.click(chip)
  expect(document.activeElement).toBe(screen.getByTestId('unity-journey'))
  const cancel = screen.getByText(cevir('uj.cancel'))
  cancel.focus()
  rerender(ui({ attempt: null }))
  expect(document.activeElement).toBe(screen.getByRole('switch'))
})

it.each(['en', 'tr'] as const)('renders card refusals as translated reasons in %s', lang => {
  aktifDilAyarla(lang)
  render(ui({ status: 'off', attempt: { ...attempt, sent: false,
    problem: { kind: 'refused', reasonCode: 'package_install_failed' } } }))
  expect(screen.getByTestId('unity-journey').textContent).toContain(cevir('uj.refusedPackage'))
})
