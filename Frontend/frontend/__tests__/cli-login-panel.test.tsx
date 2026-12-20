import React, { useState } from 'react'
import { execFileSync } from 'child_process'
import { EventEmitter } from 'node:events'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { buildLoginSpawn, MAC_CLI_PATH, MAC_LOGIN_CMDS, readWindowsLoginPath, WINDOWS_LOGIN_CMDS, watchLoginRenderer } from '../main/helpers/cli-login'
import { CliLoginPanel } from '../renderer/components/home/CliLoginPanel'
import { useCliDoctor } from '../renderer/hooks/home/useCliDoctor'
import { aktifDilAyarla, cevir, translations } from '../renderer/lib/i18n'
import { remoteEventAllowed, remoteIpcAllowed } from '../renderer/lib/remote/desktopRunner'
import * as remoteTransport from '../renderer/lib/remote/transport'

vi.mock('child_process', async importOriginal => {
  const real = await importOriginal<typeof import('child_process')>()
  const execFileSync = vi.fn()
  return { ...real, execFileSync, default: { ...real, execFileSync } }
})

vi.mock('@xterm/xterm', () => ({
  Terminal: class {
    cols = 80
    rows = 24
    options = {}
    private host!: HTMLElement
    loadAddon(addon: { activate: (term: { cols: number; rows: number }) => void }) { addon.activate(this) }
    open(host: HTMLElement) { this.host = host }
    focus() {
      this.host.tabIndex = 0
      this.host.focus()
    }
    write(data: string) { this.host.append(data) }
    onData(callback: (data: string) => void) {
      const listener = (event: Event) => callback((event as CustomEvent<string>).detail)
      this.host.addEventListener('fake-terminal-input', listener)
      return { dispose: () => this.host.removeEventListener('fake-terminal-input', listener) }
    }
    dispose() { this.host.textContent = '' }
  },
}))
const fit = vi.hoisted(() => vi.fn())
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: class {
    private term!: { cols: number; rows: number }
    activate(term: { cols: number; rows: number }) { this.term = term }
    fit() {
      fit()
      this.term.cols = 97
      this.term.rows = 31
    }
  },
}))

describe('fixed CLI sign-in command', () => {
  it.each(Object.entries(WINDOWS_LOGIN_CMDS))('builds the Windows sign-in for %s', (family, command) => {
    expect(buildLoginSpawn('win32', family, { PATH: 'base' })).toEqual({
      file: 'powershell.exe',
      args: ['-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', command],
      env: { PATH: 'base' },
    })
  })

  it.each(Object.entries(MAC_LOGIN_CMDS))('builds the macOS sign-in for %s', (family, command) => {
    const env = { SHELL: '/bin/bash', PATH: '/bin' }
    expect(buildLoginSpawn('darwin', family, env)).toEqual({
      file: '/bin/bash',
      args: ['-lc', `${MAC_CLI_PATH}; ${command}`],
      env,
    })
  })

  it.each(['unknown', 'toString', '__proto__', 'codex; another command', { family: 'codex', command: 'other' }])(
    'rejects a non-allowlisted family (%s)',
    family => {
      expect(buildLoginSpawn('win32', family, {})).toBeNull()
      expect(buildLoginSpawn('darwin', family, {})).toBeNull()
    },
  )

  it('uses the same macOS shell default as the embedded terminal', () => {
    expect(buildLoginSpawn('darwin', 'cursor', {})?.file).toBe('/bin/zsh')
  })

  it('prepends Windows directories while preserving the existing Path spelling and original environment', () => {
    const env = { GAMACHINE_NODE_DIR: 'C:/Node', GAMACHINE_CLI_PREFIX: 'C:/Tools', Path: 'C:/Base' }
    expect(buildLoginSpawn('win32', 'codex', env)?.env).toEqual({ ...env, Path: 'C:/Tools;C:/Base;C:/Node' })
    expect(env.Path).toBe('C:/Base')
  })

  it('puts macOS CLI tools first and the bundled Node last', () => {
    const env = { GAMACHINE_NODE_DIR: '/node', GAMACHINE_CLI_PREFIX: '/tools', PATH: '/bin' }
    expect(buildLoginSpawn('darwin', 'codex', env)?.env.PATH).toBe('/tools/bin:/bin:/node')
  })

  it('handles either override by itself and leaves an absent PATH absent without overrides', () => {
    expect(buildLoginSpawn('win32', 'codex', { GAMACHINE_CLI_PREFIX: 'C:/Tools' })?.env.PATH).toBe('C:/Tools')
    expect(buildLoginSpawn('darwin', 'codex', { GAMACHINE_NODE_DIR: '/node', PATH: '/bin' })?.env.PATH).toBe('/bin:/node')
    expect(buildLoginSpawn('darwin', 'codex', {})?.env).not.toHaveProperty('PATH')
  })

  it('reads the machine and user PATH from a hidden PowerShell process', () => {
    vi.mocked(execFileSync).mockReturnValueOnce('C:/Machine\r\nC:/User\r\n')
    expect(readWindowsLoginPath()).toBe('C:/Machine;C:/User')
    expect(execFileSync).toHaveBeenCalledWith('powershell.exe', expect.arrayContaining([
      expect.stringContaining("[Environment]::GetEnvironmentVariable('Path', 'Machine'); " +
        "[Environment]::GetEnvironmentVariable('Path', 'User')"),
    ]), expect.objectContaining({ windowsHide: true }))
  })

  it.each([
    ['win32', 'C:/Node/;;C:/Windows;"";', 'C:/Node', 'C:/Windows;C:/Node'],
    ['darwin', '/node/::/usr/bin:', '/node', '/usr/bin:/node'],
  ] as const)('puts bundled Node last on %s despite empty segments and trailing separators', (platform, PATH, node, expected) => {
    expect(buildLoginSpawn(platform, 'codex', { PATH, GAMACHINE_NODE_DIR: node })?.env.PATH).toBe(expected)
  })

  it('uses the Windows registry PATH from each sign-in invocation and preserves process-only entries', () => {
    const readPath = vi.fn().mockReturnValueOnce('C:/Windows;C:/User')
      .mockReturnValueOnce('C:/Windows;C:/User;C:/New')
    const env = { Path: 'C:/NODE;C:/Windows;C:/Extra', GAMACHINE_CLI_PREFIX: 'C:/Tools', GAMACHINE_NODE_DIR: 'C:/Node' }
    expect(buildLoginSpawn('win32', 'codex', env, readPath)?.env.Path).toBe('C:/Tools;C:/Windows;C:/User;C:/Extra;C:/Node')
    expect(buildLoginSpawn('win32', 'codex', env, readPath)?.env.Path).toBe('C:/Tools;C:/Windows;C:/User;C:/New;C:/Extra;C:/Node')
    expect(readPath).toHaveBeenCalledTimes(2)
  })

  it('matches both backend maps and the macOS PATH export', () => {
    const sourceFile = join(__dirname, '../../../Backend/app/routes/config_routes.py')
    const source = readFileSync(sourceFile, 'utf8')
    const readMap = (name: string) => {
      const body = source.match(new RegExp(`^${name} = \\{([\\s\\S]*?)^\\}`, 'm'))?.[1]
      expect(body).toBeDefined()
      return Object.fromEntries(Array.from(body!.matchAll(/"([^"]+)":\s*"([^"]+)"/g), match => [match[1], match[2]]))
    }
    expect(WINDOWS_LOGIN_CMDS).toEqual(readMap('_WINDOWS_LOGIN_CMDS'))
    expect(MAC_LOGIN_CMDS).toEqual(readMap('_MAC_LOGIN_CMDS'))
    expect(MAC_CLI_PATH).toBe(source.match(/^_MAC_CLI_PATH = '([^']+)'/m)?.[1])
  })

  it('keeps sign-in IPC calls and their output channels inaccessible remotely', () => {
    for (const channel of ['terminal-write', 'terminal-resize']) {
      expect(remoteIpcAllowed(channel, [{ id: 'cli-login.123' }])).toBe(false)
      expect(remoteIpcAllowed(channel, [{ id: 'workspace-terminal' }])).toBe(true)
    }
    expect(remoteIpcAllowed('cli-login-spawn', [{ family: 'codex' }])).toBe(false)
    expect(remoteIpcAllowed('cli-login-kill', [{ id: 'cli-login.123' }])).toBe(false)
    expect(remoteEventAllowed('terminal-data-cli-login.123')).toBe(false)
    expect(remoteEventAllowed('terminal-exit-cli-login.123')).toBe(false)
  })
})

describe('sign-in PTY ownership', () => {
  it.each([
    ['destroyed', []],
    ['render-process-gone', []],
    ['did-start-navigation', [{ isMainFrame: true, isSameDocument: false }]],
    ['did-start-navigation', [{}, 'app://./home.html', false, true]],
  ] as const)('cleans up the lost renderer on %s', (event, args) => {
    const owner = new EventEmitter()
    const unrelated = new EventEmitter()
    const killOwned = vi.fn()
    const killOther = vi.fn()
    watchLoginRenderer(owner, killOwned)
    watchLoginRenderer(unrelated, killOther)
    owner.emit(event, ...args)
    expect(killOwned).toHaveBeenCalledOnce()
    expect(killOther).not.toHaveBeenCalled()
  })

  it('ignores in-page and subframe navigation and wires cleanup to the spawning owner', () => {
    const owner = new EventEmitter()
    const killOwned = vi.fn()
    watchLoginRenderer(owner, killOwned)
    owner.emit('did-start-navigation', { isMainFrame: true, isSameDocument: true })
    owner.emit('did-start-navigation', { isMainFrame: false, isSameDocument: false })
    expect(killOwned).not.toHaveBeenCalled()
    const main = readFileSync(join(__dirname, '../main/background.ts'), 'utf8')
    expect(main).toContain('watchLoginRenderer(sender, () => killLoginPtys(sender))')
    expect(main).toContain('if (!owner || sender === owner) killLoginPty(id)')
  })
})

it('keeps the localized sign-in label used by the UI', () => {
  for (const lang of ['tr', 'en'] as const) {
    expect(translations[lang]['set.cli.login']).toBeTruthy()
    for (const key of ['models.login', 'mm.sub.needsLogin', 'mm.note.login']) {
      expect(Object.keys(translations[lang])).not.toContain(key)
    }
  }
})

function fakeIpc() {
  const listeners = new Map<string, (...args: unknown[]) => void>()
  const ipc = {
    invoke: vi.fn(async (_channel: string, _args: Record<string, unknown>) => ({ success: true })),
    on: vi.fn((channel: string, fn: (...args: unknown[]) => void) => {
      listeners.set(channel, fn)
      return () => { listeners.delete(channel) }
    }),
  }
  vi.stubGlobal('ipc', ipc)
  const emit = (channel: string, ...args: unknown[]) => listeners.get(channel)?.(...args)
  const calls = (channel: string) => ipc.invoke.mock.calls.filter(([name]) => name === channel)
  const lastId = () => calls('cli-login-spawn').at(-1)?.[1].id
  return { ipc, calls, emit, lastId, listeners }
}

const API = 'http://backend.test'
const token = 'session-token'
const onDoctorSettled = vi.fn()
const showToast = vi.fn()

function fakeHttp() {
  return {
    get: vi.fn(async (_url: string) => ({ data: { codex: { installed: true, loggedIn: true } } })),
    post: vi.fn(async (_url: string) => ({ data: { status: 'started' } })),
  }
}

function panelProps() {
  return {
    family: 'codex',
    refreshLogin: vi.fn(async (): Promise<boolean | null> => false),
    openExternalLogin: vi.fn(async (_family: string) => true),
    onClose: vi.fn(),
  }
}

beforeEach(() => {
  aktifDilAyarla('en')
  onDoctorSettled.mockClear()
  showToast.mockClear()
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  vi.restoreAllMocks()
  aktifDilAyarla('tr')
})

describe('CLI sign-in panel', () => {
  it('opens via the shared doctor action, streams terminal I/O, and refreshes before closing on success', async () => {
    vi.useFakeTimers()
    const { ipc, emit, lastId, calls } = fakeIpc()
    const http = fakeHttp()
    function Host() {
      const cli = useCliDoctor({ API, token, http, t: cevir, showToast, onDoctorSettled })
      return (
        <>
          <button onClick={() => { void cli.loginCli('codex') }}>Sign in</button>
          {cli.loginFamily && <CliLoginPanel family={cli.loginFamily} refreshLogin={cli.refreshLogin}
            onClose={cli.closeLogin} openExternalLogin={cli.openExternalLogin} />}
        </>
      )
    }

    render(<Host />)
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(screen.getByRole('dialog', { name: 'Codex' })).toBeTruthy()
    const id = lastId()
    expect(id).toMatch(/^cli-login\.[a-f0-9]{32}$/)
    expect(calls('cli-login-spawn')).toEqual([['cli-login-spawn', { id, family: 'codex', cols: 80, rows: 24 }]])
    expect(http.post).not.toHaveBeenCalled()

    act(() => { emit(`terminal-data-${id}`, 'Go to https://signin.example.test and enter ABCD.') })
    expect(screen.getByText(/ABCD/)).toBeTruthy()
    fireEvent(screen.getByRole('group', { name: 'Sign-in terminal' }), new CustomEvent('fake-terminal-input', { detail: 'ABCD\r' }))
    expect(ipc.invoke).toHaveBeenCalledWith('terminal-write', { id, data: 'ABCD\r' })

    await act(async () => { emit(`terminal-exit-${id}`, { exitCode: 1 }) })
    expect(http.get.mock.calls.filter(([url]) => url.includes('/cli-doctor'))).toEqual([
      [`${API}/cli-doctor?refresh=true`, { headers: { 'X-Session-Token': token } }],
    ])
    expect(onDoctorSettled).toHaveBeenCalledOnce()
    expect(screen.getByRole('status').textContent).toBe('Sign-in confirmed.')
    act(() => { vi.advanceTimersByTime(1199) })
    expect(screen.getByRole('dialog')).toBeTruthy()
    act(() => { vi.advanceTimersByTime(1) })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(calls('cli-login-kill')).toHaveLength(0)
  })

  it('fits the terminal and sends its dimensions when the panel resizes', () => {
    const { lastId, calls } = fakeIpc()
    render(<CliLoginPanel {...panelProps()} />)
    const host = screen.getByRole('group', { name: 'Sign-in terminal' })
    Object.defineProperties(host, { offsetWidth: { value: 700 }, offsetHeight: { value: 300 } })
    fit.mockClear()
    fireEvent(window, new Event('resize'))
    expect(fit).toHaveBeenCalledOnce()
    expect(calls('terminal-resize')).toEqual([['terminal-resize', { id: lastId(), cols: 97, rows: 31 }]])
  })

  it('closes after a zero exit with unknown sign-in state and reports neutral completion', async () => {
    vi.useFakeTimers()
    const { emit, lastId } = fakeIpc()
    const props = panelProps()
    props.refreshLogin.mockResolvedValue(null)
    render(<CliLoginPanel {...props} family="kimi" />)
    await act(async () => { emit('terminal-exit-' + lastId(), { exitCode: 0 }) })
    expect(screen.getByRole('status').textContent).toBe('Sign-in finished.')
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    act(() => { vi.advanceTimersByTime(1200) })
    expect(props.onClose).toHaveBeenCalledOnce()
  })

  it.each([
    [false, 'Sign-in was not completed.'],
    [null, 'Could not confirm sign-in.'],
  ] as const)('offers Retry and external fallback for measured state %s', async (loggedIn, message) => {
    const { calls, emit, lastId } = fakeIpc()
    const props = panelProps()
    props.refreshLogin.mockResolvedValue(loggedIn)
    render(<CliLoginPanel {...props} />)
    const first = lastId()
    await act(async () => { emit(`terminal-exit-${first}`, { exitCode: loggedIn === null ? 1 : 0 }) })
    expect(props.refreshLogin).toHaveBeenCalledExactlyOnceWith('codex')
    expect(screen.getByRole('status').textContent).toBe(message)
    expect(screen.getByRole('button', { name: 'Open in external terminal' })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(lastId()).not.toBe(first)
    expect(calls('cli-login-spawn')).toHaveLength(2)
    expect(calls('cli-login-kill')).toHaveLength(0)
    expect(screen.getByRole('status').textContent).toBe('Signing in…')
  })

  it('opens the legacy endpoint from a failed panel and closes after it starts', async () => {
    const { emit, lastId } = fakeIpc()
    const http = fakeHttp()
    function Host() {
      const cli = useCliDoctor({ API, token, http, t: cevir, showToast })
      return cli.loginFamily
        ? <CliLoginPanel family={cli.loginFamily} refreshLogin={async () => false}
          onClose={cli.closeLogin} openExternalLogin={cli.openExternalLogin} />
        : <button onClick={() => { void cli.loginCli('codex') }}>Sign in</button>
    }
    render(<Host />)
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await act(async () => { emit(`terminal-exit-${lastId()}`, { exitCode: 1 }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open in external terminal' })) })
    expect(http.post).toHaveBeenCalledExactlyOnceWith(`${API}/cli-login/codex`, null, { headers: { 'X-Session-Token': token } })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('cancels the running PTY and ignores later output and exit', async () => {
    const { ipc, emit, lastId, listeners } = fakeIpc()
    const props = panelProps()
    render(<CliLoginPanel {...props} />)
    const id = lastId()
    const cancel = screen.getByRole('button', { name: 'Cancel' })
    cancel.focus()
    await act(async () => { fireEvent.click(cancel) })
    expect(ipc.invoke).toHaveBeenCalledWith('cli-login-kill', { id })
    expect(screen.getByRole('status').textContent).toBe('Sign-in cancelled.')
    expect(listeners.size).toBe(0)
    await act(async () => { emit(`terminal-exit-${id}`, { exitCode: 1 }) })
    expect(props.refreshLogin).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true)
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    expect(props.onClose).toHaveBeenCalledOnce()
  })

  it('keeps Escape available after the terminal exits with the Cancel button focused', async () => {
    const { emit, lastId, calls } = fakeIpc()
    const props = panelProps()
    render(<CliLoginPanel {...props} />)
    screen.getByRole('button', { name: 'Cancel' }).focus()
    await act(async () => { emit(`terminal-exit-${lastId()}`, { exitCode: 1 }) })

    const dialog = screen.getByRole('dialog')
    expect(dialog.contains(document.activeElement)).toBe(true)
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    expect(props.onClose).toHaveBeenCalledOnce()
    expect(calls('cli-login-kill')).toHaveLength(0)
  })

  it.each([
    [false, 'Sign-in was not completed.'],
    [true, 'Sign-in confirmed.'],
  ] as const)('closes on window Escape after exit when the doctor reports %s', async (loggedIn, message) => {
    vi.useFakeTimers()
    const { emit, lastId, calls } = fakeIpc()
    const props = panelProps()
    props.refreshLogin.mockResolvedValue(loggedIn)

    function Host() {
      const [open, setOpen] = useState(true)
      return open ? <CliLoginPanel {...props} onClose={() => setOpen(false)} /> : null
    }

    render(<Host />)
    const cancel = screen.getByRole('button', { name: 'Cancel' })
    cancel.focus()
    expect(document.activeElement).toBe(cancel)
    await act(async () => { emit('terminal-exit-' + lastId(), { exitCode: 0 }) })
    expect(screen.getByRole('status').textContent).toBe(message)
    expect(cancel.isConnected).toBe(false)

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(calls('cli-login-kill')).toHaveLength(0)
  })

  it('kills the running PTY when Close unmounts the panel', () => {
    const { ipc, lastId, listeners } = fakeIpc()
    function Host() {
      const [open, setOpen] = useState(true)
      return open ? <CliLoginPanel {...panelProps()} onClose={() => setOpen(false)} /> : null
    }
    render(<Host />)
    const id = lastId()
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(ipc.invoke).toHaveBeenCalledWith('cli-login-kill', { id })
    expect(listeners.size).toBe(0)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('shows recovery actions if Electron cannot start the PTY', async () => {
    const { ipc, calls } = fakeIpc()
    ipc.invoke.mockResolvedValueOnce({ success: false })
    await act(async () => { render(<CliLoginPanel {...panelProps()} />) })
    expect(screen.getByRole('status').textContent).toBe('Could not open the sign-in terminal.')
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Open in external terminal' })).toBeTruthy()
    expect(calls('cli-login-kill')).toHaveLength(0)
  })
})

it.each([false, true])('uses the legacy POST without desktop IPC (remote shim: %s)', async remote => {
  if (remote) {
    fakeIpc()
    vi.spyOn(remoteTransport, 'isRemotePage').mockReturnValue(true)
  }
  const http = fakeHttp()
  const { result } = renderHook(() => useCliDoctor({ API, token, http, t: cevir, showToast }))
  await act(async () => { await result.current.loginCli('codex') })
  expect(http.post).toHaveBeenCalledExactlyOnceWith(`${API}/cli-login/codex`, null, { headers: { 'X-Session-Token': token } })
  expect(result.current.loginFamily).toBeNull()
})

it('never opens a panel or POSTs a family outside the CLI list', async () => {
  fakeIpc()
  const http = fakeHttp()
  const { result } = renderHook(() => useCliDoctor({ API, token, http, t: cevir, showToast }))
  await act(async () => { await result.current.loginCli('unknown') })
  expect(http.post).not.toHaveBeenCalled()
  expect(result.current.loginFamily).toBeNull()
})
