import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { RemoteGate } from '../renderer/components/remote/RemotePairing'
import { aktifDilAyarla } from '../renderer/lib/i18n'
import { RemoteSession } from '../renderer/lib/remote/bootstrap'

const hash = '#pair=one-time-link'
const saved = { pairId: 'current', pcPub: 'pc', deviceId: 'phone', token: 'token', vapidPub: 'old', pushDone: true }
const originalAgent = Object.getOwnPropertyDescriptor(navigator, 'userAgent')
const originalWorkers = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker')
const originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')

function stubNavigator(key: string, value: unknown) {
  Object.defineProperty(navigator, key, { configurable: true, value })
}

function setup(device: typeof saved | null = null) {
  const store = { get: vi.fn(async () => device), put: vi.fn(async () => {}), del: vi.fn(async () => {}) }
  const start = vi.fn()
  const pair = vi.fn(async () => ({ deviceId: 'other', token: 'new', vapidPub: 'new', publicRaw: [], privateKey: {} }))
  class Link {
    constructor(private opts: { device: { pairId: string }; onStatus: (status: 'ready') => void }) {}
    async start() { start(this.opts.device.pairId); this.opts.onStatus('ready') }
    stop() {}
  }
  const relay: Record<string, unknown> = {
    '/net.js': { Link, pair, wsOrigin: () => 'wss://relay.test' },
    '/crypto.js': {
      parsePairFragment: (value: string) => value === hash ? { pairId: 'new-pc', pcPub: [] } : null,
      fromB64u: () => new Uint8Array([1]), b64u: () => 'pc',
    },
    '/store.js': store,
  }
  const session = new RemoteSession(async (path) => relay[path])
  return { session, pair, start, store, mount: () => render(<RemoteGate session={session}><div>Chat workspace</div></RemoteGate>) }
}

beforeEach(() => {
  aktifDilAyarla('en')
  window.history.replaceState(null, '', '/app/' + hash)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  for (const [key, descriptor] of [
    ['userAgent', originalAgent], ['serviceWorker', originalWorkers], ['clipboard', originalClipboard],
  ] as const) {
    if (descriptor) Object.defineProperty(navigator, key, descriptor)
    else Reflect.deleteProperty(navigator, key)
  }
})

describe('pairing links in /app/', () => {
  it('asks before replacing and connects to the current PC when kept', async () => {
    const { mount, pair, start, store } = setup(saved)
    mount()
    const keep = await screen.findByRole('button', { name: 'Keep the current PC' })
    expect(pair).not.toHaveBeenCalled()
    expect(store.put).not.toHaveBeenCalled()
    fireEvent.click(keep)
    expect(await screen.findByText('Chat workspace')).toBeTruthy()
    expect(screen.getByText('Still paired with the current PC.')).toBeTruthy()
    expect(start).toHaveBeenCalledExactlyOnceWith('current')
  })

  it('preserves the stored pairing and shows the reason if the new link fails', async () => {
    const { mount, pair, start, store } = setup(saved)
    pair.mockRejectedValueOnce(new Error('expired'))
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Pair with the new PC' }))
    expect(await screen.findByText('Chat workspace')).toBeTruthy()
    expect(screen.getByText(/The QR code has expired/)).toBeTruthy()
    expect(start).toHaveBeenCalledExactlyOnceWith('current')
    expect(store.put).not.toHaveBeenCalled()
    expect(store.del).not.toHaveBeenCalled()
  })

  it('drops the old subscription only after successful replacement and starts with notifications off', async () => {
    const unsubscribe = vi.fn(async () => true)
    const subscription = { unsubscribe, options: { applicationServerKey: new Uint8Array([1]).buffer } }
    const registration = { pushManager: { getSubscription: vi.fn(async () => subscription) } }
    stubNavigator('serviceWorker', Object.assign(new EventTarget(), {
      register: vi.fn(async () => registration), getRegistration: vi.fn(async () => registration),
    }))
    const { mount, pair, start, store, session } = setup(saved)
    let approve!: (result: Awaited<ReturnType<typeof pair>>) => void
    pair.mockImplementationOnce(() => new Promise(resolve => { approve = resolve }))
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Pair with the new PC' }))
    expect(store.put).not.toHaveBeenCalled()
    expect(unsubscribe).not.toHaveBeenCalled()
    await act(async () => approve({ deviceId: 'other', token: 'new', vapidPub: 'new', publicRaw: [], privateKey: {} }))
    expect(start).toHaveBeenCalledExactlyOnceWith('new-pc')
    expect(store.put).toHaveBeenCalledWith('device', expect.objectContaining({ pairId: 'new-pc', pushDone: false }))
    expect(unsubscribe).toHaveBeenCalledTimes(1)
    expect(session.notificationsOn).toBe(false)
  })

  it('keeps the one-time link available to copy on iOS until Pair here anyway is tapped', async () => {
    stubNavigator('userAgent', 'iPhone')
    const writeText = vi.fn(async () => {})
    stubNavigator('clipboard', { writeText })
    const url = window.location.href
    const { mount, pair } = setup()
    mount()
    expect(await screen.findByText('Add to your home screen first')).toBeTruthy()
    expect(window.location.hash).toBe(hash) // the installed app starts with this address
    expect(pair).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Copy pairing link' }))
    expect(writeText).toHaveBeenCalledExactlyOnceWith(url)
    fireEvent.click(screen.getByRole('button', { name: 'Pair here anyway' }))
    await waitFor(() => expect(pair).toHaveBeenCalledTimes(1))
    expect(window.location.hash).toBe('')
  })

  it('goes straight to the paired PC when the home-screen icon brings its own link again', async () => {
    const { mount, pair, start } = setup({ ...saved, pairId: 'new-pc' })
    mount()
    expect(await screen.findByText('Chat workspace')).toBeTruthy()
    expect(pair).not.toHaveBeenCalled()
    expect(start).toHaveBeenCalledExactlyOnceWith('new-pc')
    expect(window.location.hash).toBe('')
  })

  it('clears the fragment from the address and both Next history fields before modules resolve', async () => {
    const path = '/app/?source=qr'
    window.history.replaceState({ __N: true, as: path + hash, url: '/' + hash, other: 42 }, '', path + hash)
    const session = new RemoteSession(() => new Promise(() => {}))
    void session.start()
    expect(window.location.pathname + window.location.search + window.location.hash).toBe(path)
    expect(window.history.state).toEqual({ __N: true, as: path, url: '/', other: 42 })
  })
})

it('puts the one-time link back when the relay modules fail to load', async () => {
  window.history.replaceState(null, '', `/app/${hash}`)
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const session = new RemoteSession(async () => { throw new Error('offline') })
  await session.start()
  expect(session.view.pairStep).toBe('failed')
  expect(window.location.hash).toBe(hash)
})
