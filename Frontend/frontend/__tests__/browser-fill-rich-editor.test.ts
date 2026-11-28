import { EventEmitter } from 'events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BrowserHost, type BrowserHostDeps } from '../main/helpers/browser-host'

// Same jsdom setup as browser-host.test.ts: the page script runs for real, the Electron side is a fake.
beforeEach(() => {
  vi.spyOn(Element.prototype, 'getClientRects').mockImplementation(() => [{}] as unknown as DOMRectList)
  Element.prototype.scrollIntoView = vi.fn()
  Object.defineProperty(HTMLElement.prototype, 'innerText', { configurable: true, get() { return this.textContent } })
  // jsdom has no isContentEditable and no execCommand.
  Object.defineProperty(HTMLElement.prototype, 'isContentEditable', {
    configurable: true,
    get() { const v = this.getAttribute('contenteditable'); return v !== null && v.toLowerCase() !== 'false' },
  })
  ;(document as any).execCommand = vi.fn((cmd: string) => {
    if (cmd === 'delete') document.querySelectorAll('[contenteditable]').forEach((e) => { e.textContent = '' })
    return true
  })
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
    id: 1, url: '', title: '', loading: false, destroyed: false,
    isDestroyed: () => wc.destroyed, getURL: () => wc.url, getTitle: () => wc.title, isLoading: () => wc.loading,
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
  const snap = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: {} })
  const elements = snap.elements as { ref: string; name: string }[]
  return { snap, ref: (name: string) => elements.find((e) => e.name === name)!.ref }
}

const fill = (f: ReturnType<typeof fixture>, snap: any, ref: string, value: string) =>
  f.host.handle({ op: 'fill', conversation_id: 4, args: { snapshot_id: snap.snapshot_id, ref, value } })

describe('browser_fill on rich editors', () => {
  it('types into a contenteditable that ignores textContent through insertText, after selecting its content', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="e" contenteditable="true" role="textbox" aria-label="Lyrics">old</div>')
    const editor = document.getElementById('e')!
    // Like ProseMirror: assigning textContent is undone, only real input sticks.
    let held = 'old'
    Object.defineProperty(editor, 'textContent', { configurable: true, get: () => held, set: () => {} })
    f.wc.insertText.mockImplementation(async (text: string) => {
      expect(String(getSelection())).toBe('old')
      held = text
    })
    const reply = await fill(f, snap, ref('Lyrics'), 'line one\nline two')
    expect(reply).toMatchObject({ ok: true })
    expect(reply.error).toBeUndefined()
    expect(f.wc.insertText).toHaveBeenCalledWith('line one\nline two')
    expect(held).toBe('line one\nline two')
    expect(JSON.stringify(reply)).not.toContain('line one')
  })

  it('answers editor_rejected_input when the editor keeps ignoring the input, without echoing any text', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div contenteditable="true" aria-label="Lyrics"></div>')
    const editor = document.querySelector('[contenteditable]')!
    Object.defineProperty(editor, 'textContent', { configurable: true, get: () => '', set: () => {} })
    const reply = await fill(f, snap, ref('Lyrics'), 'secret words')
    expect(f.wc.insertText).toHaveBeenCalledWith('secret words')
    expect(reply.error).toBe('editor_rejected_input')
    expect(JSON.stringify(reply)).not.toContain('secret')
  })

  it('finds the contenteditable inside a role=textbox wrapper', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div role="textbox" aria-label="Body"><p contenteditable="true"></p></div>')
    f.wc.insertText.mockImplementation(async (text: string) => { document.querySelector('p')!.textContent = text })
    expect((await fill(f, snap, ref('Body'), 'hello')).error).toBeUndefined()
    expect(f.wc.insertText).toHaveBeenCalledWith('hello')
  })

  it('clears an editor for an empty value without typing', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div contenteditable="true" aria-label="Lyrics">old</div>')
    expect((await fill(f, snap, ref('Lyrics'), '')).error).toBeUndefined()
    expect(f.wc.insertText).not.toHaveBeenCalled()
    expect(document.querySelector('[contenteditable]')!.textContent).toBe('')
  })

  it('does not type while the user holds the tab', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div contenteditable="true" aria-label="Lyrics"></div>')
    ;(f.host as any).agentTab(4).userControl = true
    expect((await fill(f, snap, ref('Lyrics'), 'x')).error).toBe('user_control')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('keeps the plain input path: value set, no insertText, read back', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<input id="u" aria-label="User"><input id="r" aria-label="Rigid">')
    const reply = await fill(f, snap, ref('User'), 'walker')
    expect(reply.error).toBeUndefined()
    expect((document.getElementById('u') as HTMLInputElement).value).toBe('walker')
    expect(f.wc.insertText).not.toHaveBeenCalled()
    // A page that rewrites the value on input rejects the fill.
    const rigid = document.getElementById('r') as HTMLInputElement
    rigid.addEventListener('input', () => { rigid.value = '' })
    expect((await fill(f, snap, ref('Rigid'), 'abc')).error).toBe('editor_rejected_input')
  })
})

describe('browser_snapshot max_elements', () => {
  const buttons = (n: number) => Array.from({ length: n }, (_, i) => `<button>B${i}</button>`).join('')

  it('lists at most max_elements and says how many were omitted', async () => {
    const f = fixture()
    await open(f, buttons(10))
    const snap = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: 4 } })
    expect((snap.elements as unknown[]).length).toBe(4)
    expect(snap.omitted_elements).toBe(6)
  })

  it('keeps the default of 300 and has no omitted count when nothing is cut', async () => {
    const f = fixture()
    await open(f, buttons(5))
    const snap = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: {} })
    expect((snap.elements as unknown[]).length).toBe(5)
    expect(snap.omitted_elements).toBeUndefined()
    await open(f, buttons(305))
    const big = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: {} })
    expect((big.elements as unknown[]).length).toBe(300)
    expect(big.omitted_elements).toBe(5)
  })

  it('clamps max_elements to 1..2000', async () => {
    const f = fixture()
    await open(f, buttons(3))
    expect(((await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: 0 } })).elements as unknown[]).length).toBe(3)
    expect(((await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: -5 } })).elements as unknown[]).length).toBe(3)
    expect(((await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: 1 } })).elements as unknown[]).length).toBe(1)
    await open(f, buttons(2100))
    const all = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: 99999 } })
    expect((all.elements as unknown[]).length).toBe(2000)
    expect(all.omitted_elements).toBe(100)
  })
})
