import { EventEmitter } from 'events'
import React from 'react'
import { act, cleanup, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BrowserHost, type BrowserHostDeps } from '../main/helpers/browser-host'
import { BrowserPanel } from '../renderer/components/home/BrowserPanel'
import { AppearanceContext, applyZoom, DEFAULTS, type Appearance } from '../renderer/lib/appearance'

function fakeWebContents() {
  const wc: any = new EventEmitter()
  Object.assign(wc, {
    url: '', title: '', loading: false, destroyed: false, openHandler: null as any,
    isDestroyed: () => wc.destroyed,
    getURL: () => wc.url,
    getTitle: () => wc.title,
    isLoading: () => wc.loading, isLoadingMainFrame: () => wc.loading,
    setWindowOpenHandler: (h: any) => { wc.openHandler = h },
    loadURL: vi.fn(async (url: string) => { wc.loading = true; wc.pending = url }),
    stop: vi.fn(() => { wc.loading = false }),
    reload: vi.fn(),
    focus: vi.fn(),
    close: vi.fn(() => { wc.destroyed = true }),
    sendInputEvent: vi.fn(),
    executeJavaScript: vi.fn(async () => undefined),
    capturePage: vi.fn(),
    navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack: vi.fn(), goForward: vi.fn() },
    executeJavaScriptInIsolatedWorld: vi.fn(async () => ({})),
    finish(url: string, title = 'Page') { wc.url = url; wc.title = title; wc.loading = false; wc.emit('did-finish-load') },
  })
  return wc
}

function fakeView(id: number) {
  const wc = fakeWebContents()
  wc.id = id
  return { webContents: wc, setBounds: vi.fn(), setVisible: vi.fn() } as any
}

function fixture(getZoomFactor?: () => number) {
  const view = fakeView(1)
  const wc = view.webContents
  const session: any = new EventEmitter()
  session.setPermissionRequestHandler = vi.fn()
  session.setPermissionCheckHandler = vi.fn()
  session.clearStorageData = vi.fn(async () => {})
  session.clearCache = vi.fn(async () => {})
  session.webRequest = { onBeforeRequest: vi.fn(), onResponseStarted: vi.fn(), onCompleted: vi.fn() }
  const webContents: any = { send: vi.fn() }
  if (getZoomFactor) webContents.getZoomFactor = getZoomFactor
  const win: any = {
    isDestroyed: () => false,
    contentView: { addChildView: vi.fn(), removeChildView: vi.fn() },
    webContents,
  }
  const http = { request: vi.fn(async () => ({ data: {} })) }
  const lookup = vi.fn(async () => [{ address: '93.184.216.34', family: 4 }])
  const views = [view]
  const deps: BrowserHostDeps = {
    window: () => win,
    createView: vi.fn(() => {
      const next = fakeView(views.length + 1)
      views.push(next)
      return next
    }).mockReturnValueOnce(view),
    fromPartition: vi.fn(() => session),
    http,
    baseUrl: () => 'http://127.0.0.1:9',
    appToken: 'tok',
    uiSecret: 'secret',
    lookup,
  }
  const host = new BrowserHost(deps)
  return { host, view, wc, win, views }
}

async function openTab(f: ReturnType<typeof fixture>, url = 'https://example.com/', conversationId = 4) {
  const reply = f.host.handle({ op: 'navigate', conversation_id: conversationId, args: { url } })
  await vi.waitFor(() => expect(f.wc.loadURL).toHaveBeenCalledWith(url))
  f.wc.finish(url)
  return reply
}

const CSS_BOUNDS = { x: 1422, y: 100, width: 400, height: 300 }

describe('BrowserHost set-bounds zoom scaling', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('multiplies CSS bounds by sender getZoomFactor() 1.1', async () => {
    const f = fixture(() => 1.1)
    await openTab(f)
    f.view.setBounds.mockClear()

    const res = await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })
    const expected = { x: 1564, y: 110, width: 440, height: 330 }
    expect(res).toEqual({ bounds: expected })
    expect(f.view.setBounds).toHaveBeenCalledWith(expected)
  })

  it('multiplies CSS bounds by sender getZoomFactor() 1.25', async () => {
    const f = fixture(() => 1.25)
    await openTab(f)
    f.view.setBounds.mockClear()

    const res = await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })
    const expected = { x: 1778, y: 125, width: 500, height: 375 }
    expect(res).toEqual({ bounds: expected })
    expect(f.view.setBounds).toHaveBeenCalledWith(expected)
  })

  it('leaves CSS bounds unchanged when sender getZoomFactor() is 1.0', async () => {
    const f = fixture(() => 1.0)
    await openTab(f)
    f.view.setBounds.mockClear()

    const res = await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })
    expect(res).toEqual({ bounds: CSS_BOUNDS })
    expect(f.view.setBounds).toHaveBeenCalledWith(CSS_BOUNDS)
  })

  it('scales CSS bounds down when sender getZoomFactor() is 0.9', async () => {
    const f = fixture(() => 0.9)
    await openTab(f)
    f.view.setBounds.mockClear()

    const res = await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: { x: 1000, y: 100, width: 400, height: 300 } })
    const expected = { x: 900, y: 90, width: 360, height: 270 }
    expect(res).toEqual({ bounds: expected })
    expect(f.view.setBounds).toHaveBeenCalledWith(expected)
  })

  it('re-applies updated scaled bounds when zoom changes while the tab is open', async () => {
    let zoom = 1.0
    const f = fixture(() => zoom)
    await openTab(f)
    f.view.setBounds.mockClear()

    await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })
    expect(f.view.setBounds).toHaveBeenLastCalledWith(CSS_BOUNDS)

    zoom = 1.1
    await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })
    expect(f.view.setBounds).toHaveBeenLastCalledWith({ x: 1564, y: 110, width: 440, height: 330 })
  })

  it('falls back to factor 1 when getZoomFactor is absent or invalid', async () => {
    const absent = fixture()
    expect(await absent.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })).toEqual({ bounds: CSS_BOUNDS })

    for (const bad of [0, -1, Number.NaN, Number.POSITIVE_INFINITY]) {
      const f = fixture(() => bad)
      expect(await f.host.invoke({ op: 'set-bounds', conversationId: 4, bounds: CSS_BOUNDS })).toEqual({ bounds: CSS_BOUNDS })
    }
  })
})

describe('BrowserPanel re-sends set-bounds on text size change', () => {
  let invoke: ReturnType<typeof vi.fn>

  beforeEach(() => {
    invoke = vi.fn(async (_c: string, req: any) => (req?.op === 'panel-status' ? { active: false, conversationId: 3, tabs: [] } : { ok: true }))
    vi.stubGlobal('ipc', { invoke, on: vi.fn(() => () => {}) })
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => ({
      left: 1422, top: 100, width: 400, height: 300, right: 1822, bottom: 400, x: 1422, y: 100, toJSON: () => ({}),
    }) as DOMRect)
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('aligns the overlay and frozen pick after a delayed text size acknowledgement', async () => {
    vi.useFakeTimers()
    let zoom = 1
    const f = fixture(() => zoom)
    await f.host.handle({ op: 'scroll', conversation_id: 4, args: { direction: 'down' } })
    f.wc.finish('https://example.com/')
    const frame = { docId: 'doc', scroll: [0, 0], viewport: { width: 400, height: 300 }, elements: [] }
    f.wc.executeJavaScriptInIsolatedWorld.mockResolvedValue(frame)
    f.wc.capturePage.mockResolvedValue({ isEmpty: () => false, getSize: () => frame.viewport, toJPEG: () => Buffer.from('jpeg') })
    invoke.mockImplementation((channel, input) => {
      if (channel === 'app-zoom-set') return new Promise(resolve => setTimeout(() => { zoom = input; resolve(true) }, 150))
      return f.host.invoke(input)
    })
    const tree = (textSize: Appearance['textSize']) => React.createElement(AppearanceContext.Provider,
      { value: { appearance: { ...DEFAULTS, textSize }, setAppearance: () => {} } },
      React.createElement(BrowserPanel, { visible: true, conversationId: 4, running: false, onStop: async () => {}, onNeedChat: async () => 4 }))
    const panel = render(tree('normal'))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    await f.host.invoke({ op: 'visible', conversationId: 4, visible: true })
    await f.host.invoke({ op: 'annotate', conversationId: 4, on: true })
    const overlay = f.views[1]
    expect(overlay.setBounds).toHaveBeenLastCalledWith(CSS_BOUNDS)
    const rect = { x: 10, y: 40, width: 25, height: 35 }
    overlay.webContents.emit('page-title-updated', {}, JSON.stringify({ t: 'area', rect }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const box = f.views[2]
    const before = box.setBounds.mock.lastCall[0]
    await act(async () => { applyZoom('large'); panel.rerender(tree('large')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(zoom).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(500) })
    expect(zoom).toBe(1.1)
    const scaled = { x: 1564, y: 110, width: 440, height: 330 }
    expect(f.view.setBounds).toHaveBeenLastCalledWith(scaled)
    expect(overlay.setBounds).toHaveBeenLastCalledWith(scaled)
    expect(box.setVisible).toHaveBeenLastCalledWith(true)
    expect(box.setBounds.mock.lastCall[0]).toMatchObject({ x: before.x + 142, y: before.y + 10 })
    const freezes = overlay.webContents.executeJavaScript.mock.calls.filter(([code]: string[]) => code.startsWith('window.__freeze('))
    expect(freezes.at(-1)[0]).toContain(JSON.stringify(rect))
  })

  it('sends set-bounds again when appearance.textSize changes even with identical CSS rect', async () => {
    const sentBounds = () => invoke.mock.calls.filter(c => c[1]?.op === 'set-bounds').map(c => c[1].bounds)
    const renderWith = (appearance: Appearance) => React.createElement(
      AppearanceContext.Provider,
      { value: { appearance, setAppearance: () => {} } },
      React.createElement(BrowserPanel, { visible: true, conversationId: 3, running: false, onStop: async () => {}, onNeedChat: async () => 3 }),
    )

    const { rerender } = render(renderWith({ ...DEFAULTS, textSize: 'normal' }))
    await waitFor(() => expect(sentBounds().length).toBeGreaterThanOrEqual(1))
    const before = sentBounds().length

    await act(async () => {
      rerender(renderWith({ ...DEFAULTS, textSize: 'large' }))
    })
    await waitFor(() => expect(sentBounds().length).toBeGreaterThan(before))
    expect(sentBounds().at(-1)).toEqual({ x: 1422, y: 100, width: 400, height: 300 })
  })
})
