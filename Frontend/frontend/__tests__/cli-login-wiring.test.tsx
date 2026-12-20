import React from 'react'
import axios from 'axios'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import Home from '../renderer/pages/home'

const rig = vi.hoisted(() => ({
  user: { id: 1, name: 'Local user', sessionToken: 'first-session' },
  workspace: '/first-project',
  signedIn: false,
  doctorSignedIn: undefined as boolean | undefined,
  toast: vi.fn(),
  dismiss: vi.fn(),
}))

vi.mock('../renderer/hooks/home/useAppInitialization', () => ({
  useAppInitialization: () => ({
    API: 'http://backend.test', backendReady: true, backendError: false,
    showToast: rig.toast, dismissToast: rig.dismiss, toasts: [],
  }),
}))
vi.mock('../renderer/hooks/home/useAuth', () => ({
  useAuth: () => ({ user: rig.user, isLoading: false, tokenError: null }),
}))
vi.mock('../renderer/hooks/home/useFileSystem', async importOriginal => {
  const actual = await importOriginal<typeof import('../renderer/hooks/home/useFileSystem')>()
  return { ...actual, useFileSystem: (...args: Parameters<typeof actual.useFileSystem>) => ({
    ...actual.useFileSystem(...args), workspacePath: rig.workspace, savedWorkspacePath: rig.workspace,
  }) }
})
vi.mock('axios', () => {
  const offline = vi.fn(async () => { throw new Error('offline in test') })
  return { default: {
    get: vi.fn(), post: offline, put: offline, delete: offline, patch: offline,
    defaults: { headers: { common: {} } }, isAxiosError: () => false,
  }, isAxiosError: () => false }
})
vi.mock('@monaco-editor/react', () => ({
  default: () => null, Editor: () => null, DiffEditor: () => null,
  loader: { config: () => {}, init: async () => ({}) },
}))
vi.mock('@xterm/xterm', () => ({
  Terminal: class {
    cols = 80
    rows = 24
    options = {}
    loadAddon() {}
    open() {}
    focus() {}
    dispose() {}
    onData() { return { dispose() {} } }
  },
}))
vi.mock('@xterm/addon-fit', () => ({ FitAddon: class { fit() {} } }))

beforeEach(() => {
  rig.user = { id: 1, name: 'Local user', sessionToken: 'first-session' }
  rig.workspace = '/first-project'
  rig.signedIn = false
  rig.doctorSignedIn = undefined
  localStorage.setItem('app-lang', 'en')
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline in test') }))
  vi.mocked(axios.get).mockImplementation(async (url: string) => {
    if (url.includes('/get-ai-config/')) {
      return { data: { provider_type: 'subscription', model_name: 'gpt-6.2-codex', api_key: '' } }
    }
    if (url.includes('/provider-ready/')) {
      return { data: { ready: rig.signedIn, kind: 'cli', provider: 'codex', needs: rig.signedIn ? null : 'login' } }
    }
    if (url.includes('/cli-doctor')) {
      return { data: { codex: { installed: true, loggedIn: rig.doctorSignedIn ?? rig.signedIn } } }
    }
    throw new Error('offline in test')
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  localStorage.removeItem('app-lang')
})

async function mountAndOpen() {
  const invoke = vi.fn(async (channel: string, _payload?: unknown) => {
    if (channel === 'cli-login-spawn') return { success: true }
    if (channel === 'remote-control') return { ok: false, code: 'no_desktop' }
  })
  const listeners = new Map<string, (event: { exitCode: number }) => void>()
  vi.stubGlobal('ipc', { invoke, on: (name: string, handler: (event: { exitCode: number }) => void) => {
    listeners.set(name, handler)
    return () => { listeners.delete(name) }
  } })
  const home = render(<Home />)
  const gate = await screen.findByRole('button', { name: 'Sign in' })
  fireEvent.click(gate)
  expect(screen.getAllByRole('dialog', { name: 'Codex' })).toHaveLength(1)
  const spawn = invoke.mock.calls.find(([channel]) => channel === 'cli-login-spawn')
  expect(spawn?.[1]).toEqual(expect.objectContaining({ family: 'codex' }))
  return { home, invoke, gate, id: (spawn?.[1] as { id: string }).id, listeners }
}

it.each(['session', 'workspace'] as const)('unmounts and kills Home\'s panel when the %s changes', async scope => {
  const { home, invoke, id } = await mountAndOpen()
  if (scope === 'session') rig.user = { ...rig.user, sessionToken: 'second-session' }
  else rig.workspace = '/second-project'
  home.rerender(<Home />)
  expect(screen.queryByRole('dialog', { name: 'Codex' })).toBeNull()
  expect(invoke).toHaveBeenCalledWith('cli-login-kill', { id })
})

it('re-evaluates the actual Home chat gate after focus refresh changes CLI auth', async () => {
  const { gate } = await mountAndOpen()
  expect(gate.isConnected).toBe(true)
  vi.mocked(axios.get).mockClear()
  rig.signedIn = true
  await act(async () => { fireEvent.focus(window) })
  await waitFor(() => expect(gate.isConnected).toBe(false))
  expect(vi.mocked(axios.get).mock.calls.map(([url]) => url)).toEqual(expect.arrayContaining([
    'http://backend.test/cli-doctor?refresh=true',
    'http://backend.test/provider-ready/1',
  ]))
})

it('unlocks the actual chat gate after panel exit even when the doctor already reported signed in', async () => {
  rig.doctorSignedIn = true
  const { gate, id, listeners } = await mountAndOpen()
  await act(async () => { fireEvent.focus(window) })
  expect(gate.isConnected).toBe(true)
  vi.mocked(axios.get).mockClear()

  rig.signedIn = true
  await act(async () => { listeners.get(`terminal-exit-${id}`)?.({ exitCode: 0 }) })

  await waitFor(() => expect(gate.isConnected).toBe(false))
  expect(axios.get).toHaveBeenCalledWith('http://backend.test/provider-ready/1', {
    params: { provider_type: 'subscription', model_name: 'gpt-6.2-codex' },
  })
})

it('rechecks the active chat model when the panel closes while still running', async () => {
  const { gate } = await mountAndOpen()
  vi.mocked(axios.get).mockClear()
  rig.signedIn = true
  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  await waitFor(() => expect(gate.isConnected).toBe(false))
  expect(axios.get).toHaveBeenCalledWith('http://backend.test/provider-ready/1', {
    params: { provider_type: 'subscription', model_name: 'gpt-6.2-codex', refresh: true },
  })
})
