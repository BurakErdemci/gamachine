import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createElement } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { BrowserPanel } from '../renderer/components/home/BrowserPanel'
import { LangContext, ceviriUygula } from '../renderer/lib/i18n'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('labels a background page message by tab using the shared translated notice styles', async () => {
  const payload = {
    active: true, conversationId: 4, activeTabId: 2, url: 'file:///demo.html',
    tabs: [{ id: 1, agent: true }, { id: 2, agent: false }],
    blockedOrigins: 'https://cdn.example',
    pageMessage: { tab_id: 1, frame_id: 7, source: 'page', kind: 'alert', message: 'Export complete' },
  }
  vi.stubGlobal('ipc', { invoke: vi.fn(async () => payload) })
  const t = vi.fn((key: string) => key === 'bp.pageMessage' ? 'Translated page label' : key)
  render(createElement(LangContext.Provider, { value: { lang: 'en', setLang: vi.fn(), t } },
    createElement(BrowserPanel, { visible: true, conversationId: 4, running: true, onStop: async () => {}, onNeedChat: async () => 4 })))
  const dialog = await screen.findByText(/Export complete/)
  expect(dialog.textContent).toContain('Translated page label')
  expect(dialog.textContent).toContain('1')
  for (const notice of [dialog, screen.getByText('bp.blockedOrigins')]) {
    expect(notice.classList.contains('bp-notice')).toBe(true)
    expect(notice.hasAttribute('style')).toBe(false)
  }
  expect(readFileSync(join(__dirname, '..', 'renderer/styles/gm/browser-panel.css'), 'utf8')).toContain('.bp-notice {')
  expect(ceviriUygula('en', 'bp.pageMessage')).toContain('Page message')
  expect(ceviriUygula('tr', 'bp.pageMessage')).toContain('Sayfa mesajı')
})

it('uses the shared message limit at both dialog boundaries', () => {
  const host = readFileSync(join(__dirname, '..', 'main/helpers/browser-host.ts'), 'utf8')
  expect(host).toContain('const PAGE_MESSAGE_LIMIT = 300')
  expect(host).toContain('slice(0, ${PAGE_MESSAGE_LIMIT})')
  expect(host).toContain('slice(0, PAGE_MESSAGE_LIMIT)')
})
