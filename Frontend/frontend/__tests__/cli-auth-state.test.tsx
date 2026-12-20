import React from 'react'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { CLI_GROUPS } from '../renderer/components/home/providerGroups'
import { ModelsPage } from '../renderer/components/home/settings/ModelsPage'
import { useCliDoctor } from '../renderer/hooks/home/useCliDoctor'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'
import { ProviderLoginGate } from '../renderer/pages/home'

vi.mock('@monaco-editor/react', () => ({
  default: () => null,
  Editor: () => null,
  DiffEditor: () => null,
  loader: { config: () => {}, init: () => Promise.resolve({}) },
}))

const API = 'http://backend.test'
const token = 'test-token'
const headers = { 'X-Session-Token': token }
const codex = CLI_GROUPS.find(group => group.key === 'codex')!

const statuses = {
  claude: { installed: true, loggedIn: true },
  codex: { installed: true, loggedIn: false },
  agy: { installed: true, loggedIn: null },
}

function fakeHttp() {
  return {
    get: vi.fn(async (url: string) => ({
      data: url.includes('/cli-doctor')
        ? statuses
        : { now: '', families: [], models: [] },
    })),
    post: vi.fn(async () => ({ data: { status: 'started' } })),
  }
}

beforeEach(() => aktifDilAyarla('en'))
afterEach(() => {
  cleanup()
  aktifDilAyarla('tr')
  vi.restoreAllMocks()
})

describe('CLI doctor', () => {
  it('keeps confirmed, signed-out, and unknown sign-in states distinct', async () => {
    const http = fakeHttp()
    const { result } = renderHook(() => useCliDoctor({ API, http, token, showToast: vi.fn(), t: cevir }))
    expect(result.current.isLoggedIn(codex)).toBeNull()
    expect(result.current.needsLogin(codex)).toBe(false)

    await act(async () => { await result.current.fetchDoctor() })
    for (const [family, state] of Object.entries(statuses)) {
      const group = CLI_GROUPS.find(item => item.availKey === family)!
      expect(result.current.isLoggedIn(group)).toBe(state.loggedIn)
      expect(result.current.needsLogin(group)).toBe(state.loggedIn !== true)
    }
  })

  it('refreshes on focus after starting login, until the family is signed in', async () => {
    const http = fakeHttp()
    const onLoginChanged = vi.fn()
    const showToast = vi.fn()
    const { result } = renderHook(() => useCliDoctor({ API, http, token, showToast, t: cevir, onLoginChanged }))
    await act(async () => { fireEvent.focus(window) })
    expect(http.get).not.toHaveBeenCalled()

    await act(async () => { await result.current.loginCli('codex') })
    expect(http.post).toHaveBeenCalledWith(`${API}/cli-login/codex`, null, { headers })
    expect(http.get).not.toHaveBeenCalled()
    await act(async () => { fireEvent.focus(window) })
    expect(http.get).toHaveBeenCalledWith(`${API}/cli-doctor?refresh=true`, { headers })
    expect(result.current.isLoggedIn(codex)).toBe(false)
    expect(onLoginChanged).toHaveBeenCalledOnce()

    http.get.mockResolvedValueOnce({ data: { ...statuses, codex: { installed: true, loggedIn: true } } })
    await act(async () => { fireEvent.focus(window) })
    expect(result.current.isLoggedIn(codex)).toBe(true)
    expect(onLoginChanged).toHaveBeenCalledTimes(2)
    await act(async () => { fireEvent.focus(window) })
    expect(http.get).toHaveBeenCalledTimes(2)
  })

  it('refreshes on the first focus even if the external terminal POST has not answered', async () => {
    const http = fakeHttp()
    let finish!: (response: { data: { status: string } }) => void
    http.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { result } = renderHook(() => useCliDoctor({ API, http, token, showToast: vi.fn(), t: cevir }))
    let login!: Promise<void>
    act(() => { login = result.current.loginCli('codex') })
    await act(async () => { fireEvent.focus(window) })
    expect(http.get).toHaveBeenCalledExactlyOnceWith(API + '/cli-doctor?refresh=true', { headers })
    await act(async () => {
      finish({ data: { status: 'started' } })
      await login
    })
  })

  it('keeps a manual refresh when an older read finishes late and another read starts during it', async () => {
    const http = fakeHttp()
    const onLoginChanged = vi.fn()
    const showToast = vi.fn()
    const { result } = renderHook(() => useCliDoctor({ API, http, token, showToast, t: cevir, onLoginChanged }))
    await act(async () => { await result.current.fetchDoctor() })
    onLoginChanged.mockClear()
    const manual = { ...statuses, codex: { installed: true, loggedIn: true } }
    let finishOld!: (response: { data: typeof statuses }) => void
    let finishManual!: (response: { data: typeof statuses }) => void
    http.get.mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve }))
      .mockImplementationOnce(() => new Promise(resolve => { finishManual = resolve }))
    let old!: Promise<unknown>, refresh!: Promise<unknown>, joined!: Promise<unknown>
    act(() => {
      old = result.current.fetchDoctor()
      refresh = result.current.fetchDoctor(true)
      joined = result.current.fetchDoctor()
    })
    await act(async () => {
      finishManual({ data: manual })
      await refresh
      expect(await joined).toEqual(manual)
      finishOld({ data: statuses })
      await old
    })
    expect(http.get).toHaveBeenCalledTimes(3)
    expect(result.current.isLoggedIn(codex)).toBe(true)
    expect(onLoginChanged).toHaveBeenCalledOnce()
    expect(result.current.refreshing).toBe(false)
  })

  it('signals a readiness change when an ordinary doctor read finds sign-in completed', async () => {
    const http = fakeHttp()
    const onLoginChanged = vi.fn()
    const { result } = renderHook(() => useCliDoctor({ API, http, token, showToast: vi.fn(), t: cevir, onLoginChanged }))
    await act(async () => { await result.current.fetchDoctor() })
    onLoginChanged.mockClear()

    const signedIn = { ...statuses, codex: { installed: true, loggedIn: true } }
    for (let i = 0; i < 2; i++) {
      http.get.mockResolvedValueOnce({ data: signedIn })
      await act(async () => { await result.current.fetchDoctor() })
    }
    expect(result.current.isLoggedIn(codex)).toBe(true)
    expect(onLoginChanged).toHaveBeenCalledOnce()
  })

  it('stops waiting for focus ten minutes after the login click', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(1000)
    const http = fakeHttp()
    const { result } = renderHook(() => useCliDoctor({ API, http, token, showToast: vi.fn(), t: cevir }))
    await act(async () => { await result.current.loginCli('codex') })
    clock.mockReturnValue(1000 + 10 * 60_000)
    await act(async () => { fireEvent.focus(window) })
    expect(http.get).not.toHaveBeenCalled()
  })
})

it.each(['cursor', 'copilot'])('shows %s default-model choices while login is unknown', async family => {
  const http = {
    ...fakeHttp(),
    get: vi.fn(async (url: string) => {
      if (url.includes('/cli-doctor')) return { data: { [family]: { installed: true, loggedIn: null } } }
      if (url.endsWith('/cli-models/' + family)) return { data: { models: [{ id: family + '-auto', name: 'Automatic test model' }] } }
      return { data: { families: [] } }
    }),
  }
  render(<ModelsPage
    aiConfig={{ provider_type: 'subscription', model_name: 'claude-opus-5-5', api_key: '', thinking_level: 'medium' }}
    providersWithKeys={[]} onDeleteKey={vi.fn()} saved={vi.fn()} onSaveDefaultModel={vi.fn()}
    API={API} http={http} token={token}
  />)
  const option = await within(screen.getByTestId('default-model-select')).findByRole('option', { name: 'Automatic test model' })
  expect(option.getAttribute('value')).toBe('subscription\u0000' + family + '-auto')
})

it('shows a sign-in action and the measured state in each installed ModelsPage row', async () => {
  const http = fakeHttp()
  render(<ModelsPage
    aiConfig={{ provider_type: 'subscription', model_name: 'claude-opus-5-5', api_key: '' }}
    providersWithKeys={[]} onDeleteKey={vi.fn()} saved={vi.fn()}
    API={API} http={http} token={token}
  />)
  await screen.findByRole('button', { name: 'Sign in again' })
  const states = [
    ['claude', 'Signed in', 'Sign in again', 'btn-ghost'],
    ['codex', 'Signed out', 'Sign in', 'btn-primary'],
    ['gemini', 'Sign-in status unknown', 'Sign in', 'btn-primary'],
  ]
  for (const [key, state, action, tone] of states) {
    const row = within(screen.getByTestId(`sub-row-${key}`))
    expect(row.getByText(state)).toBeTruthy()
    const button = row.getByRole('button', { name: action, exact: true })
    expect(button.classList.contains(tone)).toBe(true)
  }
})

it('reopens login for the CLI family on the failed chat message', () => {
  const onCliLogin = vi.fn()
  const noop = () => {}
  render(<ChatPanel
    messages={[{ id: 1, role: 'assistant', content: 'Sign in to Kimi again.', smells: [],
      timestamp: '2026-12-20T12:00:00Z', authProvider: 'kimi' }]}
    activeConvId={1} user={null} loading={false} lang="en" thinkingLevel="auto" workspacePath={null}
    handleExportToUnity={noop} pendingGenFiles={null} setPendingGenFiles={noop}
    pendingFix={null} setPendingFix={noop} openedFilePath={null} setCode={noop} refreshFileTree={noop}
    openFile={noop} sendMessage={noop} onCliLogin={onCliLogin}
    messagesEndRef={React.createRef<HTMLDivElement>()} ipc={null} showToast={noop}
    diffFile={null} setDiffFile={noop} pendingDelete={null} setPendingDelete={noop} pendingCommand={null}
    setPendingCommand={noop} onApproveCommand={async () => null} pendingQuestion={null}
    setPendingQuestion={noop} onAnswerQuestion={async () => {}} deleteFile={async () => {}}
    setIsTerminalOpen={noop} apiBase={API} mcpGate={null} mcpWorkspaceMismatch={false}
    mcpOpenWorkspacePath={null} onMcpResolved={noop}
  />)
  fireEvent.click(screen.getByRole('button', { name: 'Sign in again' }))
  expect(onCliLogin).toHaveBeenCalledExactlyOnceWith('kimi')
})

it('the login gate offers the same sign-in action for the blocked family', () => {
  const onLogin = vi.fn()
  const { rerender } = render(<ProviderLoginGate
    ready={{ ready: false, kind: 'cli', needs: 'login', provider: 'agy' }}
    onLogin={onLogin} busyCli={null}
  />)
  expect(screen.getByText(cevir('gate.needs.login'))).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Sign in', exact: true }))
  expect(onLogin).toHaveBeenCalledExactlyOnceWith('agy')
  rerender(<ProviderLoginGate
    ready={{ ready: false, kind: 'cli', needs: 'install', provider: 'agy' }}
    onLogin={onLogin} busyCli={null}
  />)
  expect(screen.queryByRole('button', { name: 'Sign in', exact: true })).toBeNull()
})
