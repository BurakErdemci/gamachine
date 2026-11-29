import { EventEmitter } from 'events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BrowserHost, type BrowserHostDeps } from '../main/helpers/browser-host'

// Same jsdom setup as browser-fill-rich-editor.test.ts: the page script runs for real, the Electron side is a fake.
beforeEach(() => {
  vi.spyOn(Element.prototype, 'getClientRects').mockImplementation(() => [{}] as unknown as DOMRectList)
  Element.prototype.scrollIntoView = vi.fn()
  Object.defineProperty(HTMLElement.prototype, 'innerText', { configurable: true, get() { return this.textContent } })
  window.scrollBy = vi.fn() as typeof window.scrollBy
})
afterEach(() => {
  vi.restoreAllMocks()
  delete (globalThis as any).__gmBrowser
  document.body.innerHTML = ''
})

function fixture() {
  const wc: any = new EventEmitter()
  Object.assign(wc, {
    id: 1, url: '', title: '', loading: false, loadingMain: false, destroyed: false,
    isDestroyed: () => wc.destroyed, getURL: () => wc.url, getTitle: () => wc.title, isLoading: () => wc.loading, isLoadingMainFrame: () => wc.loadingMain,
    setWindowOpenHandler: vi.fn(), loadURL: vi.fn(async (url: string) => { wc.loading = true; wc.pending = url }),
    stop: vi.fn(), reload: vi.fn(), focus: vi.fn(), close: vi.fn(() => { wc.destroyed = true }),
    sendInputEvent: vi.fn(), insertText: vi.fn(async () => {}), capturePage: vi.fn(),
    navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack: vi.fn(), goForward: vi.fn() },
    executeJavaScriptInIsolatedWorld: vi.fn(async (_world: number, scripts: { code: string }[]) => (0, eval)(scripts[0].code)),
    finish(url: string) { wc.url = url; wc.title = 'Page'; wc.loading = false; wc.emit('did-finish-load') },
  })
  const view: any = { webContents: wc, setBounds: vi.fn(), setVisible: vi.fn() }
  const session: any = new EventEmitter()
  Object.assign(session, { setPermissionRequestHandler: vi.fn(), setPermissionCheckHandler: vi.fn(), clearStorageData: vi.fn(async () => {}), clearCache: vi.fn(async () => {}),
    webRequest: { onBeforeRequest: vi.fn(), onResponseStarted: vi.fn(), onCompleted: vi.fn() } })
  const win: any = { isDestroyed: () => false, contentView: { addChildView: vi.fn(), removeChildView: vi.fn() }, webContents: { send: vi.fn() } }
  const deps: BrowserHostDeps = {
    window: () => win, createView: vi.fn(() => view), fromPartition: vi.fn(() => session),
    http: { request: vi.fn(async () => ({ data: {} })) } as any, baseUrl: () => 'http://127.0.0.1:9', appToken: 'tok', uiSecret: 'secret',
    lookup: vi.fn(async () => [{ address: '93.184.216.34', family: 4 }]) as any, onHalt: vi.fn(), now: () => 1_000,
    history: { visit: vi.fn(), update: vi.fn(), list: vi.fn(() => []), clear: vi.fn(), flush: vi.fn() } as any,
    fetch: vi.fn(async () => { throw new Error('no network') }) as any,
  }
  return { host: new BrowserHost(deps), wc }
}

async function open(f: ReturnType<typeof fixture>, html: string) {
  const reply = f.host.handle({ op: 'navigate', conversation_id: 4, args: { url: 'https://example.com/' } })
  await vi.waitFor(() => expect(f.wc.pending).toBe('https://example.com/'))
  delete (globalThis as any).__gmBrowser
  document.body.innerHTML = html
  f.wc.pending = undefined
  f.wc.finish('https://example.com/')
  await reply
}

const buttons = (n: number) => Array.from({ length: n }, (_, i) => `<button>B${i}</button>`).join('')
const snapshot = (f: ReturnType<typeof fixture>, args: Record<string, unknown> = {}) =>
  f.host.handle({ op: 'snapshot', conversation_id: 4, args })

describe('browser_snapshot default element limit', () => {
  it('lists 100 elements by default and counts the rest as omitted', async () => {
    const f = fixture()
    await open(f, buttons(270))
    const snap = await snapshot(f)
    expect((snap.elements as unknown[]).length).toBe(100)
    expect(snap.omitted_elements).toBe(170)
  })

  it('lists everything with no omitted count when the page has 100 or fewer', async () => {
    const f = fixture()
    await open(f, buttons(100))
    const snap = await snapshot(f)
    expect((snap.elements as unknown[]).length).toBe(100)
    expect(snap.omitted_elements).toBeUndefined()
  })

  it('lists more than 100 when max_elements asks for it, still clamped at 2000', async () => {
    const f = fixture()
    await open(f, buttons(2100))
    const more = await snapshot(f, { max_elements: 270 })
    expect((more.elements as unknown[]).length).toBe(270)
    expect(more.omitted_elements).toBe(1830)
    const most = await snapshot(f, { max_elements: 99999 })
    expect((most.elements as unknown[]).length).toBe(2000)
    expect(most.omitted_elements).toBe(100)
  })
})
