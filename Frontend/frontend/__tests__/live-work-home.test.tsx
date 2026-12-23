/** The page itself: a run that starts must leave the side panel as the user has it (the work shows as a card in the chat). */
import React from 'react'
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

vi.mock('@monaco-editor/react', () => ({ __esModule: true, default: () => null, DiffEditor: () => null, Editor: () => null, loader: { config: () => {}, init: () => Promise.resolve({}) } }))
vi.mock('axios', () => {
  const offline = vi.fn(async () => { throw new Error('offline') })
  return { default: { get: offline, post: offline, put: offline, delete: offline, patch: offline, defaults: { headers: { common: {} } }, isAxiosError: () => false }, isAxiosError: () => false }
})
vi.mock('../renderer/hooks/home/useFileSystem', async () => {
  const actual: any = await vi.importActual('../renderer/hooks/home/useFileSystem')
  return { ...actual, useFileSystem: (...a: any[]) => ({ ...actual.useFileSystem(...a), workspacePath: '/ws', savedWorkspacePath: '/ws' }) }
})
const started = vi.hoisted(() => [] as (() => void)[])
vi.mock('../renderer/lib/computerLiveReveal', async () => {
  const actual: any = await vi.importActual('../renderer/lib/computerLiveReveal')
  // What the page does when the agent goes to the browser or the computer, to be called at will.
  return { ...actual, createLiveRevealTracker: (begin: () => void) => { started.push(begin); return () => {} }, mayRevealComputer: () => true }
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('a browser or computer run neither opens the panel nor changes its tab', async () => {
  vi.stubGlobal('ipc', {
    invoke: async (c: string) => (c === 'get-backend-base-url' ? 'http://x' : c === 'app-token-get' ? 'tok' : c === 'remote-control' ? { ok: false, code: 'no_desktop' } : undefined),
    on: () => () => {},
  })
  const Home = (await import('../renderer/pages/home')).default
  render(<Home />)
  await act(async () => {})
  const panel = () => [document.querySelector('.workspace')?.hasAttribute('hidden'), document.querySelector('[id^="ws-tab-"][aria-selected="true"]')?.id]
  const before = panel()
  expect(before[1]).toBeTruthy()
  expect(started.length).toBeGreaterThan(1)
  await act(async () => { started.forEach(begin => begin()) })
  expect(panel()).toEqual(before)
}, 30_000)
