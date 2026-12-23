import { EventEmitter } from 'node:events'
import { expect, it, vi } from 'vitest'
import { BrowserHost } from '../main/helpers/browser-host'

function setup() {
  const views: any[] = []
  const session = Object.assign(new EventEmitter(), {
    setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
    webRequest: { onBeforeRequest() {}, onResponseStarted() {}, onCompleted() {} },
  })
  const send = vi.fn()
  const removeChildView = vi.fn()
  const onHalt = vi.fn()
  const host = new BrowserHost({
    window: () => ({ isDestroyed: () => false, contentView: { addChildView() {}, removeChildView }, webContents: { send } }),
    createView: () => {
      const view: any = { setBounds: vi.fn(), setVisible: vi.fn() }
      const wc = Object.assign(new EventEmitter(), {
        isDestroyed: () => view.webContents === undefined,
        getURL: () => 'https://docs.example/', getTitle: () => 'Doc', isLoading: () => false,
        navigationHistory: { canGoBack: () => false },
        setWindowOpenHandler() {}, stop() {}, close: vi.fn(), reload: vi.fn(),
      })
      view.webContents = wc
      views.push(view)
      return view
    },
    fromPartition: () => session,
    http: { request: async () => ({ data: {} }) },
    baseUrl: () => 'http://127.0.0.1:9', appToken: 't', uiSecret: 's', windowVisible: () => true, onHalt,
  } as any)
  const destroy = (view: any) => {
    const wc = view.webContents
    view.webContents = undefined
    wc.emit('destroyed')
  }
  return { host, views, send, removeChildView, onHalt, destroy }
}

it('removes a self-closed selected tab even when Electron already cleared its webContents', async () => {
  const f = setup()
  await f.host.invoke({ op: 'open', conversationId: 4 })
  await f.host.invoke({ op: 'open', conversationId: 4 })
  f.destroy(f.views[1])
  expect(f.removeChildView).toHaveBeenCalledWith(f.views[1])
  expect(f.host.livePayload(4)).toMatchObject({ activeTabId: 1, tabs: [expect.objectContaining({ id: 1 })] })
  await expect(f.host.invoke({ op: 'visible', conversationId: 7, visible: true })).resolves.not.toHaveProperty('error')
})

it('ignores a tab with missing webContents even before its destroyed event', async () => {
  const f = setup()
  await f.host.invoke({ op: 'open', conversationId: 4 })
  f.views[0].webContents = undefined
  expect(f.host.livePayload(4)).toMatchObject({ active: false, activeTabId: null, tabs: [] })
  await expect(f.host.handle({ op: 'back', conversation_id: 7, args: {} })).resolves.toMatchObject({ error: 'no_history' })
  await expect(f.host.invoke({ op: 'visible', conversationId: 7, visible: true })).resolves.not.toHaveProperty('error')
})

it('ends a running step when its page closes and leaves the selected user tab alone', async () => {
  const f = setup()
  await f.host.invoke({ op: 'open', conversationId: 4 })
  const pending = f.host.handle({ op: 'reload', conversation_id: 4, args: {} })
  const [, agent] = f.views
  expect(agent.webContents.reload).toHaveBeenCalledOnce()
  expect(f.host.livePayload(4).agentOp).toBe('reload')
  f.destroy(agent)
  expect(f.onHalt).toHaveBeenCalledWith(4)
  expect(f.send).toHaveBeenLastCalledWith('browser-live', expect.objectContaining({
    conversationId: 4, activeTabId: 1, tabs: [expect.objectContaining({ id: 1, agent: false })],
  }))
  expect(f.host.livePayload(4).agentOp).toBeUndefined()
  await expect(pending).resolves.toMatchObject({ ok: false, error: 'halted' })
})