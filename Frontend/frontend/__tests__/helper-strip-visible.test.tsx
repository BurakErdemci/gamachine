/**
 * The helpers strip must show whenever the open chat has a helper. Root cause: it was a child of
 * ChatPanel's `.thread-col`, so it vanished with ChatPanel (which draws nothing for a chat without
 * messages and no running turn, ChatPanel.tsx isChatEmpty) and, once its list was opened, scrolled
 * away with the thread (`.crew.is-expanded` was position: static). It now sits in home.tsx's
 * threadWrap, above the scroller, independent of ChatPanel.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import React from 'react'
import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import { readFileSync } from 'fs'
import { join } from 'path'

import { ChatPanel, isChatEmpty } from '../renderer/components/home/ChatPanel'
import { HelperStrip, STRIP_OPEN_KEY } from '../renderer/components/home/HelperStrip'
import type { Helper } from '../renderer/hooks/home/useHelpers'

afterEach(() => { cleanup(); localStorage.clear() })

const helper: Helper = {
  agent_id: 'hammer-v2', chat_id: 176, name: 'HAMMER-V2', model_name: 'gpt-6.2-sol', provider_type: 'subscription',
  effort: 'medium', status: 'running', last_result: null, progress: null,
}

const panel = (messages: any[], helpers = [helper]) => render(<ChatPanel {...({
  messages, activeConvId: 7, user: { id: 1, name: 'b', sessionToken: 't' }, loading: false, lang: 'en',
  thinkingLevel: 'auto', workspacePath: '/ws', handleExportToUnity: vi.fn(),
  pendingGenFiles: null, setPendingGenFiles: vi.fn(), pendingFix: null, setPendingFix: vi.fn(),
  openedFilePath: null, setCode: vi.fn(), refreshFileTree: vi.fn(),
  openFile: vi.fn(), sendMessage: vi.fn(), messagesEndRef: React.createRef<HTMLDivElement>(),
  ipc: { invoke: vi.fn() }, showToast: vi.fn(), diffFile: null, setDiffFile: vi.fn(),
  pendingDelete: null, setPendingDelete: vi.fn(), pendingCommand: null, setPendingCommand: vi.fn(),
  onApproveCommand: vi.fn(), pendingQuestion: null, setPendingQuestion: vi.fn(),
  onAnswerQuestion: vi.fn(), deleteFile: vi.fn(), setIsTerminalOpen: vi.fn(), apiBase: 'http://x',
  mcpGate: null, mcpWorkspaceMismatch: false, mcpOpenWorkspacePath: null, onMcpResolved: vi.fn(),
  activity: null, helpers,
} as any)} />)

describe('helper strip placement', () => {
  it('ChatPanel draws nothing for an empty chat, so the strip cannot live inside it', () => {
    expect(isChatEmpty(7, 0, false, false)).toBe(true)
    const { container } = panel([])
    expect(container.innerHTML).toBe('')
  })

  it('the chat shows what a working helper saw last', async () => {
    vi.stubGlobal('ipc', { invoke: async () => ({ data: new Uint8Array([1]) }) })
    URL.createObjectURL = vi.fn(() => 'blob:seen'); URL.revokeObjectURL = vi.fn()
    panel([{ id: 1, role: 'user', content: 'Oyna', smells: [], timestamp: '' }], [{ ...helper, pictures: [{ path: '/ws/Library/GamachineCaptures/a.png' }] }])
    expect(await screen.findByTestId('helper-watch-hammer-v2')).toBeTruthy()
    vi.unstubAllGlobals()
  })

  it('the strip shows for one helper and stays while its list is opened', () => {
    localStorage.setItem(STRIP_OPEN_KEY, '1')
    render(<HelperStrip helpers={[helper]} fetchedAt={Date.now()} openAgentId="hammer-v2"
      onOpen={vi.fn()} onStop={vi.fn()} onStopAll={vi.fn()} onClear={vi.fn()} />)
    expect(screen.getByTestId('helper-strip')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /all|Tümü/i }))
    expect(screen.getByTestId('helper-strip')).toBeTruthy()
    expect(screen.getByTestId('helper-list')).toBeTruthy()
  })
})

// ---- Home level: the strip in an empty chat, rendered. ----
const homeRig = vi.hoisted(() => ({ helpers: [] as any[] }))
vi.mock('../renderer/hooks/home/useHelpers', async () => {
  const actual: any = await vi.importActual('../renderer/hooks/home/useHelpers')
  return { ...actual, useHelpers: () => ({
    helpers: homeRig.helpers, fuse: null, fetchedAt: 0,
    refresh: async () => {}, stop: async () => {}, stopAll: async () => {}, dismissFinished: async () => {}, continueTurns: async () => 'ok',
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

async function mountHome() {
  localStorage.setItem(STRIP_OPEN_KEY, '1')
  homeRig.helpers = [helper]
  vi.stubGlobal('ipc', {
    invoke: async (c: string) => (c === 'get-backend-base-url' ? 'http://x' : c === 'app-token-get' ? 'tok' : c === 'remote-control' ? { ok: false, code: 'no_desktop' } : undefined),
    on: () => () => {},
  })
  const Home = (await import('../renderer/pages/home')).default
  render(<Home />)
  return screen.findByTestId('helper-strip')
}

/** Why an element cannot be seen, from what jsdom knows: hidden attributes and inline styles up the tree. */
function hiddenBy(el: Element): string | null {
  for (let n: Element | null = el; n; n = n.parentElement) {
    if (n.hasAttribute('hidden')) return 'hidden attribute'
    if (n.getAttribute('aria-hidden') === 'true') return 'aria-hidden'
    if (n.hasAttribute('inert')) return 'inert'
    const st = (n as HTMLElement).style
    if (st && (st.display === 'none' || st.visibility === 'hidden')) return `inline ${st.display === 'none' ? 'display' : 'visibility'}`
  }
  return null
}

describe('helper strip in an empty chat', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals() })

  it('is drawn in the thread wrap, ahead of the empty-chat stage, with nothing hiding it', async () => {
    const strip = await mountHome()
    // an empty chat: no thread scroller and no ChatPanel column, the welcome stage instead
    expect(document.querySelector('.thread.custom-scrollbar')).toBeNull()
    expect(screen.queryByTestId('thread-col')).toBeNull()
    const wrap = document.querySelector('.thread-wrap')!
    expect(strip.parentElement).toBe(wrap)
    // the strip is the first thing in the wrap: it sits above whatever the chat draws
    expect(wrap.firstElementChild).toBe(strip)
    expect(wrap.children.length).toBeGreaterThan(1)
    expect(hiddenBy(strip)).toBeNull()
    expect(screen.getByTestId('helper-chip-hammer-v2')).toBeTruthy()
  }, 90000)

  it('its own list opens without leaving the wrap', async () => {
    const strip = await mountHome()
    fireEvent.click(strip.querySelector('.crew-more')!)
    expect(screen.getByTestId('helper-list').closest('.thread-wrap')).not.toBeNull()
    expect(document.querySelector('.thread-wrap')!.firstElementChild).toBe(strip)
  }, 90000)
})

// ---- The stylesheets, parsed (no substring scans). ----
type Rule = { selectors: string[]; decls: Record<string, string> }
function parseCss(src: string): Rule[] {
  const text = src.replace(/\/\*[\s\S]*?\*\//g, '')
  const rules: Rule[] = []
  const re = /([^{}]+)\{([^{}]*)\}/g
  for (let m = re.exec(text); m; m = re.exec(text)) {
    const decls: Record<string, string> = {}
    for (const d of m[2].split(';')) {
      const i = d.indexOf(':')
      if (i > 0) decls[d.slice(0, i).trim().toLowerCase()] = d.slice(i + 1).trim()
    }
    rules.push({ selectors: m[1].split(/,(?![^(]*\))/).map(x => x.trim().replace(/\s+/g, ' ')).filter(Boolean), decls })
  }
  return rules
}
const sheet = (rel: string) => parseCss(readFileSync(join(__dirname, rel), 'utf8'))
const rulesFor = (rules: Rule[], selector: string) => rules.filter(r => r.selectors.includes(selector))
const merged = (rules: Rule[]) => Object.assign({}, ...rules.map(r => r.decls)) as Record<string, string>

describe('strip stylesheet', () => {
  const thread = sheet('../renderer/styles/gm/thread.css')

  it('pins the strip above the scroller; the strip itself is no scroll container', () => {
    const strip = merged(rulesFor(thread, '.thread-wrap > .crew'))
    expect(strip['flex']).toBe('none')
    // an overflow here would clip the absolutely positioned hover card .crew-pop
    for (const prop of ['overflow', 'overflow-x', 'overflow-y']) expect(['visible', undefined]).toContain(strip[prop])
    expect(thread.some(r => r.selectors.some(s => s.startsWith('.thread-col > .crew')))).toBe(false)
  })

  it('caps the strip against its thread wrap, not the viewport, and scrolls only the inner part', () => {
    const strip = merged(rulesFor(thread, '.thread-wrap > .crew'))
    expect(strip['max-height']).toMatch(/^\d+%$/)
    expect(parseInt(strip['max-height'], 10)).toBeLessThanOrEqual(50)
    expect(merged(rulesFor(thread, '.crew'))['flex-direction']).toBe('column')
    const inner = merged(rulesFor(thread, '.crew-in'))
    expect(inner['overflow-y']).toBe('auto')
    expect(inner['min-height']).toBe('0')
    // no viewport units anywhere on the strip rules
    for (const sel of ['.crew', '.thread-wrap > .crew', '.crew-in', '.crew-list', '.crew-chip']) {
      for (const v of Object.values(merged(rulesFor(thread, sel)))) expect(v).not.toMatch(/\d(vh|vw)/)
    }
  })

  it('the hover card fits its strip and hangs outside every clipping box', () => {
    const pop = merged(rulesFor(thread, '.crew-pop'))
    expect(pop['position']).toBe('absolute')
    // never wider than the strip it hangs from (the floating chat window is 300px wide)
    expect(pop['width']).toMatch(/^min\(\s*\d+px\s*,\s*calc\(100%\s*-\s*\d+px\)\s*\)$/)
    expect(pop['width']).not.toMatch(/vw/)
    expect(pop['max-width']).toBeUndefined()
    // the chip must not be the positioned ancestor, or the scrolling .crew-in would clip the card
    expect(merged(rulesFor(thread, '.crew-chip'))['position']).toBeUndefined()
    expect(merged(rulesFor(thread, '.crew'))['position']).toBe('relative')
    // the list scrolls with .crew-in, not on its own against the viewport
    expect(merged(rulesFor(thread, '.crew-list'))['max-height']).toBeUndefined()
  })
})

describe('chat table stylesheet', () => {
  const sheets = {
    'thread.css': sheet('../renderer/styles/gm/thread.css').filter(r => r.selectors.some(s => s.includes('.chat-table'))),
    'globals.css': sheet('../renderer/styles/globals.css').filter(r => r.selectors.some(s => s.includes('.chat-table'))),
  }

  it.each(Object.keys(sheets))('%s: cells wrap between words only and set no blanket minimum width', name => {
    const rules = sheets[name as keyof typeof sheets]
    const cell = rules.filter(r => r.selectors.some(s => /\.chat-table :is\(th, td\)$/.test(s)))
    expect(cell.length).toBe(1)
    expect(cell[0].decls['overflow-wrap']).toBe('normal')
    expect(cell[0].decls['word-break']).toBe('normal')
    // no rule on a chat table may break inside words again, nor widen every column
    for (const r of rules) {
      for (const prop of ['overflow-wrap', 'word-wrap', 'word-break']) {
        if (r.decls[prop] !== undefined) expect(['normal']).toContain(r.decls[prop])
      }
      expect(r.decls['min-width']).toBeUndefined()
    }
  })

  it('the card scrolls sideways', () => {
    expect(merged(rulesFor(sheets['thread.css'], '.stage .chat-table'))['overflow-x']).toBe('auto')
  })
})
