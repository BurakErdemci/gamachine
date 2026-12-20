import { EventEmitter } from 'events'
import path from 'path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BrowserHost } from '../main/helpers/browser-host'

const url = 'https://files.example/export?id=42'
const dir = path.join('user', 'Downloads')
const scroll = { op: 'scroll', conversation_id: 4, args: { direction: 'down' } }

async function fixture() {
  const session: any = Object.assign(new EventEmitter(), {
    setPermissionRequestHandler: vi.fn(), setPermissionCheckHandler: vi.fn(),
    webRequest: { onBeforeRequest: vi.fn(), onHeadersReceived: vi.fn(), onResponseStarted: vi.fn(), onCompleted: vi.fn() },
  })
  const contents: any[] = []
  const createView = vi.fn((_options) => {
    const wc: any = Object.assign(new EventEmitter(), {
      id: contents.length + 1, isDestroyed: () => wc.close.mock.calls.length > 0, close: vi.fn(), stop: vi.fn(),
      getURL: () => 'https://music.example/', getTitle: () => 'Music', isLoading: () => false,
      setWindowOpenHandler: (handler: unknown) => { wc.open = handler },
      executeJavaScriptInIsolatedWorld: vi.fn(async () => ({})),
      loadURL: vi.fn(() => new Promise<void>((resolve, reject) => { wc.finish = resolve; wc.fail = reject })),
    })
    contents.push(wc)
    return { webContents: wc, setBounds: vi.fn(), setVisible: vi.fn() } as any
  })
  const win: any = { isDestroyed: () => false, contentView: { addChildView: vi.fn(), removeChildView: vi.fn() }, webContents: { send: vi.fn() } }
  const host = new BrowserHost({
    window: () => win, createView, fromPartition: () => session,
    http: { request: vi.fn(async () => ({ data: {} })) } as any,
    baseUrl: () => 'http://127.0.0.1:9', appToken: 'tok', uiSecret: 'secret',
    lookup: async (name) => [{ address: name === 'private.example' ? '10.0.0.1' : '93.184.216.34', family: 4 }],
    downloadsDir: () => dir, fileExists: file => file === path.join(dir, 'track.wav'),
  })
  expect(await host.handle(scroll)).toMatchObject({ ok: true })
  const open = (target = url) => contents[0].open({ url: target, disposition: 'new-window' })
  const start = async (target = url) => {
    expect(open(target)).toEqual({ action: 'deny' })
    await vi.waitFor(() => expect(contents).toHaveLength(2))
    expect(contents[1].loadURL.mock.calls[0][0]).toBe(target)
    return contents[1]
  }
  const download = (wc: any, filename = 'track.wav') => {
    const item = Object.assign(new EventEmitter(), {
      getFilename: () => filename, getURL: () => url, getMimeType: () => 'audio/wav',
      getTotalBytes: () => 128, getReceivedBytes: () => 128,
      setSavePath: vi.fn(), pause: vi.fn(), resume: vi.fn(), cancel: vi.fn(),
    })
    session.emit('will-download', { preventDefault: vi.fn() }, item, wc)
    return item
  }
  return { host, open, start, download, createView, contents, session, win }
}

describe('agent popup downloads', () => {
  afterEach(() => { vi.useRealTimers() })

  it('closes exactly once at 30 seconds and frees the popup slot', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    f.open()
    await vi.advanceTimersByTimeAsync(29_999)
    const probe = f.contents[1]
    expect(probe.close).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(probe.close).toHaveBeenCalledOnce()
    expect((await f.host.handle(scroll)).popup_blocked).toBe(url)
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.contents[2].loadURL).toHaveBeenCalled()
    probe.finish()
    f.contents[2].finish()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(probe.close).toHaveBeenCalledOnce()
  })

  it.each(['render-process-gone', 'destroyed', 'take-over'])('retires a popup immediately on %s', async event => {
    vi.useFakeTimers()
    const f = await fixture()
    const before = vi.getTimerCount()
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const probe = f.contents[1]
    if (event === 'take-over') await f.host.invoke({ op: event, conversationId: 4 })
    else f.contents[0].emit(event)
    expect(probe.close).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(before)
    expect(f.download(probe).cancel).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(probe.close).toHaveBeenCalledOnce()
    if (event !== 'take-over') {
      expect((await f.host.handle(scroll)).popup_blocked).toBe(url)
      expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
    }
  })

  it('starts a fresh popup export on the user click that takes control', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    await f.host.invoke({ op: 'visible', conversationId: 4, visible: true })
    const opener = f.contents[0]
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const old = f.contents[1]
    opener.emit('input-event', {}, { type: 'mouseDown' })
    expect(f.host.livePayload(4).userControl).toBe(true)
    expect(old.close).toHaveBeenCalledOnce()
    expect(f.download(old).cancel).toHaveBeenCalledOnce()
    const click = { url, disposition: 'foreground-tab' }
    expect(opener.open(click)).toEqual({ action: 'deny' })
    await vi.advanceTimersByTimeAsync(0)
    expect(f.contents).toHaveLength(3)
    const popup = f.contents[2]
    expect(popup.loadURL.mock.calls[0][0]).toBe(url)
    const item = f.download(popup)
    expect(item.cancel).not.toHaveBeenCalled()
    expect(f.host.livePayload(4).downloads).toMatchObject([{ state: 'progressing' }])
    expect(vi.getTimerCount()).toBe(0)
  })

  it('still rejects held-tab exports without recent input or with a forbidden request', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    await f.host.invoke({ op: 'visible', conversationId: 4, visible: true })
    await f.host.invoke({ op: 'take-over', conversationId: 4 })
    const opener = f.contents[0]
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.contents).toHaveLength(1)
    opener.emit('input-event', {}, { type: 'mouseDown' })
    opener.open({ url, disposition: 'foreground-tab', postBody: { data: [] } })
    f.open('https://private.example/file.wav')
    await vi.advanceTimersByTimeAsync(1001)
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    expect(f.contents).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('keeps both overlapping refusals in completion order', async () => {
    const f = await fixture()
    const probe = await f.start()
    expect(f.open(url + '&second')).toEqual({ action: 'deny' })
    probe.finish()
    expect((await f.host.handle(scroll)).popup_blocked).toBe(url + '&second')
    expect((await f.host.handle(scroll)).popup_blocked).toBe(url)
    expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
  })

  it('retires a popup even when its opener is already destroyed', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const [opener, popup] = f.contents
    opener.close()
    expect(opener.isDestroyed()).toBe(true)
    opener.emit('destroyed')
    expect(popup.close).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
    expect(f.download(popup).cancel).toHaveBeenCalledOnce()
  })

  it.each(['close-tab', 'destroyed', 'render-process-gone'])('cancels a paused popup approval immediately on %s', async event => {
    vi.useFakeTimers()
    const f = await fixture()
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const [opener, popup] = f.contents
    const item = f.download(popup)
    await vi.advanceTimersByTimeAsync(0)
    expect(popup.close).toHaveBeenCalledOnce()
    const { download } = await f.host.handle(scroll)
    expect(download).toMatchObject({ state: 'awaiting_approval' })
    expect(vi.getTimerCount()).toBe(1)
    if (event === 'close-tab') await f.host.invoke({ op: event, conversationId: 4, tabId: 1 })
    else {
      if (event === 'destroyed') opener.close()
      opener.emit(event)
    }
    expect(item.cancel).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
    item.emit('updated', {}, 'progressing')
    item.emit('done', {}, 'interrupted')
    const args = { id: (download as any).id }
    expect(await f.host.handle({ op: 'download_resume', conversation_id: 4, args }))
      .toMatchObject({ ok: false, download: { state: 'cancelled' } })
    await vi.advanceTimersByTimeAsync(180_000)
    expect(item.cancel).toHaveBeenCalledOnce()
    expect(item.resume).not.toHaveBeenCalled()
  })

  it('reserves a refusal across internal describe for the next visible reply', async () => {
    const f = await fixture()
    const probe = await f.start()
    probe.finish()
    expect((await f.host.handle({ op: 'describe', conversation_id: 4, args: { focused: true } })).popup_blocked).toBeUndefined()
    expect((await f.host.handle(scroll)).popup_blocked).toBe(url)
    expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
  })

  it('reports a refusal in the waiting downloads reply', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const reply = f.host.handle({ op: 'downloads', conversation_id: 4, args: { wait_ms: 1000 } })
    f.contents[1].finish()
    await vi.advanceTimersByTimeAsync(1000)
    expect(await reply).toMatchObject({ downloads: [], popup_blocked: url })
    expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
  })

  it('reports an unread refusal once after a commit in the same agent tab', async () => {
    const f = await fixture()
    const opener = f.contents[0]
    expect(opener.open({ url, disposition: 'new-window', postBody: { data: [] } })).toEqual({ action: 'deny' })
    const next = 'https://music.example/next'
    opener.getURL = () => next
    opener.emit('did-navigate', {}, next)
    expect(await f.host.handle(scroll)).toMatchObject({ ok: true, url: next, popup_blocked: url })
    expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
  })

  it('drops old refusals when a former agent tab commits a new document', async () => {
    const f = await fixture()
    const probe = await f.start()
    await f.host.invoke({ op: 'open', conversationId: 4 })
    const move = (tab_id: number) => f.host.handle({ op: 'use_tab', conversation_id: 4, args: { tab_id } })
    expect((await move(2)).ok).toBe(true)
    expect(probe.close).toHaveBeenCalledOnce()
    f.contents[0].emit('did-navigate', {}, 'https://music.example/next')
    expect((await move(1)).ok).toBe(true)
    expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
  })

  it.each([
    { interrupted: true, deleted: false },
    { interrupted: true, deleted: true },
    { interrupted: false, deleted: true },
  ])('reserves the destination until done (interrupted=$interrupted, deleted=$deleted)', async ({ interrupted, deleted }) => {
    vi.useFakeTimers()
    const f = await fixture()
    const first = f.download(f.contents[0], 'same.wav')
    const { download } = await f.host.handle(scroll)
    const args = { id: (download as any).id }
    expect(await f.host.handle({ op: 'download_resume', conversation_id: 4, args })).toMatchObject({ ok: true })
    expect(first.setSavePath).toHaveBeenCalledWith(path.join(dir, 'same.wav'))
    if (interrupted) first.emit('updated', {}, 'interrupted')
    if (deleted) await f.host.invoke({ op: 'close', conversationId: 4 })
    await f.host.invoke({ op: 'open', conversationId: 5 })
    const other = f.contents[1]
    const second = f.download(other, 'same.wav')
    expect(first.cancel).not.toHaveBeenCalled()
    expect(second.setSavePath).toHaveBeenCalledWith(path.join(dir, 'same (1).wav'))
    first.emit('updated', {}, 'progressing')
    first.emit('done', {}, 'interrupted')
    const third = f.download(other, 'same.wav')
    expect(third.setSavePath).toHaveBeenCalledWith(path.join(dir, 'same.wav'))
  })

  it('retires a downloads wait without taking notices from a reused chat id', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const list = { op: 'downloads', conversation_id: 4 }
    const waiting = f.host.handle({ ...list, args: { wait_ms: 1000 } })
    expect(vi.getTimerCount()).toBe(2)
    const closing = f.host.invoke({ op: 'close', conversationId: 4 })
    const timersAfterClose = vi.getTimerCount()
    // Reuse the id before the original command can decorate its reply.
    const opening = f.host.invoke({ op: 'open', conversationId: 4 })
    const releasing = f.host.invoke({ op: 'release', conversationId: 4 })
    const next = f.contents[2]
    const fresh = f.download(next, 'fresh.wav')
    expect(fresh.pause).toHaveBeenCalledOnce()
    next.open({ url, disposition: 'new-window', postBody: { data: [] } })
    await Promise.all([closing, opening, releasing])
    await vi.advanceTimersByTimeAsync(1000)
    expect(await waiting).toEqual({ ok: false, error: 'halted', url: '', title: '' })
    expect(timersAfterClose).toBe(0)
    expect(await f.host.handle(list)).toMatchObject({
      downloads: [{ filename: 'fresh.wav' }], download: { filename: 'fresh.wav' }, popup_blocked: url,
    })
    const later = await f.host.handle(list)
    expect(later.download).toBeUndefined()
    expect(later.popup_blocked).toBeUndefined()
  })

  it('deletes pending approvals, timers and notices before chat id reuse', async () => {
    vi.useFakeTimers()
    const f = await fixture()
    f.open()
    await vi.advanceTimersByTimeAsync(0)
    const item = f.download(f.contents[1])
    expect(item.pause).toHaveBeenCalledOnce()
    expect(await f.host.invoke({ op: 'close', conversationId: 4 })).not.toHaveProperty('downloads')
    expect(item.cancel).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
    item.emit('done', {}, 'cancelled')
    expect(await f.host.handle(scroll)).not.toHaveProperty('download')
    expect(f.host.livePayload(4).downloads).toBeUndefined()
    await vi.advanceTimersByTimeAsync(180_000)
    expect(item.cancel).toHaveBeenCalledOnce()
    expect(item.resume).not.toHaveBeenCalled()
  })

  it('routes an extensionless attachment to the opener through approval and download_info', async () => {
    const f = await fixture()
    const wc = await f.start()
    expect(f.createView.mock.calls[1][0].webPreferences).toMatchObject({
      session: f.session, sandbox: true, nodeIntegration: false, javascript: false, disableDialogs: true,
    })
    expect(f.win.contentView.addChildView).toHaveBeenCalledTimes(1)
    expect(f.host.livePayload(4).tabs).toHaveLength(1)
    expect(f.contents[0].loadURL).not.toHaveBeenCalled()
    const headers = f.session.webRequest.onHeadersReceived.mock.calls[0][0]
    const callback = vi.fn()
    headers({ url, webContentsId: wc.id, resourceType: 'mainFrame', statusCode: 200,
      responseHeaders: { 'Content-Type': ['audio/wav'], 'Content-Disposition': ['attachment; filename="track.wav"'] } }, callback)
    expect(callback).toHaveBeenCalledWith({})
    // Chromium aborts the navigation when it turns into a download.
    wc.fail(Object.assign(new Error('ERR_ABORTED'), { errno: -3 }))
    await Promise.resolve()
    const item = f.download(wc)
    const savePath = path.join(dir, 'track (1).wav')
    expect(item.setSavePath).toHaveBeenCalledWith(savePath)
    expect(item.pause).toHaveBeenCalled()
    const reply = await f.host.handle(scroll)
    expect(reply.popup_blocked).toBeUndefined()
    expect(reply.download).toMatchObject({ filename: 'track.wav', state: 'awaiting_approval', tab_id: f.host.livePayload(4).activeTabId })
    const args = { id: (reply.download as any).id }
    await f.host.handle({ op: 'download_resume', conversation_id: 4, args })
    expect(item.resume).toHaveBeenCalledOnce()
    item.emit('done', {}, 'completed')
    expect(await f.host.handle({ op: 'download_info', conversation_id: 4, args }))
      .toMatchObject({ ok: true, download: { filename: 'track.wav', savePath, state: 'completed' } })
    await vi.waitFor(() => expect(wc.close).toHaveBeenCalledOnce())
  })

  it('treats a playable audio response as an attachment only in the detached view', async () => {
    const f = await fixture()
    const wc = await f.start()
    const headers = f.session.webRequest.onHeadersReceived.mock.calls[0][0]
    const response = { 'content-type': ['audio/mpeg'], 'Content-Disposition': ['inline; filename="track.mp3"'] }
    const receive = (webContentsId: number) => {
      const callback = vi.fn()
      headers({ url, webContentsId, resourceType: 'mainFrame', statusCode: 200, responseHeaders: response }, callback)
      return callback.mock.calls[0][0]
    }
    expect(receive(f.contents[0].id).responseHeaders).toBeUndefined()
    expect(receive(wc.id).responseHeaders['Content-Disposition']).toEqual(['attachment; filename="track.mp3"'])
    expect(f.download(wc, 'setup.exe').cancel).toHaveBeenCalled()
    expect((await f.host.handle(scroll)).download).toMatchObject({ state: 'blocked', filename: 'setup.exe' })
  })

  it('cancels HTML before it commits and reports the blocked popup only once', async () => {
    const f = await fixture()
    const target = 'https://files.example/login.wav'
    const wc = await f.start(target)
    const headers = f.session.webRequest.onHeadersReceived.mock.calls[0][0]
    const callback = vi.fn()
    headers({ url: target, webContentsId: wc.id, resourceType: 'mainFrame', statusCode: 200,
      responseHeaders: { 'Content-Type': ['text/html; charset=utf-8'] } }, callback)
    expect(callback).toHaveBeenCalledWith({ cancel: true })
    await vi.waitFor(() => expect(wc.close).toHaveBeenCalled())
    expect((await f.host.handle(scroll)).popup_blocked).toBe(target)
    expect((await f.host.handle(scroll)).popup_blocked).toBeUndefined()
    expect(f.host.livePayload(4).downloads).toBeUndefined()
    expect(f.win.contentView.addChildView).toHaveBeenCalledTimes(1)
  })

  it('discards a document that loaded normally without will-download', async () => {
    const f = await fixture()
    const wc = await f.start()
    wc.finish()
    expect((await f.host.handle(scroll)).popup_blocked).toBe(url)
    expect(wc.close).toHaveBeenCalledOnce()
    expect(f.host.livePayload(4).downloads).toBeUndefined()
  })

  it.each(['http://127.0.0.1:9/file.wav', 'file:///private/file.wav', 'https://private.example/file.wav'])(
    'does not load a forbidden target %s', async target => {
      const f = await fixture()
      expect(f.open(target)).toEqual({ action: 'deny' })
      expect((await f.host.handle(scroll)).popup_blocked).toBe(target)
      expect(f.contents.every(wc => !wc.loadURL.mock.calls.length)).toBe(true)
    })

  it('rejects a redirect back to loopback after a public hop, without changing the opener origin', async () => {
    const f = await fixture()
    f.host.setRuntime({ port: 53001, token: 'test' })
    await f.host.handle({ op: 'ports', denied_ports: [53002] } as never)
    const local = 'http://localhost:53003/'
    f.contents[0].getURL = () => local
    const wc = await f.start(local)
    const before = f.session.webRequest.onBeforeRequest.mock.calls[0][0]
    const request = (target: string) => new Promise(resolve =>
      before({ url: target, resourceType: 'mainFrame', webContentsId: wc.id }, resolve))
    expect(await request(local)).toEqual({ cancel: false })
    expect(await request(url)).toEqual({ cancel: false })
    expect(await request(local)).toEqual({ cancel: true })
    expect(wc.close).toHaveBeenCalledOnce()
    expect((await f.host.handle(scroll)).popup_blocked).toBe(local)
    expect(f.download(wc).cancel).toHaveBeenCalled()
    expect(await f.host.requestBlocked(local, 'mainFrame', f.contents[0].id, local)).toBe(false)
  })

  it('rejects a private connected address even after a public lookup', async () => {
    const f = await fixture()
    const wc = await f.start()
    const started = f.session.webRequest.onResponseStarted.mock.calls[0][0]
    started({ url, ip: '10.0.0.1', webContentsId: wc.id, resourceType: 'mainFrame' })
    expect(f.download(wc).cancel).toHaveBeenCalled()
    expect((await f.host.handle(scroll)).popup_blocked).toBe(url)
    expect(f.contents[0].stop).not.toHaveBeenCalled()
  })

  it('refuses a private redirect and ignores a late download after Stop', async () => {
    const f = await fixture()
    const wc = await f.start()
    expect(await f.host.requestBlocked(url, 'mainFrame', wc.id)).toBe(false)
    expect(await f.host.requestBlocked('https://private.example/file', 'mainFrame', wc.id)).toBe(true)
    expect(await f.host.requestBlocked('http://localhost:9/file', 'mainFrame', wc.id)).toBe(true)
    await f.host.handle({ op: 'halt', conversation_id: 4 })
    expect(wc.close).toHaveBeenCalled()
    expect(f.download(wc).cancel).toHaveBeenCalled()
    expect(f.host.livePayload(4).downloads).toBeUndefined()
  })

  it('includes an immediate download in the reply to the command that opened the popup', async () => {
    const f = await fixture()
    f.contents[0].executeJavaScriptInIsolatedWorld.mockImplementationOnce(async () => {
      f.open()
      return {}
    })
    const reply = f.host.handle(scroll)
    await vi.waitFor(() => expect(f.contents[1]?.loadURL).toHaveBeenCalled())
    const item = f.download(f.contents[1])
    expect((await reply).download).toMatchObject({ filename: 'track.wav', state: 'awaiting_approval' })
    item.emit('done', {}, 'interrupted')
    const answer = vi.fn()
    f.contents[0].emit('-run-dialog', { dialogType: 'alert', messageText: 'Download failed' }, answer)
    expect(answer).toHaveBeenCalledExactlyOnceWith(true, '')
    expect((await f.host.handle({ op: 'downloads', conversation_id: 4 })).downloads)
      .toMatchObject([{ state: 'interrupted', reason: expect.stringMatching(/interrupt/i) }])
    expect((await f.host.handle(scroll)).page_messages).toEqual([{ source: 'page', tab_id: 1, frame_id: null, kind: 'alert', message: 'Download failed' }])
  })
})
