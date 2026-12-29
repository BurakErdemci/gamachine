/** The crew, full screen: one body for each, the pressed one in front, everything the helper list could do, and back. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { CrewScreen, inOrder, type CrewScreenProps } from '../renderer/components/crew/CrewScreen'
import { CrewPill } from '../renderer/components/crew/CrewPill'
import { fitName } from '../renderer/components/crew/PosterName'
import { LEAD, bodyAround } from '../renderer/components/crew/places'
import { HelperRoom } from '../renderer/components/home/HelperRoom'
import { HelperWatch } from '../renderer/components/home/HelperWatch'
import { liveWork } from '../renderer/lib/liveWork'
import { ADDED, resetCrewLogsForTests } from '../renderer/lib/crewLog'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import { cevir } from '../renderer/lib/i18n'

const helper = (n: number, over: Partial<Helper> = {}): Helper => ({
  agent_id: String(n), chat_id: 40 + n, name: `h${n}`, model_name: 'gpt-6-luna', provider_type: 'subscription', effort: 'high', status: 'running',
  progress: { phase: 'running_tool', step: { tool: 'Edit', target: 'Assets/Bell.cs' }, steps_done: 1, elapsed_s: 30, last_said: 'Çana bakıyorum.', last_steps: [{ tool: 'Read', target: 'Assets/Old.cs', ok: true }] }, pictures: [], ...over,
})
const http = { get: vi.fn(async (_url: string) => ({ data: [{ id: 1, role: 'user', content: `Çanı parlat. Yavaş sönsün.\n\n${ADDED.shared}\n\n${ADDED.contract}` }] })) }
const props = (over: Partial<CrewScreenProps> = {}): CrewScreenProps => ({
  API: 'http://x', chat: 7, helpers: [helper(1), helper(2, { model_name: 'claude-opus-5-6' })], fetchedAt: Date.now(), workspacePath: 'C:\\Game',
  lead: { cast: 'claude', name: 'Claude Code', model: 'Opus 5.6', phase: 'wait', text: 'Yardımcıları bekliyor', asked: 'Çanı düzelt.', steps: [], pictures: [], since: null },
  first: '1', opener: null, onStop: vi.fn(), onStopAll: vi.fn(), onClear: vi.fn(), onSend: vi.fn(), onTalk: vi.fn(), onClose: vi.fn(), http, ...over,
})
let app: HTMLElement
beforeEach(() => { app = document.createElement('div'); app.className = 'app'; app.innerHTML = '<main><button id="was">x</button></main><div class="gm-toasts"></div>'; document.body.append(app); http.get.mockClear(); resetCrewLogsForTests() })
afterEach(() => { cleanup(); app.remove(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
const place = (id: string) => document.querySelector<HTMLElement>(`.cs-place[data-id="${id}"]`)!
const bodies = () => [...document.querySelectorAll<HTMLElement>('[data-body]')].map(el => el.dataset.body).sort()

describe('who is there', () => {
  it('everybody has one body: the pressed one in front, the others in the row', () => {
    render(<CrewScreen {...props()} />)
    expect(bodies()).toEqual(['1', '2', 'lead'])
    expect(document.querySelector('.cs-big [data-body]')!.getAttribute('data-body')).toBe('1')
    fireEvent.click(place('2').querySelector('button')!)
    expect(bodies()).toEqual(['1', '2', 'lead'])
    expect(document.querySelector('.cs-big [data-body]')!.getAttribute('data-body')).toBe('2')
    expect(place('1').querySelector('[data-body]')).toBeTruthy()
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('h2')
  })
  it('who works stands before who has finished; one that was cleared away is not there', () => {
    const all = [helper(3, { status: 'done' }), helper(10), helper(2), helper(4, { dismissed: true }), helper(1, { status: 'error' })]
    expect(inOrder(all).map(h => h.agent_id)).toEqual(['2', '10', '1', '3'])
    // One that left the list for its age comes without its result: it is not shown as somebody who has none.
    expect(inOrder(all.map(h => (h.agent_id === '3' ? { ...h, older: true } : h))).map(h => h.agent_id)).toEqual(['2', '10', '1'])
  })
  it('one that is cleared away while it stands in front leaves its place to the main agent', () => {
    const view = render(<CrewScreen {...props()} />)
    view.rerender(<CrewScreen {...props({ helpers: [helper(1, { dismissed: true, status: 'done' }), helper(2)] })} />)
    expect(document.querySelector('.cs-big [data-body]')!.getAttribute('data-body')).toBe(LEAD)
  })
  it('the main agent alone shows its own finished steps, and says that nobody stands beside it', () => {
    const steps = [{ tool: 'Read', args: { file_path: 'C:/g/Room.cs' }, success: true }, { tool: 'Read', args: { file_path: 'C:/g/Now.cs' } }] as any
    const p = props({ helpers: [], first: LEAD })
    render(<CrewScreen {...p} lead={{ ...p.lead, steps }} />)
    expect(screen.getByTestId('crew-steps').textContent).toBe('Room.cs okudu')
    expect(screen.getByText(cevir('crewView.none'))).toBeTruthy()
  })
})

describe('its work', () => {
  it('the job in the main agent’s words, what it does now, what it said and did', async () => {
    render(<CrewScreen {...props()} />)
    expect(await screen.findByText('Çanı parlat.')).toBeTruthy()
    expect(screen.queryByText(/GAMACHINE SUB-AGENT/)).toBeNull()
    expect(screen.getByRole('heading', { level: 2 }).textContent).toBe('Bell.cs düzenliyor')
    expect(screen.getByText('“Çana bakıyorum.”')).toBeTruthy()
    expect(screen.getByTestId('crew-steps').textContent).toBe('Old.cs okudu')
    fireEvent.click(screen.getByText('Çanı parlat.'))
    expect(screen.getByText(/Yavaş sönsün/)).toBeTruthy()
    // What the app added is folded, not gone.
    expect(screen.getByTestId('brief-added').textContent).toContain('GAMACHINE SUB-AGENT')
  })
  it('stops it, all of them, and clears the finished', () => {
    const p = props({ helpers: [helper(1), helper(2), helper(3, { status: 'done', last_result: 'Bitti.' })] })
    render(<CrewScreen {...p} />)
    fireEvent.click(screen.getByTestId('crew-stop'))
    expect(p.onStop).toHaveBeenCalledWith('1')
    expect((screen.getByTestId('crew-stop') as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByText(cevir('crewView.stopAll')))
    fireEvent.click(screen.getByText(cevir('crewView.clear')))
    expect([p.onStopAll, p.onClear].map(f => (f as any).mock.calls.length)).toEqual([1, 1])
  })
  it('submits Stop all once for the same running helpers', () => {
    const onStopAll = vi.fn()
    const p = props({ onStopAll })
    const view = render(<CrewScreen {...p} />)
    const stopAll = () => screen.getByText(cevir('crewView.stopAll'))
    fireEvent.click(stopAll())
    fireEvent.click(stopAll())
    expect(onStopAll).toHaveBeenCalledTimes(1)
    view.rerender(<CrewScreen {...p} helpers={[helper(1), helper(3)]} />)
    fireEvent.click(stopAll())
    expect(onStopAll).toHaveBeenCalledTimes(2)
  })
  it('allows another Stop all after an error', async () => {
    const onStopAll = vi.fn().mockRejectedValueOnce(new Error('Offline')).mockResolvedValue(true)
    render(<CrewScreen {...props({ onStopAll })} />)
    const button = screen.getByRole('button', { name: cevir('crewView.stopAll') }) as HTMLButtonElement
    fireEvent.click(button)
    expect(button.disabled).toBe(true)
    await waitFor(() => expect(button.disabled).toBe(false))
    fireEvent.click(button)
    expect(onStopAll).toHaveBeenCalledTimes(2)
  })
  it('reveals stale crew state and shows the new activity on recovery', () => {
    const p = props()
    const view = render(<CrewScreen {...p} />)
    const stale = cevir('helper.st.stale')
    view.rerender(<CrewScreen {...p} stale helpers={p.helpers.map(h => ({ ...h, stale: true }))} />)
    expect(document.querySelector('.cs-sum')?.textContent).toBe(stale)
    expect(within(place('1')).getByText(stale)).toBeTruthy()
    view.rerender(<CrewScreen {...p} />)
    expect(document.querySelector('.cs-sum')?.textContent).not.toBe(stale)
  })
  it('one that is over shows what came of it, and a failed one why', () => {
    render(<CrewScreen {...props({ helpers: [helper(1, { status: 'done', progress: null, last_result: '**Çan** parlıyor.' }), helper(2, { status: 'error', progress: null, last_result: 'Kota doldu.' })] })} />)
    expect(screen.getByTestId('crew-result').querySelector('strong')?.textContent).toBe('Çan')
    expect(screen.queryByTestId('crew-stop')).toBeNull()
    fireEvent.click(place('2').querySelector('button')!)
    expect(screen.getByTestId('crew-result').textContent).toBe('Kota doldu.')
    expect(screen.getByRole('heading', { level: 2 }).textContent).toContain(cevir('crew.failed'))
  })
  it('its whole conversation is one press away, and leads back here only when it was opened from here', () => {
    const p = props()
    render(<CrewScreen {...p} />)
    fireEvent.click(screen.getByText(cevir('crewView.talk')))
    expect(p.onClose).toHaveBeenCalled()
    expect(p.onTalk).toHaveBeenCalledWith('1')
    cleanup()
    const calls = { onBack: vi.fn(), onCrew: vi.fn() }
    const room = (onCrew?: () => void) => <HelperRoom helper={helper(1)} parentId={7} parentTitle="Oda" parentWaits={false} onAskApproval={() => {}} onBack={calls.onBack} onCrew={onCrew} onWrite={() => {}} onStop={() => {}} />
    const view = render(room(calls.onCrew))
    fireEvent.click(screen.getByTestId('helper-room-crew'))
    fireEvent.keyDown(screen.getByTestId('helper-room'), { key: 'Escape' })
    expect([calls.onCrew.mock.calls.length, calls.onBack.mock.calls.length]).toEqual([2, 0])
    view.rerender(room())
    expect(screen.queryByTestId('helper-room-crew')).toBeNull()
    fireEvent.keyDown(screen.getByTestId('helper-room'), { key: 'Escape' })
    expect(calls.onBack).toHaveBeenCalledTimes(1)
  })
  it('writes directly to the helper and preserves a refused draft across views', async () => {
    const onSend = vi.fn(async () => false)
    const onSay = vi.fn(async () => { throw new Error('Helper is unavailable') })
    const view = render(<CrewScreen {...props({ onSend, onSay })} />)
    const field = screen.getByLabelText(cevir('crewView.write', { ad: 'h1' })) as HTMLTextAreaElement
    fireEvent.change(field, { target: { value: ' Daha yavaş. ' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onSay).toHaveBeenCalledWith('1', 'Daha yavaş.')
    expect(onSend).not.toHaveBeenCalled()
    await screen.findByRole('alert')
    expect(field.value).toBe(' Daha yavaş. ')
    fireEvent.click(place(LEAD).querySelector('button')!)
    const own = screen.getByLabelText(cevir('crewView.writeLead'))
    fireEvent.change(own, { target: { value: 'Dur.' } })
    fireEvent.submit(own.closest('form')!)
    expect(onSend).toHaveBeenLastCalledWith('Dur.')
    await act(async () => {})
    view.unmount()
    render(<HelperRoom helper={helper(1)} parentId={7} parentTitle="Main" parentWaits={false}
      onAskApproval={vi.fn()} onBack={vi.fn()} onWrite={vi.fn()} onStop={vi.fn()} onSay={onSay} />)
    const shared = screen.getByRole('textbox') as HTMLTextAreaElement
    expect(shared.value).toBe(' Daha yavaş. ')
    expect(screen.getByRole('alert').textContent).toBe('Helper is unavailable')
    fireEvent.change(shared, { target: { value: '' } })
  })
})

describe('what it sees', () => {
  const images = () => { vi.stubGlobal('ipc', { invoke: vi.fn(async () => ({ data: new Uint8Array([1]) })) }); vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:${Math.random()}`); vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {}) }
  const shot = { path: 'C:\\Game\\Library\\GamachineCaptures\\step_f1.png', kind: 'game' }
  it('the newest picture of the game stands large and opens larger', async () => {
    images()
    render(<CrewScreen {...props({ helpers: [helper(1, { pictures: [shot] })] })} />)
    fireEvent.click(await screen.findByRole('button', { name: cevir('crewView.picture', { ad: 'h1' }) }))
    expect(document.querySelector('.chat-img-lightbox')).toBeTruthy()
    // The keys belong to the picture while it is open.
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.querySelector('.chat-img-lightbox')).toBeNull()
    expect(screen.getByTestId('crew-screen')).toBeTruthy()
  })
  it('while it is at a page, the page; and that one’s pictures are asked for, not those of the covered cards', () => {
    const work = (id: string, source: number) => liveWork.begin({ id, surface: 'browser', source, helper: null, anchor: 'a' })
    work('b1', 41); work('b2', 42); liveWork.see('b2', true)
    act(() => { liveWork.page(41, 'https://docs.unity3d.com/x', 'Işık') ; liveWork.picture({ conversationId: 41, url: 'https://docs.unity3d.com/x', title: 'Işık', frame: 'data:image/jpeg;base64,AA', width: 10, height: 10 }) })
    const { unmount } = render(<CrewScreen {...props({ helpers: [helper(1, { pictures: [shot] }), helper(2)] })} />)
    expect(screen.getByTestId('crew-sight').querySelector('img')!.getAttribute('src')).toContain('data:image/')
    expect(screen.getByText('Işık')).toBeTruthy()
    expect([liveWork.isSeen('b1'), liveWork.isSeen('b2')]).toEqual([true, false])
    unmount()
    expect([liveWork.isSeen('b1'), liveWork.isSeen('b2')]).toEqual([false, true])
    liveWork.clear()
  })
  it('finished work without a kept picture promises none', () => {
    liveWork.begin({ id: 'b3', surface: 'computer', source: 41, helper: null, anchor: 'a' })
    act(() => liveWork.change('b3', { shown: true, going: false, frame: null, title: 'mspaint' }))
    render(<CrewScreen {...props({ helpers: [helper(1), helper(2)] })} />)
    expect(screen.queryByTestId('crew-sight')).toBeNull()
    act(() => liveWork.change('b3', { going: true }))
    expect(screen.getByTestId('crew-sight')).toBeTruthy()
    liveWork.clear()
  })
})

describe('somebody asks', () => {
  const asks = (over: Partial<CrewScreenProps> = {}) => props({ asking: new Set([42]), ...over })
  it('steps forward in the row; the card stands with the one it belongs to and nowhere else', () => {
    const card = { of: 42, node: <button>Çalıştır</button> }
    render(<CrewScreen {...asks({ card })} />)
    expect(within(place('2')).getByText(cevir('crewView.needsYou'))).toBeTruthy()
    expect(screen.queryByText('Çalıştır')).toBeNull()
    fireEvent.click(place('2').querySelector('button')!)
    expect(screen.getByTestId('crew-card').textContent).toBe('Çalıştır')
  })
  it('the card of whoever stands in front is asked for when another one is on hand', () => {
    const onBringCard = vi.fn()
    render(<CrewScreen {...asks({ first: '2', card: { of: 41, node: 'başka' }, onBringCard })} />)
    expect(onBringCard).toHaveBeenCalledWith(42)
    expect(screen.queryByTestId('crew-card')).toBeNull()
  })
  it('a card of the main agent that stands in its message is one press away', () => {
    const p = props({ first: LEAD, cardInChat: true })
    render(<CrewScreen {...p} lead={{ ...p.lead, phase: 'ask', text: 'Kararını bekliyor' }} />)
    fireEvent.click(screen.getByText(cevir('helper.showApproval')))
    expect(p.onClose).toHaveBeenCalled()
  })
})

describe('coming and going', () => {
  it('the rest of the window is out of reach while it stands, but not the messages', () => {
    const { unmount } = render(<CrewScreen {...props()} />)
    const main = app.querySelector('main')!
    expect([main.inert, app.querySelector<HTMLElement>('.gm-toasts')!.inert]).toEqual([true, undefined])
    unmount()
    expect(main.inert).toBe(false)
  })
  it('Escape closes it and the focus goes back to what was pressed', async () => {
    const opener = document.getElementById('was')!
    const p = props({ opener })
    const Page = () => { const [on, setOn] = React.useState(true); return on ? <CrewScreen {...p} onClose={() => setOn(false)} /> : null }
    render(<Page />)
    expect(document.activeElement).toBe(screen.getByRole('dialog'))
    const field = screen.getByRole('textbox')
    field.focus()
    fireEvent.change(field, { target: { value: 'Draft through Escape' } })
    fireEvent.keyDown(field, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    await waitFor(() => expect(document.activeElement).toBe(opener))
    render(<CrewScreen {...p} />)
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Draft through Escape')
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '' } })
  })
  it('Tab stays inside, and the arrows go along the crew but not out of a text', () => {
    render(<CrewScreen {...props()} />)
    const front = () => document.querySelector('.cs-big [data-body]')!.getAttribute('data-body')
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'ArrowRight' })
    expect(front()).toBe('2')
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' })
    expect(front()).toBe('2')
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' })
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' })
    expect(front()).toBe(LEAD)
    fireEvent.keyDown(document.querySelector('.cs-write textarea')!, { key: 'ArrowRight' })
    expect(front()).toBe(LEAD)
  })
  it('a face in the chat and the face of the whole body cover each other exactly', () => {
    const body = bodyAround(new DOMRect(100, 200, 376, 306))
    expect([body.left, body.top, body.width, body.height]).toEqual([-12, 116, 600, 640])
  })
  it('turned round in the middle: the homes in the chat are filled again', async () => {
    const thread = document.createElement('div'); thread.className = 'thread'; thread.innerHTML = '<div class="thread-col"></div>'; app.append(thread)
    render(<HelperWatch helpers={[helper(1)]} />, { container: thread.firstElementChild as HTMLElement })
    const home = thread.querySelector('.crew-cell .rb')!
    const { unmount } = render(<CrewScreen {...props()} />)
    expect(home.hasAttribute('data-away')).toBe(true)
    await act(async () => { unmount() })
    expect(home.hasAttribute('data-away')).toBe(false)
    expect(app.dataset.crew).toBeUndefined()
  })
})

it('half a sentence for one helper waits while another is looked at', () => {
  render(<CrewScreen {...props()} />)
  const field = () => document.querySelector<HTMLTextAreaElement>('.cs-write textarea')!
  fireEvent.change(field(), { target: { value: 'Işık altın' } })
  fireEvent.click(place('2').querySelector('button')!)
  expect(field().value).toBe('')
  fireEvent.click(place('1').querySelector('button')!)
  expect(field().value).toBe('Işık altın')
})

describe('the name on the poster', () => {
  const wide = (text: string) => text.length * 0.6
  it('takes the largest size that fits, on two lines where that is worth it', () => {
    expect(fitName('hamam', 400, 100, wide)).toEqual({ lines: ['hamam'], size: 100 })
    expect(fitName('Çakışma temizliği', 400, 100, wide).lines).toEqual(['Çakışma', 'temizliği'])
    expect(fitName('a b', 400, 100, wide).lines).toEqual(['a b'])
    expect(fitName('çokuzunbiryardımcıadıdırbukırkharflikad', 400, 100, wide).size).toBeCloseTo(17.1, 1)
  })
})

describe('the way to the robots', () => {
  const pill = (over: object) => { const calls = { onFind: vi.fn(), onOpen: vi.fn() }; const view = render(<CrewPill helpers={[helper(1)]} robots="away" {...calls} {...over} />); return { ...calls, view } }
  it('is there only when they cannot be seen, and leads to them', () => {
    expect(pill({ robots: 'seen' }).view.container.innerHTML).toBe('')
    cleanup()
    const away = pill({})
    fireEvent.click(screen.getByRole('button', { name: cevir('crewView.goTo', { text: cevir('helper.pill.working', { n: 1 }) }) }))
    expect([away.onFind.mock.calls.length, away.onOpen.mock.calls.length]).toEqual([1, 0])
    cleanup()
    const none = pill({ robots: 'none', helpers: [helper(1, { status: 'done' })] })
    fireEvent.click(screen.getByTestId('crew-pill'))
    expect([none.onFind.mock.calls.length, none.onOpen.mock.calls.length]).toEqual([0, 1])
  })
  it('is orange only when somebody waits for the user', () => {
    pill({ asking: new Set([41]) })
    expect(screen.getByTestId('crew-pill').dataset.attn).toBe('1')
  })
})

it('shows measured memory and resource waits for each crew member', () => {
  render(<CrewScreen {...props({ helpers: [
    helper(1, { context: { percent: 62, used: 6200, window: 10000 },
      progress: { phase: 'running_tool', idle_s: 160, wait: { for: 'play', holder: 'Ada', position: 2, held_s: 40 } } }),
    helper(2, { context: null, progress: { phase: 'lane_starting', wait: { for: 'memory', remaining_s: 300 } } }),
  ] })} />)
  expect(within(place('1')).getByTestId('helper-context').textContent).toBe('Hafıza%62')
  expect(within(place('1')).queryByTestId('helper-context')?.querySelector('[data-should-compact]')).toBeNull()
  expect(within(place('2')).queryByTestId('helper-context')).toBeNull()
  expect(screen.getByRole('heading', { level: 2 }).textContent).toBe('Unity sırası 2. · Ada kullanıyor · 40 sn')
  fireEvent.click(place('2').querySelector('button')!)
  expect(screen.getByRole('heading', { level: 2 }).textContent).toBe('Bellek boşalmasını bekliyor')
  expect(place('2').dataset.phase).toBe('wait')
})
