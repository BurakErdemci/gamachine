import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import { describe, expect, it, vi } from 'vitest'
import { createFrameStrip, watchScreens } from '../main/helpers/computer-frame-window'

const electron = vi.hoisted(() => {
  const events = () => ({ on: vi.fn() })
  const strip = { setIgnoreMouseEvents: vi.fn(), setContentProtection: vi.fn(), showInactive: vi.fn(), show: vi.fn() }
  return {
    strip, BaseWindow: vi.fn(function () { return strip }), powerMonitor: events(), screen: events(),
    app: { ...events(), getPath: vi.fn(() => '.'), setPath: vi.fn(), requestSingleInstanceLock: () => true,
      whenReady: vi.fn(async () => {}), setAppUserModelId: vi.fn(), quit: vi.fn() },
    ipcMain: { handle: vi.fn() }, dialog: {}, shell: {}, systemPreferences: {},
    BrowserWindow: { getAllWindows: () => [] }, Notification: class { static isSupported = () => false },
  }
})
vi.mock('electron', () => electron)
vi.mock('electron-serve', () => ({ default: vi.fn() }))
vi.mock('electron-updater', () => ({ autoUpdater: {} }))
vi.mock('node-pty', () => ({ spawn: vi.fn() }))
vi.mock('../main/helpers/csp', () => ({ applyContentSecurityPolicy: vi.fn() }))
vi.mock('../main/helpers', () => ({
  createWindow: () => Object.assign(new EventEmitter(), { loadURL: () => new Promise(() => {}) }),
}))
vi.mock('net', async importOriginal => {
  const actual = await importOriginal<typeof import('net')>()
  return { ...actual, default: { ...actual, createServer: () => { throw new Error('no backend in this test') } } }
})

describe('native computer frame setup', () => {
  it('creates a click-through, non-focusable strip and shows it without activating it', () => {
    const strip = createFrameStrip()
    strip.show()
    expect(electron.BaseWindow).toHaveBeenCalledWith(expect.objectContaining({ focusable: false }))
    expect(electron.strip.setIgnoreMouseEvents).toHaveBeenCalledWith(true)
    expect(electron.strip.showInactive).toHaveBeenCalledOnce()
    expect(electron.strip.show).not.toHaveBeenCalled()
  })

  it('forwards display removal and locking to the live controller', () => {
    const live = { screensChanged: vi.fn(), screenLocked: vi.fn() }
    watchScreens(live)
    const fire = (event: string, on: typeof electron.screen.on) => {
      const listener = on.mock.calls.find(([name]) => name === event)?.[1]
      expect(listener).toBeTypeOf('function')
      listener()
    }
    fire('display-removed', electron.screen.on)
    fire('lock-screen', electron.powerMonitor.on)
    fire('unlock-screen', electron.powerMonitor.on)
    expect(live.screensChanged).toHaveBeenCalledOnce()
    expect(live.screenLocked.mock.calls).toEqual([[true], [false]])
  })

  it('registers the native watchers when the main window starts', async () => {
    electron.screen.on.mockClear()
    electron.powerMonitor.on.mockClear()
    const append = vi.spyOn(fs, 'appendFileSync').mockImplementation(() => {})
    vi.stubEnv('USE_DOCKER_BACKEND', 'false')
    const consoleMethods = { log: console.log, warn: console.warn, error: console.error }
    const events = ['exit', 'SIGTERM', 'uncaughtException', 'unhandledRejection'] as const
    const processEvents: EventEmitter = process
    const previous = events.map(event => processEvents.listeners(event))
    try {
      await import('../main/background')
      expect(electron.screen.on).toHaveBeenCalledWith('display-removed', expect.any(Function))
      expect(electron.powerMonitor.on).toHaveBeenCalledWith('lock-screen', expect.any(Function))
    } finally {
      events.forEach((event, i) => {
        for (const listener of processEvents.listeners(event)) {
          if (!previous[i].includes(listener)) processEvents.removeListener(event, listener as (...args: unknown[]) => void)
        }
      })
      Object.assign(console, consoleMethods)
      append.mockRestore()
      vi.unstubAllEnvs()
    }
  })
})
