/**
 * Only actions that touch the screen make the computer live view live; clipboard, listings, window
 * state and zoom reads do not, and a run never pulls the user off the browser side of the Canlı tab.
 */
import { describe, expect, it, vi } from 'vitest'
import { ComputerLive, touchesScreen, type ComputerLiveDeps } from '../main/helpers/computer-use-live'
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
    newIndicator: vi.fn(), loadIndicator: vi.fn(), preload: 'preload.js',
    workAreas: () => ({ primary: { x: 0, y: 0, width: 1440, height: 900 }, all: [] }),
    shortcut: { register: vi.fn(() => true), unregister: vi.fn() },
    fs: { readFileSync: vi.fn(() => { throw new Error('ENOENT') }), writeFileSync: vi.fn() },
    focusMain: vi.fn(), now: () => state.now, mainVisible: () => true,
  }
  return { live: new ComputerLive(deps), deps }
}

describe('touchesScreen', () => {
  it.each([
    'computer_click', 'computer_double_click', 'computer_right_click', 'computer_type_text', 'computer_press_key',
    'computer_hotkey', 'computer_scroll', 'computer_drag', 'computer_set_value', 'computer_run_steps',
    'mcp__computer-use__computer_click', 'mcp__plugin_windows-computer-use_desktop__computer_hotkey',
  ])('%s reveals', tool => expect(touchesScreen(tool)).toBe(true))

  it.each([
    'computer_clipboard_read', 'computer_clipboard_write', 'computer_list_apps', 'computer_list_windows',
    'computer_window_state', 'computer_zoom', 'computer_screenshot', 'computer_describe', 'computer_unknown_thing',
    'mcp__x__computer_clipboard_write', 'click', 'computer_click_extra', '', null, undefined,
  ])('%s does not', tool => expect(touchesScreen(tool as any)).toBe(false))
})

describe('ComputerLive goes live on screen actions only', () => {
  it.each(['computer_clipboard_write', 'computer_list_apps', 'computer_list_windows', 'computer_window_state', 'computer_clipboard_read'])(
    '%s leaves the view idle', async tool => {
      const f = fixture(tool)
      await f.live.tick()
      expect(f.live.status().active).toBe(false)
      expect(f.deps.shortcut.register).not.toHaveBeenCalled()
    })

  it('a click, bare or in its mcp form, goes live', async () => {
    for (const tool of ['computer_click', 'mcp__computer-use__computer_click']) {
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
