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

  it('leaves another tab alone when the helper tab was closed from the side', () => {
    const { result } = renderHook(() => useWorkspacePanel())
    act(() => result.current.reveal('yardimci'))
    act(() => result.current.setTab('canli'))
    act(() => result.current.leaveHelper())
    expect(result.current.tab).toBe('canli')
  })
})
