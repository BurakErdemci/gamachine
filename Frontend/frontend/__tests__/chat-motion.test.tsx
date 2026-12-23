/**
 * The living chat: motion plays once, for what is new, and a decided card becomes a line.
 * jsdom has no animation engine, so `calm()` turns everything off; a stand-in `animate` turns it on.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { ChatPanel } from '../renderer/components/home/ChatPanel'
import { resetCardsForTests } from '../renderer/components/home/CardSlot'
import { addDecision, decisionsOf, resetDecisionsForTests } from '../renderer/lib/decisions'
import { keepLiveFacts } from '../renderer/lib/liveFacts'
import { streamDraw } from '../renderer/lib/streamDraw'
import { Ink } from '../renderer/lib/ink'
import { calm } from '../renderer/lib/motion'
import type { Message } from '../renderer/components/home/types'

const animate = vi.fn(function (this: Element, frames: any, options: any) {
  const a: any = { id: '', onfinish: null, oncancel: null, el: this, frames, options, cancel: vi.fn() }
  return a
})
const row = (id: number, role: Message['role'], content: string, more: Partial<Message> = {}): Message =>
  ({ id, role, content, smells: [], timestamp: '2026-12-22 10:00:00', ...more })
const OLD = [row(1, 'user', 'eski soru'), row(2, 'assistant', 'eski cevap')]
const OTHER = [row(11, 'user', 'öbür sohbet'), row(12, 'assistant', 'öbür cevap')]

const panel = (over: Record<string, unknown> = {}) => (
  <ChatPanel {...({
    messages: OLD, activeConvId: 5, user: { id: 1, name: 'b', sessionToken: 't' }, loading: false, lang: 'tr',
    thinkingLevel: 'auto', workspacePath: '/ws', handleExportToUnity: vi.fn(),
    pendingGenFiles: null, setPendingGenFiles: vi.fn(), pendingFix: null, setPendingFix: vi.fn(),
    openedFilePath: null, setCode: vi.fn(), refreshFileTree: vi.fn(), openFile: vi.fn(), sendMessage: vi.fn(),
    messagesEndRef: React.createRef<HTMLDivElement>(), ipc: { invoke: vi.fn() }, showToast: vi.fn(),
    diffFile: null, setDiffFile: vi.fn(), pendingDelete: null, setPendingDelete: vi.fn(),
    pendingCommand: null, setPendingCommand: vi.fn(), onApproveCommand: vi.fn().mockResolvedValue(null),
    pendingQuestion: null, setPendingQuestion: vi.fn(), onAnswerQuestion: vi.fn().mockResolvedValue(null),
    deleteFile: vi.fn(), setIsTerminalOpen: vi.fn(), apiBase: '', mcpGate: null, mcpWorkspaceMismatch: false,
    mcpOpenWorkspacePath: null, onMcpResolved: vi.fn(), ...over,
  } as any)} />
)
const sent = () => Array.from(document.querySelectorAll('.is-sent')).map(e => e.querySelector('.msg-user-text')?.textContent?.trim())
const opening = () => document.querySelectorAll('.is-opening').length

beforeEach(() => {
  ;(Element.prototype as any).animate = animate
  ;(Element.prototype as any).getAnimations = () => []
  animate.mockClear()
  resetCardsForTests()
  resetDecisionsForTests()
})
afterEach(() => {
  cleanup()
  delete (Element.prototype as any).animate
  delete (Element.prototype as any).getAnimations
  streamDraw.everyMs = 0
})

describe('a new message moves once, an old one never', () => {
  const NEW = [...OLD, row(3, 'user', 'yeni istek'), row(4, 'assistant', '')]

  it('marks the sent bubble and the answer place under it, and nothing that was there', () => {
    const view = render(panel())
    expect(sent()).toEqual([])
    view.rerender(panel({ messages: NEW, loading: true }))
    expect(sent()).toEqual(['yeni istek'])
    expect(opening()).toBe(1)
  })

  it('does not mark it again when the class has played and the thread is drawn again', () => {
    const view = render(panel())
    view.rerender(panel({ messages: NEW, loading: true }))
    fireEvent.animationEnd(document.querySelector('.is-sent')!)
    fireEvent.animationEnd(document.querySelector('.is-opening')!)
    view.rerender(panel({ messages: [...NEW.slice(0, 3), { ...NEW[3], content: 'akıyor' }], loading: true }))
    view.rerender(panel({ messages: [...NEW.slice(0, 3), { ...NEW[3], content: 'akıyor ve bitti' }] }))
    expect(sent()).toEqual([])
    expect(opening()).toBe(0)
  })

  it('stays still when another chat is opened and when coming back', () => {
    const view = render(panel())
    view.rerender(panel({ messages: NEW }))
    view.rerender(panel({ messages: OTHER, activeConvId: 6 }))
    expect(sent()).toEqual([])
    view.rerender(panel({ messages: NEW }))
    expect(sent()).toEqual([])
    expect(opening()).toBe(0)
  })

  it.each([[NEW], [OLD]])('stays still when the list is read again from the server under new ids', list => {
    const view = render(panel({ messages: list }))
    // Only the live rows change their ids; the stored ones keep theirs.
    view.rerender(panel({ messages: list.map((m, i) => (i < list.length - 2 ? m : { ...m, id: m.id + 100 })) }))
    expect(sent()).toEqual([])
    expect(opening()).toBe(0)
  })

  it('uses the app motion setting even when the system allows animation', () => {
    const before = window.matchMedia
    const motion = document.documentElement.dataset.motion
    window.matchMedia = (() => ({ matches: false })) as any
    try {
      delete document.documentElement.dataset.motion
      expect(calm()).toBe(false)
      document.documentElement.dataset.motion = 'reduced'
      expect(calm()).toBe(true)
    } finally {
      window.matchMedia = before
      if (motion === undefined) delete document.documentElement.dataset.motion
      else document.documentElement.dataset.motion = motion
    }
  })

  it('moves nothing when the system asks for less motion', () => {
    const before = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q.includes('reduce') })) as any
    try {
      const view = render(panel())
      view.rerender(panel({ messages: NEW, loading: true }))
      expect(sent()).toEqual([])
      expect(animate).not.toHaveBeenCalled()
    } finally { window.matchMedia = before }
  })
})

describe('a decided card becomes one line', () => {
  const asking = (over = {}) => ({
    messages: [...OLD, row(4, 'assistant', 'Şimdi derliyorum.')], loading: true,
    pendingCommand: { command: 'dotnet test', gateId: 'g1', messageId: 4 }, ...over,
  })

  it('keeps what was approved in the answer, where the card stood', async () => {
    const view = render(panel(asking()))
    fireEvent.click(screen.getByText('Komutu Çalıştır'))
    await waitFor(() => expect(decisionsOf(4)).toHaveLength(1))
    view.rerender(panel(asking({ pendingCommand: null })))
    expect(screen.queryByTestId('command-approval')).toBeNull()
    expect(screen.getByTestId('decision-line').textContent).toBe('Onaylandıdotnet test')
    // What the agent says next comes under it, not above.
    view.rerender(panel({ messages: [...OLD, row(4, 'assistant', 'Şimdi derliyorum.\n\nTestler geçti.')] }))
    const flow = screen.getByTestId('decision-line').closest('.msg-flow')!
    expect(Array.from(flow.children).map(c => c.textContent)).toEqual(['Şimdi derliyorum.', 'Onaylandıdotnet test', 'Testler geçti.'])
  })

  it('says "rejected" for a delivered refusal and "undelivered" for a failed delivery', async () => {
    const view = render(panel(asking()))
    fireEvent.click(screen.getByText('İptal'))
    await waitFor(() => expect(decisionsOf(4)[0]?.verdict).toBe('rejected'))
    view.unmount()
    resetDecisionsForTests()
    const onApproveCommand = vi.fn().mockResolvedValue({ message: 'iletilemedi', type: 'warning' })
    render(panel(asking({ onApproveCommand })))
    fireEvent.click(screen.getByText('Komutu Çalıştır'))
    await act(async () => { await Promise.resolve() })
    expect(onApproveCommand).toHaveBeenCalled()
    expect(decisionsOf(4).map(d => d.verdict)).toEqual(['undelivered'])
  })

  it('keeps the answer to a question', async () => {
    const questions = [{ question: 'Zırha da vursun mu?', options: [{ label: 'Vursun' }, { label: 'Vurmasın' }] }]
    render(panel(asking({ pendingCommand: null, pendingQuestion: { questions, gateId: 'q1', messageId: 4 } })))
    fireEvent.click(screen.getByText('Vursun'))
    fireEvent.click(screen.getByTestId('question-send'))
    await waitFor(() => expect(screen.getByTestId('decision-line').textContent).toBe('CevaplandıVursun'))
  })

  describe('and its words never stand on the words of the card', () => {
    // jsdom has no layout: every box is 300 px tall and stands 200 px down.
    beforeEach(() => {
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(300)
      const box = { left: 40, top: 200, right: 240, bottom: 220, width: 200, height: 20 }
      for (const kind of [Element, Range]) (kind.prototype as any).getClientRects = () => [box]
    })
    afterEach(() => { vi.restoreAllMocks(); for (const kind of [Element, Range]) delete (kind.prototype as any).getClientRects })
    const played = () => animate.mock.results.map(r => r.value as { el: HTMLElement; frames: any[]; options: any })
    const ends = (a: { options: any }) => (a.options.delay ?? 0) + a.options.duration

    const answer = async (questions: any[], choose: () => void) => {
      const state = asking({ pendingCommand: null, pendingQuestion: { questions, gateId: 'q1', messageId: 4 } })
      // As in the app: the card leaves as soon as the answer is delivered, and its line comes in the same breath.
      const onAnswerQuestion = vi.fn(async () => { view.rerender(panel({ ...state, pendingQuestion: null })); return null })
      const view = render(panel({ ...state, onAnswerQuestion }))
      choose()
      animate.mockClear()
      fireEvent.click(screen.getByTestId('question-send'))
      await waitFor(() => expect(screen.getByTestId('decision-line')).toBeTruthy())
      const old = played().find(a => a.el.className === 'card-picture')!
      return { gone: ends(old), line: played().filter(a => a.el.closest('[data-testid=decision-line]')), closing: played().filter(a => a.frames[0].height) }
    }

    it.each([
      ['a picked option', 'Vursun', () => fireEvent.click(screen.getByText('Vursun'))],
      ['an answer in own words', 'Yarısına', () => fireEvent.change(screen.getByTestId('question-custom'), { target: { value: 'Yarısına' } })],
    ])('%s stays in sight and goes to its line', async (_, text, choose) => {
      const { gone, line, closing } = await answer([{ question: 'Zırha da vursun mu?', options: [{ label: 'Vursun' }, { label: 'Vurmasın' }] }], choose)
      const [chosen, tag] = [line.find(a => a.el.textContent === text)!, line.find(a => a.el.textContent === 'Cevaplandı')!]
      expect(chosen.frames[0]).toMatchObject({ opacity: '1', transform: expect.stringContaining('translate(') })
      // Nothing moves over the old words, nothing cuts them from below, nothing new comes up through them.
      for (const a of [chosen, tag, ...closing]) expect(a.options.delay).toBeGreaterThanOrEqual(gone)
    })

    it('several answers have no single place to come from: the line waits for the card to go', async () => {
      const questions = [1, 2].map(n => ({ question: `Soru ${n}`, options: [{ label: `Evet ${n}` }] }))
      const { gone, line } = await answer(questions, () => { fireEvent.click(screen.getByText('Evet 1')); fireEvent.click(screen.getByText('Evet 2')) })
      expect(line.length).toBeGreaterThanOrEqual(2)
      for (const a of line) { expect(a.options.delay).toBeGreaterThanOrEqual(gone); expect(a.frames[0].transform).toBeUndefined() }
    })
  })

  it('is still there after another chat, and a waiting card does not arrive twice', () => {
    const view = render(panel(asking()))
    const arrived = () => document.querySelectorAll('.approval.is-arriving').length
    expect(arrived()).toBe(1)
    view.rerender(panel({ messages: OTHER, activeConvId: 6 }))
    animate.mockClear()
    view.rerender(panel(asking()))
    expect(screen.getByTestId('command-approval')).toBeTruthy()
    expect(arrived()).toBe(0)
    expect(animate).not.toHaveBeenCalled()
  })
})

describe('an answer read again from the server keeps what this window saw', () => {
  const step = { tool: 'Read', id: 'a', args: {}, success: true, at: 5 }
  const live = row(1_700, 'assistant', 'Tamam.\n\n', { tool_calls: [step], took_ms: 9000 })
  it('takes over steps, time and decisions by the text, the later answer first', () => {
    addDecision(live.id, { key: 'g', verdict: 'approved', what: 'x', at: 5, steps: 0 })
    const out = keepLiveFacts([row(3, 'user', 'a'), live], [row(20, 'assistant', 'Tamam.'), row(21, 'user', 'a'), row(22, 'assistant', 'Tamam.')])
    expect(out[0].tool_calls).toBeUndefined()
    expect(out[2]).toMatchObject({ id: 22, content: 'Tamam.', tool_calls: [step], took_ms: 9000 })
    expect(decisionsOf(22).map(d => d.key)).toEqual(['g'])
  })
  it('never dresses another text with them', () => {
    const stored = [row(20, 'assistant', 'Tamam, ama şunu da yaptım.')]
    expect(keepLiveFacts([live], stored)[0]).toEqual(stored[0])
  })
})

describe('the words come at an even pace', () => {
  const live = (content: string, more: Partial<Message> = {}, loading = true) =>
    panel({ messages: [...OLD, row(4, 'assistant', content, more)], loading })
  const shown = () => Array.from(document.querySelectorAll('.msg-ai')).pop()!.querySelector('.msg-flow')?.textContent ?? ''
  const WORDS = 'Işığı çanın kendi malzemesine bağladım ve sönmesini oyuncunun geri çekilmesine denk getirdim. '.repeat(4).trim()

  beforeEach(() => { streamDraw.everyMs = 40; vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance', 'Date'] }) })
  afterEach(() => vi.useRealTimers())
  const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

  it('a lump arrives as whole words over several draws, never more often than the draw interval', () => {
    const view = render(live(''))
    view.rerender(live(WORDS))
    expect(shown()).toBe('')
    const seen: string[] = []
    for (let i = 0; i < 60; i++) { pass(20); if (shown() !== seen[seen.length - 1]) seen.push(shown()) }
    expect(seen.length).toBeGreaterThan(8)
    expect(seen.length).toBeLessThanOrEqual(31)
    for (const s of seen.filter(Boolean)) expect(WORDS.startsWith(s) && (s.length === WORDS.length || WORDS[s.length] === ' ')).toBe(true)
  })

  it('an answer opened in the middle of its turn is there at once', () => {
    render(live(WORDS))
    expect(shown()).toBe(WORDS)
  })

  it('a step that began after a sentence waits for the sentence and stands under it', () => {
    const view = render(live(''))
    const step = { tool: 'Read', id: 'a', args: { file_path: '/ws/Bell.cs' }, success: true, at: 18 }
    view.rerender(live('Çana bakıyorum. \n\n', { tool_calls: [step] }))
    expect(screen.queryByTestId('tool-row')).toBeNull()
    pass(1500)
    const flow = Array.from(document.querySelectorAll('.msg-flow')).pop()!
    expect(Array.from(flow.children).map(c => c.className.split(' ')[0])).toEqual(['msg-body', 'tool-row'])
  })

  it('the line of what happens now stays until the last word stands, also when the turn has ended', async () => {
    const view = render(live(''))
    view.rerender(live(WORDS))
    pass(100)
    view.rerender(live(WORDS, {}, false))
    expect(shown()).not.toBe(WORDS)
    expect(screen.getByTestId('now-line')).toBeTruthy()
    pass(1500)
    expect(shown()).toBe(WORDS)
    // Its words are gone with the work; the robot leaves the line for its place at the name.
    expect(screen.queryByTestId('now-line')?.textContent ?? '').toBe('')
    for (let i = 0; i < 4; i++) { await act(async () => {}); pass(700) }
    expect(screen.queryByTestId('now-line')).toBeNull()
    expect(document.querySelector('[data-lead-home] .rb-still')).toBeTruthy()
  })

  it('only new words are wet: not a finished sentence after a pause, nor a caption that came with a picture', () => {
    const ink = new Map<string, Range[]>()
    vi.stubGlobal('CSS', { highlights: { set: (n: string, h: any) => ink.set(n, h.ranges), delete: (n: string) => ink.delete(n) } })
    vi.stubGlobal('Highlight', class { ranges: Range[]; constructor(...r: Range[]) { this.ranges = r } })
    try {
      const wet = () => Array.from(ink.values()).flat().map(r => r.toString()).join('')
      const body = document.createElement('div')
      document.body.append(body)
      const pen = new Ink()
      body.innerHTML = '<p>Bitmiş cümle.</p>'
      pen.write(body, 13)
      expect(wet()).toBe('Bitmiş cümle.')
      pass(1000)
      expect(wet()).toBe('')
      body.innerHTML = '<p>Bitmiş cümle.</p><figure><figcaption>Resim</figcaption></figure><p>Yeni söz</p>'
      pen.write(body, 60)
      expect(wet()).toBe('Yeni söz')
      body.remove()
    } finally { vi.unstubAllGlobals() }
  })

  it('while a step runs it is said in the present, not listed as done', () => {
    const running = { tool: 'Read', id: 'a', args: { file_path: '/ws/Bell.cs' }, at: 0 }
    const view = render(live('', { tool_calls: [running] }))
    expect(screen.queryByTestId('tool-row')).toBeNull()
    expect(screen.getByTestId('now-line').textContent).toContain('Bell.cs okuyor')
    view.rerender(live('', { tool_calls: [{ ...running, success: true }] }))
    expect(screen.getByTestId('tool-summary').textContent).toBe('Bell.cs okudu')
  })
})

describe('how a piece of work ends', () => {
  const wrote = { tool: 'Write', id: 'w', args: { file_path: '/ws/BellGlow.cs' }, success: true, at: 0 }
  it('one line with the changed file and the time, only when the turn finished', () => {
    const view = render(panel({ messages: [...OLD, row(4, 'assistant', 'Hazır.', { tool_calls: [wrote], took_ms: 72_000 })] }))
    expect(screen.getByTestId('result-line').textContent).toBe('BittiBellGlow.cs değişti1 dk 12 sn')
    view.rerender(panel({ messages: [...OLD, row(4, 'assistant', 'Hazır.', { tool_calls: [wrote] })] }))
    expect(screen.queryByTestId('result-line')).toBeNull()
  })
  it('no line for an answer that changed nothing, or for a write that failed', () => {
    render(panel({ messages: [...OLD, row(4, 'assistant', 'Evet.', { took_ms: 5000 }), row(6, 'assistant', 'Olmadı.', { took_ms: 5000, tool_calls: [{ ...wrote, success: false }] })] }))
    expect(screen.queryByTestId('result-line')).toBeNull()
  })
})
