import type { NativeImage, Rectangle, WebContents, WebFrameMain } from 'electron'

/**
 * Pictures of a chat's agent tab for the live card in the chat (renderer/components/home/LiveWork.tsx).
 *
 * They go to the app's own window and nowhere else: the channel is not one a paired phone may listen to
 * (renderer/lib/remote/desktopRunner.ts), nothing is written to disk and nothing is logged. One chat is
 * watched at a time and one capture runs at a time; the renderer asks only while the card can be seen.
 * A capture never brings a view forward: a hidden tab stays hidden (`stayHidden`).
 */
export const BROWSER_CARD_CHANNEL = 'browser-card-frame'

/** Right after something happened, and at rest: the wait doubles while the page stands still. */
export const CARD_FAST_MS = 350
export const CARD_REST_MS = 2_000
const TIMEOUT_MS = 4_000
/** A capture that never settles stops holding up the other pages after this long; its own page is not captured again until it settles. */
const CEILING_MS = 15_000
const CARD_SIDE = 800
const PANE_SIDE = 1440
const MAX_TALL = 1600
const QUALITY = 74
const FRAME_CHECK_MS = 400

/** Where the agent acts on the page, as shares of the viewport, and the element's own name. */
export interface CardTarget { x: number; y: number; w: number; h: number; name: string; url?: string }

export interface CardFrame {
  conversationId: number
  url: string
  title: string
  /** null: nothing new to draw (the page is private, or the user holds the tab). */
  frame: string | null
  width: number
  height: number
  /** A sign-in, password or payment page: no picture is taken off it, and an earlier one is dropped. */
  private?: true
  /** The user has the tab: nothing is captured until the agent gets it back. */
  held?: true
}

/** The agent's page of one chat, or null when it has none it has worked in. */
export interface CardPage {
  wc: WebContents
  shown: boolean
  held: boolean
  generation: number
  /** The part of the view the page is drawn in, when it is drawn smaller than its layout (fitPage in browser-host.ts). */
  crop?: Rectangle
}

export interface BrowserCardDeps {
  page(conversationId: number): CardPage | null
  /** Runs one of the page library's read-only functions in the tab (BrowserHost.page). */
  ask(conversationId: number, fn: string, args: Record<string, unknown>): Promise<Record<string, unknown>>
  send(channel: string, payload: unknown): void
  /** The app window is on screen: not hidden, not minimised. */
  windowVisible(): boolean
  later: typeof setTimeout
  clear: typeof clearTimeout
}

const PRIVATE_SEGMENT = /^(?:log-?in|sign-?in|sign-?up|sign_in|register|password|passwords?-reset|reset-?password|forgot-?password|change-?password|o?auth2?|authorize|sso|saml2?|2fa|mfa|otp|verify-otp|checkout|payments?|billing)(?:\.\w{2,5})?$/i
const PRIVATE_HOST = /^(?:accounts?|log-?in|sign-?in|auth|sso|idp|pay|payments?|checkout)\./i

/** An address that is a sign-in, password or payment page by its own name. */
export function privateAddress(raw: string): boolean {
  let url: URL
  try { url = new URL(raw) } catch { return false }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return false
  return PRIVATE_HOST.test(url.hostname) || url.pathname.split('/').some(part => PRIVATE_SEGMENT.test(part))
}

const PRIVATE_FIELDS = ['input[type=password]', ...['username', 'one-time-code', 'current-password', 'new-password'].map(name => `[autocomplete~="${name}" i]`), '[autocomplete*="cc-" i]'].join(',')
/**
 * Asked inside a page and its frames; only `true` or `false` leaves them. A username field counts: many sign-ins
 * ask for the account name first and for the password on the next page. A revealed password is a text field that only
 * its `autocomplete` gives away. Fields inside open shadow roots are looked for too.
 */
export const FIELD_CHECK = `(function asks(root){return [...root.querySelectorAll('${PRIVATE_FIELDS}')].some(e=>e.getClientRects().length)||[...root.querySelectorAll('*')].some(e=>e.shadowRoot&&asks(e.shadowRoot))})(document)`

export class BrowserCard {
  private chat: number | null = null
  private side = CARD_SIDE
  private timer: ReturnType<typeof setTimeout> | null = null
  private wait = CARD_FAST_MS
  private busy = false
  private again = false
  /** When the last look began: page events make the next one sooner, never closer than CARD_FAST_MS. */
  private looked = 0
  /** What the renderer has: the same picture is not sent twice. */
  private sent = ''

  constructor(private readonly deps: BrowserCardDeps) {}

  /** The chat whose card is on screen, or null. `large`: the picture stands in the panel. */
  watch(conversationId: number | null, large = false): void {
    const side = large ? PANE_SIDE : CARD_SIDE
    if (conversationId === this.chat && side === this.side) return
    this.chat = conversationId
    this.side = side
    this.sent = ''
    this.stopTimer()
    if (conversationId !== null) this.poke(conversationId)
  }

  /** The agent did something in this chat, or its page changed: look again now, and often for a while. */
  poke(conversationId: number): void {
    if (conversationId !== this.chat) return
    this.wait = CARD_FAST_MS
    if (this.busy) { this.again = true; return }
    this.stopTimer()
    this.next(0)
  }

  private next(wait: number): void {
    const gap = Math.max(0, this.looked + CARD_FAST_MS - Date.now())
    this.timer = this.deps.later(() => { this.timer = null; void this.tick() }, Math.max(wait, gap))
  }

  /** The agent is about to act on an element: where it is on the page. Never waited for, never fails the step. */
  async aim(conversationId: number, args: Record<string, unknown>): Promise<void> {
    if (conversationId !== this.chat) return
    try {
      const url = this.deps.page(conversationId)?.wc.getURL() ?? ''
      const spot = await this.deps.ask(conversationId, 'spot', args)
      if (conversationId !== this.chat || typeof spot.w !== 'number') return
      this.deps.send(BROWSER_CARD_CHANNEL, { conversationId, target: { ...(spot as unknown as CardTarget), url } })
      // The page has moved to the element: the frame around it is drawn only on a picture taken after that.
      this.sent = ''
      this.poke(conversationId)
    } catch { /* the page is gone or slow: the step says so itself */ }
  }

  /** One picture for the end of the work, also when the panel showed the page all along. */
  async still(conversationId: number, large = false): Promise<CardFrame | null> {
    const taken = this.deps.windowVisible() ? await this.take(conversationId, large ? PANE_SIDE : CARD_SIDE) : null
    return taken === 'failed' ? null : taken
  }

  /** The renderer drops the pictures it kept: of one chat (deleted), of one site, or all of them. */
  forget(what: { conversationId: number } | { site: string } | 'all'): void {
    this.sent = ''
    this.deps.send(BROWSER_CARD_CHANNEL, { forget: what })
  }

  private stopTimer(): void {
    if (this.timer) this.deps.clear(this.timer)
    this.timer = null
  }

  private async tick(): Promise<void> {
    const chat = this.chat
    if (chat === null || this.busy) return
    this.busy = true
    this.again = false
    this.looked = Date.now()
    try {
      const taken = this.deps.windowVisible() ? await this.take(chat, this.side) : null
      if (chat === this.chat && taken && taken !== 'failed') {
        const key = taken.private ? `private ${taken.url}` : taken.held ? 'held' : taken.frame ?? ''
        if (key !== this.sent) {
          this.sent = key
          this.wait = CARD_FAST_MS
          this.deps.send(BROWSER_CARD_CHANNEL, taken)
        } else this.wait = Math.min(CARD_REST_MS, this.wait * 2)
      } else this.wait = Math.min(CARD_REST_MS, this.wait * 2)
    } finally {
      this.busy = false
    }
    if (this.chat === null || this.timer) return
    if (this.again) this.wait = CARD_FAST_MS
    this.next(this.again ? 0 : this.wait)
  }

  private inFlight: Promise<unknown> | null = null
  /** Pages whose capture never came back. */
  private readonly stuck = new WeakSet<WebContents>()

  private async take(conversationId: number, side: number): Promise<CardFrame | null | 'failed'> {
    const page = this.deps.page(conversationId)
    if (!page) return null
    const { wc } = page
    const at = () => ({ conversationId, url: wc.getURL(), title: wc.getTitle(), frame: null, width: 0, height: 0 })
    if (page.held) return { ...at(), held: true }
    if (/^(about:blank)?$/.test(wc.getURL())) return null
    // Recheck the page after every wait and start capture without yielding after the last privacy check.
    const same = () => {
      const now = this.deps.page(conversationId)
      return now && now.wc === wc && now.generation === page.generation && !now.held && !wc.isDestroyed() ? now : null
    }
    let ready: CardPage | null
    do {
      while (this.inFlight) await this.inFlight
      if (!same() || this.stuck.has(wc) || !this.deps.windowVisible()) return 'failed'
      const before = await this.isPrivate(conversationId, wc)
      ready = same()
      if (!ready || !this.deps.windowVisible()) return 'failed'
      if (before !== false) return before === 'unsure' ? 'failed' : { ...at(), private: true }
    } while (this.inFlight)
    if (this.stuck.has(wc)) return 'failed'
    const image = await this.capture(ready)
    // What was captured is judged by the page it was, or thrown away.
    if (!image || !same()) return 'failed'
    const after = await this.isPrivate(conversationId, wc)
    if (!same()) return 'failed'
    if (after !== false) return after === 'unsure' ? 'failed' : { ...at(), private: true }
    const { width, height } = image.getSize()
    const scale = Math.min(1, side / width, MAX_TALL / height)
    const small = scale < 1 ? image.resize({ width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)), quality: 'good' }) : image
    const size = small.getSize()
    return { ...at(), frame: `data:image/jpeg;base64,${small.toJPEG(QUALITY).toString('base64')}`, width: size.width, height: size.height }
  }

  private async capture({ wc, shown, crop }: CardPage): Promise<NativeImage | null> {
    let timer: ReturnType<typeof setTimeout> | undefined
    let ceiling: ReturnType<typeof setTimeout> | undefined
    try {
      const native = shown ? wc.capturePage(crop) : wc.capturePage(crop, { stayHidden: true })
      const done = native.catch(() => null).then(() => { this.stuck.delete(wc) })
      const settled = Promise.race([done, new Promise<void>(resolve => { ceiling = this.deps.later(() => { this.stuck.add(wc); resolve() }, CEILING_MS) })])
        .finally(() => { this.deps.clear(ceiling); if (this.inFlight === settled) this.inFlight = null })
      this.inFlight = settled
      const image = await Promise.race([native, new Promise<null>(resolve => { timer = this.deps.later(() => resolve(null), TIMEOUT_MS) })])
      return image && !image.isEmpty() ? image : null
    } catch {
      return null
    } finally {
      this.deps.clear(timer)
    }
  }

  /**
   * Ask the page and its embedded frames: a sign-in form often sits in one. 'unsure': the page did not
   * answer in time (it is loading), so nothing is shown of it and the picture before it stays.
   */
  private async isPrivate(conversationId: number, wc: WebContents): Promise<boolean | 'unsure'> {
    if (privateAddress(wc.getURL())) return true
    try {
      const { guarded } = await this.inTime(this.deps.ask(conversationId, 'guarded', {}))
      if (guarded !== false) return guarded === true || 'unsure'
    } catch { return 'unsure' }
    let frames: WebFrameMain[] = []
    try { frames = (wc.mainFrame?.framesInSubtree ?? []).filter(frame => frame !== wc.mainFrame) } catch { return 'unsure' }
    // A frame that does not answer may be the sign-in form still loading; one that is gone or empty shows nothing.
    const gone = (frame: WebFrameMain) => { try { return frame.detached || frame.url === '' || frame.url === 'about:blank' } catch { return true } }
    const answers = await Promise.all(frames.map(async frame => {
      try { return await this.inTime(frame.executeJavaScript(FIELD_CHECK)) }
      catch { return gone(frame) ? false : 'unsure' }
    }))
    return answers.some(answer => answer === true) || (answers.every(answer => answer === false) ? false : 'unsure')
  }

  private inTime<T>(work: Promise<T>): Promise<T> {
    let timer: ReturnType<typeof setTimeout> | undefined
    return Promise.race([work, new Promise<never>((_resolve, reject) => { timer = this.deps.later(() => reject(new Error('timeout')), FRAME_CHECK_MS) })])
      .finally(() => this.deps.clear(timer))
  }
}
