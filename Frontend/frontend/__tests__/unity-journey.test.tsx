/** One press of the Unity switch, carried to the end: what the card says for every measured fact,
 * and what the press really does (prepare, open the editor once, wait, or be given up). */
import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), defaults: { headers: { common: {} } } } }))
vi.mock('../renderer/lib/backendWorkspacePath', () => ({ backendWorkspacePath: async (p: string) => p }))

import axios from 'axios'
import { UnityMcpToggle, QUIET_CHIP_MS } from '../renderer/components/home/UnityMcpToggle'
import { useAIConfig, UNITY_DONE_MS, type UnityLauncher } from '../renderer/hooks/home/useAIConfig'
import { EDITOR_GONE_MS, NO_ANSWER_MS, unityJourney, type JourneyFacts, type UnityAttempt } from '../renderer/lib/unityJourney'
import { cevir } from '../renderer/lib/i18n'

const NOW = 1_000_000
const attempt = (over: Partial<UnityAttempt> = {}): UnityAttempt => ({
  id: 1, firstTime: false, firstOpen: false, sent: true, wasOpen: false, launchedAt: NOW, seenAt: NOW, openSince: null, focusedAt: null, canLaunch: true, problem: null, ...over,
})
const facts = (over: Partial<JourneyFacts> = {}): JourneyFacts => ({
  status: 'running', editorOpen: false, loadingSince: null, dialog: null, reasonCode: null, reasonLines: [], project: 'Arena', now: NOW, ...over,
})
const open = { editorOpen: true }

describe('what the card says', () => {
  it.each([
    ['the request is on its way, first time', { sent: false, firstTime: true }, {}, 0, 'go', 'uj.adding', null],
    ['the request is on its way, known project', { sent: false }, {}, 0, 'go', 'uj.preparing', null],
    ['Unity is opening', {}, { loadingSince: NOW - 9000 }, 1, 'go', 'uj.opening', null],
    ['launched, not seen yet', {}, { now: NOW + EDITOR_GONE_MS - 1 }, 1, 'go', 'uj.opening', null],
    ['launched, never seen', {}, { now: NOW + EDITOR_GONE_MS }, 1, 'need', 'uj.closed', 'launch'],
    ['this page cannot open Unity', { canLaunch: false, launchedAt: null }, {}, 1, 'need', 'uj.closed', null],
    ['another project is open', { sent: false, problem: { kind: 'otherProject', other: 'Orman' } }, {}, 1, 'need', 'uj.other', 'beside'],
    ['the Unity version is missing', { launchedAt: null, problem: { kind: 'launch', message: 'x', installVersion: '6000.1.1f1' } }, {}, 1, 'need', 'uj.missing', 'install'],
    ['Unity did not start', { launchedAt: null, problem: { kind: 'launch', message: 'x' } }, {}, 1, 'need', 'uj.launchFailed', 'launch'],
    ['the user opened it himself after a failed launch', { launchedAt: null, problem: { kind: 'launch', message: 'x' } }, { loadingSince: NOW }, 1, 'go', 'uj.opening', null],
    ['a Unity dialog waits', {}, { ...open, dialog: { title: 'Save?', buttons: [] } }, 2, 'need', 'uj.dialog', 'focus'],
    ['package new, editor was open', { firstTime: true, wasOpen: true, openSince: NOW }, open, 2, 'need', 'uj.front', 'focus'],
    ['package new, brought forward', { firstTime: true, wasOpen: true, openSince: NOW, focusedAt: NOW }, open, 2, 'go', 'uj.loading', null],
    ['known package, open', { openSince: NOW }, open, 2, 'go', 'uj.linking', null],
    ['open but silent', { openSince: NOW - NO_ANSWER_MS }, open, 2, 'need', 'uj.front', 'focus'],
    ['the project has script errors', {}, { ...open, reasonCode: 'project_compile_failed', reasonLines: ['A.cs(1,1): error CS1: x'] }, 2, 'need', 'uj.scripts', 'focus'],
    ['our package does not compile', {}, { ...open, reasonCode: 'bridge_compile_failed' }, 2, 'need', 'uj.bridge', null],
    ['not a Unity project', { sent: false, problem: { kind: 'notProject' } }, {}, 0, 'need', 'uj.notProject', 'project'],
    ['refused', { sent: false, problem: { kind: 'refused', reasonCode: 'package_install_failed' } }, {}, 0, 'need', 'uj.refused', 'retry'],
    ['stopped halfway', { sent: false, problem: { kind: 'stopped' } }, { status: 'off' }, 0, 'need', 'uj.stopped', 'retry'],
    ['connected', {}, { status: 'connected', workspaceConnected: true }, 3, 'done', 'uj.done', null],
  ] as const)('%s', (_name, a, f, step, tone, title, action) => {
    expect(unityJourney(attempt(a as Partial<UnityAttempt>), facts(f as Partial<JourneyFacts>))).toMatchObject({ step, tone, title, action })
  })

  it('promises minutes only when this computer never opened the project', () => {
    expect(unityJourney(attempt({ firstOpen: true }), facts({ loadingSince: NOW })).body).toBe('uj.openingFirstBody')
    expect(unityJourney(attempt(), facts({ loadingSince: NOW })).body).toBe('uj.openingBody')
  })
})

describe('the card at the switch', () => {
  const ui = (a: UnityAttempt | null, over: Partial<React.ComponentProps<typeof UnityMcpToggle>> = {}) => (
    <UnityMcpToggle status="running" toggling={false} reason={null} error={null} onToggle={vi.fn()} editorOpen={false} targetProject="Arena" attempt={a} {...over} />
  )
  const fresh = (over: Partial<UnityAttempt> = {}) => attempt({ launchedAt: Date.now(), seenAt: Date.now(), ...over })
  const card = () => screen.queryByTestId('unity-journey')
  const chip = () => screen.queryByTestId('unity-journey-chip')
  afterEach(() => { cleanup(); vi.useRealTimers() })

  it('the switch keeps its two words while the card tells the way', () => {
    render(ui(fresh()))
    expect(screen.getByText(cevir('unity.wordDisconnected'))).toBeTruthy()
    expect(card()!.textContent).toContain(cevir('uj.opening', { name: 'Arena' }))
  })

  it('folds when the user goes on working, and opens again only when he is needed', () => {
    const { rerender } = render(ui(fresh()))
    fireEvent.mouseDown(document.body)
    expect(card()).toBeNull()
    expect(chip()!.textContent).toContain(cevir('uj.chipOpening'))
    rerender(ui(fresh(), { dialog: { title: 'Save?', buttons: [] } }))
    expect(card()!.textContent).toContain('Save?')
    rerender(ui(fresh()))
    expect(card()).toBeNull()
    fireEvent.click(chip()!)
    expect(card()).toBeTruthy()
  })

  it('a set-up, open project connects without a card and names a longer wait on one line', () => {
    vi.useFakeTimers()
    const a = fresh({ wasOpen: true, openSince: Date.now() })
    render(ui(a, { editorOpen: true }))
    expect(card()).toBeNull()
    expect(chip()).toBeNull()
    act(() => { vi.advanceTimersByTime(QUIET_CHIP_MS + 1000) })
    expect(chip()!.textContent).toContain(cevir('uj.chipLink'))
  })

  it('the switch itself gives the press up, also while the connection is starting', () => {
    const onCancel = vi.fn(); const onToggle = vi.fn()
    render(ui(fresh(), { status: 'starting', onCancel, onToggle }))
    const button = screen.getByRole('switch') as HTMLButtonElement
    expect(button.disabled).toBe(false)
    expect(button.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(button)
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(onToggle).not.toHaveBeenCalled()
  })
})

describe('what one press does', () => {
  const API = 'http://backend'
  const get = vi.mocked(axios.get); const post = vi.mocked(axios.post)
  const status = (over = {}) => ({ data: { status: 'off', instances: [], unity_project: true, package_present: false, opened_before: false, editor_open: false, ...over } })
  const mount = async (launch: UnityLauncher | null) => {
    const showToast = vi.fn()
    const hook = renderHook(() => useAIConfig(API, null, showToast, 'D:/Arena', { current: launch }))
    await waitFor(() => expect(hook.result.current.unityEditorOpen).not.toBeNull())
    return { ...hook, showToast }
  }
  const press = (r: { current: ReturnType<typeof useAIConfig> }, arg?: unknown) => act(async () => { await r.current.toggleUnityMcp(arg) })
  beforeEach(() => { get.mockReset().mockResolvedValue(status()); post.mockReset().mockResolvedValue({ data: { status: 'started', editor: 'closed', package_added: true } }) })
  afterEach(() => { cleanup(); vi.useRealTimers() })

  it('prepares the project, then opens the editor exactly once', async () => {
    const launch = vi.fn(async () => { expect(post).toHaveBeenCalledTimes(1); return { opened: true as const } })
    const { result, showToast } = await mount(launch)
    await press(result)
    expect(post.mock.calls[0][1]).toMatchObject({ enabled: true, wait_for_editor: true, workspace_path: 'D:/Arena' })
    expect(launch).toHaveBeenCalledTimes(1)
    expect(result.current.unityAttempt).toMatchObject({ sent: true, packageAdded: true, firstOpen: true, problem: null })
    expect(showToast).not.toHaveBeenCalled()
  })

  it('still opens the editor when a status poll ran during a long package copy', async () => {
    let answer!: (v: unknown) => void
    post.mockImplementationOnce(() => new Promise(r => { answer = r }) as any)
    const launch = vi.fn(async () => ({ opened: true as const }))
    const { result } = await mount(launch)
    let pressing!: Promise<boolean>
    await act(async () => { pressing = result.current.toggleUnityMcp(); await Promise.resolve() })
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    get.mockResolvedValue(status({ status: 'starting' }))
    await act(async () => { await result.current.refreshUnityMcpStatus() })
    await act(async () => { answer({ data: { status: 'started', editor: 'closed', package_added: true } }); await pressing })
    expect(launch).toHaveBeenCalledTimes(1)
  })

  it.each(['open', 'opening'])('starts no second editor when this project is %s', async editor => {
    post.mockResolvedValue({ data: { status: 'started', editor, package_added: false } })
    const launch = vi.fn(async () => ({ opened: true as const }))
    const { result } = await mount(launch)
    await press(result)
    expect(launch).not.toHaveBeenCalled()
  })

  it('asks before opening a second Unity next to another project', async () => {
    post.mockResolvedValue({ data: { status: 'started', editor: 'closed', other_projects: ['Orman'] } })
    const launch = vi.fn(async () => ({ opened: true as const }))
    const { result } = await mount(launch)
    await press(result)
    expect(post).toHaveBeenCalledTimes(1)
    expect(launch).not.toHaveBeenCalled()
    expect(result.current.unityAttempt?.problem).toEqual({ kind: 'otherProject', other: 'Orman' })
    await press(result, { beside: true })
    expect(launch).toHaveBeenCalledTimes(1)
  })

  it('touches nothing in a folder that is not a Unity project', async () => {
    get.mockResolvedValue(status({ unity_project: false }))
    const { result } = await mount(vi.fn())
    await press(result)
    expect(post).not.toHaveBeenCalled()
    expect(result.current.unityAttempt?.problem).toEqual({ kind: 'notProject' })
  })

  it('giving up while the request runs undoes it and opens nothing', async () => {
    let answer!: (v: unknown) => void
    post.mockImplementationOnce(() => new Promise(r => { answer = r }) as any)
    const launch = vi.fn(async () => ({ opened: true as const }))
    const { result } = await mount(launch)
    let pressing!: Promise<boolean>
    await act(async () => { pressing = result.current.toggleUnityMcp(); await Promise.resolve() })
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    await act(async () => { await result.current.cancelUnityAttempt() })
    await act(async () => { answer({ data: { status: 'started', editor: 'closed' } }); await pressing })
    expect(launch).not.toHaveBeenCalled()
    expect(post.mock.calls.at(-1)![1]).toMatchObject({ enabled: false })
    expect(result.current.unityAttempt).toBeNull()
  })

  it('a failed launch keeps the connection waiting and says why', async () => {
    const { result } = await mount(async () => ({ opened: false, message: 'no', installVersion: '6000.1.1f1' }))
    await press(result)
    expect(result.current.unityAttempt).toMatchObject({ sent: true, problem: { kind: 'launch', installVersion: '6000.1.1f1' } })
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('leaves shortly after the connection stands', async () => {
    const { result } = await mount(async () => ({ opened: true }))
    await press(result)
    get.mockResolvedValue(status({ status: 'connected', editor_open: true, workspace_connected: true }))
    await act(async () => { await result.current.refreshUnityMcpStatus() })
    expect(result.current.unityAttempt).not.toBeNull()
    await waitFor(() => expect(result.current.unityAttempt).toBeNull(), { timeout: UNITY_DONE_MS + 1500 })
  })
})
