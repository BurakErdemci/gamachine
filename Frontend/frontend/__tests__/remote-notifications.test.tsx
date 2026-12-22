import React, { useState } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import Document from '../renderer/pages/_document'
import { RemoteSession, remoteSession, type NotificationResult } from '../renderer/lib/remote/bootstrap'
import { usePhoneRoute } from '../renderer/lib/mobile'
import { PhoneShell } from '../renderer/components/phone/PhoneShell'
import { PhoneMenuSheet } from '../renderer/components/phone/PhoneMenuSheet'
import { aktifDilAyarla } from '../renderer/lib/i18n'

vi.mock('next/document', () => ({
  Html: 'html', Head: 'head', Main: () => <main />, NextScript: () => <script />,
}))
vi.mock('../renderer/lib/remote/bootstrap', async (importOriginal) => ({
  ...await importOriginal<typeof import('../renderer/lib/remote/bootstrap')>(),
  remoteSession: vi.fn(),
}))

const chat = { id: 12, title: 'Camera', created_at: '', updated_at: '', parent_id: null }
const paired = { pairId: 'room', deviceId: 'phone', pcPub: 'key', vapidPub: 'push-key', pushDone: false }
const noOp = () => {}
const menu = {
  models: { local: [], cloud: [], subscription: [] }, currentModel: { provider_type: '', model_name: '' }, effortLevels: null,
  thinkingLevel: 'auto', onEffortChanged: noOp, mode: 'balanced' as const,
  loading: false, isCompacting: false, onCompact: noOp, onStop: noOp,
}

let permission: NotificationPermission
let requestPermission: ReturnType<typeof vi.fn>
let browser: ReturnType<typeof installBrowser>
const originalWorkers = Object.getOwnPropertyDescriptor(window.navigator, 'serviceWorker')
const originalAgent = Object.getOwnPropertyDescriptor(window.navigator, 'userAgent')

function installBrowser() {
  const subscription = { toJSON: () => ({ endpoint: 'https://push.test/phone' }), unsubscribe: vi.fn(async () => true) }
  const pushManager = {
    getSubscription: vi.fn<() => Promise<typeof subscription | null>>(async () => null),
    subscribe: vi.fn(async () => subscription),
  }
  const registration = { pushManager }
  const workers = Object.assign(new EventTarget(), {
    register: vi.fn(async () => registration), ready: Promise.resolve(registration),
    getRegistration: vi.fn(async () => registration),
  })
  Object.defineProperty(window.navigator, 'serviceWorker', { configurable: true, value: workers })
  return { subscription, pushManager, workers }
}

function restoreNavigator(key: string, descriptor?: PropertyDescriptor) {
  if (descriptor) Object.defineProperty(window.navigator, key, descriptor)
  else Reflect.deleteProperty(window.navigator, key)
}

async function boot(device = paired) {
  const store = { get: vi.fn(async () => device), put: vi.fn(async () => {}), del: vi.fn(async () => {}) }
  const parsePairFragment = vi.fn(() => null)
  class Link {
    constructor(private opts: { onStatus: (status: 'ready') => void }) {}
    async start() { this.opts.onStatus('ready') }
    stop() {}
  }
  const relay: Record<string, unknown> = {
    '/net.js': { Link, wsOrigin: () => 'wss://relay.test' },
    '/crypto.js': { parsePairFragment, fromB64u: () => new Uint8Array([1, 2]) },
    '/store.js': store,
  }
  const session = new RemoteSession(async (path) => relay[path])
  const request = vi.spyOn(session.transport, 'request').mockResolvedValue({})
  await session.start()
  return { session, store, request, parsePairFragment }
}

function navigate(url: string) {
  act(() => {
    browser.workers.dispatchEvent(new MessageEvent('message', { data: { type: 'navigate', url } }))
  })
}

function Shell({ session, select = noOp, loaded = true }: {
  session: RemoteSession; select?: (conv: typeof chat) => void; loaded?: boolean
}) {
  const route = usePhoneRoute()
  const [active, setActive] = useState<number | null>(null)
  return <PhoneShell
    route={route} conversations={loaded ? [chat] : []} conversationsReady={loaded} activeConvId={active}
    convStatus={{}} unknownGates={0} projectName="Project" onSwitchProject={noOp} onOpenSettings={noOp}
    selectConversation={(conv) => { select(conv as typeof chat); setActive(conv.id) }}
    createNewConversation={noOp} session={session}
    chat={{ thread: <div data-testid="thread" />, composer: null, contextUsage: null, menu }}
  />
}

beforeEach(() => {
  window.history.replaceState(null, '', '/app/')
  aktifDilAyarla('en')
  vi.mocked(remoteSession).mockReturnValue(null)
  permission = 'granted'
  requestPermission = vi.fn(async () => permission)
  vi.stubGlobal('Notification', { get permission() { return permission }, requestPermission })
  vi.stubGlobal('PushManager', class {})
  browser = installBrowser()
})
afterEach(() => {
  cleanup()
  restoreNavigator('serviceWorker', originalWorkers)
  restoreNavigator('userAgent', originalAgent)
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
})

it('adds root install metadata only to the remote export', () => {
  vi.stubEnv('REMOTE_WEB', '')
  expect(renderToStaticMarkup(<Document />)).toBe('<html lang="en" data-theme="arena"><head></head><body><main></main><script></script></body></html>')
  vi.stubEnv('REMOTE_WEB', '1')
  const html = renderToStaticMarkup(<Document />)
  for (const tag of [
    '<link rel="manifest" href="/manifest.webmanifest"/>',
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png"/>',
    '<meta name="theme-color" content="#0D1018"/>',
    '<meta name="apple-mobile-web-app-capable" content="yes"/>',
    '<meta name="apple-mobile-web-app-title" content="Gamachine"/>',
    '<meta name="apple-mobile-web-app-status-bar-style" content="black"/>',
    '<meta name="mobile-web-app-capable" content="yes"/>',
  ]) expect(html).toContain(tag)
})

describe('notification enrollment', () => {
  it('registers at start and asks permission synchronously before subscribing and storing the marker', async () => {
    const { session, store, request } = await boot()
    expect(browser.workers.register).toHaveBeenCalledWith('/sw.js', { scope: '/' })
    const enable = session.enableNotifications()
    expect(requestPermission).toHaveBeenCalledTimes(1)
    expect(browser.pushManager.getSubscription).not.toHaveBeenCalled()
    expect(await enable).toBe('on')
    expect(browser.pushManager.subscribe).toHaveBeenCalledWith({
      userVisibleOnly: true, applicationServerKey: new Uint8Array([1, 2]),
    })
    expect(request).toHaveBeenCalledWith('push_subscribe', { subscription: browser.subscription.toJSON() })
    expect(store.put).toHaveBeenCalledWith('device', { ...paired, pushDone: true })
    expect(session.notificationsOn).toBe(true)
  })

  it('recognizes a previously enrolled device while permission remains granted', async () => {
    const { session } = await boot({ ...paired, pushDone: true })
    expect(session.notificationsOn).toBe(true)
    permission = 'denied'
    expect(session.notificationsOn).toBe(false)
  })

  const cases: Array<[Exclude<NotificationResult, 'on'>, () => void]> = [
    ['homeScreenRequired', () => {
      Object.defineProperty(window.navigator, 'userAgent', { configurable: true, value: 'iPhone' })
      vi.stubGlobal('PushManager', undefined)
    }],
    ['unsupported', () => vi.stubGlobal('PushManager', undefined)],
    ['denied', () => { permission = 'denied' }],
    ['noKey', noOp],
    ['notConnected', noOp],
    ['failed', () => browser.pushManager.getSubscription.mockRejectedValueOnce(new Error('unavailable'))],
  ]

  it.each(cases)('returns %s when enrollment cannot finish', async (result, prepare) => {
    const { session, store } = await boot(result === 'noKey' ? { ...paired, vapidPub: '' } : paired)
    if (result === 'notConnected') session.transport.handleStatus('pc_offline')
    prepare()
    expect(await session.enableNotifications()).toBe(result)
    expect(store.put).not.toHaveBeenCalled()
  })

  it('unsubscribes on forget and drops the stored device', async () => {
    const { session, store } = await boot({ ...paired, pushDone: true })
    browser.pushManager.getSubscription.mockResolvedValueOnce(browser.subscription)
    await session.forget()
    expect(browser.subscription.unsubscribe).toHaveBeenCalledTimes(1)
    expect(store.del).toHaveBeenCalledWith('device')
    expect(session.notificationsOn).toBe(false)
  })
})

describe('notification navigation', () => {
  it('opens the chat from the startup hash after the conversation list arrives', async () => {
    window.history.replaceState(null, '', '/app/?from=push#chat=12')
    const { session } = await boot()
    const select = vi.fn()
    const { rerender } = render(<Shell session={session} select={select} loaded={false} />)
    expect(select).not.toHaveBeenCalled()
    rerender(<Shell session={session} select={select} />)
    await waitFor(() => expect(select).toHaveBeenCalledExactlyOnceWith(chat))
    expect(screen.getByTestId('thread')).toBeTruthy()
    expect(window.location.search + window.location.hash).toBe('?from=push')
  })

  it('uses the phone chat route from a service worker message', async () => {
    const { session } = await boot()
    const select = vi.fn()
    render(<Shell session={session} select={select} />)
    navigate('/app/#chat=12')
    expect(select).toHaveBeenCalledExactlyOnceWith(chat)
    expect(screen.getByTestId('thread')).toBeTruthy()
    expect(window.location.hash).toBe('')
  })

  it('consumes an unknown id without changing the route or replaying it later', async () => {
    const select = vi.fn()
    window.history.replaceState(null, '', '/app/#chat=13')
    const { session } = await boot()
    const view = render(<Shell session={session} select={select} />)
    expect(select).not.toHaveBeenCalled()
    expect(screen.queryByTestId('thread')).toBeNull()
    expect(window.location.hash).toBe('')
    expect(session.view.notificationChatId).toBeNull()
    navigate('/app/#chat=14')
    view.rerender(<Shell session={session} select={select} />)
    expect(select).not.toHaveBeenCalled()
    expect(session.view.notificationChatId).toBeNull()
  })
})

describe('phone menu notifications', () => {
  it('turns on from the row and shows the enabled state', async () => {
    const { session } = await boot()
    vi.mocked(remoteSession).mockReturnValue(session)
    render(<PhoneMenuSheet {...menu} convId={12} open onClose={noOp} />)
    fireEvent.click(screen.getByRole('button', { name: 'Notifications' }))
    const row = await screen.findByRole('button', { name: 'Notifications enabled.' })
    expect(row.textContent).toContain('On')
    expect((row as HTMLButtonElement).disabled).toBe(true)
  })

  it('shows a retry instruction when setup fails', async () => {
    const { session } = await boot()
    browser.pushManager.getSubscription.mockRejectedValueOnce(new Error('unavailable'))
    vi.mocked(remoteSession).mockReturnValue(session)
    render(<PhoneMenuSheet {...menu} convId={12} open onClose={noOp} />)
    fireEvent.click(screen.getByRole('button', { name: 'Notifications' }))
    expect(await screen.findByText('Could not set up notifications. Try again.')).toBeTruthy()
  })
})
