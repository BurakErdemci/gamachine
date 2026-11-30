// The web remote's view-only picture of the agent tab (docs/remote-control-web.md): the PC's capture loop
// (main/helpers/browser-host.ts), the desktop renderer's relay (renderer/lib/remote/desktopRunner.ts) and the
// remote BrowserPanel.
import React from 'react'
import { EventEmitter } from 'events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'

const remote = vi.hoisted(() => ({ on: false }))
vi.mock('../renderer/lib/remote/transport', async (orig) => ({
  ...(await orig<typeof import('../renderer/lib/remote/transport')>()),
  isRemotePage: () => remote.on,
}))
vi.mock('axios', () => {
  const post = vi.fn()
  const get = vi.fn()
  return { default: { post, get }, post, get }
})

import axios from 'axios'
import { BrowserHost, type BrowserHostDeps } from '../main/helpers/browser-host'
import {
  remoteEventAllowed, remoteIpcAllowed, remoteIpcCall, resetRemoteSubscriptionsForTests, restoreRemoteSubscriptions,
  runRemoteIpc, subscribeRemoteEvents,
} from '../renderer/lib/remote/desktopRunner'
import { BrowserPanel } from '../renderer/components/home/BrowserPanel'
import { translations } from '../renderer/lib/i18n'

const flush = () => new Promise(r => setTimeout(r, 0))

// ---- the PC's capture loop ----

function fakeWebContents() {
  const wc: any = new EventEmitter()
  Object.assign(wc, {
    url: '', title: '', loading: false, destroyed: false,
    isDestroyed: () => wc.destroyed,
    getURL: () => wc.url, getTitle: () => wc.title, isLoading: () => wc.loading, isLoadingMainFrame: () => wc.loading,
    setWindowOpenHandler: vi.fn(),
    loadURL: vi.fn(async (url: string) => { wc.loading = true; wc.pending = url }),
    stop: vi.fn(), reload: vi.fn(), focus: vi.fn(), close: vi.fn(() => { wc.destroyed = true }), sendInputEvent: vi.fn(),
    capturePage: vi.fn(async () => ({
      isEmpty: () => false, getSize: () => ({ width: 800, height: 600 }), resize: vi.fn(),
      toJPEG: () => Buffer.from('jpeg-bytes'),
    })),
    navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack: vi.fn(), goForward: vi.fn() },
    executeJavaScriptInIsolatedWorld: vi.fn(async () => ({})),
    finish(url: string, title = 'Page') { wc.url = url; wc.title = title; wc.loading = false; wc.emit('did-finish-load') },
  })
  return wc
}

function hostFixture() {
  const views: any[] = []
  const timers: Array<{ fn: () => void; ms: number }> = []
  const session: any = new EventEmitter()
  session.setPermissionRequestHandler = vi.fn()
  session.setPermissionCheckHandler = vi.fn()
  session.clearStorageData = vi.fn(async () => {})
  session.clearCache = vi.fn(async () => {})
  session.webRequest = { onBeforeRequest: vi.fn(), onResponseStarted: vi.fn(), onCompleted: vi.fn() }
  const win: any = { isDestroyed: () => false, contentView: { addChildView: vi.fn(), removeChildView: vi.fn() }, webContents: { send: vi.fn() } }
  const http = { request: vi.fn(async (config: any) => (config.method === 'get'
    ? { data: { enabled: true, runtime: { running: false, port: null, token: null } } } : { data: {} })) }
  const deps: BrowserHostDeps = {
    window: () => win,
    createView: vi.fn(() => { const wc = fakeWebContents(); wc.id = views.length + 1; const v = { webContents: wc, setBounds: vi.fn(), setVisible: vi.fn() }; views.push(v); return v as any }),
    fromPartition: vi.fn(() => session), http, baseUrl: () => 'http://127.0.0.1:9', appToken: 'tok', uiSecret: 'secret',
    lookup: vi.fn(async () => [{ address: '93.184.216.34', family: 4 }]), onHalt: vi.fn(), now: () => 1_000,
    history: { visit: vi.fn(), update: vi.fn(), list: vi.fn(() => []), clear: vi.fn(), flush: vi.fn() } as any,
    platform: 'win32', fetch: vi.fn(async () => { throw new Error('no network in tests') }),
    setTimeout: ((fn: () => void, ms: number) => { const t = { fn, ms }; timers.push(t); return t }) as any,
    clearTimeout: ((t: any) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1) }) as any,
  }
  const host = new BrowserHost(deps)
  /** Runs the loop's pending 1000 ms timers once. */
  const tick = async () => {
    for (const t of timers.filter(one => one.ms === 1000)) {
      timers.splice(timers.indexOf(t), 1)
      t.fn()
    }
    await flush()
  }
  const loopTimers = () => timers.filter(one => one.ms === 1000).length
  const timersRef = () => timers
  const frames = () => win.webContents.send.mock.calls.filter(([c]: [string]) => c === 'browser-remote-frame').map(([, p]: [string, any]) => p)
  return { host, views, win, tick, loopTimers, frames, timersRef }
}

/** Fires the fixture's pending host timers whose duration matches, oldest first. */
async function fireTimers(f: ReturnType<typeof hostFixture>, match: (ms: number) => boolean) {
  for (const t of f.timersRef().filter(one => match(one.ms))) {
    f.timersRef().splice(f.timersRef().indexOf(t), 1)
    t.fn()
  }
  await flush()
}

async function agentTab(f: ReturnType<typeof hostFixture>, conversationId: number, url: string) {
  const reply = f.host.handle({ op: 'navigate', conversation_id: conversationId, args: { url } })
  let wc: any
  await vi.waitFor(() => {
    wc = f.views.find((v: any) => v.webContents.pending === url)?.webContents
    expect(wc).toBeTruthy()
  })
  wc.pending = undefined
  wc.finish(url)
  await reply
  return wc
}

describe('BrowserHost remote frame loop', () => {
  it('captures only the agent tab, retargets and stops', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    await f.host.invoke({ op: 'open', conversationId: 4, url: 'https://mine.example/' })
    const mine = f.views[1].webContents
    const other = await agentTab(f, 5, 'https://other.example/')

    expect(await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })).toEqual({ visible: true })
    await flush()
    expect(agent.capturePage).toHaveBeenCalledTimes(1)
    expect(mine.capturePage).not.toHaveBeenCalled()
    expect(other.capturePage).not.toHaveBeenCalled()
    expect(f.frames()).toEqual([{ conversationId: 4, frame: `data:image/jpeg;base64,${Buffer.from('jpeg-bytes').toString('base64')}` }])
    // A hidden view is captured where it is.
    expect(agent.capturePage).toHaveBeenCalledWith(undefined, { stayHidden: true })

    await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(2)
    expect(f.loopTimers()).toBe(1)

    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 5, visible: true })
    await f.tick()
    expect(other.capturePage).toHaveBeenCalled()
    expect(agent.capturePage).toHaveBeenCalledTimes(2)
    expect(f.frames().at(-1).conversationId).toBe(5)

    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 5, visible: false })
    expect(f.loopTimers()).toBe(0)
    const sent = f.frames().length
    await f.tick()
    expect(f.frames().length).toBe(sent)
    expect(mine.capturePage).not.toHaveBeenCalled()
  })

  it('sends null when the chat has no agent tab or the capture is empty, and validates arguments', async () => {
    const f = hostFixture()
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 8, visible: true })
    await flush()
    expect(f.frames()).toEqual([{ conversationId: 8, frame: null }])
    await f.host.invoke({ op: 'remote-panel-visible', visible: false })
    expect(f.loopTimers()).toBe(0)

    const agent = await agentTab(f, 4, 'https://agent.example/')
    agent.capturePage.mockResolvedValue({ isEmpty: () => true })
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await flush()
    expect(f.frames().at(-1)).toEqual({ conversationId: 4, frame: null })

    for (const bad of [{ conversationId: 0, visible: true }, { conversationId: 4, visible: 'yes' }, { visible: true }]) {
      expect(await f.host.invoke({ op: 'remote-panel-visible', ...bad })).toEqual({ error: 'Unknown operation or malformed browser-live arguments.' })
    }
  })

  it('stops with the host', async () => {
    const f = hostFixture()
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    expect(f.loopTimers()).toBe(1)
    await f.host.shutdown()
    expect(f.loopTimers()).toBe(0)
  })

  it('drops a capture that finishes after a retarget', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    let resolveCapture!: (image: any) => void
    agent.capturePage.mockImplementation(() => new Promise(resolve => { resolveCapture = resolve }))
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await agentTab(f, 5, 'https://other.example/')
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 5, visible: true })
    resolveCapture({ isEmpty: () => false, getSize: () => ({ width: 800, height: 600 }), resize: vi.fn(), toJPEG: () => Buffer.from('late') })
    await flush()
    expect(f.frames().some(p => p.conversationId === 4)).toBe(false)
  })

  it('never overlaps captures', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    agent.capturePage.mockImplementation(() => new Promise(() => {}))
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await flush()
    expect(agent.capturePage).toHaveBeenCalledTimes(1)
    await f.tick()
    await f.tick()
    await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(1)
    await f.host.shutdown()
  })

  it('holds the busy flag through a timed-out capture, emits nothing when it settles late, then captures again', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    let settle!: (image: any) => void
    agent.capturePage.mockImplementationOnce(() => new Promise(resolve => { settle = resolve }))
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await flush()
    // The JavaScript deadline wins while the native call is still in flight.
    await fireTimers(f, ms => ms === 4_000)
    expect(f.frames()).toEqual([])
    // The loop keeps its busy flag until that native promise settles: no overlapping capture.
    await f.tick(); await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(1)
    settle({ isEmpty: () => false, getSize: () => ({ width: 800, height: 600 }), resize: vi.fn(), toJPEG: () => Buffer.from('late') })
    await flush()
    // A capture that timed out emits nothing, even when it settles later.
    expect(f.frames()).toEqual([])
    await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(2)
    expect(f.frames()).toHaveLength(1)
  })

  it('gives up a hung capture of the same tab at the ceiling and captures again', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    agent.capturePage.mockImplementationOnce(() => new Promise(() => {}))
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await flush()
    await fireTimers(f, ms => ms === 4_000)
    expect(agent.capturePage).toHaveBeenCalledTimes(1)
    // The hard ceiling (15 s, well above the JS deadline) frees the chat though the native promise never settles.
    expect(f.timersRef().map(t => t.ms)).toContain(15_000)
    await fireTimers(f, ms => ms > 4_000 && ms <= 60_000)
    await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(2)
    expect(f.frames()).toHaveLength(1)
  })

  it('keeps a hung capture from blocking a different chat', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    agent.capturePage.mockImplementation(() => new Promise(() => {}))
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await flush()
    await fireTimers(f, ms => ms === 4_000)
    expect(f.frames()).toEqual([])
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: false })
    const other = await agentTab(f, 5, 'https://other.example/')
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 5, visible: true })
    await f.tick()
    expect(other.capturePage).toHaveBeenCalled()
    expect(f.frames().some(p => p.conversationId === 5)).toBe(true)
  })

  it('does not let a capture that settles after the ceiling free a newer one', async () => {
    const f = hostFixture()
    const agent = await agentTab(f, 4, 'https://agent.example/')
    const pending: Array<(image: any) => void> = []
    agent.capturePage.mockImplementation(() => new Promise(resolve => { pending.push(resolve) }))
    await f.host.invoke({ op: 'remote-panel-visible', conversationId: 4, visible: true })
    await flush()
    await fireTimers(f, ms => ms === 4_000)
    await fireTimers(f, ms => ms > 4_000 && ms <= 60_000)
    await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(2)
    // The first, timed-out capture settles after its run was given up; the newer capture must stay in flight.
    pending[0]({ isEmpty: () => false, getSize: () => ({ width: 800, height: 600 }), resize: vi.fn(), toJPEG: () => Buffer.from('old') })
    await flush()
    await f.tick()
    expect(agent.capturePage).toHaveBeenCalledTimes(2)
    expect(f.frames()).toEqual([])
  })
})

// ---- the desktop renderer's relay ----

describe('desktopRunner remote frames', () => {
  let invoke: ReturnType<typeof vi.fn>
  let listeners: Map<string, (...args: unknown[]) => void>
  const post = (axios as unknown as { post: ReturnType<typeof vi.fn> }).post
  const get = (axios as unknown as { get: ReturnType<typeof vi.fn> }).get
  const hidden = () => invoke.mock.calls.filter(c => c[0] === 'browser-live' && c[1]?.op === 'remote-panel-visible' && c[1]?.visible === false)

  beforeEach(() => {
    listeners = new Map()
    invoke = vi.fn(async () => ({}))
    ;(window as any).ipc = { invoke, on: vi.fn((c: string, cb: (...a: unknown[]) => void) => { listeners.set(c, cb); return () => { listeners.delete(c) } }) }
    post.mockReset()
    post.mockResolvedValue({ data: { accepted: true } })
    get.mockReset()
  })
  afterEach(() => { resetRemoteSubscriptionsForTests(); delete (window as any).ipc })

  it('rewrites panel-visible, allows the op and the event, and keeps set-bounds out', async () => {
    const args = remoteIpcCall('browser-live', [{ op: 'panel-visible', conversationId: 5, visible: true }])
    expect(args[0]).toEqual({ op: 'remote-panel-visible', conversationId: 5, visible: true })
    expect(remoteIpcAllowed('browser-live', args)).toBe(true)
    expect(remoteIpcAllowed('browser-live', [{ op: 'panel-visible', conversationId: 5 }])).toBe(false)
    expect(remoteIpcAllowed('browser-live', [{ op: 'set-bounds', conversationId: 5 }])).toBe(false)
    expect(remoteEventAllowed('browser-remote-frame')).toBe(true)
    await runRemoteIpc({ requestId: '0123456789abcdef', channel: 'browser-live', args: [{ op: 'panel-visible', conversationId: 5, visible: true }] }, 'http://api', 'tok')
    expect(invoke).toHaveBeenCalledWith('browser-live', { op: 'remote-panel-visible', conversationId: 5, visible: true })
  })

  it('forwards a null frame at once and clears when the last subscription ends', async () => {
    subscribeRemoteEvents('browser-remote-frame', 'http://api', 'tok')
    listeners.get('browser-remote-frame')!({ conversationId: 5, frame: null })
    await flush()
    const body = post.mock.calls.find(c => String(c[0]).endsWith('/remote/ui-ipc-event'))![1]
    expect(body.channel).toBe('browser-remote-frame')
    expect(body.args[0]).toMatchObject({ conversationId: 5, frame: null })
    expect(hidden()).toHaveLength(0)
    resetRemoteSubscriptionsForTests()
    expect(hidden()).toHaveLength(1)
    expect(listeners.has('browser-remote-frame')).toBe(false)
  })

  it('labels a finished encode with the chat of the frame it encoded', async () => {
    vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ width: 100, height: 80, close: vi.fn() })))
    vi.stubGlobal('OffscreenCanvas', class {
      getContext() { return { drawImage: vi.fn() } }
      async convertToBlob() { return { type: 'image/jpeg', arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer } }
    })
    try {
      subscribeRemoteEvents('browser-remote-frame', 'http://api', 'tok')
      const on = listeners.get('browser-remote-frame')!
      on({ conversationId: 5, frame: 'data:image/jpeg;base64,AAAA' })
      on({ conversationId: 6, frame: 'data:image/jpeg;base64,BBBB' })
      await vi.waitFor(() => expect(post.mock.calls.some(c => String(c[0]).endsWith('/remote/ui-ipc-event'))).toBe(true))
      const first = post.mock.calls.find(c => String(c[0]).endsWith('/remote/ui-ipc-event'))![1]
      expect(first.args[0]).toMatchObject({ conversationId: 5, active: true })
      expect(first.args[0].frame).toMatch(/^data:image\/jpeg;base64,/)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('keeps a forwarded frame under the relay cap, sending none when nothing fits', async () => {
    const big = new Uint8Array(900_000)
    vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ width: 4000, height: 3000, close: vi.fn() })))
    vi.stubGlobal('OffscreenCanvas', class {
      getContext() { return { drawImage: vi.fn() } }
      async convertToBlob() { return { type: 'image/jpeg', arrayBuffer: async () => big.buffer } }
    })
    try {
      subscribeRemoteEvents('browser-remote-frame', 'http://api', 'tok')
      listeners.get('browser-remote-frame')!({ conversationId: 5, frame: 'data:image/jpeg;base64,AAAA' })
      await vi.waitFor(() => expect(post.mock.calls.some(c => String(c[0]).endsWith('/remote/ui-ipc-event'))).toBe(true))
      const body = post.mock.calls.find(c => String(c[0]).endsWith('/remote/ui-ipc-event'))![1]
      expect(new TextEncoder().encode(JSON.stringify(body)).length).toBeLessThan(700_000)
      expect(body.args[0].frame).toBe(null)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('clears on a resync only when no browser still wants the frames', async () => {
    get.mockResolvedValue({ data: { channels: ['browser-remote-frame'] } })
    await restoreRemoteSubscriptions('http://api', 'tok')
    expect(hidden()).toHaveLength(0)
    expect(listeners.has('browser-remote-frame')).toBe(true)
    resetRemoteSubscriptionsForTests()
    invoke.mockClear()
    get.mockResolvedValue({ data: { channels: ['computer-use-live'] } })
    await restoreRemoteSubscriptions('http://api', 'tok')
    expect(hidden()).toHaveLength(1)
  })
})

// ---- the remote BrowserPanel ----

describe('BrowserPanel on the web remote', () => {
  let invoke: ReturnType<typeof vi.fn>
  let listeners: Map<string, (payload: unknown) => void>
  const ops = (op: string) => invoke.mock.calls.filter(c => c[0] === 'browser-live' && c[1]?.op === op).map(c => c[1])
  const props = (over: Record<string, unknown> = {}) =>
    ({ visible: true, conversationId: 3, running: false, onStop: vi.fn(async () => {}), onNeedChat: vi.fn(async () => 9), ...over }) as any

  beforeEach(() => {
    remote.on = true
    listeners = new Map()
    invoke = vi.fn(async (_c: string, req: any) => (req?.op === 'status' ? { active: true, conversationId: 3, url: 'https://x.example/', title: 'X' } : { ok: true }))
    vi.stubGlobal('ipc', { invoke, on: vi.fn((c: string, cb: (p: unknown) => void) => { listeners.set(c, cb); return () => listeners.delete(c) }) })
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  })
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); remote.on = false })

  it('shows the newest frame of its chat, view only, and sends no set-bounds', async () => {
    const { unmount } = render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    expect(ops('panel-visible')).toEqual([{ op: 'panel-visible', conversationId: 3, visible: true }])
    expect(screen.getByText(translations.tr['bp.remoteWaiting'])).toBeTruthy()
    expect(screen.getByText(translations.tr['bp.remoteViewOnly'])).toBeTruthy()

    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 7, frame: 'data:image/jpeg;base64,AAAA' }) })
    expect(screen.queryByTestId('bp-remote-frame')).toBeNull()
    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 3, frame: 'data:image/jpeg;base64,BBBB' }) })
    expect(screen.getByTestId('bp-remote-frame').getAttribute('src')).toBe('data:image/jpeg;base64,BBBB')
    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 3, frame: null }) })
    expect(screen.queryByTestId('bp-remote-frame')).toBeNull()
    expect(screen.getByText(translations.tr['bp.remoteWaiting'])).toBeTruthy()

    for (const op of ['set-bounds', 'panel-status', 'visible']) expect(ops(op)).toEqual([])
    unmount()
    expect(ops('panel-visible').at(-1)).toEqual({ op: 'panel-visible', conversationId: 3, visible: false })
    expect(ops('set-bounds')).toEqual([])
  })

  it('keeps the read-only toolbar: address, Stop (halt), no tab controls', async () => {
    const onStop = vi.fn(async () => {})
    render(<BrowserPanel {...props({ running: true, onStop })} />)
    await act(async () => { await flush() })
    const address = screen.getByRole('combobox') as HTMLInputElement
    expect(address.value).toBe('x.example')
    expect(address.readOnly).toBe(true)
    for (const label of ['back', 'forward', 'reload', 'markHint', 'askPage']) {
      expect(document.querySelector(`[aria-label^="${translations.tr[`bp.${label}`]?.split('{')[0].trim()}"]`)).toBeNull()
    }
    expect(document.querySelector('.bp-mark, .bp-ask, .bp-nav, .bp-full, .bp-downloads')).toBeNull()
    await act(async () => { screen.getByText(translations.tr['bp.stop']).click(); await flush() })
    expect(ops('halt')).toEqual([{ op: 'halt', conversationId: 3 }])
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('asks for capture only while its visible prop is true', async () => {
    const { rerender, unmount } = render(<BrowserPanel {...props({ visible: false })} />)
    await act(async () => { await flush() })
    expect(ops('panel-visible')).toEqual([])
    rerender(<BrowserPanel {...props({ visible: true })} />)
    await act(async () => { await flush() })
    expect(ops('panel-visible')).toEqual([{ op: 'panel-visible', conversationId: 3, visible: true }])
    rerender(<BrowserPanel {...props({ visible: false })} />)
    await act(async () => { await flush() })
    expect(ops('panel-visible').at(-1)).toEqual({ op: 'panel-visible', conversationId: 3, visible: false })
    unmount()
  })

  it('re-announces capture when the remote session is re-established', async () => {
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    const { RemoteTransport } = await import('../renderer/lib/remote/transport')
    invoke.mockClear()
    await act(async () => { new RemoteTransport().handleStatus('ready') })
    expect(ops('panel-visible')).toEqual([{ op: 'panel-visible', conversationId: 3, visible: true }])
  })

  it('re-reads the browser status when the remote session comes back', async () => {
    let active = false
    invoke.mockImplementation(async (_c: string, req: any) => (req?.op === 'status'
      ? (active ? { active: true, conversationId: 3, url: 'https://agent.example/', title: 'Agent' } : { active: false, conversationId: 3 })
      : { ok: true }))
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    expect(screen.getByText(translations.tr['bp.idle'])).toBeTruthy()
    // The agent tab opens while the link is down; the replacement session must refresh the panel, not leave it idle.
    active = true
    invoke.mockClear()
    const { RemoteTransport } = await import('../renderer/lib/remote/transport')
    await act(async () => { new RemoteTransport().handleStatus('ready') })
    await act(async () => { await flush() })
    expect(ops('status').length).toBeGreaterThan(0)
    expect(screen.getByText(translations.tr['bp.remoteWaiting'])).toBeTruthy()
    expect(screen.queryByText(translations.tr['bp.idle'])).toBeNull()
  })

  it('shows no stale picture after the panel is hidden and shown again', async () => {
    const { rerender } = render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 3, frame: 'data:image/jpeg;base64,OLD' }) })
    expect(screen.getByTestId('bp-remote-frame').getAttribute('src')).toBe('data:image/jpeg;base64,OLD')
    rerender(<BrowserPanel {...props({ visible: false })} />)
    await act(async () => { await flush() })
    rerender(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    expect(screen.queryByTestId('bp-remote-frame')).toBeNull()
    expect(screen.getByText(translations.tr['bp.remoteWaiting'])).toBeTruthy()
  })

  it('drops the picture when the agent tab closes, so a new tab never shows the old one', async () => {
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 3, frame: 'data:image/jpeg;base64,OLD' }) })
    expect(screen.getByTestId('bp-remote-frame')).toBeTruthy()
    act(() => { listeners.get('browser-live')!({ active: false, conversationId: 3, url: '', title: '', loading: false, userControl: false }) })
    await act(async () => { await flush() })
    act(() => {
      listeners.get('browser-live')!({ active: true, conversationId: 3, url: 'https://new.example/', title: 'New', loading: false, userControl: false })
    })
    await act(async () => { await flush() })
    expect(screen.queryByTestId('bp-remote-frame')).toBeNull()
    expect(screen.getByText(translations.tr['bp.remoteWaiting'])).toBeTruthy()
  })

  it('keeps the picture while the agent navigates inside its tab', async () => {
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 3, frame: 'data:image/jpeg;base64,OLD' }) })
    act(() => {
      listeners.get('browser-live')!({ active: true, conversationId: 3, url: 'https://next.example/', title: 'Next', loading: true, userControl: false })
    })
    await act(async () => { await flush() })
    expect(screen.getByTestId('bp-remote-frame')).toBeTruthy()
  })

  it('clears the picture when the chat changes', async () => {
    const { rerender } = render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    act(() => { listeners.get('browser-remote-frame')!({ conversationId: 3, frame: 'data:image/jpeg;base64,OLD' }) })
    expect(screen.getByTestId('bp-remote-frame')).toBeTruthy()
    invoke.mockImplementation(async (_c: string, req: any) => (req?.op === 'status'
      ? { active: true, conversationId: 4, url: 'https://four.example/', title: 'Four' } : { ok: true }))
    rerender(<BrowserPanel {...props({ conversationId: 4 })} />)
    await act(async () => { await flush() })
    // Once the new chat's status is in, its picture starts empty: the old chat's frame is gone.
    await vi.waitFor(() => expect(screen.getByText(translations.tr['bp.remoteWaiting'])).toBeTruthy())
    expect(screen.queryByTestId('bp-remote-frame')).toBeNull()
  })

  it('shows the user-control badge from the agent-only status', async () => {
    invoke.mockImplementation(async (_c: string, req: any) => (req?.op === 'status'
      ? { active: true, conversationId: 3, url: 'https://x.example/', title: 'X', userControl: true } : { ok: true }))
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    expect(screen.getByText(translations.tr['bp.userControlShort'])).toBeTruthy()
  })

  it('sends nothing from the read-only address', async () => {
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    const address = screen.getByRole('combobox') as HTMLInputElement
    act(() => { address.focus() })
    act(() => { fireEvent.change(address, { target: { value: 'evil.example' } }) })
    await act(async () => { await flush() })
    invoke.mockClear()
    act(() => { fireEvent.keyDown(address, { key: 'Enter', code: 'Enter' }) })
    await act(async () => { await flush() })
    expect(ops('navigate')).toEqual([])
    expect(ops('history')).toEqual([])
    expect((screen.getByRole('combobox') as HTMLInputElement).readOnly).toBe(true)
  })

  it('shows the idle text, not the waiting line, when the chat has no agent tab', async () => {
    invoke.mockImplementation(async (_c: string, req: any) => (req?.op === 'status' ? { active: false, conversationId: 3 } : { ok: true }))
    // A full-screen toggle is offered on the desktop; the remote panel must not put it in its empty view.
    render(<BrowserPanel {...props({ onToggleFull: vi.fn() })} />)
    await act(async () => { await flush() })
    expect(screen.getByText(translations.tr['bp.idle'])).toBeTruthy()
    expect(screen.queryByText(translations.tr['bp.remoteWaiting'])).toBeNull()
    // The remote panel offers no desktop open controls or idle tools.
    expect(document.querySelector('.bp-open, .bp-idle-tools')).toBeNull()
  })

  it('shows the loading dot from the remote status', async () => {
    invoke.mockImplementation(async (_c: string, req: any) => (req?.op === 'status'
      ? { active: true, conversationId: 3, url: 'https://x.example/', title: 'X', loading: true } : { ok: true }))
    const { container } = render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    expect(container.querySelector('.bp-dot[data-loading="true"]')).toBeTruthy()
  })

  it('keeps the desktop path on the desktop', async () => {
    remote.on = false
    invoke.mockImplementation(async (_c: string, req: any) => (req?.op === 'panel-status' ? { active: false } : { ok: true }))
    render(<BrowserPanel {...props()} />)
    await act(async () => { await flush() })
    expect(ops('panel-visible')).toEqual([])
    expect(ops('panel-status')).toHaveLength(1)
    expect(screen.queryByText(translations.tr['bp.remoteViewOnly'])).toBeNull()
  })
})
