/**
 * The helper tab's own close control: it clears the open helper and leaves the tab for the one that
 * was shown before it opened (Dosyalar when unknown), and the workspace panel itself stays open.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, fireEvent, renderHook, act } from '@testing-library/react'

vi.mock('@monaco-editor/react', () => ({
  __esModule: true,
  default: () => null,
  DiffEditor: () => null,
  Editor: () => null,
  loader: { config: () => {}, init: () => Promise.resolve({}) },
}))

import { useWorkspacePanel } from '../renderer/lib/workspacePanel'
import { Workspace } from '../renderer/components/home/Workspace'
import { translations } from '../renderer/lib/i18n'

afterEach(cleanup)

describe('i18n', () => {
  it('names the close control in both languages', () => {
    expect(translations.tr['ws.closeHelper']).toBe('Yardımcı sekmesini kapat')
    expect(translations.en['ws.closeHelper']).toBe('Close helper tab')
  })
})

describe('Workspace tabClose', () => {
  const panes = { dosyalar: <p>files</p>, yardimci: <p>helper talk</p> }

  it('draws a close button beside the helper tab; it closes the tab, not the panel', () => {
    const onClose = vi.fn(); const onTab = vi.fn(); const closeTab = vi.fn()
    render(<Workspace open tab="yardimci" onTab={onTab} width="yarim" onWidth={vi.fn()} onClose={onClose}
      panes={panes} tabLabels={{ yardimci: 'HAMMER-V2' }}
      tabClose={{ yardimci: { label: translations.tr['ws.closeHelper'], onClose: closeTab } }} drawer={null} />)
    const x = screen.getByRole('button', { name: 'Yardımcı sekmesini kapat' })
    // a sibling of the tab, never nested in it
    expect(document.getElementById('ws-tab-yardimci')!.contains(x)).toBe(false)
    expect(document.getElementById('ws-tab-yardimci')!.textContent).toBe('HAMMER-V2')
    fireEvent.click(x)
    expect(closeTab).toHaveBeenCalledOnce()
    expect(onClose).not.toHaveBeenCalled()
    expect(onTab).not.toHaveBeenCalled()
  })

  it('draws none without tabClose', () => {
    render(<Workspace open tab="dosyalar" onTab={vi.fn()} width="yarim" onWidth={vi.fn()} onClose={vi.fn()}
      panes={{ dosyalar: <p>files</p> }} drawer={null} />)
    expect(document.querySelector('.ws-tab-x')).toBeNull()
  })
})

describe('useWorkspacePanel.leaveHelper', () => {
  it('returns to the tab shown before the helper tab opened, panel stays open', () => {
    const { result } = renderHook(() => useWorkspacePanel())
    act(() => result.current.reveal('kod'))
    act(() => result.current.reveal('yardimci'))
    // opening another helper while on the helper tab keeps the original way back
    act(() => result.current.reveal('yardimci'))
    expect(result.current.tab).toBe('yardimci')
    act(() => result.current.leaveHelper())
    expect(result.current.tab).toBe('kod')
    expect(result.current.open).toBe(true)
  })

  it('falls back to Dosyalar when nothing was recorded, and reopening brings the tab back', () => {
    const { result } = renderHook(() => useWorkspacePanel({ tab: 'yardimci' }))
    act(() => result.current.leaveHelper())
    expect(result.current.tab).toBe('dosyalar')
    act(() => result.current.reveal('onizleme'))
    act(() => result.current.reveal('yardimci'))
    expect(result.current.tab).toBe('yardimci')
    act(() => result.current.leaveHelper())
    expect(result.current.tab).toBe('onizleme')
  })

  it('returns to the tab shown right before the helper tab, also when it was entered by a tab click', () => {
    const { result } = renderHook(() => useWorkspacePanel())
    act(() => result.current.reveal('kod'))
    act(() => result.current.reveal('yardimci'))
    act(() => result.current.setTab('dosyalar'))
    act(() => result.current.setTab('yardimci'))
    act(() => result.current.leaveHelper())
    expect(result.current.tab).toBe('dosyalar')
  })

  it('leaves another tab alone when the helper tab was closed from the side', () => {
    const { result } = renderHook(() => useWorkspacePanel())
    act(() => result.current.reveal('yardimci'))
    act(() => result.current.setTab('canli'))
    act(() => result.current.leaveHelper())
    expect(result.current.tab).toBe('canli')
  })
})

// ---- Home level: the wiring in home.tsx, rendered. ----
const homeRig = vi.hoisted(() => ({ helpers: [] as any[] }))
vi.mock('../renderer/hooks/home/useHelpers', async () => {
  const actual: any = await vi.importActual('../renderer/hooks/home/useHelpers')
  return { ...actual, useHelpers: () => ({
    helpers: homeRig.helpers, fuse: null, fetchedAt: 0,
    refresh: async () => {}, stop: async () => {}, stopAll: async () => {}, continueTurns: async () => 'ok',
  }) }
})

vi.mock('../renderer/hooks/home/useFileSystem', async () => {
  const actual: any = await vi.importActual('../renderer/hooks/home/useFileSystem')
  return { ...actual, useFileSystem: (...a: any[]) => ({ ...actual.useFileSystem(...a), workspacePath: '/ws', savedWorkspacePath: '/ws' }) }
})
vi.mock('axios', () => {
  const offline = vi.fn(async () => { throw new Error('offline') })
  return { default: { get: offline, post: offline, put: offline, delete: offline, patch: offline, defaults: { headers: { common: {} } }, isAxiosError: () => false }, isAxiosError: () => false }
})

// What a live card's helper name in the chat does: the desktop has no other way to the side panel's helper tab in a chat without messages.
const opens = vi.hoisted(() => ({ helper: (_: any) => {} }))
vi.mock('../renderer/components/home/LiveWork', async () => {
  const actual: any = await vi.importActual('../renderer/components/home/LiveWork')
  return { ...actual, useLiveWork: (a: any) => { opens.helper = a.onOpenHelper; return actual.useLiveWork(a) } }
})

const helperRow = { agent_id: 'hammer-v2', chat_id: 176, name: 'HAMMER-V2', model_name: 'gpt-6.2-sol', provider_type: 'subscription',
  effort: 'medium', status: 'done', last_result: 'ok', progress: null }

async function mountHome() {
  homeRig.helpers = [helperRow]
  vi.stubGlobal('ipc', {
    invoke: async (c: string) => (c === 'get-backend-base-url' ? 'http://x' : c === 'app-token-get' ? 'tok' : c === 'remote-control' ? { ok: false, code: 'no_desktop' } : undefined),
    on: () => () => {},
  })
  const Home = (await import('../renderer/pages/home')).default
  render(<Home />)
  await screen.findByTestId('crew-pill')
}
const tabNamed = (re: RegExp) => screen.queryAllByRole('tab').find(el => re.test(el.textContent || ''))

const wsTabs = () => Array.from(document.querySelectorAll<HTMLElement>('.ws-tabs [role="tab"]'))
const tab = (name: RegExp) => wsTabs().find(el => name.test(el.textContent || ''))!
const selected = () => wsTabs().filter(el => el.getAttribute('aria-selected') === 'true').map(el => el.textContent)
const openHelper = () => act(() => opens.helper(helperRow))

describe('Home wiring', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals() })

  it('the X closes the helper tab, returns to the tab shown just before it and leaves the panel open', async () => {
    await mountHome()
    fireEvent.click(tab(/^Code$/))
    openHelper()
    expect(selected()).toEqual(['HAMMER-V2'])
    // however the helper tab became active: Files, then a click on the helper tab itself
    fireEvent.click(tab(/^Preview$/))
    fireEvent.click(tab(/HAMMER-V2/))
    expect(selected()).toEqual(['HAMMER-V2'])
    fireEvent.click(screen.getByRole('button', { name: 'Close helper tab' }))
    // lands on Preview, not Files: Files is also the fallback, so only the recorded return tab gets here
    expect(selected()).toEqual(['Preview'])
    // the helper is forgotten, not just hidden, and the panel itself is still there
    expect(wsTabs().some(el => /HAMMER-V2/.test(el.textContent || ''))).toBe(false)
    expect(screen.queryByRole('button', { name: 'Close helper tab' })).toBeNull()
    expect(document.querySelector('[role="tablist"]')).not.toBeNull()
    // opened again, the tab is back
    openHelper()
    expect(selected()).toEqual(['HAMMER-V2'])
  }, 90000)
})
