import { EventEmitter } from 'events'
import { createElement } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { BrowserHost } from '../main/helpers/browser-host'
import { BrowserPanel } from '../renderer/components/home/BrowserPanel'

const dialog = vi.hoisted(() => ({
  showMessageBox: vi.fn(), showMessageBoxSync: vi.fn(), showErrorBox: vi.fn(),
  showSaveDialog: vi.fn(), showSaveDialogSync: vi.fn(), showOpenDialog: vi.fn(), showOpenDialogSync: vi.fn(),
}))
vi.mock('electron', () => ({ dialog, default: { dialog } }))

afterEach(() => {
  vi.useRealTimers()
  cleanup()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

const scroll = { op: 'scroll', conversation_id: 4, args: { direction: 'down' } }

async function fixture(register: () => Promise<object> = async () => ({ identifier: 'initial' })) {
  const session: any = Object.assign(new EventEmitter(), {
    setPermissionRequestHandler: vi.fn(), setPermissionCheckHandler: vi.fn(),
    webRequest: { onBeforeRequest: vi.fn(), onResponseStarted: vi.fn(), onCompleted: vi.fn(), onHeadersReceived: vi.fn() },
  })
  let nextId = 0
  const createView = vi.fn((_options) => {
    let attached = false
    const wc = Object.assign(new EventEmitter(), {
      id: ++nextId, isDestroyed: () => false, getURL: () => 'https://music.example/', getTitle: () => '', isLoading: () => false,
      setWindowOpenHandler: vi.fn(), executeJavaScriptInIsolatedWorld: vi.fn(async () => ({})),
      loadURL: vi.fn(async (_url: string) => {}),
      debugger: Object.assign(new EventEmitter(), {
        attach: vi.fn(() => { attached = true }), detach: vi.fn(() => { attached = false }), isAttached: () => attached,
        sendCommand: vi.fn(async (method: string, _params?: any) => method === 'Page.addScriptToEvaluateOnNewDocument' ? register() : {}),
      }),
      mainFrame: { frameTreeNodeId: 42, framesInSubtree: [{ executeJavaScript: vi.fn(async (_source: string) => {}) }] },
    })
    // Electron installs this listener before returning the view. A second listener cannot veto it.
    wc.on('-run-dialog', dialog.showMessageBox)
    return { webContents: wc, setBounds: vi.fn(), setVisible: vi.fn() }
  })
  const send = vi.fn()
  const host = new BrowserHost({
    window: () => ({ isDestroyed: () => false, contentView: { addChildView: vi.fn() }, webContents: { send } } as any),
    createView: createView as any, fromPartition: () => session, downloadsDir: () => 'Downloads', fileExists: () => false,
    lookup: async () => [{ address: '93.184.216.34', family: 4 }],
    http: { request: vi.fn(async () => ({ data: {} })) } as any,
    baseUrl: () => 'http://127.0.0.1:9', appToken: 'tok', uiSecret: 'secret',
  })
  await host.handle(scroll)
  const wc = createView.mock.results[0].value.webContents as ReturnType<typeof createView>['webContents']
  const item = Object.assign(new EventEmitter(), {
    getFilename: () => 'track.mp3', getURL: () => 'https://music.example/track.mp3', getMimeType: () => 'audio/mpeg',
    getTotalBytes: () => 100, getReceivedBytes: () => 12, pause: vi.fn(), resume: vi.fn(), cancel: vi.fn(), setSavePath: vi.fn(),
  })
  const event = { preventDefault: vi.fn() }
  const start = () => session.emit('will-download', event, item, wc)
  const list = () => host.handle({ op: 'downloads', conversation_id: 4, args: {} })
  return { start, item, event, list, send, host, wc, createView }
}

it('ignores ordinary console output and identifies the native dialog frame', async () => {
  const { host, wc } = await fixture()
  wc.emit('console-message', {}, 1, 'gamachine:page-prompt:ordinary log')
  expect(host.livePayload(4).pageMessage).toBeUndefined()
  expect((await host.handle(scroll)).page_messages).toBeUndefined()
  wc.emit('-run-dialog', { frame: { frameTreeNodeId: 17 }, dialogType: 'alert', messageText: 'a'.repeat(400) }, vi.fn())
  const message = { source: 'page', tab_id: 1, frame_id: 17, kind: 'alert', message: 'a'.repeat(300) }
  expect(host.livePayload(4).pageMessage).toEqual(message)
  expect((await host.handle(scroll)).page_messages).toEqual([message])
})

it('attributes a background dialog and delivers it once on handover', async () => {
  const { host, wc } = await fixture()
  await host.invoke({ op: 'open', conversationId: 4 })
  const answer = vi.fn()
  wc.emit('-run-dialog', { dialogType: 'confirm', messageText: 'Save?' }, answer)
  expect(answer).toHaveBeenCalledExactlyOnceWith(false, '')
  expect(host.livePayload(4)).toMatchObject({ activeTabId: 2, pageMessage: { tab_id: 1, message: 'Save?' } })
  const moved = await host.handle({ op: 'use_tab', conversation_id: 4, args: { tab_id: 2 } })
  expect(moved).toMatchObject({ ok: true, page_messages: [{ tab_id: 1, kind: 'confirm', message: 'Save?', answer: 'cancel (false)' }] })
  expect((await host.handle(scroll)).page_messages).toBeUndefined()
  wc.emit('-run-dialog', { dialogType: 'alert', messageText: 'User' }, vi.fn())
  expect(dialog.showMessageBox).toHaveBeenCalledOnce()
})

it('keeps exactly one agent when debugger detach throws', async () => {
  const { host, wc } = await fixture()
  await host.invoke({ op: 'open', conversationId: 4 })
  wc.debugger.detach.mockImplementation(() => { throw new Error('detach failed') })
  expect(await host.handle({ op: 'use_tab', conversation_id: 4, args: { tab_id: 2 } })).toMatchObject({ ok: true })
  expect(host.livePayload(4).tabs.filter(tab => tab.agent).map(tab => tab.id)).toEqual([2])
  expect(wc.debugger.listenerCount('message')).toBe(0)
  expect(wc.debugger.sendCommand).toHaveBeenCalledWith('Page.removeScriptToEvaluateOnNewDocument', { identifier: 'initial' })
  expect(wc.debugger.sendCommand).toHaveBeenCalledWith('Runtime.removeBinding', { name: expect.any(String) })
  expect(wc.listeners('-run-dialog')).toEqual([dialog.showMessageBox])
})

const navigate = { op: 'navigate', conversation_id: 4, args: { url: 'https://music.example/first' } }

function installPrompt(wc: Awaited<ReturnType<typeof fixture>>['wc'], page: object) {
  const command = (method: string) => wc.debugger.sendCommand.mock.calls.find(([op]) => op === method)?.[1]
  const script = command('Page.addScriptToEvaluateOnNewDocument')
  expect(script).toMatchObject({ runImmediately: true })
  const name = command('Runtime.addBinding').name
  expect(name).toBeTruthy()
  const binding = (executionContextId: number, payload: string) =>
    wc.debugger.emit('message', {}, 'Runtime.bindingCalled', { name, executionContextId, payload })
  binding(99, 'unknown context')
  wc.debugger.emit('message', {}, 'Runtime.executionContextCreated', {
    context: { id: 7, auxData: { isDefault: true, frameId: 'child' } },
  })
  const send = vi.fn((payload: string) => binding(7, payload))
  Object.assign(page, { [name]: send })
  new Function('window', script.source)(page)
  expect(page).not.toHaveProperty(name)
  return { binding, send }
}

it('waits for delayed prompt registration before loading the first page', async () => {
  vi.useFakeTimers()
  let ready!: (result: object) => void
  const { host, wc } = await fixture(() => new Promise(resolve => { ready = resolve }))
  const page = { prompt: (_text: string) => { throw new Error('Unsupported prompt') } }
  const answered = vi.fn()
  wc.loadURL.mockImplementationOnce(async () => {
    installPrompt(wc, page)
    answered(page.prompt('First page'))
    wc.emit('did-finish-load')
  })
  const reply = host.handle(navigate)
  await vi.advanceTimersByTimeAsync(150)
  expect(wc.loadURL).not.toHaveBeenCalled()
  ready({ identifier: 'initial' })
  await vi.advanceTimersByTimeAsync(0)
  expect(wc.loadURL).toHaveBeenCalledWith(navigate.args.url)
  expect(answered).toHaveBeenCalledExactlyOnceWith(null)
  expect(await reply).toMatchObject({ ok: true, page_messages: [{ kind: 'prompt', message: 'First page' }] })
  expect(host.livePayload(4)).not.toHaveProperty('promptUnavailable')
})

it('bounds the first-page wait and warns when registration never settles', async () => {
  vi.useFakeTimers()
  const { host, wc } = await fixture(() => new Promise(() => {}))
  const reply = host.handle(navigate)
  await vi.advanceTimersByTimeAsync(500)
  expect(wc.loadURL).toHaveBeenCalledOnce()
  wc.emit('did-finish-load')
  expect(await reply).toMatchObject({ ok: true, prompt_unavailable: true })
  expect(host.livePayload(4).promptUnavailable).toBe(true)
})

it('discloses unavailable prompt handling on registration failure without claiming an answer', async () => {
  const { host, wc } = await fixture(async () => { throw new Error('registration failed') })
  const reply = host.handle(navigate)
  await vi.waitFor(() => expect(wc.loadURL).toHaveBeenCalled())
  wc.emit('did-finish-load')
  expect(await reply).toMatchObject({ ok: true, prompt_unavailable: true })
  expect(host.livePayload(4)).toMatchObject({ promptUnavailable: true })
  expect((await host.handle(scroll)).page_messages).toBeUndefined()
})

it('publishes interrupted updates with the last known byte counts when getters throw', async () => {
  const f = await fixture()
  f.start()
  const { id } = (await f.list()).download as { id: string }
  await f.host.handle({ op: 'download_resume', conversation_id: 4, args: { id } })
  f.item.emit('updated', {}, 'progressing')
  f.item.getReceivedBytes = f.item.getTotalBytes = () => { throw new Error('unavailable') }
  expect(() => f.item.emit('updated', {}, 'interrupted')).not.toThrow()
  const progress = { received: 12, bytes: 100, state: 'interrupted' }
  expect(f.send.mock.lastCall?.[1].downloads).toMatchObject([progress])
  expect((await f.list()).downloads).toMatchObject([progress])
})

it('shows an interruption in the panel and agent reply without a native dialog', async () => {
  const f = await fixture()
  f.start()
  expect(f.item.setSavePath).toHaveBeenCalledOnce()
  f.item.emit('done', {}, 'interrupted')
  expect(f.send).toHaveBeenLastCalledWith('browser-live', expect.objectContaining({
    downloads: [expect.objectContaining({ filename: 'track.mp3', received: 12, state: 'interrupted' })],
  }))
  for (const show of Object.values(dialog)) expect(show).not.toHaveBeenCalled()
  expect((await f.list()).download).toMatchObject({ filename: 'track.mp3', state: 'interrupted', reason: expect.stringMatching(/interrupt/i) })
})

it('answers an agent alert once without a modal and displays the actual page text in BrowserPanel', async () => {
  const { host, wc, send, createView } = await fixture()
  const answer = vi.fn()
  wc.executeJavaScriptInIsolatedWorld.mockImplementationOnce(async () => {
    wc.emit('-run-dialog', { dialogType: 'alert', messageText: '  Download failed  ' }, answer)
    return {}
  })
  const reply = await host.handle(scroll)
  expect(answer).toHaveBeenCalledExactlyOnceWith(true, '')
  for (const show of Object.values(dialog)) expect(show).not.toHaveBeenCalled()
  expect(createView.mock.calls[0][0].webPreferences).toMatchObject({ sandbox: true, contextIsolation: true, nodeIntegration: false })
  const notice = { source: 'page', tab_id: 1, frame_id: null, kind: 'alert', message: 'Download failed' }
  expect(reply.page_messages).toEqual([notice])
  expect(send).toHaveBeenCalledWith('browser-live', expect.objectContaining({ pageMessage: notice }))
  vi.stubGlobal('ipc', { invoke: (_: string, req: unknown) => host.invoke(req) })
  render(createElement(BrowserPanel, { visible: true, conversationId: 4, running: true, onStop: async () => {}, onNeedChat: async () => 4 }))
  expect(await screen.findByText(/Download failed/)).toBeTruthy()
  expect((await host.handle(scroll)).page_messages).toBeUndefined()
})

it('expires the panel notice without losing a delayed agent reply or leaking it to another chat', async () => {
  vi.useFakeTimers()
  const { host, wc } = await fixture()
  wc.emit('-run-dialog', { dialogType: 'alert', messageText: 'Download failed' }, vi.fn())
  expect(host.livePayload(4).pageMessage?.message).toBe('Download failed')
  expect(host.livePayload(5).pageMessage).toBeUndefined()
  vi.advanceTimersByTime(8_000)
  expect(host.livePayload(4).pageMessage).toBeUndefined()
  expect((await host.handle({ ...scroll, conversation_id: 5 })).page_messages).toBeUndefined()
  expect((await host.handle(scroll)).page_messages).toEqual([{ source: 'page', tab_id: 1, frame_id: null, kind: 'alert', message: 'Download failed' }])
})

it('cancels confirm and the document-start prompt, allows unload and keeps all notices past an internal describe', async () => {
  const { host, wc } = await fixture()
  const answer = vi.fn()
  wc.emit('-run-dialog', { dialogType: 'confirm', messageText: 'Save?' }, answer)
  expect(answer).toHaveBeenCalledExactlyOnceWith(false, '')
  const page = { prompt: vi.fn((_text: string, _value: string) => { throw new Error('prompt() is not supported.') }) }
  const original = page.prompt
  const { binding, send } = installPrompt(wc, page)
  expect(page.prompt('x'.repeat(400), 'secret')).toBeNull()
  expect(send).toHaveBeenCalledExactlyOnceWith('x'.repeat(300))
  expect(original).not.toHaveBeenCalled()
  wc.debugger.emit('message', {}, 'Runtime.executionContextDestroyed', { executionContextId: 7 })
  binding(7, 'retired context')
  const preventDefault = vi.fn()
  wc.emit('will-prevent-unload', { preventDefault })
  expect(preventDefault).toHaveBeenCalledOnce()
  expect((await host.handle({ op: 'describe', conversation_id: 4 })).page_messages).toBeUndefined()
  expect((await host.handle(scroll)).page_messages).toEqual([
    { source: 'page', tab_id: 1, frame_id: null, kind: 'confirm', message: 'Save?', answer: 'cancel (false)' },
    { source: 'page', tab_id: 1, frame_id: 'child', kind: 'prompt', message: 'x'.repeat(300), answer: 'cancel (null)' },
    { source: 'page', tab_id: 1, frame_id: 42, kind: 'beforeunload', message: expect.stringMatching(/leave/i), answer: 'leave' },
  ])
  for (const show of Object.values(dialog)) expect(show).not.toHaveBeenCalled()
  await host.invoke({ op: 'open', conversationId: 4 })
  await host.invoke({ op: 'release', conversationId: 4 })
  const reset = wc.mainFrame.framesInSubtree[0].executeJavaScript.mock.calls[0][0]
  new Function('window', reset)(page)
  expect(page.prompt).toBe(original)
  expect(wc.debugger.detach).toHaveBeenCalledOnce()
})

it('leaves user dialogs alone and switches handling in both directions on use_tab', async () => {
  const { host, wc, createView } = await fixture()
  await host.invoke({ op: 'open', conversationId: 4 })
  const user = createView.mock.results[1].value.webContents
  const prefs = createView.mock.calls[1][0].webPreferences
  expect(prefs.safeDialogs).toBe(true)
  expect(prefs.disableDialogs).toBeUndefined()
  expect(user.debugger.attach).not.toHaveBeenCalled()
  const alert = { dialogType: 'alert', messageText: 'User only' }
  const cb = vi.fn()
  user.emit('-run-dialog', alert, cb)
  const preventDefault = vi.fn()
  user.emit('will-prevent-unload', { preventDefault })
  expect(preventDefault).not.toHaveBeenCalled()
  expect(dialog.showMessageBox).toHaveBeenCalledExactlyOnceWith(alert, cb)
  expect(host.livePayload(4)).not.toHaveProperty('pageMessage')
  expect((await host.handle(scroll)).page_messages).toBeUndefined()
  expect(await host.handle({ op: 'use_tab', conversation_id: 4, args: { tab_id: 2 } })).toMatchObject({ ok: true })
  user.emit('-run-dialog', { dialogType: 'alert', messageText: 'Agent now' }, cb)
  expect(cb).toHaveBeenCalledExactlyOnceWith(true, '')
  expect(dialog.showMessageBox).toHaveBeenCalledOnce()
  wc.emit('-run-dialog', alert, cb)
  expect(dialog.showMessageBox).toHaveBeenCalledTimes(2)
  expect((await host.handle(scroll)).page_messages).toEqual([{ source: 'page', tab_id: 2, frame_id: null, kind: 'alert', message: 'Agent now' }])
})

it('cancels and reports a failed save path instead of falling back to a native save prompt', async () => {
  const f = await fixture()
  f.item.setSavePath.mockImplementation(() => { throw new Error('unwritable') })
  f.start()
  expect(f.event.preventDefault).toHaveBeenCalled()
  expect(f.item.cancel).toHaveBeenCalled()
  expect((await f.list()).download).toMatchObject({ filename: 'track.mp3', state: 'interrupted', reason: expect.any(String) })
  for (const show of Object.values(dialog)) expect(show).not.toHaveBeenCalled()
})
