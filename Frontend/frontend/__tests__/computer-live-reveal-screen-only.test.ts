/**
 * Only actions that touch the screen make the computer live view live; clipboard, listings, window
 * state and zoom reads do not, and a run never pulls the user off the browser side of the Canlı tab.
 */
import React from 'react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ComputerLive, READ_ONLY_TOOLS, SCREEN_TOOLS, touchesScreen, type ComputerLiveDeps } from '../main/helpers/computer-use-live'
import { mayRevealComputer } from '../renderer/lib/computerLiveReveal'

function fixture(tool: string | null) {
  const state = { now: 1000 }
  const deps: ComputerLiveDeps = {
    host: { running: true, socketPath: null, driverPath: () => 'unused', invoke: vi.fn() },
    http: { request: vi.fn(async () => ({ data: {
      active: true, conversation_id: 7, started_at: 1000,
      last: { tool, at: 1000, decision: 'allow' }, target: null,
    } })) },
    baseUrl: () => 'http://localhost:9', appToken: 'test-token', platform: 'darwin',
    userData: 'user', spawn: vi.fn(), windows: () => [],
    newIndicator: vi.fn(() => { throw new Error('no windows here') }), loadIndicator: vi.fn(), preload: 'preload.js',
    screens: () => { const primary = { id: 1, bounds: { x: 0, y: 0, width: 1440, height: 900 }, workArea: { x: 0, y: 0, width: 1440, height: 900 } }; return { primary, all: [primary] } },
    shortcut: { register: vi.fn(() => true), unregister: vi.fn() },
    fs: { readFileSync: vi.fn(() => { throw new Error('ENOENT') }), writeFileSync: vi.fn() },
    focusMain: vi.fn(), now: () => state.now,
  }
  return { live: new ComputerLive(deps), deps }
}

describe('touchesScreen', () => {
  it.each([
    'computer_click', 'computer_double_click', 'computer_right_click', 'computer_type_text', 'computer_press_key',
    'computer_hotkey', 'computer_scroll', 'computer_drag', 'computer_set_value', 'computer_run_steps',
    'computer_launch_app', 'computer_invoke_menu', 'computer_bring_to_front', 'mcp__computer-use__computer_launch_app',
    'mcp__computer-use__computer_click', 'mcp__plugin_windows-computer-use_desktop__computer_hotkey',
  ])('%s reveals', tool => expect(touchesScreen(tool)).toBe(true))

  it.each([
    'computer_clipboard_read', 'computer_clipboard_write', 'computer_list_apps', 'computer_list_windows',
    'computer_window_state', 'computer_zoom', 'computer_screenshot', 'computer_describe', 'computer_unknown_thing',
    'mcp__x__computer_clipboard_write', 'click', 'computer_click_extra', '', null, undefined,
  ])('%s does not', tool => expect(touchesScreen(tool as any)).toBe(false))
})

describe('the gate and the Python tool registry cannot drift apart', () => {
  // Backend/app/computer_use/policy.py registers every computer tool the agent can call.
  const policy = readFileSync(join(__dirname, '../../../Backend/app/computer_use/policy.py'), 'utf8')
  const registered = [...policy.matchAll(/^\s+"(computer_\w+)":\s*_tool\(/gm)].map(m => m[1])

  it('reads a believable registry', () => {
    expect(registered.length).toBeGreaterThanOrEqual(15)
    expect(registered).toContain('computer_click')
    expect(registered).toContain('computer_launch_app')
  })

  it('lists every registered tool in exactly one of the screen list and the read-only list', () => {
    const unlisted = registered.filter(t => !SCREEN_TOOLS.has(t) && !READ_ONLY_TOOLS.has(t))
    expect(unlisted).toEqual([])
    expect(registered.filter(t => SCREEN_TOOLS.has(t) && READ_ONLY_TOOLS.has(t))).toEqual([])
  })

  it('keeps no tool in a list that the registry no longer has', () => {
    for (const t of [...SCREEN_TOOLS, ...READ_ONLY_TOOLS]) expect(registered).toContain(t)
  })

  it('an unlisted tool never starts the view, a read-only one neither', () => {
    expect(touchesScreen('computer_brand_new_tool')).toBe(false)
    for (const t of READ_ONLY_TOOLS) expect(touchesScreen(t)).toBe(false)
    for (const t of SCREEN_TOOLS) expect(touchesScreen(t)).toBe(true)
  })
})

describe('ComputerLive goes live on screen actions only', () => {
  it.each(['computer_clipboard_write', 'computer_list_apps', 'computer_list_windows', 'computer_window_state', 'computer_clipboard_read'])(
    '%s leaves the view idle', async tool => {
      const f = fixture(tool)
      await f.live.tick()
      expect(f.live.status().active).toBe(false)
      expect(f.deps.shortcut.register).not.toHaveBeenCalled()
    })

  it('a click, a launch, a menu or a bring-to-front, bare or in its mcp form, goes live', async () => {
    for (const tool of ['computer_click', 'mcp__computer-use__computer_click', 'computer_launch_app', 'computer_invoke_menu', 'computer_bring_to_front']) {
      const f = fixture(tool)
      await f.live.tick()
      expect(f.live.status().active).toBe(true)
      f.live.shutdown()
    }
  })
})

describe('mayRevealComputer', () => {
  it('refuses only while the browser side of the Canlı tab is open', () => {
    expect(mayRevealComputer({ open: true, tab: 'canli', side: 'tarayici' })).toBe(false)
    expect(mayRevealComputer({ open: true, tab: 'canli', side: 'bilgisayar' })).toBe(true)
    expect(mayRevealComputer({ open: true, tab: 'dosyalar', side: 'tarayici' })).toBe(true)
    expect(mayRevealComputer({ open: false, tab: 'canli', side: 'tarayici' })).toBe(true)
  })
})

// ---- Home level: the guard in home.tsx's computer tracker, rendered. ----
vi.mock('../renderer/hooks/home/useFileSystem', async () => {
  const actual: any = await vi.importActual('../renderer/hooks/home/useFileSystem')
  return { ...actual, useFileSystem: (...a: any[]) => ({ ...actual.useFileSystem(...a), workspacePath: '/ws', savedWorkspacePath: '/ws' }) }
})
vi.mock('axios', () => {
  const offline = vi.fn(async () => { throw new Error('offline') })
  return { default: { get: offline, post: offline, put: offline, delete: offline, patch: offline, defaults: { headers: { common: {} } }, isAxiosError: () => false }, isAxiosError: () => false }
})

const COMPUTER_STATUS = { available: true, running: false, platform: 'win32', settings: { enabled: true, grants: [] }, permissions: { accessibility: true, screen: 'granted' } }

// home.tsx reads window.ipc once, when the module loads, so every mount shares this one object.
const listeners = new Map<string, Set<(p: unknown) => void>>()
const ipcStub = {
  invoke: async (c: string, req?: any) => {
    if (c === 'get-backend-base-url') return 'http://x'
    if (c === 'app-token-get') return 'tok'
    if (c === 'remote-control') return { ok: false, code: 'no_desktop' }
    if (c === 'computer-use') return COMPUTER_STATUS
    if (c === 'browser-live') return req?.op === 'settings' ? { enabled: true } : {}
    return undefined
  },
  on: (c: string, cb: (p: unknown) => void) => {
    const set = listeners.get(c) ?? new Set<(p: unknown) => void>()
    set.add(cb); listeners.set(c, set)
    return () => { set.delete(cb) }
  },
}

/** Home with both live sides on; `emit` plays an event of the computer-use-live channel. */
async function mountHome() {
  vi.stubGlobal('ipc', ipcStub)
  const Home = (await import('../renderer/pages/home')).default
  render(React.createElement(Home))
  await waitFor(() => expect(document.querySelector('#ws-tab-canli')).not.toBeNull(), { timeout: 20000 })
  return { emit: (payload: unknown) => act(() => { for (const cb of [...(listeners.get('computer-use-live') ?? [])]) cb(payload) }) }
}
const selectedTabs = () => Array.from(document.querySelectorAll('.ws-tabs [role="tab"]')).filter(el => el.getAttribute('aria-selected') === 'true').map(el => el.id)
const liveSide = (side: string) => document.getElementById(`live-tab-${side}`)!.getAttribute('aria-selected')

describe('Home: a computer run and the Canlı tab', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals() })

  it('never pulls the user off the browser side of the Canlı tab', async () => {
    const { emit } = await mountHome()
    fireEvent.click(document.getElementById('ws-tab-canli')!)
    await waitFor(() => expect(document.getElementById('live-tab-tarayici')).not.toBeNull())
    fireEvent.click(document.getElementById('live-tab-tarayici')!)
    expect(liveSide('tarayici')).toBe('true')
    emit({ active: true, conversationId: 7 })
    expect(selectedTabs()).toEqual(['ws-tab-canli'])
    expect(liveSide('tarayici')).toBe('true')
    expect(liveSide('bilgisayar')).toBe('false')
  }, 90000)

  it('leaves the user on their tab when a run starts, and stands on the computer once they open Canlı', async () => {
    const { emit } = await mountHome()
    expect(selectedTabs()).toEqual(['ws-tab-dosyalar'])
    emit({ active: true, conversationId: 7 })
    expect(selectedTabs()).toEqual(['ws-tab-dosyalar'])
    fireEvent.click(document.getElementById('ws-tab-canli')!)
    expect(liveSide('bilgisayar')).toBe('true')
  }, 90000)
})
