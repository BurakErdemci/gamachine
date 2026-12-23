// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BROWSER_CARD_CHANNEL, BrowserCard, FIELD_CHECK, privateAddress } from '../main/helpers/browser-card'
import { remoteEventAllowed } from '../renderer/lib/remote/desktopRunner'

const image = (jpeg: string, w = 1280, h = 800): any => ({
  isEmpty: () => false, getSize: () => ({ width: w, height: h }), toJPEG: () => Buffer.from(jpeg),
  resize: ({ width, height }: any) => image(jpeg, width, height),
})

function setup() {
  const sent: any[] = []
  const wc: any = {
    url: 'https://docs.example/a', getURL: () => wc.url, getTitle: () => 'Doc', isDestroyed: () => false,
    capturePage: vi.fn(async () => image('one')), mainFrame: null,
  }
  const state = { guarded: false as unknown, held: false, shown: false, visible: true, generation: 1, spot: { x: 0.1, y: 0.2, w: 0.3, h: 0.1, name: 'Go' } as any }
  const ask = vi.fn(async (_id: number, fn: string) => (fn === 'guarded' ? { guarded: state.guarded } : state.spot))
  const page = vi.fn((id: number) => (id === 7 ? { wc, shown: state.shown, held: state.held, generation: state.generation } : null))
  const card = new BrowserCard({
    page,
    ask,
    send: (channel, payload) => { sent.push([channel, payload]) },
    windowVisible: () => state.visible, later: setTimeout, clear: clearTimeout,
  })
  return { card, wc, state, sent, ask, page, frames: () => sent.map(([, p]) => p).filter(p => p.frame) }
}

describe('pictures for the live card', () => {
  beforeEach(() => { vi.useFakeTimers() })

  it('captures a hidden tab without bringing it forward, only while watched, and not the same picture twice', async () => {
    const f = setup()
    await vi.advanceTimersByTimeAsync(5000)
    expect(f.wc.capturePage).not.toHaveBeenCalled()
    f.card.watch(7)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(f.wc.capturePage.mock.calls.every((c: any[]) => c[1]?.stayHidden === true)).toBe(true)
    expect(f.frames()).toHaveLength(1)
    // A page that stands still is looked at ever less often: far fewer than the 28 of the fast pace.
    expect(f.wc.capturePage.mock.calls.length).toBeLessThan(10)
    f.card.watch(null)
    const n = f.wc.capturePage.mock.calls.length
    await vi.advanceTimersByTimeAsync(10_000)
    expect(f.wc.capturePage.mock.calls.length).toBe(n)
  })

  it('has one capture at a time, also when it hangs and the watched chat is asked again', async () => {
    const f = setup()
    f.wc.capturePage = vi.fn(() => new Promise(() => {}))
    f.card.watch(7)
    await vi.advanceTimersByTimeAsync(1000)
    f.card.poke(7); f.card.watch(null); f.card.watch(7, true); void f.card.still(7)
    await vi.advanceTimersByTimeAsync(8000)
    expect(f.wc.capturePage).toHaveBeenCalledTimes(1)
  })

  it('captures nothing while the window is hidden or the user holds the tab', async () => {
    const f = setup()
    f.state.visible = false
    f.card.watch(7)
    await vi.advanceTimersByTimeAsync(5000)
    f.state.visible = true
    f.state.held = true
    await vi.advanceTimersByTimeAsync(5000)
    expect(f.wc.capturePage).not.toHaveBeenCalled()
    expect(f.sent.map(([, p]) => p.held)).toEqual([true])
  })

  it('sends no picture of a password page, by its fields or its address, nor of one that navigated away meanwhile', async () => {
    const f = setup()
    f.state.guarded = true
    f.card.watch(7)
    await vi.advanceTimersByTimeAsync(1000)
    f.state.guarded = false
    f.wc.url = 'https://site.example/login'
    f.card.poke(7)
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.wc.capturePage).not.toHaveBeenCalled()
    expect(f.sent.every(([, p]) => p.private && p.frame === null)).toBe(true)
    f.wc.url = 'https://site.example/home'
    f.wc.capturePage = vi.fn(async () => { f.state.generation++; return image('was the login page') })
    f.card.poke(7)
    await vi.advanceTimersByTimeAsync(3000)
    expect(f.wc.capturePage).toHaveBeenCalled()
    expect(f.frames()).toHaveLength(0)
  })

  it('looks for a password field in the frames of the page too', async () => {
    const f = setup()
    const main = {}
    f.wc.mainFrame = Object.assign(main, { framesInSubtree: [main, { executeJavaScript: async () => true }] })
    expect((await f.card.still(7))?.private).toBe(true)
    expect(f.wc.capturePage).not.toHaveBeenCalled()
  })

  it('does not ask the page for a final picture while the window is hidden', async () => {
    const f = setup()
    f.state.visible = false
    expect(await f.card.still(7)).toBeNull()
    expect(f.page).not.toHaveBeenCalled()
    expect(f.ask).not.toHaveBeenCalled()
    expect(f.wc.capturePage).not.toHaveBeenCalled()
  })

  it('drops a picture if a frame becomes private during capture', async () => {
    const f = setup()
    const main = {}
    const frame = { executeJavaScript: vi.fn(async () => false) }
    f.wc.mainFrame = Object.assign(main, { framesInSubtree: [main, frame] })
    f.wc.capturePage.mockImplementation(async () => {
      frame.executeJavaScript.mockResolvedValue(true)
      return image('private')
    })
    expect(await f.card.still(7)).toMatchObject({ private: true, frame: null })
    expect(f.wc.capturePage).toHaveBeenCalledTimes(1)
  })

  it('says where the agent acts only for the watched chat, and forgets on request', async () => {
    const f = setup()
    await f.card.aim(7, {})
    expect(f.sent).toHaveLength(0)
    f.card.watch(7)
    await f.card.aim(7, {})
    f.card.forget({ conversationId: 7 })
    expect(f.sent.find(([, p]) => p.target)?.[1].target).toMatchObject({ name: 'Go', url: 'https://docs.example/a' })
    expect(f.sent[f.sent.length - 1]).toEqual([BROWSER_CARD_CHANNEL, { forget: { conversationId: 7 } }])
    f.card.watch(null)
  })

  it('takes no picture while a frame of the page does not answer, and none is lost to a frame that is gone', async () => {
    const f = setup()
    const main: any = {}
    const frame = { url: 'https://pay.example/', detached: false, executeJavaScript: () => new Promise(r => setTimeout(() => r(true), 1500)) }
    f.wc.mainFrame = Object.assign(main, { framesInSubtree: [main, frame] })
    f.card.watch(7)
    await vi.advanceTimersByTimeAsync(1000)
    expect(f.frames()).toHaveLength(0)
    expect(f.wc.capturePage).not.toHaveBeenCalled()
    frame.detached = true
    await vi.advanceTimersByTimeAsync(5000)
    expect(f.frames()).toHaveLength(1)
    f.card.watch(null)
  })

  it('starts no capture once the user has taken the tab, one at a time for every chat, and none with the window minimised', async () => {
    const f = setup()
    let running = 0, most = 0
    f.wc.capturePage = vi.fn(() => { most = Math.max(most, ++running); return new Promise(r => setTimeout(() => { running--; r(image('x')) }, 300)) })
    f.card.watch(7)
    await vi.advanceTimersByTimeAsync(10)
    const waiting = [f.card.still(7), f.card.still(7), f.card.still(7)]
    await vi.advanceTimersByTimeAsync(400)
    f.state.held = true
    await vi.advanceTimersByTimeAsync(2000)
    await Promise.all(waiting)
    expect(f.wc.capturePage).toHaveBeenCalledTimes(2)
    expect(most).toBe(1)
    f.state.held = false
    f.state.visible = false
    await f.card.still(7)
    expect(f.wc.capturePage).toHaveBeenCalledTimes(2)
    f.card.watch(null)
  })

  it('does not ask a page again while its last capture never came back, and does when it has', async () => {
    const f = setup()
    let back!: (value: unknown) => void
    f.wc.capturePage = vi.fn(() => new Promise(r => { back = r }))
    const first = f.card.still(7)
    await vi.advanceTimersByTimeAsync(16_000)
    await first
    const second = f.card.still(7)
    await vi.advanceTimersByTimeAsync(16_000)
    await second
    expect(f.wc.capturePage).toHaveBeenCalledTimes(1)
    back(image('late'))
    await vi.advanceTimersByTimeAsync(10)
    f.wc.capturePage = vi.fn(async () => image('new'))
    expect((await f.card.still(7))?.frame).toBeTruthy()
  })

  it('keeps its pace when the page reports something all the time', async () => {
    const f = setup()
    f.wc.capturePage = vi.fn(() => new Promise(r => setTimeout(() => r(image('x')), 50)))
    f.card.watch(7)
    for (let t = 0; t < 3000; t += 40) { f.card.poke(7); await vi.advanceTimersByTimeAsync(40) }
    f.card.watch(null)
    expect(f.wc.capturePage.mock.calls.length).toBeLessThanOrEqual(10)
  })

  it('is no channel a paired phone may listen to', () => {
    expect(remoteEventAllowed(BROWSER_CARD_CHANNEL)).toBe(false)
  })

  it('knows sign-in and payment addresses and leaves documentation alone', () => {
    for (const url of ['https://accounts.google.com/x', 'https://a.com/login', 'https://a.com/users/sign_in', 'https://a.com/checkout/1', 'https://a.com/login.php']) expect(privateAddress(url), url).toBe(true)
    for (const url of ['https://docs.unity3d.com/Manual/Authentication.html', 'https://a.com/blog/how-to-login-safely', 'about:blank']) expect(privateAddress(url), url).toBe(false)
  })
})

describe('FIELD_CHECK', () => {
  const asks = (html: string) => {
    document.body.innerHTML = html
    for (const input of document.querySelectorAll('input')) input.getClientRects = () => (input.dataset.hidden ? [] : [{}]) as unknown as DOMRectList
    return (0, eval)(FIELD_CHECK) as boolean
  }

  it('knows a sign-in by its fields, also one that asks for the name first', () => {
    expect(asks('<input type="password">')).toBe(true)
    expect(asks('<input type="email" autocomplete="username webauthn">')).toBe(true)
    expect(asks('<input autocomplete="one-time-code">')).toBe(true)
    expect(asks('<input type="email" name="newsletter">')).toBe(false)
    expect(asks('<input type="password" data-hidden="1">')).toBe(false)
  })

  it('knows a card number of any section, a password that is being shown, and fields inside a component', () => {
    expect(asks('<input autocomplete="billing cc-number">')).toBe(true)
    expect(asks('<input type="text" autocomplete="current-password">')).toBe(true)
    expect(asks('<div id="host"></div>')).toBe(false)
    const input = document.createElement('input')
    input.type = 'password'
    input.getClientRects = () => [{}] as unknown as DOMRectList
    document.getElementById('host')!.attachShadow({ mode: 'open' }).appendChild(input)
    expect((0, eval)(FIELD_CHECK)).toBe(true)
  })
})
