import { EventEmitter } from 'events'
import path from 'path'
import { pathToFileURL } from 'url'
import { createElement } from 'react'
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BrowserHost } from '../main/helpers/browser-host'
import { BrowserPanel } from '../renderer/components/home/BrowserPanel'

const root = process.cwd()
const battle = pathToFileURL(path.join(root, 'Docs', 'Design', 'battle.html')).href
const three = 'https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.js'

function fixture() {
  const wc: any = Object.assign(new EventEmitter(), {
    id: 1, url: '', isDestroyed: () => false, isLoading: () => false,
    getURL: (): string => wc.url, getTitle: () => 'Battle', setWindowOpenHandler: vi.fn(),
    loadURL: vi.fn(async () => {}), reload: vi.fn(), executeJavaScriptInIsolatedWorld: async () => ({ text: '' }),
  })
  const view: any = { webContents: wc, setVisible: vi.fn(), setBounds: vi.fn() }
  const session: any = Object.assign(new EventEmitter(), {
    setPermissionRequestHandler: vi.fn(), setPermissionCheckHandler: vi.fn(),
    webRequest: { onBeforeRequest: vi.fn(), onResponseStarted: vi.fn(), onCompleted: vi.fn() },
  })
  const send = vi.fn()
  const win: any = { isDestroyed: () => false, contentView: { addChildView: vi.fn() }, webContents: { send } }
  const lookup = vi.fn(async () => [{ address: '93.184.216.34', family: 4 }])
  const host = new BrowserHost({
    window: () => win, createView: () => view, fromPartition: () => session, lookup,
    http: { request: vi.fn() }, baseUrl: () => 'http://127.0.0.1:9', appToken: 'tok', uiSecret: 'secret',
  })
  const command = (op: string) => host.handle({ op, conversation_id: 4, args: { url: battle, file_roots: [root] } } as never)
  const commit = (url: string) => {
    wc.emit('did-start-navigation', { isMainFrame: true, isSameDocument: false, url })
    wc.url = url
    wc.emit('did-navigate', {}, url)
  }
  const finish = () => {
    wc.emit('did-finish-load')
    wc.emit('did-stop-loading')
  }
  const request = (url: string, resourceType = 'script') => new Promise<boolean>(resolve => {
    session.webRequest.onBeforeRequest.mock.calls[0][0](
      { webContentsId: wc.id, frame: { url: wc.url, parent: null }, url, resourceType },
      ({ cancel }: { cancel: boolean }) => resolve(cancel))
  })
  const load = async (duringLoad?: () => Promise<void>) => {
    const result = command('navigate')
    await vi.waitFor(() => expect(wc.loadURL).toHaveBeenCalledWith(battle))
    commit(battle)
    await duringLoad?.()
    finish()
    return result
  }
  return { host, wc, lookup, send, load, commit, finish, request, command }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('file page with a CDN module', () => {
  it('reports each late origin once while the panel retains the first three', async () => {
    const f = fixture()
    await f.load()
    for (const name of ['one', 'two', 'three']) {
      expect(await f.request(`https://user:secret@${name}.example/path?q=1`)).toBe(true)
      expect((await f.command('snapshot')).notice).toBe(
        'Local file pages cannot load resources from the internet. Blocked: https://' + name + '.example')
      expect(await f.request(`https://${name}.example/duplicate`)).toBe(true)
      expect(await f.command('snapshot')).not.toHaveProperty('notice')
    }
    expect(f.host.livePayload(4).blockedOrigins).toBe('https://one.example, https://two.example, https://three.example')
  })

  it('cancels the Three.js import before DNS and explains the rule once in the load result', async () => {
    const f = fixture()
    const result = await f.load(async () => {
      expect(await f.request(three)).toBe(true)
      expect(await f.request(three + '?key=secret')).toBe(true)
      expect(await f.request('https://assets.example:8443/scene.png', 'image')).toBe(true)
    })
    expect(f.lookup).not.toHaveBeenCalled()
    expect(result).toMatchObject({ ok: true, url: battle,
      notice: 'Local file pages cannot load resources from the internet. Blocked: https://cdn.jsdelivr.net, https://assets.example:8443' })
    expect(await f.command('snapshot')).not.toHaveProperty('notice')
  })

  it('reports a late import on the next snapshot and resets only on a new document', async () => {
    const f = fixture()
    expect(await f.load()).not.toHaveProperty('notice')
    expect(await f.request(three)).toBe(true)
    f.wc.emit('did-start-navigation', { isMainFrame: true, isSameDocument: true, url: battle + '#move' })
    expect(await f.command('snapshot')).toMatchObject({ ok: true, notice: expect.stringContaining('https://cdn.jsdelivr.net') })
    expect(await f.request(three)).toBe(true)
    expect(await f.command('snapshot')).not.toHaveProperty('notice')
    const reload = f.command('reload')
    f.commit(battle)
    expect(f.host.livePayload(4)).not.toHaveProperty('blockedOrigins')
    expect(await f.request(three)).toBe(true)
    f.finish()
    expect(await reload).toHaveProperty('notice')
    f.commit('http://localhost:53917/game')
    expect(await f.request(three)).toBe(false)
    expect(f.host.livePayload(4)).not.toHaveProperty('blockedOrigins')
    expect(await f.command('snapshot')).not.toHaveProperty('notice')
  })

  it('reports an iframe refused before the request hook, without counting a cancelled top-level navigation', async () => {
    const f = fixture()
    await f.load()
    const frame = { url: battle, parent: null }
    const top = { isMainFrame: true, frame, url: 'https://other.example/', preventDefault: vi.fn() }
    f.wc.emit('will-navigate', top)
    expect(top.preventDefault).toHaveBeenCalledOnce()
    expect(f.host.livePayload(4)).not.toHaveProperty('blockedOrigins')
    const child = { isMainFrame: false, frame: { url: 'about:blank', parent: frame },
      url: 'https://scene.example/game', preventDefault: vi.fn() }
    f.wc.emit('will-frame-navigate', child)
    expect(child.preventDefault).toHaveBeenCalledOnce()
    expect(f.host.livePayload(4).blockedOrigins).toBe('https://scene.example')
    expect(await f.command('snapshot')).toHaveProperty('notice', expect.stringContaining('https://scene.example'))
  })

  it('limits the list to three distinct origins and never includes credentials or paths', async () => {
    const f = fixture()
    const result = await f.load(async () => {
      for (const name of ['one', 'one', 'two', 'three', 'four', 'five']) {
        expect(await f.request(`https://user:secret@${name}.example/private`)).toBe(true)
      }
    })
    const origins = 'https://one.example, https://two.example, https://three.example, …'
    expect(f.host.livePayload(4).blockedOrigins).toBe(origins)
    expect(result.notice).toBe('Local file pages cannot load resources from the internet. Blocked: ' + origins)
  })

  it('shows one panel notice across live updates and removes it on navigation', async () => {
    const f = fixture()
    await f.load()
    let push: (payload: unknown) => void
    vi.stubGlobal('ipc', {
      invoke: vi.fn(), on: (channel: string, cb: typeof push) => { if (channel === 'browser-live') push = cb },
    })
    await act(async () => {
      render(createElement(BrowserPanel, { visible: true, conversationId: 4, running: false, onStop: async () => {}, onNeedChat: async () => 4 }))
    })
    f.send.mockImplementation((_channel, payload) => act(() => push(payload)))
    await f.request(three)
    await f.request(three + '?key=secret')
    f.wc.emit('page-title-updated', {}, 'Battle')
    expect(screen.getAllByText(/cdn\.jsdelivr\.net/)).toHaveLength(1)
    expect(screen.getByText(/cdn\.jsdelivr\.net/).textContent).toMatch(/internet/i)
    expect(document.body.textContent).not.toContain('secret')
    f.commit('https://example.com/')
    expect(screen.queryByText(/cdn\.jsdelivr\.net/)).toBeNull()
  })
})
