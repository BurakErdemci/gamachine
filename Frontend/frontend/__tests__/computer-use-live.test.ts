import { EventEmitter } from 'events'
import { ComputerFrame } from '../main/helpers/computer-frame'
import path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ComputerLive, HALT_SHORTCUT, IDLE_MS, pickWindow, PLATE_OUT_MS, FRONT_MS, type ComputerLiveDeps } from '../main/helpers/computer-use-live'

const READ_ONLY = new Set(['get_window_state', 'list_windows'])
const SOCKET = '/private/cua/d-1.sock'

function activeBody(over: Record<string, unknown> = {}, target: Record<string, unknown> = {}) {
  const at = Date.now()
  return {
    active: true, conversation_id: 7, started_at: at - 5000,
    last: { tool: 'computer_click', bundle_id: 'com.apple.TextEdit', app_name: 'TextEdit', pid: 4242, window_id: 55, at, decision: 'allow' },
    target: { bundle_id: 'com.apple.TextEdit', app_name: 'TextEdit', pid: 4242, window_id: 55, ...target },
    ...over,
  }
}
const INACTIVE = { active: false, conversation_id: null, started_at: null, last: null, target: null }

function fixture(options: { platform?: string; saved?: string; panel?: boolean } = {}) {
  const state = { activity: INACTIVE as any, windows: null as any, hold: false, holdList: false, held: [] as Array<() => void> }
  const rpc: any[] = []
  const children: any[] = []
  const host = { running: true, socketPath: SOCKET as string | null, driverPath: () => '/app/cua/cua-driver',
    invoke: vi.fn(async (_req: unknown): Promise<unknown> => ({ halted: true })) }
  const http = { request: vi.fn(async (_config: any) => ({ data: state.activity })) }
  const reply = (msg: any) => {
    if (msg.method === 'initialize') return { protocolVersion: '2024-11-05', capabilities: {} }
    if (msg.params?.name === 'list_windows') {
      return state.windows ?? { content: [{ type: 'text', text: JSON.stringify({ windows: [
        { window_id: 3, pid: 4242, z_index: 0, is_on_screen: false },
        { window_id: 9, pid: 4242, z_index: 2, is_on_screen: true },
        { window_id: 8, pid: 4242, z_index: 5, is_on_screen: true },
      ] }) }] }
    }
    return { content: [{ type: 'text', text: 'state' }, { type: 'image', data: 'iVBORw0KGgo=', mimeType: 'image/png' }] }
  }
  const spawn = vi.fn((_command: string, _args: string[], _options: any) => {
    const child: any = new EventEmitter()
    child.stdout = new EventEmitter()
    child.stderr = new EventEmitter()
    child.stdin = Object.assign(new EventEmitter(), {
      write: vi.fn((line: string) => {
        const msg = JSON.parse(line)
        rpc.push(msg)
        if (msg.id !== undefined) {
          const respond = () => child.stdout.emit('data', Buffer.from(JSON.stringify({ jsonrpc: '2.0', id: msg.id, result: reply(msg) }) + '\n'))
          if ((state.hold && msg.params?.name === 'get_window_state') || (state.holdList && msg.params?.name === 'list_windows')) state.held.push(respond)
          else queueMicrotask(respond)
        }
        return true
      }),
    })
    child.kill = vi.fn(() => { queueMicrotask(() => child.emit('exit', null, 'SIGTERM')); return true })
    children.push(child)
    return child
  })
  const main = { isDestroyed: () => false, webContents: { send: vi.fn() } }
  const indicators: any[] = []
  const newIndicator = vi.fn((opts: Record<string, unknown>) => {
    const win: any = new EventEmitter()
    win.options = opts
    win.destroyed = false
    win.isDestroyed = () => win.destroyed
    win.webContents = { send: vi.fn(), on: vi.fn() }
    win.setBounds = vi.fn()
    win.setContentProtection = vi.fn()
    win.close = vi.fn(() => { win.destroyed = true; win.emit('closed') })
    win.showInactive = vi.fn()
    win.moveTop = vi.fn()
    win.setIgnoreMouseEvents = vi.fn()
    win.getPosition = () => [400, 300]
    win.setAlwaysOnTop = vi.fn()
    win.setVisibleOnAllWorkspaces = vi.fn()
    indicators.push(win)
    return win
  })
  const shortcut = { register: vi.fn((_accelerator: string, _callback: () => void) => true), unregister: vi.fn() }
  const fs = {
    readFileSync: vi.fn(() => { if (options.saved === undefined) throw new Error('ENOENT'); return options.saved }),
    writeFileSync: vi.fn(),
  }
  const log = vi.fn()
  const onHalt = vi.fn()
  const deps: ComputerLiveDeps = {
    host, http, baseUrl: () => 'http://127.0.0.1:9', appToken: 'app-token-secret', platform: options.platform ?? 'darwin',
    userData: '/user', spawn: spawn as any,
    windows: () => [main, ...indicators.filter(w => !w.destroyed)],
    newIndicator, loadIndicator: vi.fn(async () => {}), preload: '/app/preload.js',
    screens: () => { const primary = { id: 1, bounds: { x: 0, y: 25, width: 1440, height: 875 }, workArea: { x: 0, y: 25, width: 1440, height: 875 } }; return { primary, all: [primary] } },
    shortcut, fs, focusMain: vi.fn(), now: () => Date.now(), setTimeout, clearTimeout, log, onHalt,
  }
  const live = new ComputerLive(deps)
  // Most cases watch the Computer tab at its higher frame rate.
  if (options.panel !== false) void live.invoke({ op: 'panel-visible', visible: true })
  const frames = () => main.webContents.send.mock.calls.filter(([, p]: any) => typeof p.frame === 'string')
  const windowCalls = () => rpc.filter(m => m.method === 'tools/call')
  return { live, deps, log, onHalt, state, rpc, children, host, http, spawn, main, indicators, shortcut, fs, frames, windowCalls }
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe('computer-use-live: idle', () => {
  it('polls the activity route with the app token and shows nothing while inactive', async () => {
    const f = fixture()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(3100)
    expect(f.http.request).toHaveBeenCalledTimes(7)
    expect(f.http.request.mock.calls[0][0]).toMatchObject({
      method: 'get', url: 'http://127.0.0.1:9/computer-use/activity', headers: { 'X-Session-Token': 'app-token-secret' },
    })
    expect(f.spawn).not.toHaveBeenCalled()
    expect(f.indicators).toHaveLength(0)
    expect(f.shortcut.register).not.toHaveBeenCalled()
    f.live.shutdown()
  })

  it('does not even ask the backend while the driver is stopped', async () => {
    const f = fixture()
    f.host.running = false
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(2100)
    expect(f.http.request).not.toHaveBeenCalled()
    expect(f.spawn).not.toHaveBeenCalled()
    f.live.shutdown()
  })

  it('a failing activity request is no news, not a crash', async () => {
    const f = fixture()
    f.http.request.mockRejectedValue(new Error('backend down'))
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(2100)
    expect(f.http.request).toHaveBeenCalledTimes(5)
    expect(f.indicators).toHaveLength(0)
    f.live.shutdown()
  })
})

describe('computer-use-live: active', () => {
  it('opens a non-activating always-on-top indicator, registers the shortcut and captures ~8 fps', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(10)
    expect(f.indicators).toHaveLength(1)
    expect(f.indicators[0].options).toMatchObject({
      frame: false, transparent: true, alwaysOnTop: true, skipTaskbar: true, show: false, type: 'panel',
      x: (1440 - 620) / 2, y: 25 + 10, width: 620, height: 64, webPreferences: { preload: '/app/preload.js' },
    })
    expect(f.indicators[0].setVisibleOnAllWorkspaces).toHaveBeenCalledWith(true, { visibleOnFullScreen: true, skipTransformProcessType: true })
    f.indicators[0].emit('ready-to-show')
    expect(f.indicators[0].showInactive).toHaveBeenCalled()
    expect(f.deps.loadIndicator).toHaveBeenCalledWith(f.indicators[0])
    expect(f.shortcut.register).toHaveBeenCalledWith(HALT_SHORTCUT, expect.any(Function))
    expect(HALT_SHORTCUT).toBe('CommandOrControl+Shift+Escape')

    const before = f.frames().length
    await vi.advanceTimersByTimeAsync(1000)
    const perSecond = f.frames().length - before
    expect(perSecond).toBeGreaterThanOrEqual(7)
    expect(perSecond).toBeLessThanOrEqual(9)
    const [, payload] = f.frames().at(-1)!
    expect(payload).toMatchObject({ active: true, conversationId: 7, frame: 'data:image/png;base64,iVBORw0KGgo=',
      last: { tool: 'computer_click', app_name: 'TextEdit' } })
    expect(typeof payload.startedAt).toBe('number')
    expect(typeof payload.at).toBe('number')
    expect(f.indicators[0].webContents.send.mock.calls.filter(([, p]: any) => typeof p.frame === 'string')).toEqual(f.frames())
    expect(f.spawn).toHaveBeenCalledTimes(1)
    f.live.shutdown()
  })

  it('Stop from a card halts the chat of that card, also when another chat has the computer by now', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(10)
    f.host.invoke.mockClear()
    await f.live.invoke({ op: 'halt', conversationId: 4 })
    expect(f.host.invoke.mock.calls).toEqual([[{ op: 'halt', conversationId: 4 }]])
    expect(f.onHalt).not.toHaveBeenCalled()
    expect(f.live.status()).toMatchObject({ active: true, conversationId: 7 })
    await f.live.invoke({ op: 'halt', conversationId: 7 })
    expect(f.live.status()).toMatchObject({ active: false })
    f.live.shutdown()
  })

  it('takes frames for a card in the chat only while one is on screen', async () => {
    const f = fixture({ panel: false })
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(10)
    f.indicators[0].emit('closed')
    const during = async () => { const before = f.frames().length; await vi.advanceTimersByTimeAsync(1500); return f.frames().length - before }
    expect(await during()).toBe(0)
    await f.live.invoke({ op: 'card-visible', visible: true })
    expect(await during()).toBeGreaterThan(0)
    await f.live.invoke({ op: 'card-visible', visible: false })
    await vi.advanceTimersByTimeAsync(300)
    expect(await during()).toBe(0)
    f.live.shutdown()
  })

  it('spawns one MCP proxy on the host socket with a minimal, secret-free environment', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    const [command, args, options] = f.spawn.mock.calls[0]
    expect(command).toBe('/app/cua/cua-driver')
    expect(args).toEqual(['mcp', '--embedded', '--socket', SOCKET])
    const env = options.env as Record<string, string>
    for (const key of Object.keys(env)) {
      expect(['PATH', 'HOME', 'TMPDIR'].includes(key) || key.startsWith('CUA_DRIVER_') || key === 'DO_NOT_TRACK').toBe(true)
    }
    expect(JSON.stringify(env)).not.toContain('app-token-secret')
    expect(env.CUA_DRIVER_RS_HOME).toBe(path.join('/user', 'cua', 'home'))
    expect(f.rpc[0]).toMatchObject({ method: 'initialize' })
    expect(f.rpc[1]).toEqual({ jsonrpc: '2.0', method: 'notifications/initialized' })
    f.live.shutdown()
  })

  it('calls only read-only driver tools, without the accessibility tree, at 480 px', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(2000)
    expect(f.windowCalls().length).toBeGreaterThan(5)
    for (const call of f.windowCalls()) expect(READ_ONLY.has(call.params.name)).toBe(true)
    expect(f.windowCalls()[0].params).toEqual({ name: 'get_window_state',
      arguments: { pid: 4242, window_id: 55, include_accessibility_tree: false, display_only: true, max_dimension: 480 } })
    f.live.shutdown()
  })

  it('without a window id, looks the window up once and mirrors the on-screen frontmost one', async () => {
    const f = fixture()
    f.state.activity = activeBody({}, { window_id: null })
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(1000)
    const names = f.windowCalls().map(c => c.params.name)
    expect(names[0]).toBe('list_windows')
    expect(names.filter(n => n === 'list_windows')).toHaveLength(1)
    expect(f.windowCalls()[1].params.arguments).toMatchObject({ pid: 4242, window_id: 8 })
    f.live.shutdown()
  })

  it('stops capturing, kills its proxy, closes the indicator and drops the shortcut after 10 s idle', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(1500)
    f.state.activity = INACTIVE
    await vi.advanceTimersByTimeAsync(IDLE_MS - 2000)
    expect(f.children[0].kill).not.toHaveBeenCalled()
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    // Last seen active at the 1 s poll; the first poll more than 10 s later (12 s) goes idle.
    await vi.advanceTimersByTimeAsync(3000)
    expect(f.children[0].kill).toHaveBeenCalledWith('SIGTERM')
    expect(f.indicators[0].close).toHaveBeenCalled()
    expect(f.shortcut.unregister).toHaveBeenCalledWith(HALT_SHORTCUT)
    expect(f.main.webContents.send.mock.calls.at(-1)![1]).toMatchObject({ active: false, frame: null })
    const calls = f.windowCalls().length
    await vi.advanceTimersByTimeAsync(3000)
    expect(f.windowCalls()).toHaveLength(calls)
    f.live.shutdown()
  })

  it('ends live presence on the next poll when the backend explicitly ends the turn', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    expect(f.children).toHaveLength(1)
    expect(f.indicators).toHaveLength(1)
    f.state.activity = { ...INACTIVE, ended: true }
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.children[0].kill).toHaveBeenCalledWith('SIGTERM')
    expect(f.indicators[0].close).toHaveBeenCalledOnce()
    expect(f.shortcut.unregister).toHaveBeenCalledWith(HALT_SHORTCUT)
    expect(f.main.webContents.send.mock.calls.at(-1)![1]).toMatchObject({ active: false, frame: null })
    const calls = f.windowCalls().length
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.windowCalls()).toHaveLength(calls)
    f.live.shutdown()
  })

  it('keeps the idle timeout for an inactive poll without an explicit turn end', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    f.state.activity = { ...INACTIVE, ended: false }
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.children[0].kill).not.toHaveBeenCalled()
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    expect(f.shortcut.unregister).not.toHaveBeenCalled()
    expect(f.live.status().active).toBe(true)
    await vi.advanceTimersByTimeAsync(IDLE_MS + 1000)
    expect(f.children[0].kill).toHaveBeenCalledWith('SIGTERM')
    expect(f.indicators[0].close).toHaveBeenCalledOnce()
    f.live.shutdown()
  })

  it('goes idle at once when the driver stops', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    f.host.running = false
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.children[0].kill).toHaveBeenCalled()
    expect(f.indicators[0].close).toHaveBeenCalled()
    expect(f.shortcut.unregister).toHaveBeenCalled()
    f.live.shutdown()
  })

  it('restarts its proxy when the host socket changes', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    f.host.socketPath = '/private/cua/d-2.sock'
    await vi.advanceTimersByTimeAsync(500)
    expect(f.children[0].kill).toHaveBeenCalled()
    expect(f.spawn).toHaveBeenCalledTimes(2)
    expect(f.spawn.mock.calls[1][1]).toEqual(['mcp', '--embedded', '--socket', '/private/cua/d-2.sock'])
    f.live.shutdown()
  })

  it('does not capture without a target window pid', async () => {
    const f = fixture()
    f.state.activity = activeBody({ target: null })
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.indicators).toHaveLength(1)
    expect(f.spawn).not.toHaveBeenCalled()
    f.live.shutdown()
  })
})

describe('computer-use-live: activity ownership', () => {
  it('starts from a screen action followed by a read and uses the foreground lifetime', async () => {
    const f = fixture({ panel: false })
    const body = activeBody()
    const start = body.last.at - 100
    f.state.activity = {
      ...body, last_screen: { ...body.last, at: start, tool: 'computer_type_text', foreground: true },
      last: { ...body.last, tool: 'computer_window_state' },
      foreground: { tool: 'computer_type_text', start_at: start, end_at: null, expires_at: start + 135_000 },
    }
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(FRONT_MS + 1000)
    expect(f.live.status()).toMatchObject({ active: true, front: true, frontTool: 'computer_type_text' })
    expect(f.indicators).toHaveLength(1)
    f.state.activity.foreground.end_at = Date.now()
    await vi.advanceTimersByTimeAsync(FRONT_MS - 500)
    expect(f.live.status().front).toBe(true)
    await vi.advanceTimersByTimeAsync(500)
    expect(f.live.status().front).toBe(false)
    f.live.shutdown()
  })

  it('legacy foreground status and Stop suppression belong to the same conversation', async () => {
    const f = fixture({ panel: false })
    const first = activeBody()
    f.state.activity = { ...first, last: { ...first.last, foreground: true } }
    await f.live.tick()
    expect(f.live.status().front).toBe(true)
    await vi.advanceTimersByTimeAsync(500)
    f.state.activity = activeBody({ conversation_id: 8 })
    await f.live.tick()
    expect(f.live.status()).toMatchObject({ conversationId: 8, front: false })
    await f.live.halt()
    await f.live.tick()
    expect(f.live.isLive()).toBe(false)
    f.state.activity = first
    await f.live.tick()
    expect(f.live.status()).toMatchObject({ conversationId: 7, active: true })
    f.live.shutdown()
  })

  it('does not arm at foreground expiry with the pointer the agent left on Stop', async () => {
    const f = fixture({ panel: false })
    let point = { x: 700, y: 45 }
    f.deps.cursor = () => point
    const body = activeBody()
    f.state.activity = { ...body, last: { ...body.last, foreground: true } }
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(FRONT_MS + 200)
    const mouse = f.indicators[0].setIgnoreMouseEvents
    expect(f.live.status().front).toBe(false)
    expect(mouse.mock.calls).toEqual([[true]])
    point = { x: 710, y: 45 }
    await vi.advanceTimersByTimeAsync(80)
    point = { x: 720, y: 45 }
    await vi.advanceTimersByTimeAsync(80)
    expect(mouse.mock.calls).toEqual([[true], [false]])
    f.live.shutdown()
  })

  it('keeps answering a hand that rests on Stop while the agent goes on in the background', async () => {
    const f = fixture({ panel: false })
    let point = { x: 700, y: 45 }
    f.deps.cursor = () => point
    const body = activeBody()
    f.state.activity = body
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(600)
    for (const x of [710, 720, 720]) { point = { x, y: 45 }; await vi.advanceTimersByTimeAsync(80) }
    const mouse = f.indicators[0].setIgnoreMouseEvents
    expect(mouse.mock.calls.at(-1)).toEqual([false])
    for (let i = 1; i <= 4; i++) {
      f.state.activity = { ...body, last: { ...body.last, at: body.last.at + i * 700 } }
      await vi.advanceTimersByTimeAsync(700)
    }
    expect(mouse.mock.calls.at(-1)).toEqual([false])
    expect(mouse.mock.calls).toHaveLength(2)
    f.live.shutdown()
  })

  it('closes a plate with a failed navigation and retries at a bounded pace', async () => {
    const f = fixture({ panel: false })
    vi.mocked(f.deps.loadIndicator).mockRejectedValueOnce(new Error('page broken'))
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.indicators).toHaveLength(1)
    expect(f.indicators[0].close).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.indicators).toHaveLength(2)
    f.indicators[1].emit('ready-to-show')
    expect(f.indicators[1].showInactive).toHaveBeenCalledOnce()
    f.live.shutdown()
  })
})

describe('computer-use-live: halt and ops', () => {
  it("'halt' forwards to the host's halt op for the active conversation and goes idle", async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    expect(await f.live.invoke({ op: 'halt' })).toEqual({ halted: true })
    expect(f.host.invoke).toHaveBeenCalledWith({ op: 'halt', conversationId: 7 })
    // The page is told first and fades; then its window goes.
    expect(f.indicators[0].webContents.send.mock.calls.at(-1)[1]).toMatchObject({ active: false })
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(PLATE_OUT_MS)
    expect(f.indicators[0].close).toHaveBeenCalled()
    expect(f.children[0].kill).toHaveBeenCalled()
    // The backend still reports the pre-halt action for a while: it must not bring the indicator back.
    await vi.advanceTimersByTimeAsync(3000)
    expect(f.indicators).toHaveLength(1)
    // A newer action (the user's next turn) does.
    f.state.activity = activeBody()
    f.state.activity.last.at = Date.now() + 1
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.indicators).toHaveLength(2)
    f.live.shutdown()
  })

  it('the global shortcut calls the same halt', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    const callback = f.shortcut.register.mock.calls[0][1]
    callback()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.host.invoke).toHaveBeenCalledWith({ op: 'halt', conversationId: 7 })
    expect(f.onHalt).toHaveBeenCalledTimes(1)
    expect(f.shortcut.unregister).toHaveBeenCalledWith(HALT_SHORTCUT)
    f.live.shutdown()
  })

  it('halt with nothing active asks nobody but still stops the agent browser', async () => {
    const f = fixture()
    expect(await f.live.invoke({ op: 'halt' })).toEqual({ error: 'Computer use is not active.' })
    expect(f.host.invoke).not.toHaveBeenCalled()
    expect(f.onHalt).toHaveBeenCalledTimes(1)
  })

  it("'halted' only forgets the run it names and never calls the host", async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    expect(await f.live.invoke({ op: 'halted', conversationId: 8 })).toEqual({ halted: true })
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    expect(await f.live.invoke({ op: 'halted', conversationId: 7 })).toEqual({ halted: true })
    await vi.advanceTimersByTimeAsync(PLATE_OUT_MS)
    expect(f.indicators[0].close).toHaveBeenCalled()
    expect(f.host.invoke).not.toHaveBeenCalled()
    expect(f.onHalt).toHaveBeenCalledTimes(2)
    expect(await f.live.invoke({ op: 'halted', conversationId: '7' })).toHaveProperty('error')
    expect(f.onHalt).toHaveBeenCalledTimes(2)
    f.live.shutdown()
  })

  it('status, panel-visible, open-panel and malformed requests', async () => {
    const f = fixture({ panel: false })
    expect(await f.live.invoke({ op: 'status' })).toMatchObject({ active: false, running: true, conversationId: null, panelVisible: false })
    expect(await f.live.invoke({ op: 'panel-visible', visible: true })).toEqual({ panelVisible: true })
    expect(await f.live.invoke({ op: 'panel-visible', visible: 'yes' })).toHaveProperty('error')
    expect(await f.live.invoke({ op: 'open-panel' })).toEqual({ opened: true })
    expect(f.deps.focusMain).toHaveBeenCalled()
    for (const bad of [null, 'status', [], { op: 'click' }]) expect(await f.live.invoke(bad)).toHaveProperty('error')
    expect(f.spawn).not.toHaveBeenCalled()
  })

  it('shutdown kills the proxy, closes the indicator, drops the shortcut and stops polling', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    f.live.shutdown(true)
    expect(f.children[0].kill).toHaveBeenCalledWith('SIGKILL')
    expect(f.indicators[0].close).toHaveBeenCalled()
    expect(f.shortcut.unregister).toHaveBeenCalledWith(HALT_SHORTCUT)
    const polls = f.http.request.mock.calls.length
    const calls = f.windowCalls().length
    await vi.advanceTimersByTimeAsync(5000)
    expect(f.http.request.mock.calls.length).toBe(polls)
    expect(f.windowCalls()).toHaveLength(calls)
  })
})

describe('computer-use-live: where the plate stands', () => {
  it('opens at the top centre when nothing was saved, or what was saved cannot be read', async () => {
    for (const saved of [undefined, 'nonsense', JSON.stringify({ x: 5000, y: 200 })]) {
      const f = fixture({ saved, platform: 'win32' })
      f.state.activity = activeBody()
      await f.live.tick()
      expect(f.indicators[0].options).toMatchObject({ x: 410, y: 35, width: 620, height: 64, type: 'toolbar', focusable: false })
      f.live.shutdown()
    }
  })

  it('stands where the user dragged it, always whole on the screen, and saves the distance from the top centre', async () => {
    const f = fixture({ saved: JSON.stringify({ dx: -200, dy: 90 }) })
    f.state.activity = activeBody()
    await f.live.tick()
    expect(f.indicators[0].options).toMatchObject({ x: 210, y: 115 })
    f.indicators[0].emit('moved')
    expect(f.fs.writeFileSync).toHaveBeenCalledWith(path.join('/user', 'computer-live-plate.json'),
      JSON.stringify({ dx: -10, dy: 275, preview: false, frame: true }), { mode: 0o600 })
    // Put there by us, not by a hand: nothing to save.
    f.fs.writeFileSync.mockClear()
    f.indicators[0].emit('moved')
    expect(f.fs.writeFileSync).not.toHaveBeenCalled()
    f.live.shutdown()
    const g = fixture({ saved: JSON.stringify({ dx: 9000, dy: 9000 }) })
    g.state.activity = activeBody()
    await g.live.tick()
    expect(g.indicators[0].options).toMatchObject({ x: 820, y: 836 })
    g.live.shutdown()
  })

  it('opens a new plate when its page dies: Stop is never missing', async () => {
    const f = fixture()
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(10)
    const died = f.indicators[0].webContents.on.mock.calls.find(([e]: any) => e === 'render-process-gone')[1]
    died()
    expect(f.indicators[0].close).toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(600)
    expect(f.indicators).toHaveLength(2)
    f.live.shutdown()
  })
})

describe('pickWindow', () => {
  it('prefers on-screen windows, then the highest z_index, and reads structured content too', () => {
    expect(pickWindow({ structuredContent: { windows: [
      { window_id: 1, pid: 5, z_index: 0, is_on_screen: false }, { window_id: 2, pid: 5, z_index: 4 }, { window_id: 3, pid: 5, z_index: 1 },
    ] } }, 5)).toBe(2)
    expect(pickWindow({ content: [{ type: 'text', text: '[{"window_id": 4, "pid": 6}]' }] }, 5)).toBeNull()
    expect(pickWindow({ content: [{ type: 'text', text: 'not json' }] }, 5)).toBeNull()
    expect(pickWindow(null, 5)).toBeNull()
  })
})

describe('frame capture follows the Computer tab and indicator', () => {
  it('captures ~2 fps for the plate with its picture unfolded, then ~8 fps for the visible tab', async () => {
    const f = fixture({ panel: false })
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.indicators).toHaveLength(1)
    // Folded, as it comes: no pictures are taken at all.
    expect(f.frames()).toHaveLength(0)
    expect(await f.live.invoke({ op: 'plate-preview', visible: true })).toEqual({ preview: true })
    expect(f.indicators[0].setBounds).toHaveBeenLastCalledWith({ x: 410, y: 35, width: 620, height: 384 })
    const before = f.frames().length
    await vi.advanceTimersByTimeAsync(1000)
    const indicatorRate = f.frames().length - before
    expect(indicatorRate).toBeGreaterThanOrEqual(1)
    expect(indicatorRate).toBeLessThanOrEqual(3)
    expect(f.indicators[0].webContents.send.mock.calls.filter(([, p]: any) => typeof p.frame === 'string')).toEqual(f.frames())
    await f.live.invoke({ op: 'panel-visible', visible: true })
    // Allow the last indicator-only interval to finish before measuring the tab rate.
    await vi.advanceTimersByTimeAsync(500)
    const beforePanel = f.frames().length
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.frames().length - beforePanel).toBeGreaterThanOrEqual(7)
    expect(f.frames().length - beforePanel).toBeLessThanOrEqual(9)
    f.live.shutdown()
  })

  it('stops the pictures when the plate folds, and remembers that it was open', async () => {
    const f = fixture({ panel: false, saved: JSON.stringify({ dx: 0, dy: 10, preview: true }) })
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.indicators[0].options.height).toBe(384)
    expect(f.frames().length).toBeGreaterThan(0)
    await f.live.invoke({ op: 'plate-preview', visible: false })
    expect(f.children[0].kill).toHaveBeenCalledWith('SIGTERM')
    const calls = f.windowCalls().length
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.windowCalls()).toHaveLength(calls)
    f.live.shutdown()
  })
})

describe('computer-use-live: halt failure', () => {
  const liveFixture = async () => {
    const f = fixture({ panel: false })
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    return f
  }
  const lastPayload = (win: any) => win.webContents.send.mock.calls.at(-1)[1]

  it('keeps the run live, surfaces the error and succeeds on retry', async () => {
    const f = await liveFixture()
    f.host.invoke.mockResolvedValueOnce({ error: 'Computer-use request failed.' })
    expect(await f.live.invoke({ op: 'halt' })).toEqual({ error: 'Computer-use request failed.' })
    expect(f.live.status()).toMatchObject({ active: true, haltError: true, conversationId: 7 })
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    expect(f.shortcut.unregister).not.toHaveBeenCalled()
    expect(lastPayload(f.indicators[0])).toMatchObject({ active: true, haltError: true })
    expect(lastPayload(f.main)).toMatchObject({ active: true, haltError: true })
    expect(f.log).toHaveBeenCalledWith('[cua-live] halt failed')
    // Polls of the same action are not filtered out after a failed halt.
    await vi.advanceTimersByTimeAsync(2000)
    expect(f.live.status().active).toBe(true)

    expect(await f.live.invoke({ op: 'halt' })).toEqual({ halted: true })
    expect(f.live.status()).toMatchObject({ active: false, haltError: false })
    await vi.advanceTimersByTimeAsync(PLATE_OUT_MS)
    expect(f.indicators[0].close).toHaveBeenCalled()
    expect(f.shortcut.unregister).toHaveBeenCalledWith(HALT_SHORTCUT)
    f.live.shutdown()
  })

  it('a throwing host counts as a failed halt', async () => {
    const f = await liveFixture()
    f.host.invoke.mockRejectedValueOnce(new Error('socket closed'))
    expect(await f.live.invoke({ op: 'halt' })).toHaveProperty('error')
    expect(f.live.status()).toMatchObject({ active: true, haltError: true })
    f.live.shutdown()
  })

  it('the shortcut halt logs a failure and keeps the run live', async () => {
    const f = await liveFixture()
    f.host.invoke.mockResolvedValueOnce({ error: 'Computer-use request failed.' })
    f.shortcut.register.mock.calls[0][1]()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.log).toHaveBeenCalledWith('[cua-live] halt failed')
    expect(f.live.status().active).toBe(true)
    expect(f.shortcut.unregister).not.toHaveBeenCalled()
    f.live.shutdown()
  })

  it('presses while a halt is in flight are coalesced', async () => {
    const f = await liveFixture()
    let finish: (value: unknown) => void = () => {}
    f.host.invoke.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const callback = f.shortcut.register.mock.calls[0][1]
    callback()
    callback()
    const third = f.live.halt()
    finish({ halted: true })
    expect(await third).toEqual({ halted: true })
    expect(f.host.invoke).toHaveBeenCalledTimes(1)
    expect(f.live.status().active).toBe(false)
    f.live.shutdown()
  })
})

describe('computer-use-live: halt per conversation', () => {
  const start = async () => {
    const f = fixture({ panel: false })
    f.state.activity = activeBody()
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    return f
  }

  it('a halt error does not carry into the next conversation', async () => {
    const f = await start()
    f.host.invoke.mockResolvedValueOnce({ error: 'down' })
    await f.live.halt()
    expect(f.live.status().haltError).toBe(true)
    f.state.activity = activeBody({ conversation_id: 8 })
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.live.status()).toMatchObject({ conversationId: 8, haltError: false })
    f.live.shutdown()
  })

  it('a Stop for another conversation issues its own host halt while the first is in flight', async () => {
    const f = await start()
    let finish: (value: unknown) => void = () => {}
    f.host.invoke.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const first = f.live.halt()
    expect(f.live.halt()).toBe(first)
    f.state.activity = activeBody({ conversation_id: 8 })
    await vi.advanceTimersByTimeAsync(1000)
    await f.live.halt()
    expect(f.host.invoke).toHaveBeenCalledTimes(2)
    expect(f.host.invoke).toHaveBeenLastCalledWith({ op: 'halt', conversationId: 8 })
    finish({ halted: true })
    await first
    f.live.shutdown()
  })

  it.each([[{}], [[]], [{ halted: false }], [null], ['ok'], [{ error: 'x' }]])(
    'host answer %j is not a successful halt', async answer => {
      const f = await start()
      f.host.invoke.mockResolvedValueOnce(answer)
      expect(await f.live.halt()).toHaveProperty('error')
      expect(f.live.status()).toMatchObject({ active: true, haltError: true })
      f.live.shutdown()
    })
})

describe('computer-use-live: stale window listing', () => {
  it('a list_windows reply from before a conversation change does not seed the new window cache', async () => {
    const f = fixture()
    f.state.holdList = true
    f.state.windows = { structuredContent: { windows: [{ window_id: 77, pid: 42 }] } }
    f.state.activity = activeBody({}, { pid: 42, window_id: null })
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    expect(f.state.held).toHaveLength(1)
    const old = f.state.held.shift()!
    f.state.activity = activeBody({ conversation_id: 8 }, { pid: 42, window_id: null })
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.state.held).toHaveLength(1)
    const current = f.state.held.shift()!
    f.state.holdList = false
    f.state.windows = { structuredContent: { windows: [{ window_id: 88, pid: 42 }] } }
    current()
    await vi.advanceTimersByTimeAsync(0)
    f.state.windows = { structuredContent: { windows: [{ window_id: 77, pid: 42 }] } }
    old()
    await vi.advanceTimersByTimeAsync(300)
    const states = f.windowCalls().filter(m => m.params.name === 'get_window_state')
    expect(states.length).toBeGreaterThan(0)
    expect(states.every(m => m.params.arguments.window_id === 88)).toBe(true)
    f.live.shutdown()
  })
})

describe('computer-use-live: stale capture reply', () => {
  const holdFirstFrame = async () => {
    const f = fixture()
    f.state.hold = true
    f.state.activity = activeBody({}, { pid: 42, window_id: 9 })
    f.live.beginPolling()
    await vi.advanceTimersByTimeAsync(500)
    expect(f.state.held).toHaveLength(1)
    return f
  }

  it('drops a reply for the old target after the target changes', async () => {
    const f = await holdFirstFrame()
    f.state.activity = activeBody({}, { pid: 43, window_id: 10 })
    await vi.advanceTimersByTimeAsync(1000)
    f.state.held.shift()!()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.frames().filter(([, p]: any) => p.target?.pid === 43)).toHaveLength(0)
    f.live.shutdown()
  })

  it('drops a reply for the old conversation after the conversation changes', async () => {
    const f = await holdFirstFrame()
    f.state.activity = activeBody({ conversation_id: 8 }, { pid: 42, window_id: 9 })
    await vi.advanceTimersByTimeAsync(1000)
    f.state.held.shift()!()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.frames().filter(([, p]: any) => p.conversationId === 8)).toHaveLength(0)
    f.live.shutdown()
  })
})

describe('computer-use-live: the light frame', () => {
  const LEFT = { id: 1, bounds: { x: -1920, y: 0, width: 1920, height: 1080 }, workArea: { x: -1920, y: 0, width: 1920, height: 1032 } }
  const RIGHT = { id: 2, bounds: { x: 0, y: 0, width: 2560, height: 1440 }, workArea: { x: 0, y: 0, width: 2560, height: 1392 } }
  const listing = (rows: any[]) => ({ structuredContent: { windows: rows } })
  const app = (over: any = {}) => ({ window_id: 55, pid: 4242, z_index: 3, is_on_screen: true, minimized: false, app_name: 'x.exe', bounds: { x: 100, y: 100, width: 800, height: 600 }, ...over })
  const WINDOW = { kind: 'window', rect: { x: 96, y: 96, width: 808, height: 608 }, above: 55 }
  const SCREEN = { kind: 'screen', rect: RIGHT.bounds, above: null }

  function framed(options: { saved?: string } = {}) {
    const f = fixture({ panel: false, ...options })
    const frame: any = { place: null, still: false, set: vi.fn((p: any) => { frame.place = p }), beat: vi.fn(), raise: vi.fn(),
      end: vi.fn(() => { frame.place = null }), dispose: vi.fn(() => { frame.place = null }) }
    const screens = { all: [LEFT, RIGHT] }
    let own: any = null
    Object.assign(f.deps, { frame, screens: () => ({ primary: RIGHT, all: screens.all }), mainInFront: () => own })
    f.state.windows = listing([app()])
    /** The agent does something now. */
    const act = (over: any = {}, target: any = {}) => {
      const body = activeBody({}, target)
      f.state.activity = { ...body, last: { ...body.last, ...target, ...over } }
    }
    const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms)
    return { ...f, frame, screens, act, pass, own: (r: any) => { own = r; f.live.mainWindowChanged() } }
  }

  it('lies around the window while the agent works in the background, and answers each new action once', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    expect(f.frame.place).toEqual(WINDOW)
    expect(f.live.status()).toMatchObject({ front: false })
    expect(f.frame.beat).not.toHaveBeenCalled()
    f.act({ tool: 'computer_type_text' })
    await f.pass(1000)
    expect(f.frame.beat).toHaveBeenCalledTimes(1)
    // Looking at a window is no action on it.
    f.act({ tool: 'computer_window_state' })
    await f.pass(1000)
    expect(f.frame.beat).toHaveBeenCalledTimes(1)
    f.live.shutdown()
  })

  it('takes the whole screen as soon as the agent has the mouse, and gives it back a while after', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    f.act({ foreground: true })
    await f.pass(600)
    expect(f.frame.place).toEqual(SCREEN)
    expect(f.live.status()).toMatchObject({ front: true })
    await f.pass(FRONT_MS - 1500)
    expect(f.frame.place).toEqual(SCREEN)
    await f.pass(2500)
    expect(f.frame.place).toEqual(WINDOW)
    f.live.shutdown()
  })

  it('does not flicker between steps: one place through half a minute of work with long thoughts', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    f.frame.set.mockClear()
    for (const wait of [300, 2000, 7000, 9000, 400, 12_000]) { f.act(); await f.pass(wait) }
    for (const [place] of f.frame.set.mock.calls) expect(place).toEqual(WINDOW)
    expect(f.frame.end).not.toHaveBeenCalled()
    expect(f.indicators).toHaveLength(1)
    f.live.shutdown()
  })

  it('stays where it is for two seconds when two agents take turns', async () => {
    const f = framed()
    f.state.windows = listing([app(), app({ window_id: 77, pid: 9, bounds: { x: -1500, y: 100, width: 500, height: 500 } })])
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    const places: any[] = []
    for (let i = 0; i < 12; i++) {
      f.act({}, i % 2 ? {} : { pid: 9, window_id: 77 })
      await f.pass(500)
      const at = f.frame.place?.above
      if (places.at(-1) !== at) places.push(at)
    }
    expect(places.length).toBeLessThanOrEqual(4)
    expect(places).not.toContain(undefined)
    f.live.shutdown()
  })

  it('steps aside while the window is dragged and comes back where it rests', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    f.state.windows = listing([app({ bounds: { x: 300, y: 200, width: 800, height: 600 } })])
    f.act()
    await f.pass(750)
    expect(f.frame.set).toHaveBeenCalledWith(null)
    await f.pass(600)
    expect(f.frame.place).toMatchObject({ rect: { x: 296, y: 196 } })
    f.live.shutdown()
  })

  it('has no frame round a minimized window; the plate stays', async () => {
    const f = framed()
    f.state.windows = listing([app({ minimized: true })])
    f.act()
    f.live.beginPolling()
    await f.pass(1500)
    expect(f.frame.place).toBeNull()
    expect(f.indicators).toHaveLength(1)
    f.live.shutdown()
  })

  it('goes at the end of the turn, on Stop and when the driver stops', async () => {
    for (const over of ['turn', 'stop', 'driver']) {
      const f = framed()
      f.act()
      f.live.beginPolling()
      await f.pass(1000)
      if (over === 'turn') f.state.activity = { ...INACTIVE, ended: true }
      if (over === 'stop') await f.live.invoke({ op: 'halt' })
      if (over === 'driver') f.host.running = false
      await f.pass(500 + PLATE_OUT_MS)
      expect(f.frame.end).toHaveBeenCalled()
      expect(f.indicators[0].close).toHaveBeenCalled()
      const calls = f.windowCalls().length
      await f.pass(5000)
      expect(f.windowCalls()).toHaveLength(calls)
      f.live.shutdown()
    }
  })

  it('leaves nothing behind when the app closes: at once, without a fade', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    f.live.shutdown(true)
    expect(f.frame.dispose).toHaveBeenCalled()
    expect(f.indicators[0].close).toHaveBeenCalled()
    f.frame.set.mockClear()
    await f.pass(10_000)
    expect(f.frame.set).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('off in the settings: no frame, the same plate, and the choice is kept', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    expect(await f.live.invoke({ op: 'frame-on', visible: false })).toEqual({ frameOn: false })
    expect(f.frame.place).toBeNull()
    expect(f.live.status()).toMatchObject({ frameOn: false })
    expect(JSON.parse((f.fs.writeFileSync.mock.lastCall as any)[1])).toMatchObject({ frame: false })
    f.act({ foreground: true })
    await f.pass(2000)
    expect(f.frame.place).toBeNull()
    expect(f.indicators).toHaveLength(1)
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    f.live.shutdown()
    const again = framed({ saved: JSON.stringify({ dx: 0, dy: 10, frame: false }) })
    again.act()
    again.live.beginPolling()
    await again.pass(1500)
    expect(again.frame.place).toBeNull()
    expect(again.indicators).toHaveLength(1)
    again.live.shutdown()
  })

  it('follows the work to its screen, and gives a full-screen game its screen back', async () => {
    const f = framed()
    f.state.windows = listing([app({ bounds: { x: -1500, y: 100, width: 500, height: 500 } })])
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    expect(f.indicators[0].setBounds).toHaveBeenLastCalledWith({ x: -1270, y: 10, width: 620, height: 64 })
    const game = { window_id: 1, pid: 6, z_index: 9, is_on_screen: true, app_name: 'game.exe', bounds: LEFT.bounds }
    f.state.windows = listing([game, app({ bounds: { x: -1500, y: 100, width: 500, height: 500 } })])
    await f.pass(3500)
    expect(f.frame.place).toBeNull()
    expect(f.indicators[0].setBounds).toHaveBeenLastCalledWith({ x: 970, y: 10, width: 620, height: 64 })
    f.live.shutdown()
  })

  it('is small and in place on a single screen with a full-screen game', async () => {
    const f = framed()
    f.screens.all = [RIGHT]
    f.state.windows = listing([{ window_id: 1, pid: 6, z_index: 9, is_on_screen: true, app_name: 'game.exe', bounds: RIGHT.bounds }, app()])
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    expect(f.frame.place).toBeNull()
    expect(f.live.status()).toMatchObject({ plate: { form: 'small' } })
    expect(f.indicators[0].setBounds).toHaveBeenLastCalledWith({ x: 1234, y: 10, width: 92, height: 44 })
    f.live.shutdown()
  })

  it('makes room over the app’s own window in front, which shows the work itself', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    f.own(RIGHT.workArea)
    expect(f.live.status()).toMatchObject({ plate: { form: 'small' } })
    f.own(null)
    expect(f.live.status()).toMatchObject({ plate: { form: 'full' } })
    f.live.shutdown()
  })

  it('draws nothing for a locked PC, comes back after it, and measures again when a screen goes', async () => {
    const f = framed()
    f.act()
    f.live.beginPolling()
    await f.pass(1000)
    f.live.screenLocked(true)
    expect(f.frame.place).toBeNull()
    expect(f.indicators[0].close).toHaveBeenCalled()
    f.act({ foreground: true })
    await f.pass(2000)
    expect(f.frame.place).toBeNull()
    expect(f.indicators).toHaveLength(1)
    f.live.screenLocked(false)
    await f.pass(1000)
    expect(f.frame.place).not.toBeNull()
    expect(f.indicators).toHaveLength(2)
    f.screens.all = [RIGHT]
    f.live.screensChanged()
    expect(f.frame.dispose).toHaveBeenCalledTimes(2)
    await f.pass(600)
    expect(f.frame.place).not.toBeNull()
    f.live.shutdown()
  })

  it('does not dispatch a listing queued before lock, even if initialization resolves later', async () => {
    const f = framed()
    f.act()
    await f.live.tick()
    f.live.screenLocked(true)
    await f.pass(1200)
    expect(f.windowCalls()).toHaveLength(0)
    f.live.screenLocked(false)
    await f.pass(300)
    expect(f.windowCalls().map(m => m.params.name)).toEqual(['list_windows'])
    f.live.shutdown()
  })

  it('drops a stale frame after two errors and restores it on the next listing', async () => {
    const f = framed()
    f.act({ foreground: true })
    f.live.beginPolling()
    await f.pass(100)
    expect(f.frame.place).toEqual(SCREEN)
    f.state.windows = { isError: true, content: [{ type: 'text', text: 'not available' }] }
    await f.pass(1000)
    expect(f.frame.place).toEqual(SCREEN)
    await f.pass(1000)
    expect(f.frame.place).toBeNull()
    expect(f.indicators[0].close).not.toHaveBeenCalled()
    f.state.windows = listing([app()])
    await f.pass(1000)
    expect(f.frame.place).toEqual(SCREEN)
    f.live.shutdown()
  })

  it('raises the plate after the whole-screen strips are layered', async () => {
    const f = framed()
    const layer = vi.fn(() => true)
    const frame = new ComputerFrame({ calm: () => true, strip: () => ({
      place: vi.fn(), draw: vi.fn(), show: vi.fn(), hide: vi.fn(), opacity: vi.fn(), close: vi.fn(), layer,
    }) })
    f.live.shutdown()
    const live = new ComputerLive({ ...f.deps, frame })
    f.act({ foreground: true })
    await live.tick()
    await f.pass(100)
    const moveTop = f.indicators[0].moveTop
    expect(frame.place?.kind).toBe('screen')
    expect(layer).toHaveBeenCalledTimes(4)
    expect(moveTop).toHaveBeenCalledOnce()
    expect(moveTop.mock.invocationCallOrder[0]).toBeGreaterThan(layer.mock.invocationCallOrder.at(-1)!)
    live.shutdown()
  })

  it('reports a failed preference write and retains the saved frame setting', async () => {
    const f = framed()
    f.act()
    await f.live.tick()
    await f.pass(100)
    f.fs.writeFileSync.mockImplementationOnce(() => { throw new Error('disk unavailable') })
    expect(await f.live.invoke({ op: 'frame-on', visible: false })).toHaveProperty('error')
    expect(f.live.status().frameOn).toBe(true)
    expect(f.frame.place).toEqual(WINDOW)
    f.live.shutdown()
  })

  it('protects the plate from capture only where that hides it', async () => {
    for (const hide of [true, false]) {
      const f = framed()
      Object.assign(f.deps, { hideFromCapture: hide })
      f.act()
      f.live.beginPolling()
      await f.pass(10)
      expect(f.indicators[0].setContentProtection).toHaveBeenCalledTimes(hide ? 1 : 0)
      f.live.shutdown()
    }
  })

  it('passes on who is at the computer', async () => {
    const f = framed()
    f.act()
    f.state.activity.who = { provider: 'subscription', model: 'gpt-6.2-sol', helper: 'Kapı ressamı' }
    await f.live.tick()
    expect(f.live.status()).toMatchObject({ who: { provider: 'subscription', model: 'gpt-6.2-sol', helper: 'Kapı ressamı' } })
    f.live.shutdown()
  })
})
