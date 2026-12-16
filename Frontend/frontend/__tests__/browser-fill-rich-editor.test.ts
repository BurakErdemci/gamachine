import { EventEmitter } from 'events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BrowserHost, type BrowserHostDeps } from '../main/helpers/browser-host'

// Same jsdom setup as browser-host.test.ts: the page script runs for real, the Electron side is a fake.
beforeEach(() => {
  vi.spyOn(Element.prototype, 'getClientRects').mockImplementation(() => [{}] as unknown as DOMRectList)
  Element.prototype.scrollIntoView = vi.fn()
  Object.defineProperty(HTMLElement.prototype, 'innerText', { configurable: true, get() { return this.textContent } })
  // jsdom has no isContentEditable.
  Object.defineProperty(HTMLElement.prototype, 'isContentEditable', {
    configurable: true,
    get() { const v = this.getAttribute('contenteditable'); return v !== null && v.toLowerCase() !== 'false' },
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
    id: 1, url: '', title: '', loading: false, loadingMain: false, destroyed: false,
    isDestroyed: () => wc.destroyed, getURL: () => wc.url, getTitle: () => wc.title, isLoading: () => wc.loading, isLoadingMainFrame: () => wc.loadingMain,
    setWindowOpenHandler: vi.fn(), loadURL: vi.fn(async (url: string) => { wc.loading = true; wc.pending = url }),
    stop: vi.fn(), reload: vi.fn(), focus: vi.fn(), close: vi.fn(() => { wc.destroyed = true }),
    sendInputEvent: vi.fn(), insertText: vi.fn(async () => {}), delete: vi.fn(() => { document.querySelectorAll('[contenteditable]').forEach((e) => { e.textContent = '' }) }), capturePage: vi.fn(),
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
    expect(f.wc.delete).toHaveBeenCalledTimes(1)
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

  it('keeps the preview limit and has no omitted count when nothing is cut', async () => {
    const f = fixture()
    await open(f, buttons(5))
    const snap = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: {} })
    expect((snap.elements as unknown[]).length).toBe(5)
    expect(snap.omitted_elements).toBeUndefined()
    await open(f, buttons(305))
    const big = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: {} })
    expect((big.elements as unknown[]).length).toBe(25)
    expect(big.omitted_elements).toBe(280)
  })

  const count = async (f: ReturnType<typeof fixture>, max_elements?: unknown) =>
    ((await f.host.handle({ op: 'snapshot', conversation_id: 4, args: max_elements === undefined ? {} : { max_elements } })).elements as unknown[]).length

  // Builds a 2100-element page: 5.3-6.6 s on the GitHub macOS runner (16 Dec 2026), over the 5 s default.
  it('clamps max_elements to 1..2000 and keeps the preview limit for invalid values', async () => {
    const f = fixture()
    await open(f, buttons(2100))
    expect(await count(f)).toBe(25)
    expect(await count(f, 0)).toBe(1)
    expect(await count(f, -5)).toBe(1)
    expect(await count(f, 0.4)).toBe(1)
    expect(await count(f, 1)).toBe(1)
    expect(await count(f, 2.9)).toBe(2)
    expect(await count(f, 1500)).toBe(1500)
    expect(await count(f, 99999)).toBe(2000)
    expect(await count(f, '5')).toBe(5)
    expect(await count(f, ' 7 ')).toBe(7)
    expect(await count(f, 'abc')).toBe(25)
    expect(await count(f, null)).toBe(25)
    expect(await count(f, '')).toBe(25)
    expect(await count(f, Number.NaN)).toBe(25)
    const all = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: 99999 } })
    expect(all.omitted_elements).toBe(100)
  }, 30_000)

  it('stops measuring elements once the limit is reached and reports the rest of the matches as omitted', async () => {
    const f = fixture()
    await open(f, buttons(500))
    const spy = vi.mocked(Element.prototype.getClientRects)
    spy.mockClear()
    const snap = await f.host.handle({ op: 'snapshot', conversation_id: 4, args: { max_elements: 3 } })
    expect((snap.elements as unknown[]).length).toBe(3)
    expect(snap.omitted_elements).toBe(497)
    expect(spy.mock.calls.length).toBeLessThan(10)
  })
})

// Rich editors as the page sees them: the node ignores textContent assignment (so only insertText can change it) and takes focus in jsdom.
function editor(f: ReturnType<typeof fixture>, initial: string, onInput: (held: string, typed: string) => string) {
  const node = document.querySelector('[contenteditable]') as HTMLElement
  node.setAttribute('tabindex', '0')
  const state = { held: initial }
  Object.defineProperty(node, 'textContent', { configurable: true, get: () => state.held, set: () => {} })
  f.wc.insertText.mockImplementation(async (text: string) => { state.held = onInput(state.held, text) })
  return state
}
const EDITOR = '<div contenteditable="true" role="textbox" aria-label="Box"></div>'
const run = (f: ReturnType<typeof fixture>, snap: any, ref: (n: string) => string, value: string) => fill(f, snap, ref('Box'), value)

// Runs `after` right after the page-side call named `fn` has returned, i.e. while the host awaits.
function afterPage(f: ReturnType<typeof fixture>, fn: string, after: () => void) {
  const real = f.wc.executeJavaScriptInIsolatedWorld.getMockImplementation()!
  f.wc.executeJavaScriptInIsolatedWorld.mockImplementation(async (world: number, scripts: { code: string }[], gesture: boolean) => {
    const result = await real(world, scripts, gesture)
    if (scripts[0].code.includes(`.${fn}(`)) after()
    return result
  })
}

describe('browser_fill read-back compares letters and digits', () => {
  // A plain field that shows the value inside longer text counts as reformatted (it holds the value); a rich editor never does.
  const cases: [string, string, string, string, boolean, 'ok' | 'reformatted' | 'rejected'][] = [
    // [name, field before, typed value, what the field holds after, rich expected ok, plain outcome]
    ['rejected input over content that contains the value', 'hello world', 'hello', 'hello world', false, 'reformatted'],
    ['an input handler that rewrites the value', '', 'hello', 'hello world', false, 'reformatted'],
    ['typed text appended to the old content', 'old', 'new', 'oldnew', false, 'reformatted'],
    ['a phone mask', '', '5551234567', '(555) 123-4567', true, 'ok'],
    ['thousands separators', '', '1234567', '1,234,567', true, 'ok'],
    ['markdown autoformat', '', '**bold**', 'bold', true, 'ok'],
    ['extra blank lines between paragraphs', '', 'a\nb\nc', 'a\n\n\nb\n\nc', true, 'ok'],
    ['a decimal pad', '', '12', '12.00', false, 'reformatted'],
    ['a field that dropped part of the value', '', 'hello world', 'hello', false, 'rejected'],
    ['a field that kept other text', '', 'hello', 'goodbye', false, 'rejected'],
  ]
  for (const [name, before, value, after, ok, plain] of cases) {
    it(`rich editor: ${name} -> ${ok ? 'ok' : 'editor_rejected_input'}`, async () => {
      const f = fixture()
      const { snap, ref } = await open(f, EDITOR)
      editor(f, before, () => after)
      const reply = await run(f, snap, ref, value)
      if (ok) expect(reply.error).toBeUndefined()
      else expect(reply.error).toBe('editor_rejected_input')
      expect(JSON.stringify(reply)).not.toContain('hello')
    })
    it(`plain input: ${name} -> ${ok ? 'ok' : 'editor_rejected_input'}`, async () => {
      const f = fixture()
      const { snap, ref } = await open(f, '<input id="p" aria-label="Box">')
      const input = document.getElementById('p') as HTMLInputElement
      // The page's own handler decides what the field shows once the value goes in.
      input.addEventListener('input', () => { input.value = after })
      const reply = await run(f, snap, ref, value)
      if (plain === 'rejected') expect(reply.error).toBe('editor_rejected_input')
      else expect(reply.error).toBeUndefined()
      if (plain === 'reformatted') expect(reply.reformatted).toBe(true)
      else expect(reply.reformatted).toBeUndefined()
      expect(JSON.stringify(reply)).not.toContain(after)
    })
  }

  it('textarea: reformatted, exact and rejected outcomes follow the plain input rule', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<textarea id="t" aria-label="Box"></textarea>')
    const area = document.getElementById('t') as HTMLTextAreaElement
    let shown = '12.00'
    area.addEventListener('input', () => { area.value = shown })
    const reformatted = await run(f, snap, ref, '12')
    expect(reformatted.error).toBeUndefined()
    expect(reformatted.reformatted).toBe(true)
    shown = '12'
    const exact = await run(f, snap, ref, '12')
    expect(exact.error).toBeUndefined()
    expect(exact.reformatted).toBeUndefined()
    shown = 'nope'
    expect((await run(f, snap, ref, '12')).error).toBe('editor_rejected_input')
  })

  it('plain input: a value with no letters or digits is never reformatted, only equal or rejected', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<input id="p" aria-label="Box">')
    const input = document.getElementById('p') as HTMLInputElement
    let shown = ' ... '
    input.addEventListener('input', () => { input.value = shown })
    const equal = await run(f, snap, ref, '...')
    expect(equal.error).toBeUndefined()
    expect(equal.reformatted).toBeUndefined()
    shown = 'x...'
    const other = await run(f, snap, ref, '...')
    expect(other.error).toBe('editor_rejected_input')
    expect(other.reformatted).toBeUndefined()
  })

  it('a value with no letters or digits needs the whitespace-squashed field to equal it', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, EDITOR)
    editor(f, '', (_h, typed) => typed)
    expect((await run(f, snap, ref, '...')).error).toBeUndefined()
    editor(f, 'x...', () => 'x...')
    expect((await run(f, snap, ref, '...')).error).toBe('editor_rejected_input')
  })
})

describe('browser_fill on a re-created editor node', () => {
  it('reads the focused contenteditable back when the framework replaced the node it was typing into', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="host">' + EDITOR + '</div>')
    f.wc.insertText.mockImplementation(async (text: string) => {
      const fresh = document.createElement('div')
      fresh.setAttribute('contenteditable', 'true')
      fresh.setAttribute('tabindex', '0')
      fresh.textContent = text
      document.getElementById('host')!.replaceChildren(fresh)
      fresh.focus()
    })
    const reply = await run(f, snap, ref, 'fresh words')
    expect(reply.error).toBeUndefined()
    expect(JSON.stringify(reply)).not.toContain('fresh')
  })

  it('still rejects when the re-created editor does not hold the value', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="host">' + EDITOR + '</div>')
    f.wc.insertText.mockImplementation(async () => {
      const fresh = document.createElement('div')
      fresh.setAttribute('contenteditable', 'true')
      fresh.setAttribute('tabindex', '0')
      document.getElementById('host')!.replaceChildren(fresh)
      fresh.focus()
    })
    expect((await run(f, snap, ref, 'fresh words')).error).toBe('editor_rejected_input')
  })
})

describe('browser_fill checks the page and the tab again before it types', () => {
  const setup = async (html = EDITOR, initial = '') => {
    const f = fixture()
    const { snap, ref } = await open(f, html)
    const state = editor(f, initial, (_h, t) => t)
    return { f, snap, ref, state }
  }
  const control = (f: ReturnType<typeof fixture>) => { (f.host as any).agentTab(4).userControl = true }

  it('refuses with user_control when the user takes the tab after the page selected the editor', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => control(f))
    expect((await run(f, snap, ref, 'x')).error).toBe('user_control')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with user_control when the user takes the tab while the focus check runs', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'ready', () => control(f))
    expect((await run(f, snap, ref, 'x')).error).toBe('user_control')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with halted when a Stop arrives after the page selected the editor', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => f.host.halt(4))
    expect((await run(f, snap, ref, 'x')).error).toBe('halted')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with halted when a Stop arrives during the focus check', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'ready', () => f.host.halt(4))
    expect((await run(f, snap, ref, 'x')).error).toBe('halted')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with page_changed when a navigation started after the page selected the editor', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => f.wc.emit('did-start-navigation', { isMainFrame: true }))
    expect((await run(f, snap, ref, 'x')).error).toBe('page_changed')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with page_changed when the main frame address differs', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => { f.wc.url = 'https://other.example/' })
    expect((await run(f, snap, ref, 'x')).error).toBe('page_changed')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with page_changed when the page navigates during the focus check', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'ready', () => f.wc.emit('did-start-navigation', { isMainFrame: true }))
    expect((await run(f, snap, ref, 'x')).error).toBe('page_changed')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with tab_closed when the tab is gone before typing', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => { f.wc.destroyed = true })
    expect((await run(f, snap, ref, 'x')).error).toBe('tab_closed')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with clearing when browsing data is cleared after the page selected the editor', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => { (f.host as any).clearing = true })
    expect((await run(f, snap, ref, 'x')).error).toBe('clearing')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('focuses the view before it types', async () => {
    const { f, snap, ref } = await setup()
    let focusedAtTyping = false
    f.wc.insertText.mockImplementation(async () => { focusedAtTyping = f.wc.focus.mock.calls.length > 0 })
    await run(f, snap, ref, 'x')
    expect(focusedAtTyping).toBe(true)
  })

  it('refuses with page_changed when the main frame is already loading, and neither types nor deletes', async () => {
    for (const value of ['new', '']) {
      const { f, snap, ref } = await setup(EDITOR, 'old')
      f.wc.loading = true
      f.wc.loadingMain = true
      expect((await run(f, snap, ref, value)).error).toBe('page_changed')
      expect(f.wc.executeJavaScriptInIsolatedWorld.mock.calls.some((c: any[]) => c[1][0].code.includes('.fill('))).toBe(false)
      expect(f.wc.insertText).not.toHaveBeenCalled()
      expect(f.wc.delete).not.toHaveBeenCalled()
    }
  })

  it('refuses with page_changed when the main frame starts loading again right before typing', async () => {
    for (const value of ['new', '']) {
      const { f, snap, ref } = await setup(EDITOR, 'old')
      afterPage(f, 'ready', () => { f.wc.loadingMain = true })
      expect((await run(f, snap, ref, value)).error).toBe('page_changed')
      expect(f.wc.insertText).not.toHaveBeenCalled()
      expect(f.wc.delete).not.toHaveBeenCalled()
    }
  })

  it('does not block on a same-document navigation', async () => {
    const { f, snap, ref } = await setup()
    f.wc.emit('did-start-navigation', { isMainFrame: true, isSameDocument: true, url: 'https://example.com/#a' })
    f.wc.emit('did-navigate-in-page', {}, 'https://example.com/#a', true)
    expect((await run(f, snap, ref, 'x')).error).toBeUndefined()
  })

  it('does not block while only a subframe or subresource loads', async () => {
    for (const value of ['x', '']) {
      const { f, snap, ref, state } = await setup(EDITOR, 'old')
      f.wc.delete.mockImplementation(() => { state.held = '' })
      f.wc.loading = true
      f.wc.loadingMain = false
      expect((await run(f, snap, ref, value)).error).toBeUndefined()
    }
  })

  it('refuses with focus_moved when focus is blurred to the body although the selection is still inside', async () => {
    const { f, snap, ref } = await setup()
    afterPage(f, 'fill', () => (document.activeElement as HTMLElement).blur())
    expect(document.activeElement).toBe(document.body)
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('types when focus sits on a node inside the selected editor', async () => {
    const { f, snap, ref } = await setup('<div contenteditable="true" role="textbox" aria-label="Box"><p id="in" contenteditable="true" tabindex="0">a</p></div>')
    afterPage(f, 'fill', () => {
      const p = document.getElementById('in')!
      p.focus()
      getSelection()!.setBaseAndExtent(p, 0, p, 0)
    })
    expect((await run(f, snap, ref, 'x')).error).toBeUndefined()
    expect(f.wc.insertText).toHaveBeenCalledWith('x')
  })

  it('refuses with focus_moved when focus left the editor', async () => {
    const { f, snap, ref } = await setup(EDITOR + '<input id="other" aria-label="Other">')
    afterPage(f, 'fill', () => document.getElementById('other')!.focus())
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with focus_moved when focus left the editor although the selection is still inside it', async () => {
    const { f, snap, ref } = await setup(EDITOR + '<input id="other" aria-label="Other">')
    afterPage(f, 'fill', () => {
      document.getElementById('other')!.focus()
      const node = document.querySelector('[contenteditable]')!
      getSelection()!.setBaseAndExtent(node, 0, node, 0)
    })
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with focus_moved when the selection left the editor although focus is still on it', async () => {
    const { f, snap, ref } = await setup(EDITOR + '<p id="outside">text</p>')
    afterPage(f, 'fill', () => {
      (document.querySelector('[contenteditable]') as HTMLElement).focus()
      const p = document.getElementById('outside')!
      getSelection()!.setBaseAndExtent(p, 0, p, 1)
    })
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with focus_moved when the selection left the editor', async () => {
    const { f, snap, ref } = await setup(EDITOR + '<p id="outside">text</p>')
    afterPage(f, 'fill', () => { const p = document.getElementById('outside')!; getSelection()!.setBaseAndExtent(p, 0, p, 1) })
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with focus_moved when an iframe has focus', async () => {
    const { f, snap, ref } = await setup(EDITOR + '<iframe id="fr" tabindex="0"></iframe>')
    afterPage(f, 'fill', () => document.getElementById('fr')!.focus())
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('refuses with focus_moved when a contenteditable iframe inside the editor has focus', async () => {
    const { f, snap, ref } = await setup('<div contenteditable="true" role="textbox" aria-label="Box"><iframe id="fr" contenteditable="true" tabindex="0"></iframe></div>')
    afterPage(f, 'fill', () => document.getElementById('fr')!.focus())
    expect((await run(f, snap, ref, 'x')).error).toBe('focus_moved')
    expect(f.wc.insertText).not.toHaveBeenCalled()
  })

  it('does not read a contenteditable iframe back as the editor', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="host">' + EDITOR + '</div>')
    f.wc.delete.mockImplementation(() => {
      const frame = document.createElement('iframe')
      frame.setAttribute('contenteditable', 'true')
      frame.setAttribute('tabindex', '0')
      document.getElementById('host')!.replaceChildren(frame)
      frame.focus()
    })
    expect((await run(f, snap, ref, '')).error).toBe('editor_rejected_input')
  })

  it('reads the inner editor back for a nested editor, not the outer editing host', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="outer" contenteditable="true">prefix<div id="inner" contenteditable="true" tabindex="0" role="textbox" aria-label="Box"></div></div>')
    const inner = document.getElementById('inner')!
    let held = ''
    Object.defineProperty(inner, 'textContent', { configurable: true, get: () => held, set: () => {} })
    f.wc.insertText.mockImplementation(async (t: string) => { held = t })
    expect((await run(f, snap, ref, 'nested words')).error).toBeUndefined()
    held = ''
    f.wc.insertText.mockImplementation(async () => {})
    expect((await run(f, snap, ref, 'nested words')).error).toBe('editor_rejected_input')
  })

  it('types into a nested contenteditable although an editable ancestor reports the focus', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="outer" contenteditable="true"><div id="inner" contenteditable="true" role="textbox" aria-label="Box"></div></div>')
    const inner = document.getElementById('inner')!
    inner.setAttribute('tabindex', '0')
    let held = ''
    Object.defineProperty(inner, 'textContent', { configurable: true, get: () => held, set: () => {} })
    f.wc.insertText.mockImplementation(async (t: string) => { held = t })
    const reply = await run(f, snap, ref, 'nested words')
    expect(reply.error).toBeUndefined()
    expect(f.wc.insertText).toHaveBeenCalledWith('nested words')
  })

  it('types when focus sits on the editable ancestor of the selected nested editor', async () => {
    const f = fixture()
    const { snap, ref } = await open(f, '<div id="outer" contenteditable="true" tabindex="0"><div id="inner" contenteditable="true" tabindex="0" role="textbox" aria-label="Box"></div></div>')
    const inner = document.getElementById('inner')!
    let held = ''
    Object.defineProperty(inner, 'textContent', { configurable: true, get: () => held, set: () => {} })
    f.wc.insertText.mockImplementation(async (t: string) => { held = t })
    afterPage(f, 'fill', () => { document.getElementById('outer')!.focus(); getSelection()!.setBaseAndExtent(inner, 0, inner, 0) })
    expect((await run(f, snap, ref, 'nested words')).error).toBeUndefined()
    expect(f.wc.insertText).toHaveBeenCalledWith('nested words')
  })

  it('keeps the editor content for an empty value when the user takes the tab mid-way', async () => {
    const { f, snap, ref, state } = await setup(EDITOR, 'precious draft')
    afterPage(f, 'fill', () => control(f))
    expect((await run(f, snap, ref, '')).error).toBe('user_control')
    expect(f.wc.delete).not.toHaveBeenCalled()
    expect(state.held).toBe('precious draft')
  })

  it('keeps the editor content for an empty value when a Stop arrives mid-way', async () => {
    const { f, snap, ref, state } = await setup(EDITOR, 'precious draft')
    afterPage(f, 'fill', () => f.host.halt(4))
    expect((await run(f, snap, ref, '')).error).toBe('halted')
    expect(f.wc.delete).not.toHaveBeenCalled()
    expect(state.held).toBe('precious draft')
  })
})
