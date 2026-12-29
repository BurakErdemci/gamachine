import fs from 'node:fs'
import path from 'node:path'
import Module from 'node:module'
import { EventEmitter } from 'node:events'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const handlers = new Map<string, (...args: any[]) => Promise<string>>()
const loadURL = vi.fn(async () => {})
const createWindow = vi.fn(() => ({ on: vi.fn(), loadURL }))
const menu = { buildFromTemplate: vi.fn(), setApplicationMenu: vi.fn() }
const startCommandServer = vi.fn(async () => ({ port: 49154 }))
const get = vi.fn()
const spawn = vi.fn()
const port = 49153

vi.mock('electron', () => ({
  app: {
    getPath: () => path.join(__dirname, '..'),
    getAppPath: () => path.join(__dirname, '..'),
    setPath: vi.fn(), requestSingleInstanceLock: () => true, quit: vi.fn(), on: vi.fn(),
    whenReady: async () => {}, setAppUserModelId: vi.fn(),
  },
  ipcMain: { handle: (channel: string, handler: (...args: any[]) => Promise<string>) => handlers.set(channel, handler) },
  dialog: {}, shell: {}, BrowserWindow: { getAllWindows: () => [] },
}))
vi.mock('electron-serve', () => ({ default: vi.fn() }))
vi.mock('electron-updater', () => ({ autoUpdater: {} }))
vi.mock('node-pty', () => ({ spawn: vi.fn() }))
vi.mock('axios', () => ({ default: { get } }))
vi.mock('child_process', async importOriginal => {
  const actual = await importOriginal<typeof import('child_process')>()
  return { ...actual, spawn, default: { ...actual, spawn } }
})
vi.mock('net', () => ({
  default: {
    createServer: () => ({
      listen: (_port: number, _host: string, callback: () => void) => callback(),
      address: () => ({ port }),
      close: (callback: () => void) => callback(),
      on: vi.fn(),
    }),
  },
}))
vi.mock('../main/helpers', () => ({ createWindow }))
vi.mock('../main/helpers/ipc-trust', () => ({
  isOwnFrame: (event: { senderFrame?: { url: string } }) => event.senderFrame?.url === 'app://./home',
  isTrustedRoot: () => true,
}))
vi.mock('../main/helpers/csp', () => ({ applyContentSecurityPolicy: vi.fn() }))
vi.mock('../main/helpers/remote-control', () => ({ createRemoteControl: () => ({ start: vi.fn() }) }))
vi.mock('../main/helpers/computer-use', () => ({ ComputerUseHost: class { beginPolling() {} } }))
vi.mock('../main/helpers/computer-use-live', () => ({
  ComputerLive: class { beginPolling() {} },
  hideOrMinimize: vi.fn(),
}))
vi.mock('../main/helpers/browser-host', () => ({ BrowserHost: class { setRuntime() {} beginPolling() {} } }))
vi.mock('../main/helpers/browser-server', () => ({ startCommandServer }))

const own = { senderFrame: { url: 'app://./home' }, sender: {} }
const processEvents = ['exit', 'SIGTERM', 'uncaughtException', 'unhandledRejection'] as const
const processEmitter: EventEmitter = process
const originalListeners = new Map(processEvents.map(event => [event, processEmitter.listeners(event)]))
const originalConsole = { log: console.log, warn: console.warn, error: console.error }

beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  handlers.clear()
  vi.stubEnv('USE_DOCKER_BACKEND', 'false')
  vi.stubEnv('NODE_ENV', 'test')
  vi.useFakeTimers()
  const backend = path.resolve(__dirname, '../../../Backend')
  const script = path.join(backend, 'app', 'main.py')
  const python = process.platform === 'win32'
    ? path.join(backend, 'venv', 'Scripts', 'python.exe')
    : path.join(backend, 'venv', 'bin', 'python3')
  const exists = fs.existsSync
  // The child is mocked. Its startup must also work on CI without a backend venv.
  vi.spyOn(fs, 'existsSync').mockImplementation(file => file === script || file === python || exists(file))
  vi.spyOn(fs, 'appendFileSync').mockImplementation(() => {})
  // The menu is the one eager Electron require() on the startup path.
  const loader = Module as typeof Module & { _load: (id: string, ...args: unknown[]) => unknown }
  const load = loader._load
  vi.spyOn(loader, '_load').mockImplementation(function (this: typeof Module, id, ...args) {
    return id === 'electron' ? { Menu: menu } : load.call(this, id, ...args)
  })
})

afterEach(() => {
  for (const event of processEvents) {
    for (const listener of processEmitter.listeners(event)) {
      if (!originalListeners.get(event)?.includes(listener)) processEmitter.off(event, listener as (...args: any[]) => void)
    }
  }
  Object.assign(console, originalConsole)
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
  vi.useRealTimers()
})

async function launch() {
  const child = Object.assign(new EventEmitter(), {
    pid: undefined as number | undefined,
    exitCode: null as number | null,
    signalCode: null as NodeJS.Signals | null,
  })
  spawn.mockReturnValue(child)
  let answer = () => {}
  let healthRequested = () => {}
  const firstHealthRequest = new Promise<void>(resolve => { healthRequested = resolve })
  get.mockImplementation((_url, { signal }: { signal?: AbortSignal }) => new Promise((resolve, reject) => {
    const abort = () => reject(new Error('Health request aborted'))
    signal?.addEventListener('abort', abort, { once: true })
    answer = () => {
      signal?.removeEventListener('abort', abort)
      resolve({ data: { status: 'ok', service: 'gamachine' } })
    }
    healthRequested()
  }))
  await import('../main/background')
  await firstHealthRequest
  expect(createWindow).toHaveBeenCalledTimes(1)
  expect(loadURL).toHaveBeenCalledTimes(1)
  expect(get).toHaveBeenCalledWith(`http://127.0.0.1:${port}/health`, expect.objectContaining({ timeout: 500 }))
  let result: string | Error | undefined
  const pending = handlers.get('get-backend-base-url')!(own).then(
    url => { result = url },
    error => { result = error },
  )
  await vi.advanceTimersByTimeAsync(0)
  expect(result).toBeUndefined()
  expect(startCommandServer).not.toHaveBeenCalled()
  return { child, answer, pending, result: () => result }
}

it('opens the window while health is pending and starts the browser host after health succeeds', async () => {
  const { child, answer, pending, result } = await launch()
  child.pid = 42
  answer()
  await pending
  expect(result()).toBe(`http://127.0.0.1:${port}`)
  expect(startCommandServer).toHaveBeenCalledTimes(1)
})

it.each([
  ['spawn error', /could not start.*ENOENT/i],
  ['exit code', /exited.*code 7/i],
  ['signal', /exited.*SIGTERM/i],
] as const)('refuses the waiting page immediately after a backend %s', async (failure, message) => {
  const { child, result } = await launch()
  if (failure === 'spawn error') {
    child.emit('error', new Error('spawn ENOENT'))
  } else {
    child.pid = 42
    child.exitCode = failure === 'exit code' ? 7 : null
    child.signalCode = failure === 'signal' ? 'SIGTERM' : null
    child.emit('exit', child.exitCode, child.signalCode)
  }
  // No health answer and no virtual time elapsed since the event.
  await vi.advanceTimersByTimeAsync(0)
  expect(result()).toBeInstanceOf(Error)
  expect((result() as Error).message).toMatch(message)
  expect(startCommandServer).not.toHaveBeenCalled()
})
