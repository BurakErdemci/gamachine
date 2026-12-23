// @vitest-environment jsdom
/** The agent's page keeps its desktop layout wherever it is seen; the user's own tabs are laid out as wide as the panel. */
import { EventEmitter } from 'events'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { BrowserHost, fitPage } from '../main/helpers/browser-host'

const image = (tag: string): any => ({ isEmpty: () => false, getSize: () => ({ width: 640, height: 400 }), toJPEG: () => Buffer.from(tag), toPNG: () => Buffer.from(tag), resize: () => image(tag) })

function setup() {
  const views: any[] = []
  const createView = () => {
    let attached = false
    const wc: any = Object.assign(new EventEmitter(), {
      url: '', isDestroyed: () => false, getURL: () => wc.url, getTitle: () => wc.url, isLoading: () => false, isLoadingMainFrame: () => false, isCrashed: () => false,
      setWindowOpenHandler: () => {}, loadURL: vi.fn(async () => {}), stop: () => {}, focus: () => {}, close: () => {}, sendInputEvent: vi.fn(),
      navigationHistory: { canGoBack: () => false, canGoForward: () => false },
      capturePage: vi.fn(async () => image(wc.url)), executeJavaScript: vi.fn(async () => {}),
      executeJavaScriptInIsolatedWorld: async (_w: number, s: { code: string }[]) => (0, eval)(s[0].code),
      debugger: Object.assign(new EventEmitter(), { attach: vi.fn(() => { attached = true }), detach: () => { attached = false }, isAttached: () => attached, sendCommand: vi.fn(async () => ({})) }),
      mainFrame: null,
    })
    const view = { webContents: wc, setBounds: vi.fn(), setVisible: vi.fn(), setBackgroundColor: () => {} }
    views.push(view)
    return view as any
  }
  const sent: any[] = []
  const session: any = Object.assign(new EventEmitter(), { setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, clearStorageData: async () => {}, clearCache: async () => {},
    cookies: { get: async () => [], remove: async () => {}, flushStore: async () => {} }, webRequest: { onBeforeRequest() {}, onResponseStarted() {}, onCompleted() {} } })
  const win: any = { isDestroyed: () => false, contentView: { addChildView() {}, removeChildView() {} }, webContents: { send: (c: string, p: any) => sent.push([c, p]) } }
  const host = new BrowserHost({ window: () => win, createView, fromPartition: () => session, http: { request: async () => ({ data: { enabled: true, runtime: { running: false, port: null, token: null } } }) },
    baseUrl: () => 'http://127.0.0.1:9', appToken: 't', uiSecret: 's', lookup: async () => [{ address: '93.184.216.34', family: 4 }], windowVisible: () => true } as any)
  const layouts = (view: any) => view.webContents.debugger.sendCommand.mock.calls.filter(([m]: any) => m === 'Emulation.setDeviceMetricsOverride').map(([, p]: any) => [p.width, p.height, p.scale])
  const agent = (op: string, args = {}) => host.handle({ op, conversation_id: 4, args, denied_ports: [8000] } as any)
  /** The page the agent opened has arrived. */
  const arrive = (view: any, url: string) => { view.webContents.url = url; view.webContents.emit('did-navigate', {}, url) }
  const panel = (width: number, height: number) => host.invoke({ op: 'set-bounds', conversationId: 4, bounds: { x: 800, y: 100, width, height } })
  const show = (visible: boolean, more = {}) => host.invoke({ op: 'visible', conversationId: 4, visible, ...more })
  return { host, views, sent, layouts, agent, arrive, panel, show, pictures: () => sent.filter(([c, p]) => c === 'browser-card-frame' && p.frame).map(([, p]) => p.url) }
}
beforeEach(() => { vi.useFakeTimers(); vi.spyOn(Element.prototype, 'getClientRects').mockImplementation(() => [{}] as any) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); delete (globalThis as any).__gmBrowser })

it('draws the whole desktop width smaller in a narrow pane, and gives a wide one its own width', () => {
  expect(fitPage(null)).toEqual({ width: 1024, height: 640, scale: 1 })
  expect(fitPage({ width: 512, height: 600 })).toEqual({ width: 1024, height: 1200, scale: 0.5 })
  expect(fitPage({ width: 1400, height: 900 })).toEqual({ width: 1400, height: 900, scale: 1 })
})

it('keeps the width of the agent page hidden, in the panel, under a menu and after the panel closed', async () => {
  const f = setup()
  await f.agent('scroll', { direction: 'down' })
  const [view] = f.views
  // Asking before there is a page takes Electron down.
  expect(f.layouts(view)).toEqual([])
  f.arrive(view, 'https://docs.example/')
  await f.panel(512, 600)
  await f.show(true)
  await f.show(false, { open: true })
  await f.show(true)
  expect(view.setVisible.mock.calls.slice(-3).map(([v]: any) => v)).toEqual([true, false, true])
  expect(f.layouts(view)).toEqual([[1024, 640, 1], [1024, 1200, 0.5]])
  await f.agent('screenshot')
  expect(view.webContents.capturePage.mock.calls.at(-1)[0]).toEqual({ x: 0, y: 0, width: 512, height: 600 })
  await f.show(false)
  expect(f.layouts(view).at(-1)).toEqual([1024, 640, 1])
  await f.agent('screenshot')
  expect(view.webContents.capturePage.mock.calls.at(-1)[0]).toBeUndefined()
})

it('does not ask a crashed page for a layout, and asks again when a new one is there', async () => {
  const f = setup()
  await f.agent('scroll', { direction: 'down' })
  const [view] = f.views
  f.arrive(view, 'https://docs.example/')
  view.webContents.emit('render-process-gone', {}, {})
  await f.panel(512, 600); await f.show(true)
  expect(f.layouts(view)).toHaveLength(1)
  f.arrive(view, 'https://docs.example/')
  expect(f.layouts(view).at(-1)).toEqual([1024, 1200, 0.5])
})

it('stays as it is when the user takes the tab, and leaves the tabs of the user alone until the agent works in one', async () => {
  const f = setup()
  await f.agent('scroll', { direction: 'down' })
  f.arrive(f.views[0], 'https://docs.example/')
  await f.panel(512, 600); await f.show(true)
  const before = f.layouts(f.views[0]).length
  f.views[0].webContents.emit('before-input-event', { preventDefault() {} }, { type: 'keyDown', key: 'a' })
  expect(f.host.livePayload(4).userControl).toBe(true)
  expect(f.layouts(f.views[0])).toHaveLength(before)
  await f.host.invoke({ op: 'open', conversationId: 4 })
  f.arrive(f.views[1], 'https://mail.example/inbox')
  await f.host.invoke({ op: 'release', conversationId: 4 })
  expect(f.layouts(f.views[1])).toEqual([])
  await f.agent('scroll', { direction: 'down' })
  expect(f.layouts(f.views[1])).toEqual([[1024, 1200, 0.5]])
})

it('takes no picture of a tab the user opened before the agent has done something there itself', async () => {
  const f = setup()
  await f.host.invoke({ op: 'open', conversationId: 4 })
  f.arrive(f.views[0], 'https://mail.example/inbox')
  await f.host.invoke({ op: 'release', conversationId: 4 })
  await f.host.invoke({ op: 'card-watch', conversationId: 4, visible: true })
  const going = f.agent('navigate', { url: 'https://docs.example/' })
  await vi.advanceTimersByTimeAsync(2000)
  expect(f.pictures()).toEqual([])
  f.arrive(f.views[0], 'https://docs.example/')
  f.views[0].webContents.emit('did-finish-load')
  await vi.advanceTimersByTimeAsync(2000)
  expect((await going).ok).toBe(true)
  expect(new Set(f.pictures())).toEqual(new Set(['https://docs.example/']))
  await f.host.invoke({ op: 'card-watch', visible: false })
})

it('says what the agent is doing while it does it', async () => {
  const f = setup()
  await f.agent('scroll', { direction: 'down' })
  const ops = f.sent.filter(([c]) => c === 'browser-live').map(([, p]) => p.agentOp)
  expect(ops).toContain('scroll')
  expect(ops.at(-1)).toBeUndefined()
})

it.each(['navigation', 'resize', 'command'])('restores the desktop layout after detach on the next %s', async (trigger) => {
  const f = setup()
  await f.agent('press', { key: 'Enter' })
  const [view] = f.views
  f.arrive(view, 'https://docs.example/')
  await f.panel(512, 600); await f.show(true)
  const client = view.webContents.debugger
  client.detach()
  client.emit('detach', {}, 'canceled_by_user')
  const count = f.layouts(view).length
  if (trigger === 'navigation') f.arrive(view, 'https://docs.example/next')
  else if (trigger === 'resize') await f.panel(768, 600)
  else await f.agent('press', { key: 'Enter' })
  expect(f.layouts(view).slice(count)).toEqual(trigger === 'resize' ? [[1024, 800, 0.75]] : [[1024, 1200, 0.5]])
  expect(client.attach).toHaveBeenCalledTimes(2)
})

it('waits for a new layout trigger when DevTools refuses debugger attachment', async () => {
  const f = setup()
  await f.agent('press', { key: 'Enter' })
  const [view] = f.views
  f.arrive(view, 'https://docs.example/')
  const client = view.webContents.debugger
  client.detach()
  client.emit('detach', {}, 'replaced_with_devtools')
  client.attach.mockImplementationOnce(() => { throw new Error('Another debugger is already attached') })
  await f.panel(512, 600)
  await vi.advanceTimersByTimeAsync(5000)
  expect(client.attach).toHaveBeenCalledTimes(2)
  expect(f.layouts(view)).toHaveLength(1)
  await f.agent('press', { key: 'Enter' })
  expect(client.attach).toHaveBeenCalledTimes(3)
  expect(f.layouts(view)).toHaveLength(2)
})

it('emits no busy activity for invalid, user-controlled or halted commands', async () => {
  const f = setup()
  await f.agent('press', { key: 'Enter' })
  f.arrive(f.views[0], 'https://docs.example/')
  f.sent.length = 0
  expect(await f.agent('click')).toMatchObject({ ok: false, error: 'bad_args' })
  await f.host.invoke({ op: 'take-over', conversationId: 4 })
  expect(await f.agent('press', { key: 'Enter' })).toMatchObject({ ok: false, error: 'user_control' })
  await f.host.invoke({ op: 'release', conversationId: 4 })
  const navigation = f.agent('navigate', { url: 'https://docs.example/next' })
  await f.agent('halt')
  expect(await navigation).toMatchObject({ ok: false, error: 'halted' })
  expect(f.sent.filter(([channel, payload]) => channel === 'browser-live' && payload.agentOp)).toEqual([])
})

it('picks the element under the scaled annotate overlay', async () => {
  const f = setup()
  await f.agent('press', { key: 'Enter' })
  const [view] = f.views
  f.arrive(view, 'https://docs.example/')
  await f.panel(512, 600); await f.show(true)
  expect(f.layouts(view).at(-1)).toEqual([1024, 1200, 0.5])
  const place = { docId: 'd1', scroll: [0, 0], viewport: { width: 1024, height: 1200 } }
  const element = { id: 'd1-el1', kind: 'element', tag: 'button', role: 'button', path: 'button', name: 'Open', text: 'Open',
    box: { x: 110, y: 55, width: 30, height: 20 } }
  view.webContents.executeJavaScriptInIsolatedWorld = async (_world: number, [{ code }]: { code: string }[]) =>
    code.includes('.frame(') ? { ...place, elements: [element] } : place
  expect(await f.host.invoke({ op: 'annotate', conversationId: 4, on: true })).not.toHaveProperty('error')
  const overlay = f.views[1]
  overlay.webContents.emit('page-title-updated', {}, JSON.stringify({ q: 1, t: 'pick', x: 60, y: 30 }))
  await vi.advanceTimersByTimeAsync(0)
  expect(f.views).toHaveLength(3)
  expect(f.views[2].webContents.loadURL).toHaveBeenCalled()
})

it('tells the chat to drop its pictures when the chat, the browsing data or a site is deleted', async () => {
  const f = setup()
  await f.agent('scroll', { direction: 'down' })
  f.arrive(f.views[0], 'https://docs.example/')
  const forgets = () => f.sent.filter(([c, p]) => c === 'browser-card-frame' && p.forget).map(([, p]) => p.forget)
  await f.host.invoke({ op: 'close', conversationId: 4 })
  expect(forgets()).toEqual([{ conversationId: 4 }])
  const removed = f.host.invoke({ op: 'site-remove', site: 'docs.example' })
  await vi.advanceTimersByTimeAsync(5000); await removed
  expect(forgets().at(-1)).toEqual({ site: 'docs.example' })
  const cleared = f.host.invoke({ op: 'clear-browsing-data' })
  await vi.advanceTimersByTimeAsync(5000); await cleared
  expect(forgets().at(-1)).toBe('all')
})
