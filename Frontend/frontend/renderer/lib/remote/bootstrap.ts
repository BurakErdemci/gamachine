import React from 'react'

import { RemoteGate } from '../../components/remote/RemotePairing'
import { cevir, type TKey } from '../i18n'
import { needsHomeScreen } from '../mobile'
import { installFetchShim, installAxiosShim } from './httpShim'
import { createIpcShim } from './ipcShim'
import { RemoteError, RemoteTransport, isRemotePage, type LinkStatus } from './transport'

// Remote mode (docs/remote-control-web.md W2): the renderer served by the relay, without
// Electron. The pairing, keys and encrypted Link use the relay's browser modules and the
// same IndexedDB record as the retired phone page.

/** No preload bridge and served over https from a non-app origin. */
export function isRemoteMode(win: any = typeof window === 'undefined' ? undefined : window): boolean {
  if (!win || win.ipc) return false
  return isRemotePage(win)
}

export type PairStep = 'idle' | 'working' | 'failed'
export type Connection = 'connecting' | 'ready' | 'offline' | 'rejected'
export type NotificationResult = 'on' | 'homeScreenRequired' | 'unsupported' | 'denied' | 'dismissed'
  | 'noKey' | 'notConnected' | 'failed'

interface RemoteDevice {
  pairId: string
  pcPub: string
  deviceId: string
  token: string
  privateKey: CryptoKey
  vapidPub?: string
  pushDone?: boolean
}

export interface RemoteView {
  /** 'pairing' until the first session is up; after that the app stays mounted. */
  screen: 'loading' | 'pairing' | 'app'
  paired: boolean
  pairingPrompt?: 'install' | 'replace' | null
  pairStep: PairStep
  sas: string | null
  /** An i18n key plus values: a pairing error or a notice such as removal. */
  message: { key: string; values?: Record<string, string> } | null
  connection: Connection
  lastSeen: number | null
  rejectReason: string | null
  notificationChatId?: number | null
}

const PAIR_ERRORS: Record<string, string> = {
  no_room: 'remoteWeb.err.noRoom',
  pc_offline: 'remoteWeb.err.pcOffline',
  refused: 'remoteWeb.err.refused',
  rejected: 'remoteWeb.err.rejected',
  timeout: 'remoteWeb.err.timeout',
  bad_reply: 'remoteWeb.err.badReply',
  expired: 'remoteWeb.err.expired',
  rate_limited: 'remoteWeb.err.rateLimited',
}

const DEVICE_KEY = 'device'

// Kept out of webpack's graph: these files exist only on the relay origin.
const loadRelayModule = (path: string): Promise<any> => import(/* webpackIgnore: true */ path)

export class RemoteSession {
  readonly transport = new RemoteTransport()
  view: RemoteView = {
    screen: 'loading',
    paired: false,
    pairStep: 'idle',
    sas: null,
    message: null,
    connection: 'connecting',
    lastSeen: null,
    rejectReason: null,
    notificationChatId: null,
  }
  private viewListeners = new Set<(v: RemoteView) => void>()
  private unavailableListeners = new Set<(channel: string) => void>()
  private mods: { net: any; C: any; store: any } | null = null
  private link: any = null
  private device: RemoteDevice | null = null
  private workerRegistration: Promise<ServiceWorkerRegistration | null> | null = null
  private notificationSetup: Promise<NotificationResult> | null = null
  private started = false
  private pendingPairing: { parsed: any; url: string; previous: RemoteDevice | null } | null = null
  private matchingSubscription = false
  private forgetting = false

  constructor(private readonly loadModule = loadRelayModule) {}

  subscribe(listener: (v: RemoteView) => void): () => void {
    this.viewListeners.add(listener)
    return () => this.viewListeners.delete(listener)
  }

  onUnavailable(listener: (channel: string) => void): () => void {
    this.unavailableListeners.add(listener)
    return () => this.unavailableListeners.delete(listener)
  }

  notifyUnavailable = (channel: string): void => {
    this.unavailableListeners.forEach((l) => l(channel))
  }

  private set(patch: Partial<RemoteView>): void {
    this.view = { ...this.view, ...patch }
    this.viewListeners.forEach((l) => l(this.view))
  }

  async start(): Promise<void> {
    if (this.started) return
    this.started = true
    const { hash, href } = window.location
    if (hash) this.stripHash()
    const workers = navigator.serviceWorker
    if (workers) {
      workers.addEventListener('message', this.onWorkerMessage)
      this.workerRegistration = workers.register('/sw.js', { scope: '/' }).catch(() => null)
    }
    try {
      const [net, C, store] = await Promise.all(['/net.js', '/crypto.js', '/store.js'].map(this.loadModule))
      this.mods = { net, C, store }
    } catch (err) {
      console.error('[remote] relay modules', err)
      // Nothing can pair now, so a reload needs the one-time link again.
      if (hash) window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search + hash)
      this.set({ screen: 'pairing', pairStep: 'failed', message: { key: 'remoteWeb.err.loadFailed' } })
      return
    }
    let device: RemoteDevice | null = null
    try {
      device = (await this.mods.store.get(DEVICE_KEY)) || null
    } catch {}
    window.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') this.link?.wake()
    })
    window.addEventListener('online', () => this.link?.wake())

    if (hash && !hash.startsWith('#chat=')) {
      const parsed = this.mods.C.parsePairFragment(hash)
      if (parsed && device && parsed.pairId === device.pairId) {
        // A home-screen icon keeps the link it was added with and brings it on every start.
        this.connect(device)
        return
      }
      if (parsed) {
        const pairingPrompt = needsHomeScreen() ? 'install' : device ? 'replace' : null
        if (pairingPrompt) {
          this.pendingPairing = { parsed, url: href, previous: device }
          // iOS adds the page to the home screen with its address (measured on an iPhone, 28 Sep 2026),
          // so with the link still in it the installed app pairs by itself. The link works once.
          if (pairingPrompt === 'install') window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search + hash)
          this.set({ screen: 'pairing', paired: !!device, pairingPrompt })
        } else {
          await this.pair(parsed)
        }
        return
      }
      this.set({ message: { key: 'remoteWeb.err.damagedLink' } })
    }
    this.rememberNotificationChat(hash)
    if (device) this.connect(device)
    else this.set({ screen: 'pairing' })
  }

  /** The secret in the fragment must not stay in the address bar or history. */
  private stripHash(): void {
    const { pathname, search } = window.location
    const current = window.history.state
    const state = current && typeof current === 'object' ? { ...current } : current
    for (const field of ['as', 'url']) {
      if (typeof state?.[field] === 'string') state[field] = state[field].split('#', 1)[0]
    }
    window.history.replaceState(state, '', pathname + search)
  }

  get pendingPairingUrl(): string {
    return this.pendingPairing?.url ?? ''
  }

  async continuePairing(): Promise<void> {
    const pending = this.pendingPairing
    if (!pending) return
    if (this.view.pairingPrompt === 'install' && pending.previous) {
      this.set({ pairingPrompt: 'replace' })
      return
    }
    this.pendingPairing = null
    this.stripHash()
    await this.pair(pending.parsed, pending.previous)
  }

  keepPairing(): void {
    const previous = this.pendingPairing?.previous
    if (!previous) return
    this.pendingPairing = null
    this.stripHash()
    this.set({ pairingPrompt: null, message: { key: 'remoteWeb.pairKept' } })
    this.connect(previous)
  }

  private onWorkerMessage = (event: MessageEvent): void => {
    if (event.data?.type !== 'navigate' || typeof event.data.url !== 'string' || this.view.pairStep === 'working') return
    let url: URL
    try {
      url = new URL(event.data.url, window.location.origin)
    } catch {
      return
    }
    if (url.origin !== window.location.origin || !['/p', '/p/', '/app', '/app/'].includes(url.pathname)) return
    if (window.location.hash.startsWith('#chat=')) this.stripHash()
    this.rememberNotificationChat(url.hash)
  }

  private rememberNotificationChat(hash: string): void {
    if (!hash.startsWith('#chat=')) return
    const value = new URLSearchParams(hash.slice(1)).get('chat')
    if (!value || !/^[1-9]\d*$/.test(value)) return
    const id = Number(value)
    if (Number.isSafeInteger(id)) this.set({ notificationChatId: id })
  }

  consumeNotificationChat(id: number): boolean {
    if (this.view.notificationChatId !== id) return false
    this.set({ notificationChatId: null })
    return true
  }

  get notificationsOn(): boolean {
    return Boolean(this.device?.pushDone && this.matchingSubscription && typeof Notification !== 'undefined' && Notification.permission === 'granted')
  }

  enableNotifications(): Promise<NotificationResult> {
    if (this.notificationSetup) return this.notificationSetup
    const setup = this.subscribeToNotifications().finally(() => {
      if (this.notificationSetup === setup) this.notificationSetup = null
    })
    this.notificationSetup = setup
    return setup
  }

  private async subscribeToNotifications(): Promise<NotificationResult> {
    const workers = navigator.serviceWorker
    if (!workers || typeof Notification === 'undefined' || typeof PushManager === 'undefined') {
      return needsHomeScreen() ? 'homeScreenRequired' : 'unsupported'
    }

    const device = this.device
    try {
      // Safari requires the permission request to run directly in the tap handler.
      const permission = await Notification.requestPermission()
      if (permission === 'default') return 'dismissed'
      if (permission !== 'granted') return 'denied'
      if (!device?.vapidPub) return 'noKey'
      if (this.device !== device || !this.transport.ready) return 'notConnected'

      const registration = await this.workerRegistration
      if (!registration || !this.mods) return 'failed'
      const { pushManager } = await workers.ready
      const existing = await pushManager.getSubscription()
      if (this.device !== device || !this.transport.ready) return 'notConnected'
      const applicationServerKey: Uint8Array<ArrayBuffer> = this.mods.C.fromB64u(device.vapidPub)
      const matching = this.subscriptionUsesKey(existing, applicationServerKey)
      if (!matching && this.matchingSubscription) {
        this.matchingSubscription = false
        this.set({})
      }
      if (existing && !matching) await existing.unsubscribe()
      if (this.device !== device || !this.transport.ready) return 'notConnected'

      const subscription = existing && matching ? existing : await pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey,
      })
      if (this.device !== device) {
        if (!matching) await subscription.unsubscribe()
        return 'notConnected'
      }

      await this.transport.request('push_subscribe', { subscription: subscription.toJSON() })
      if (this.device !== device) return 'notConnected'
      const enrolled = { ...device, pushDone: true }
      await this.mods.store.put(DEVICE_KEY, enrolled)
      if (this.device !== device) return 'notConnected'
      this.device = enrolled
      this.matchingSubscription = true
      this.set({})
      return 'on'
    } catch (error) {
      return error instanceof RemoteError && ['not_ready', 'disconnected'].includes(error.code)
        ? 'notConnected' : 'failed'
    }
  }

  private subscriptionUsesKey(subscription: PushSubscription | null, key: Uint8Array): boolean {
    const stored = subscription?.options?.applicationServerKey
    if (!stored) return false
    const bytes = new Uint8Array(stored)
    return bytes.length === key.length && bytes.every((byte, index) => byte === key[index])
  }

  private async checkSubscription(device: RemoteDevice): Promise<void> {
    if (!device.pushDone || !device.vapidPub) return
    try {
      const registration = await this.workerRegistration
      const existing = await registration?.pushManager?.getSubscription()
      if (this.device !== device) return
      this.matchingSubscription = this.subscriptionUsesKey(existing ?? null, this.mods!.C.fromB64u(device.vapidPub))
      this.set({})
    } catch {}
  }

  private async dropSubscription(): Promise<void> {
    try {
      const registration = await navigator.serviceWorker?.getRegistration()
      const subscription = await registration?.pushManager?.getSubscription()
      await subscription?.unsubscribe()
    } catch {}
  }

  /** Pairs from a pasted link or bare fragment. */
  async pairFromText(text: string): Promise<void> {
    if (this.forgetting || this.view.paired || this.view.pairStep === 'working') return
    const v = text.trim()
    const fail = (key: string, values?: Record<string, string>) =>
      this.set({ pairStep: 'failed', message: { key, values } })
    if (!this.mods) return fail('remoteWeb.err.loadFailed')
    const hashAt = v.indexOf('#')
    if (hashAt < 0) return fail('remoteWeb.err.missingFragment')
    if (hashAt > 0) {
      let url: URL
      try {
        url = new URL(v)
      } catch {
        return fail('remoteWeb.err.invalidLink')
      }
      if (url.origin !== window.location.origin) return fail('remoteWeb.err.otherOrigin', { origin: url.origin })
    }
    const parsed = this.mods.C.parsePairFragment(v.slice(hashAt))
    if (!parsed) return fail('remoteWeb.err.damagedLink')
    await this.pair(parsed)
  }

  private async pair(parsed: any, previous: RemoteDevice | null = null): Promise<void> {
    const { net, C, store } = this.mods!
    this.set({ screen: 'pairing', pairingPrompt: null, pairStep: 'working', sas: null, message: null, notificationChatId: null })
    try {
      const res = await net.pair({
        origin: net.wsOrigin(window.location),
        parsed,
        deviceName: 'Tarayıcı',
        client: 'web',
        onSas: (sas: string) => this.set({ sas }),
      })
      const device = {
        pairId: parsed.pairId,
        pcPub: C.b64u(parsed.pcPub),
        deviceId: res.deviceId,
        token: res.token,
        vapidPub: res.vapidPub,
        privateKey: res.privateKey,
        publicRaw: C.b64u(res.publicRaw),
        pairedAt: Date.now(),
        pushDone: false,
      }
      await store.put(DEVICE_KEY, device)
      await this.dropSubscription()
      this.set({ sas: null, pairStep: 'idle' })
      this.connect(device)
    } catch (err) {
      const code = err instanceof Error ? err.message : String(err)
      this.set({
        sas: null,
        pairStep: previous ? 'idle' : 'failed',
        message: {
          key: previous ? 'remoteWeb.pairRestored' : 'remoteWeb.err.retry',
          values: {
            error: PAIR_ERRORS[code] ? cevir(PAIR_ERRORS[code] as TKey) : cevir('remoteWeb.err.unknown', { error: code }),
          },
        },
      })
      if (previous) this.connect(previous)
    }
  }

  private connect(d: RemoteDevice): void {
    const { net, C } = this.mods!
    this.link?.stop()
    const link = new net.Link({
      origin: net.wsOrigin(window.location),
      device: { pairId: d.pairId, pcPub: C.fromB64u(d.pcPub), deviceId: d.deviceId, token: d.token, privateKey: d.privateKey },
      onStatus: (status: LinkStatus, info?: any) => {
        if (this.link === link) this.onLinkStatus(status, info)
      },
      onPush: (obj: unknown) => {
        if (this.link === link) this.transport.handlePush(obj)
      },
    })
    this.link = link
    this.device = d
    this.matchingSubscription = false
    void this.checkSubscription(d)
    this.transport.attach(link)
    this.set({ paired: true, connection: 'connecting', rejectReason: null })
    if (this.view.screen === 'loading') this.set({ screen: 'pairing' })
    link.start().catch((err: unknown) => {
      console.error('[remote] link start', err)
      this.set({ connection: 'rejected', rejectReason: 'unknown' })
    })
  }

  private onLinkStatus(status: LinkStatus, info?: any): void {
    this.transport.handleStatus(status, info)
    if (status === 'removed' || (status === 'hello_rejected' && info?.reason === 'unknown_device')) {
      void this.forget({ key: 'remoteWeb.removed' })
      return
    }
    if (status === 'ready') this.set({ screen: 'app', connection: 'ready', lastSeen: null, rejectReason: null })
    else if (status === 'connecting') this.set({ connection: 'connecting' })
    else if (status === 'pc_offline') this.set({ connection: 'offline', lastSeen: info?.lastSeen ?? null })
    else if (status === 'hello_rejected') this.set({ connection: 'rejected', rejectReason: info?.reason ?? 'unknown' })
  }

  /** Drops the pairing on this browser and returns to the pairing screen. */
  async forget(message: RemoteView['message'] = null): Promise<void> {
    if (this.forgetting) return
    this.forgetting = true
    const link = this.link
    this.link = null
    this.device = null
    this.matchingSubscription = false
    this.pendingPairing = null
    link?.stop()
    this.transport.handleStatus('removed')
    // Not awaited: a permission prompt can stay open for ever. What it still creates is dropped
    // there, because this.device has changed.
    this.notificationSetup = null
    try {
      await this.mods?.store.del(DEVICE_KEY)
    } catch {}
    await this.dropSubscription()
    this.forgetting = false
    this.set({ screen: 'pairing', paired: false, pairingPrompt: null, pairStep: 'idle', sas: null, message, connection: 'connecting', notificationChatId: null })
  }
}

let session: RemoteSession | null = null

/** The running remote session, or null on the desktop. */
export function remoteSession(): RemoteSession | null {
  return session
}

/**
 * Wraps the Next app for remote mode; on the desktop (window.ipc present) returns `App` itself.
 * The shims go in while _app's module evaluates, before any page module runs: several hooks
 * read window.ipc once at module load (useAppInitialization.ts).
 */
export function withRemoteMode<P extends object>(App: React.ComponentType<P>): React.ComponentType<P> {
  if (!isRemoteMode()) return App
  if (!session) {
    session = new RemoteSession()
    ;(window as any).ipc = createIpcShim(session.transport, session.notifyUnavailable)
    installAxiosShim(session.transport)
    installFetchShim(session.transport)
  }
  const current = session
  function RemoteApp(props: P) {
    return React.createElement(RemoteGate, { session: current }, React.createElement(App, props))
  }
  return RemoteApp
}
