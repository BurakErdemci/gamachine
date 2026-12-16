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
  it('previews a catalog and keeps full text and refs available on demand', async () => {
    const f = fixture()
    const cards = Array.from({ length: 135 }, (_, i) =>
      `<article><a href="https://example.com/assets/forest-${i}">Forest Environment Pack ${i}</a>
       Low-poly trees, terrain materials, flowers and modular rocks for Unity. Includes seasonal variants and a demo scene.
       <button>Add pack ${i} to collection</button></article>`)
    await open(f, cards.join('\n'))
    const snap = await snapshot(f)
    expect(snap.text).toHaveLength(2000)
    expect(snap.truncated).toBe(true)
    expect(snap.elements).toHaveLength(25)
    expect(snap.omitted_elements).toBe(245)
    const previous = await snapshot(f, { max_chars: 20_000, max_elements: 100 })
    const full = await snapshot(f, { full: true })
    expect(full.elements).toHaveLength(270)
    expect(full.truncated).toBe(false)
    expect(full.snapshot_id).not.toBe(snap.snapshot_id)
    expect(full.text).toContain('Add pack 134')
    const size = (value: unknown) => Buffer.byteLength(JSON.stringify(value))
    expect(size(snap)).toBeLessThan(size(previous) / 4)
    const custom = await snapshot(f, { full: true, max_chars: 120, max_elements: 10 })
    expect(custom.elements).toHaveLength(10)
    expect(custom.text).toHaveLength(120)
  })

  it('lists everything with no omitted count when the page fits', async () => {
    const f = fixture()
    await open(f, buttons(25))
    const snap = await snapshot(f)
    expect(snap.elements).toHaveLength(25)
    expect(snap.omitted_elements).toBeUndefined()
  })

  it.each([[2_000, {}], [100_000, { full: true }], [5, { max_chars: 5 }]] as const)(
    'keeps Unicode characters whole at the %i-character limit', async (limit, args) => {
      const f = fixture()
      const prefix = 'x'.repeat(limit - 1)
      const label = 'x'.repeat(119)
      const value = 'x'.repeat(199)
      await open(f, `${prefix}😀suffix<input aria-label="${label}😀" value="${value}😀">`)
      const snap = await snapshot(f, args)
      expect(snap.truncated).toBe(true)
      expect(snap.text).toHaveLength(limit - 1)
      expect(snap.text).toBe(prefix)
      expect(snap.elements).toMatchObject([{ name: label, value }])
      if (limit < 100_000) {
        expect((await snapshot(f, { full: true })).text).toBe(`${prefix}😀suffix`)
      }
    },
  )

  it.each([[1920, 1080, false, { width: 768 }], [900, 1600, false, { height: 768 }],
    [1920, 1080, true, { width: 1280 }]] as const)('resizes %i by %i, full=%s', async (width, height, full, expected) => {
    const f = fixture()
    await open(f, buttons(2))
    const resize = vi.fn(() => ({ toPNG: () => Buffer.from('png') }))
    f.wc.capturePage.mockResolvedValue({ isEmpty: () => false, getSize: () => ({ width, height }), resize })
    await f.host.handle({ op: 'screenshot', conversation_id: 4, args: full ? { full } : {} })
    expect(resize).toHaveBeenCalledWith({ ...expected, quality: 'good' })
  })

  // Builds a 2100-element page: 5.3-6.6 s on the GitHub macOS runner (16 Dec 2026), over the 5 s default.
  it('lists more than 100 when max_elements asks for it, still clamped at 2000', async () => {
    const f = fixture()
    await open(f, buttons(2100))
    const more = await snapshot(f, { max_elements: 270 })
    expect((more.elements as unknown[]).length).toBe(270)
    expect(more.omitted_elements).toBe(1830)
    const most = await snapshot(f, { max_elements: 99999 })
    expect((most.elements as unknown[]).length).toBe(2000)
    expect(most.omitted_elements).toBe(100)
  }, 30_000)
})
