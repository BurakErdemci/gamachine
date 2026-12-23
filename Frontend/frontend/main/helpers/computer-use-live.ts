import path from 'path'
import type { ChildProcess, SpawnOptions } from 'child_process'
import type { HttpClient } from './remote-control'
import { WIN_ENV_KEYS } from './computer-use'
import type { ComputerFrame } from './computer-frame'
import { HOVER_MS, PlateHover, type Point } from './computer-plate-hover'
import { framePlace, frontFirst, isInt, look, NOTHING_SEEN, platePlace, plateRect, sameRect, type PlateForm, type PlateOffset, type Screen, type Seen } from './computer-place'

/** One computer call the backend let through (Backend/app/computer_use/activity.py). */
export interface LiveAction {
  tool: string | null
  bundle_id: string | null
  app_name: string | null
  pid: number | null
  window_id: number | null
  at: number
  decision: string
  /** The agent asked for the real mouse or keyboard, or to bring the window to the front. */
  foreground: boolean
}

/** The agent behind the run (Backend/app/routes/conversation_routes.py); the page turns it into a face and a name. */
export interface LiveWho { provider: string | null; model: string | null; helper: string | null }

export interface LiveTarget {
  bundle_id: string | null
  app_name: string | null
  pid: number | null
  window_id: number | null
}

/** What every renderer window receives on the 'computer-use-live' event channel. */
export interface LivePayload {
  active: boolean
  running: boolean
  conversationId: number | null
  startedAt: number | null
  last: LiveAction | null
  target: LiveTarget | null
  /** A PNG data URL, or null on a state-only update (keep showing the previous frame). */
  frame: string | null
  /** The last Stop did not reach the backend; the run is still live and Stop can be retried. */
  haltError: boolean
  who: LiveWho | null
  /** The agent has the mouse or the keyboard now (or had it a moment ago). */
  front: boolean
  frontTool?: string | null
  plate: { form: PlateForm; preview: boolean }
  at: number
}

/** The slice of ComputerUseHost this module reads; the halt itself is the host's job. */
export interface LiveHost {
  running: boolean
  socketPath: string | null
  driverPath(): string
  invoke(req: unknown): Promise<unknown>
}

export interface LiveWindow {
  isDestroyed(): boolean
  webContents: { send(channel: string, ...args: unknown[]): void; on?(event: string, listener: () => void): unknown }
}

export interface IndicatorWindow extends LiveWindow {
  close(): void
  showInactive(): void
  moveTop?(): void
  hide?(): void
  getPosition(): number[]
  setBounds?(bounds: Rect): void
  setContentProtection?(enable: boolean): void
  setShape?(rects: Rect[]): void
  setIgnoreMouseEvents?(ignore: boolean): void
  setAlwaysOnTop(flag: boolean, level?: any): void
  setVisibleOnAllWorkspaces?(visible: boolean, options?: Record<string, boolean>): void
  on(event: string, listener: () => void): unknown
  once(event: string, listener: () => void): unknown
}

export interface Rect { x: number; y: number; width: number; height: number }

export interface ComputerLiveDeps {
  host: LiveHost
  http: HttpClient
  baseUrl: () => string
  appToken: string
  platform: string
  userData: string
  spawn: (command: string, args: string[], options: SpawnOptions) => ChildProcess
  /** Every open renderer window (the indicator included). */
  windows: () => LiveWindow[]
  newIndicator: (options: Record<string, unknown>) => IndicatorWindow
  loadIndicator: (win: IndicatorWindow) => Promise<unknown> | void
  preload: string
  screens: () => { primary: Screen; all: Screen[] }
  /** The driver's pixels to the units windows are placed in. */
  toDip?: (rect: Rect) => Rect
  /** The light frame (computer-frame.ts); without it only the plate shows. */
  frame?: ComputerFrame
  /** Whether a protected window is left out of a screen picture (computer-frame-window.ts). */
  hideFromCapture?: boolean
  /** Where the pointer is, in DIP: the plate takes the mouse only under a person's hand (computer-plate-hover.ts). */
  cursor?: () => Point
  /** This process, whose own windows never count as the user's full-screen window. */
  pid?: number
  shortcut: { register(accelerator: string, callback: () => void): boolean; unregister(accelerator: string): void }
  fs: { readFileSync(file: string, encoding: 'utf8'): string; writeFileSync(file: string, data: string, options?: unknown): void }
  /** Called on every halt (shortcut or panel) so the agent browser stops with the computer. */
  onHalt?: () => void
  /** Bring the main window forward on the right-panel computer tab. */
  focusMain: () => void
  /** Where the main window lies while it is the one in front, else null. */
  mainInFront?: () => Rect | null
  now?: () => number
  setTimeout?: typeof setTimeout
  clearTimeout?: typeof clearTimeout
  log?: (...args: unknown[]) => void
}

export const LIVE_CHANNEL = 'computer-use-live'
export const LIVE_OPEN_EVENT = 'computer-use-live-open'
export const HALT_SHORTCUT = 'CommandOrControl+Shift+Escape'
// On Windows Ctrl+Shift+Esc opens Task Manager.
export const haltShortcut = (platform: string) => platform === 'win32' ? 'Control+Alt+Escape' : HALT_SHORTCUT
// The start of a run is seen within this; a poll is one read of memory in the local backend.
export const POLL_MS = 500
// ~8 fps: a 480 px frame took a median 66 ms on the real driver (15 Oct 2026),
// so 125 ms leaves the driver idle half the time.
export const FRAME_MS = 125
export const INDICATOR_FRAME_MS = 500
export const IDLE_MS = 10_000
export const MAX_DIMENSION = 480
const REQUEST_MS = 3000
const WINDOW_LOOKUP_MS = 5000
/** The plate's window in each of its forms; the picture folds out below the full one. */
export const PLATE_SIZE: Record<PlateForm, { width: number; height: number }> = { full: { width: 664, height: 64 }, small: { width: 92, height: 44 } }
export const PREVIEW_HEIGHT = 320
export const PLATE_TOP = 10
/** The page fades within this before its window closes. */
export const PLATE_OUT_MS = 260
const PLATE_FILE = 'computer-live-plate.json'
const PLATE_RETRY_POLLS = 4

// A listing takes the driver about 250 ms (23 Dec 2026), so it is asked for once a second and sooner after an action.
export const LOOK_MS = 1000
const LOOK_SOON_MS = 200
/** The agent keeps the mouse for this long after an action with it: steps are mostly under 6 s apart. */
export const FRONT_MS = 6000
/** The frame and the plate stay put for at least this long, so two agents at work do not make them jump. */
export const STAY_MS = 2000

interface Pending { resolve: (value: any) => void; reject: (error: Error) => void; timer: ReturnType<typeof setTimeout> }

interface Proxy {
  child: ChildProcess
  socketPath: string
  nextId: number
  pending: Map<number, Pending>
  buffer: string
  ready: Promise<void>
  dead: boolean
}

const str = (value: unknown) => (typeof value === 'string' && value ? value : null)
const int = (value: unknown) => (isInt(value) ? value : null)

function parseAction(raw: any): LiveAction | null {
  if (!raw || typeof raw !== 'object') return null
  return {
    tool: str(raw.tool), bundle_id: str(raw.bundle_id), app_name: str(raw.app_name),
    pid: int(raw.pid), window_id: int(raw.window_id), at: isInt(raw.at) ? raw.at : 0,
    decision: str(raw.decision) ?? '', foreground: raw.foreground === true,
  }
}

/**
 * The computer tools that act on the screen. Only these start the live view (indicator, mirror,
 * Live tab): clipboard, listings, window state and zoom reads touch nothing the user can see, and an
 * unknown tool does not count. Matches the bare name and the `mcp__<server>__computer_x` form.
 */
export const SCREEN_TOOLS: ReadonlySet<string> = new Set([
  'computer_click', 'computer_double_click', 'computer_right_click', 'computer_type_text', 'computer_press_key',
  'computer_hotkey', 'computer_scroll', 'computer_drag', 'computer_set_value', 'computer_run_steps',
  'computer_launch_app', 'computer_invoke_menu', 'computer_bring_to_front',
])
/**
 * The registered computer tools that never start the live view. Listed on purpose: a test reads
 * Backend/app/computer_use/policy.py and fails when a tool there is in neither list, so a new tool
 * cannot be silently left out of the gate.
 */
export const READ_ONLY_TOOLS: ReadonlySet<string> = new Set([
  'computer_list_apps', 'computer_list_windows', 'computer_window_state', 'computer_zoom',
  'computer_clipboard_read', 'computer_clipboard_write', 'computer_confirm_risky_step',
])
export function touchesScreen(tool: string | null | undefined): boolean {
  if (typeof tool !== 'string') return false
  const cut = tool.lastIndexOf('__')
  return SCREEN_TOOLS.has(cut >= 0 ? tool.slice(cut + 2) : tool)
}

function parseWho(raw: any): LiveWho | null {
  if (!raw || typeof raw !== 'object') return null
  return { provider: str(raw.provider), model: str(raw.model), helper: str(raw.helper) }
}

function parseTarget(raw: any): LiveTarget | null {
  if (!raw || typeof raw !== 'object' || !isInt(raw.pid) || raw.pid <= 0) return null
  return { bundle_id: str(raw.bundle_id), app_name: str(raw.app_name), pid: raw.pid, window_id: int(raw.window_id) }
}

/** Rows of a list_windows answer, from structured content or a JSON text block. */
function windowRows(result: any): any[] | null {
  if (result?.isError) return null
  const sources: unknown[] = []
  if (result?.structuredContent !== undefined) sources.push(result.structuredContent)
  for (const block of Array.isArray(result?.content) ? result.content : []) {
    if (block?.type === 'text' && typeof block.text === 'string') {
      try { sources.push(JSON.parse(block.text)) } catch { /* plain text, not a listing */ }
    }
  }
  for (const source of sources) {
    const rows = Array.isArray(source) ? source : (source as any)?.windows
    if (Array.isArray(rows)) return rows
  }
  return null
}

/** The window to mirror: on screen first, then frontmost (highest z_index). */
export function pickWindow(result: unknown, pid: number): number | null {
  const rows = (windowRows(result) ?? [])
    .filter(row => row && isInt(row.window_id) && (row.pid === undefined || row.pid === pid))
  rows.sort((a, b) => (Number(b.is_on_screen !== false) - Number(a.is_on_screen !== false)) || frontFirst(a, b))
  return rows.length ? rows[0].window_id : null
}

function frameOf(result: any): string | null {
  if (!result || result.isError) return null
  for (const block of Array.isArray(result.content) ? result.content : []) {
    if (block?.type === 'image' && typeof block.data === 'string' && block.data) {
      const mime = typeof block.mimeType === 'string' && /^image\/[a-z]+$/.test(block.mimeType) ? block.mimeType : 'image/png'
      return `data:${mime};base64,${block.data}`
    }
  }
  return null
}

/**
 * Live presence while the agent drives the computer: polls the backend's
 * activity, mirrors the driven window through its own read-only driver proxy,
 * draws the light frame and the plate with Stop, and holds the halt shortcut.
 *
 * The proxy only ever calls `get_window_state` and `list_windows`; every
 * input tool stays behind the backend's approval gate.
 */
export class ComputerLive {
  private pollTimer: ReturnType<typeof setTimeout> | null = null
  private stopped = false
  private live = false
  private conversationId: number | null = null
  private startedAt: number | null = null
  private last: LiveAction | null = null
  private lastScreen: LiveAction | null = null
  private target: LiveTarget | null = null
  private lastActiveSeen = 0
  private readonly haltedAt = new Map<number, number>()
  private haltError = false
  private readonly haltInFlight = new Map<number, Promise<unknown>>()
  private panelVisible = false
  // A paired browser's Screen tab is on screen (op 'remote-panel-visible', renderer/lib/remote/desktopRunner.ts).
  // Apart from panelVisible so the desktop panel closing never stops the phone's frames, nor the other way round;
  // the desktop renderer clears it when the last remote subscription of the live channel ends.
  private remoteVisible = false
  // The live card in the chat is on screen (op 'card-visible', renderer/components/home/LiveWork.tsx).
  private cardVisible = false
  private indicator: IndicatorWindow | null = null
  /** The plate's page is fading; its window closes when this runs out. */
  private leaving: ReturnType<typeof setTimeout> | null = null
  private who: LiveWho | null = null
  private legacyFrontAt = -Infinity
  private input: { tool: string | null; start: number; end: number | null; expires: number } | null = null
  private indicatorRetryPolls = 0
  private lookMisses = 0
  private seen: Seen = NOTHING_SEEN
  private moving = false
  /** The windows were asked for once in this run: until then nobody knows which screen the work is on. */
  private looked = false
  private lookTimer: ReturnType<typeof setTimeout> | null = null
  private lookToken = 0
  private framedAt = -Infinity
  private platedAt = -Infinity
  private plateScreen: Screen | null = null
  private plateForm: PlateForm = 'full'
  private away = false
  private prefs: { dx: number; dy: number; preview: boolean; frame: boolean }
  private shortcutOn = false
  private proxy: Proxy | null = null
  private captureToken = 0
  private capturing = false
  private windowCache: { pid: number; windowId: number | null; at: number } | null = null
  private readonly now: () => number
  private readonly later: typeof setTimeout
  private readonly clear: typeof clearTimeout
  private readonly log: (...args: unknown[]) => void

  constructor(private readonly deps: ComputerLiveDeps) {
    this.now = deps.now ?? Date.now
    this.later = deps.setTimeout ?? setTimeout
    this.clear = deps.clearTimeout ?? clearTimeout
    this.log = deps.log ?? (() => {})
    this.prefs = this.readPrefs()
    // Stop is never under the light.
    if (deps.frame) deps.frame.onCover = () => { try { this.indicator?.moveTop?.() } catch { /* closing */ } }
  }

  /** True for the indicator window, so the caller can tell it from the main window. */
  isIndicator(win: unknown): boolean {
    return win != null && win === this.indicator
  }

  isLive(): boolean {
    return this.live && !this.stopped
  }

  /** The main window came to the front, left it, moved or was hidden: the plate may have to make room. */
  mainWindowChanged() {
    if (!this.stopped && this.live) this.arrange(true)
  }

  /** A screen was added, removed or rescaled: what was measured before no longer holds. */
  screensChanged() {
    this.stopLooking()
    this.deps.frame?.dispose()
    if (this.stopped || !this.live) return
    this.arrange(true)
    this.lookSoon()
  }

  /** The PC was locked or unlocked. Nothing is drawn for a locked screen. */
  screenLocked(locked: boolean) {
    this.away = locked
    if (locked) {
      this.stopLooking()
      this.deps.frame?.dispose()
      this.closeIndicator()
    } else if (!this.stopped && this.live) {
      this.arrange(true)
      this.lookSoon()
      this.updateCapture()
    }
  }

  beginPolling() {
    if (this.stopped || this.pollTimer) return
    this.pollTimer = this.later(() => { void this.poll() }, 0)
  }

  private async poll() {
    try { await this.tick() } catch (error) { this.log('[cua-live] poll failed', error instanceof Error ? error.message : String(error)) }
    if (!this.stopped) this.pollTimer = this.later(() => { void this.poll() }, POLL_MS)
  }

  /** One poll step; public so tests can drive it without the timer. */
  async tick() {
    if (this.stopped) return
    if (!this.deps.host.running) {
      this.goIdle()
      return
    }
    let data: any = null
    try {
      data = (await this.deps.http.request({
        method: 'get', url: `${this.deps.baseUrl()}/computer-use/activity`,
        headers: { 'X-Session-Token': this.deps.appToken }, timeout: REQUEST_MS,
      })).data
    } catch {
      // A missed poll is no news; the idle timer below still runs.
    }
    if (this.stopped) return
    if (this.indicatorRetryPolls > 0) this.indicatorRetryPolls--
    if (data) this.apply(data)
    // The backend explicitly ends finished turns; the timer covers missed polls or old backends.
    if (this.live && data && data.active !== true && data.ended === true) {
      this.goIdle()
      return
    }
    if (this.live && this.now() - this.lastActiveSeen > IDLE_MS) this.goIdle()
    else if (this.live) {
      this.arrange()
      this.emit(null)
    }
  }

  private apply(data: any) {
    const last = parseAction(data.last)
    const conversationId = isInt(data.conversation_id) && data.conversation_id > 0 ? data.conversation_id : null
    if (data.active !== true || conversationId === null || !last) return
    const startedAt = int(data.started_at)
    const newRun = conversationId !== this.conversationId
      || ('last_screen' in data && startedAt !== null && startedAt !== this.startedAt)
    const screen = 'last_screen' in data ? parseAction(data.last_screen)
      : touchesScreen(last.tool) ? last : newRun ? null : this.lastScreen
    // Old actions from a stopped run must not reopen it, even when followed by a read.
    const haltedAt = this.haltedAt.get(conversationId)
    if (haltedAt !== undefined) {
      if (!screen || screen.at <= haltedAt) return
      this.haltedAt.delete(conversationId)
    }
    if ((!this.live || newRun) && !screen) return
    this.lastActiveSeen = this.now()
    let identityChanged = newRun
    if (newRun) {
      this.conversationId = conversationId
      this.startedAt = startedAt ?? this.now()
      this.haltError = false
      this.legacyFrontAt = -Infinity
      this.input = null
      this.windowCache = null
      this.stopLooking()
      this.deps.frame?.set(null)
    }
    this.who = parseWho(data.who)
    const acted = !!screen && (newRun || screen.at !== this.lastScreen?.at || screen.tool !== this.lastScreen?.tool)
    this.last = last
    this.lastScreen = screen
    if ('foreground' in data) {
      this.legacyFrontAt = -Infinity
      const raw = data.foreground
      const input = raw && isInt(raw.start_at) && isInt(raw.expires_at)
        ? { tool: str(raw.tool), start: raw.start_at, end: int(raw.end_at), expires: raw.expires_at }
        : null
      if (input && (input.start !== this.input?.start || input.tool !== this.input?.tool)) this.disarmPlate()
      this.input = input
    } else {
      this.input = null
      if (acted && screen.foreground) this.legacyFrontAt = this.now()
    }
    // A step in the background moves no pointer: a hand that rests on Stop keeps it.
    if (acted && screen.foreground) this.disarmPlate()
    const target = parseTarget(data.target)
    if (target?.pid !== this.target?.pid || target?.window_id !== this.target?.window_id) {
      this.windowCache = null
      identityChanged = true
    }
    if (identityChanged) {
      this.captureToken++
      this.capturing = false
    }
    this.target = target
    if (!this.live) {
      this.live = true
      this.registerShortcut()
      this.arrange(true)
      this.lookAgain(0)
    } else if (newRun) {
      this.arrange(true)
      this.lookAgain(0)
    } else if (acted) {
      this.deps.frame?.beat()
      this.lookSoon()
    }
    this.updateCapture()
  }

  private goIdle() {
    const wasLive = this.live
    this.live = false
    this.conversationId = null
    this.startedAt = null
    this.last = null
    this.lastScreen = null
    this.target = null
    this.windowCache = null
    this.haltError = false
    this.who = null
    this.legacyFrontAt = -Infinity
    this.input = null
    this.indicatorRetryPolls = 0
    this.stopLooking()
    this.unregisterShortcut()
    this.deps.frame?.end()
    this.stopCapture()
    this.killProxy()
    if (wasLive) this.emit(null)
    this.leaveIndicator()
  }

  private payload(frame: string | null): LivePayload {
    const resolvedWindow = this.windowCache?.windowId
    const target = this.target?.window_id === null && resolvedWindow != null
      ? { ...this.target, window_id: resolvedWindow } : this.target
    return {
      active: this.live, running: this.deps.host.running, conversationId: this.conversationId,
      startedAt: this.startedAt, last: this.last, target, frame, haltError: this.haltError,
      who: this.who, front: this.inFront(), frontTool: this.input?.tool ?? this.lastScreen?.tool, plate: { form: this.plateForm, preview: this.prefs.preview }, at: this.now(),
    }
  }

  private emit(frame: string | null) {
    const payload = this.payload(frame)
    for (const win of this.deps.windows()) {
      if (win.isDestroyed()) continue
      try { win.webContents.send(LIVE_CHANNEL, payload) } catch { /* window closing */ }
    }
  }

  status() {
    const { frame: _frame, ...rest } = this.payload(null)
    return { ...rest, panelVisible: this.panelVisible, frameOn: this.prefs.frame }
  }

  async invoke(req: unknown): Promise<unknown> {
    if (!req || typeof req !== 'object' || Array.isArray(req)) return { error: 'Invalid computer-use-live request.' }
    const { op, visible, conversationId } = req as Record<string, unknown>
    switch (op) {
      case 'status':
        return this.status()
      case 'panel-visible':
        if (typeof visible !== 'boolean') break
        this.panelVisible = visible
        this.updateCapture()
        return { panelVisible: visible }
      case 'remote-panel-visible':
        if (typeof visible !== 'boolean') break
        this.remoteVisible = visible
        this.updateCapture()
        return { remoteVisible: visible }
      case 'card-visible':
        if (typeof visible !== 'boolean') break
        this.cardVisible = visible
        this.updateCapture()
        return { cardVisible: visible }
      case 'halt':
        // A card in the chat names its own chat: by now another chat's agent may have the computer.
        if (conversationId === undefined || conversationId === this.conversationId) return this.halt()
        if (!isInt(conversationId) || conversationId <= 0) break
        return this.haltOnce(conversationId)
      case 'halted':
        // The panel already called the host's halt itself; only forget the run here.
        if (!isInt(conversationId)) break
        this.deps.onHalt?.()
        this.suppressRun(conversationId)
        return { halted: true }
      case 'open-panel':
        this.deps.focusMain()
        return { opened: true }
      case 'frame-on':
        // Settings > Computer: only the light goes; the plate with Stop stays.
        if (typeof visible !== 'boolean') break
        if (!this.savePrefs({ frame: visible })) return { error: 'Computer frame setting could not be saved.' }
        if (this.live) this.arrange(true)
        return { frameOn: visible }
      case 'calm':
        // The plate's page knows the app's own setting for less motion; the system's is read by the frame.
        if (typeof visible !== 'boolean') break
        if (this.deps.frame) this.deps.frame.still = visible
        return { calm: visible }
      case 'plate-preview':
        if (typeof visible !== 'boolean') break
        if (!this.savePrefs({ preview: visible })) return { error: 'Computer preview setting could not be saved.' }
        if (this.live) { this.arrange(true); this.emit(null) }
        this.updateCapture()
        return { preview: visible }
      default: break
    }
    return { error: 'Unknown operation or malformed computer-use-live arguments.' }
  }

  /** Stop: the host's halt contract removes the computer tools for the rest of the turn. */
  halt(): Promise<unknown> {
    this.deps.onHalt?.()
    const conversationId = this.conversationId
    if (conversationId === null) return Promise.resolve({ error: 'Computer use is not active.' })
    return this.haltOnce(conversationId)
  }

  private haltOnce(conversationId: number): Promise<unknown> {
    // Presses for the same conversation while its halt is in flight share one answer.
    const existing = this.haltInFlight.get(conversationId)
    if (existing) return existing
    const run = this.runHalt(conversationId).finally(() => {
      if (this.haltInFlight.get(conversationId) === run) this.haltInFlight.delete(conversationId)
    })
    this.haltInFlight.set(conversationId, run)
    return run
  }

  private async runHalt(conversationId: number): Promise<unknown> {
    let result: unknown
    try {
      result = await this.deps.host.invoke({ op: 'halt', conversationId })
    } catch {
      result = { error: 'Computer-use halt failed.' }
    }
    // Only the halt contract's own reply counts; anything else did not stop the run.
    const failed = !result || typeof result !== 'object' || Array.isArray(result)
      || (result as Record<string, unknown>).error !== undefined || (result as Record<string, unknown>).halted !== true
    if (failed) {
      // Nothing was halted: keep the run visible and the shortcut armed so Stop can be retried.
      this.log('[cua-live] halt failed')
      if (this.live && this.conversationId === conversationId) {
        this.haltError = true
        this.emit(null)
      }
      const reply = result as Record<string, unknown> | null
      return reply && typeof reply === 'object' && !Array.isArray(reply) && reply.error !== undefined
        ? result : { error: 'Computer-use halt failed.' }
    }
    this.suppressRun(conversationId)
    return result
  }

  private suppressRun(conversationId: number) {
    const now = this.now()
    for (const [id, at] of this.haltedAt) {
      if (now - at > 2 * IDLE_MS) this.haltedAt.delete(id)
    }
    this.haltedAt.set(conversationId, now)
    if (this.conversationId === conversationId) this.goIdle()
  }

  // --- shortcut ---------------------------------------------------------

  private registerShortcut() {
    if (this.shortcutOn) return
    try {
      this.shortcutOn = this.deps.shortcut.register(haltShortcut(this.deps.platform), () => { void this.halt().catch(() => {}) })
      if (!this.shortcutOn) this.log('[cua-live] halt shortcut is taken by another app')
    } catch (error) {
      this.log('[cua-live] halt shortcut failed', error instanceof Error ? error.message : String(error))
    }
  }

  private unregisterShortcut() {
    if (!this.shortcutOn) return
    this.shortcutOn = false
    try { this.deps.shortcut.unregister(haltShortcut(this.deps.platform)) } catch { /* already gone at quit */ }
  }

  // --- frame and plate ---------------------------------------------------

  private inFront() {
    if (!this.live) return false
    const now = this.now()
    if (!this.input) return now - this.legacyFrontAt < FRONT_MS
    return this.input.end === null ? now < this.input.expires : now - this.input.end < FRONT_MS
  }

  /** Puts the frame and the plate where they belong now. `now`: without waiting for the shortest stay. */
  private arrange(now = false) {
    if (!this.live || this.away) return
    const { primary, all } = this.deps.screens()
    const front = this.inFront()
    const frame = this.deps.frame
    if (frame) {
      const place = this.prefs.frame && this.looked && !this.moving ? framePlace(this.seen, front, all, this.plateScreen ?? primary) : null
      const taking = front && frame.place?.kind !== 'screen'
      if (now || taking || !place || !frame.place || this.now() - this.framedAt >= STAY_MS) {
        if (place && (place.kind !== frame.place?.kind || place.above !== frame.place.above)) this.framedAt = this.now()
        frame.set(place)
      }
    }
    let own: Rect | null = null
    try { own = this.deps.mainInFront?.() ?? null } catch { /* a closing window is in front of nobody */ }
    const { screen, form } = platePlace(this.seen, all, this.plateScreen ?? primary, own, s => plateRect(s, this.offset(), PLATE_SIZE.full))
    const stays = this.plateScreen && all.some(s => s.id === this.plateScreen!.id)
    if (now || !stays || screen.id === this.plateScreen!.id || this.now() - this.platedAt >= STAY_MS) {
      if (screen.id !== this.plateScreen?.id) this.platedAt = this.now()
      this.plateScreen = screen
      this.plateForm = form
    }
    this.syncIndicator()
  }

  private offset(): PlateOffset { return { dx: this.prefs.dx, dy: this.prefs.dy } }

  private plateBounds(): Rect {
    const size = PLATE_SIZE[this.plateForm]
    return plateRect(this.plateScreen ?? this.deps.screens().primary, this.offset(),
      this.plateForm === 'full' && this.prefs.preview ? { ...size, height: size.height + PREVIEW_HEIGHT } : size)
  }

  private syncIndicator() {
    if (this.leaving) { this.clear(this.leaving); this.leaving = null }
    if (!this.indicatorOpen()) { this.openIndicator(); return }
    const bounds = this.plateBounds()
    if (sameRect(bounds, this.placed)) return
    const form = bounds.width !== this.placed?.width || bounds.height !== this.placed?.height
    this.placed = bounds
    try { this.indicator!.setBounds?.(bounds) } catch { /* closing */ }
    if (form) this.shapePlate(this.indicator!, bounds)
    if (form) this.emit(null)
  }

  /**
   * Windows makes no window lower than 64 px, whatever it is asked for (computer-frame.ts STRIP): what is over
   * is cut off, or clicks beside the small plate would end in an empty window.
   */
  private shapePlate(win: IndicatorWindow, { width, height }: Rect) {
    if (this.deps.platform !== 'win32') return
    try { win.setShape?.([{ x: 0, y: 0, width, height }]) } catch { /* closing */ }
  }

  private hover = new PlateHover()
  private hoverTimer: ReturnType<typeof setTimeout> | null = null
  private takesMouse = true

  private watchCursor(win: IndicatorWindow) {
    const { cursor } = this.deps
    if (!cursor || !win.setIgnoreMouseEvents) return
    this.hover = new PlateHover()
    this.takesMouse = true
    this.disarmPlate()
    const step = () => {
      this.hoverTimer = null
      if (this.indicator !== win || win.isDestroyed()) return
      const now = this.now()
      const drag = this.input?.end === null && now < this.input.expires && /(?:^|_)drag$/.test(this.input.tool ?? '')
      this.setPlateMouse(this.hover.update(cursor(), this.placed, this.inFront(), now, drag))
      this.hoverTimer = this.later(step, HOVER_MS)
    }
    if (this.hoverTimer) this.clear(this.hoverTimer)
    this.hoverTimer = this.later(step, HOVER_MS)
  }

  private disarmPlate() {
    this.hover.action()
    this.setPlateMouse(false)
  }

  private setPlateMouse(takes: boolean) {
    const win = this.indicator
    if (!win || win.isDestroyed() || !this.deps.cursor || takes === this.takesMouse) return
    win.setIgnoreMouseEvents?.(!takes)
    this.takesMouse = takes
  }

  private placed: Rect | null = null

  private prefsFile() { return path.join(this.deps.userData, PLATE_FILE) }

  private readPrefs() {
    const prefs = { dx: 0, dy: PLATE_TOP, preview: false, frame: true }
    try {
      const saved = JSON.parse(this.deps.fs.readFileSync(this.prefsFile(), 'utf8'))
      if (isInt(saved?.dx) && isInt(saved?.dy)) { prefs.dx = saved.dx; prefs.dy = saved.dy }
      if (typeof saved?.preview === 'boolean') prefs.preview = saved.preview
      if (typeof saved?.frame === 'boolean') prefs.frame = saved.frame
    } catch { /* first run or unreadable */ }
    return prefs
  }

  private savePrefs(change: Partial<ComputerLive['prefs']>) {
    const prefs = { ...this.prefs, ...change }
    try {
      this.deps.fs.writeFileSync(this.prefsFile(), JSON.stringify(prefs), { mode: 0o600 })
    } catch (error) {
      this.log('[cua-live] plate settings not saved', error instanceof Error ? error.message : String(error))
      return false
    }
    this.prefs = prefs
    return true
  }

  /** The user dragged the plate: it keeps that distance from the top centre, on whichever screen it stands. */
  private plateMoved(win: IndicatorWindow) {
    const [x, y] = win.getPosition()
    const at = this.placed
    if (!isInt(x) || !isInt(y) || !at || (x === at.x && y === at.y)) return
    const screens = this.deps.screens().all
    const middle = { x: x + at.width / 2, y: y + at.height / 2 }
    const screen = screens.find(s => middle.x >= s.bounds.x && middle.x < s.bounds.x + s.bounds.width
      && middle.y >= s.bounds.y && middle.y < s.bounds.y + s.bounds.height) ?? this.plateScreen
    if (!screen) return
    this.placed = { ...at, x, y }
    this.plateScreen = screen
    this.platedAt = this.now()
    const { workArea } = screen
    this.savePrefs({ dx: Math.round(middle.x - workArea.x - workArea.width / 2), dy: Math.max(0, y - workArea.y) })
  }

  // --- where the window is ------------------------------------------------

  private lookSoon() { this.lookAgain(LOOK_SOON_MS) }

  private lookAgain(ms: number) {
    if (!this.deps.frame || this.stopped || !this.live || this.away) return
    if (this.lookTimer) this.clear(this.lookTimer)
    const token = ++this.lookToken
    this.lookTimer = this.later(() => { void this.lookOnce(token) }, ms)
  }

  private stopLooking() {
    this.lookToken++
    if (this.lookTimer) this.clear(this.lookTimer)
    this.lookTimer = null
    this.seen = NOTHING_SEEN
    this.moving = false
    this.looked = false
    this.lookMisses = 0
    this.framedAt = -Infinity
    this.platedAt = -Infinity
    this.plateScreen = null
  }

  private async lookOnce(token: number) {
    if (token !== this.lookToken || this.away) return
    this.lookTimer = null
    let soon = false
    try {
      if (this.deps.host.running && this.deps.host.socketPath) {
        const proxy = await this.ensureProxy()
        if (token !== this.lookToken || this.away) return
        // Every open window, of which only the target's place and whether one fills a screen are kept.
        const listing = await this.call(proxy, 'list_windows', {})
        if (token !== this.lookToken) return
        const rows = windowRows(listing)
        if (!rows) throw new Error('Invalid window listing')
        this.lookMisses = 0
        const seen = look(rows, this.target?.pid ? { pid: this.target.pid, window_id: this.target.window_id } : null,
          this.deps.pid ?? process.pid, this.deps.screens().all, this.deps.toDip ?? (rect => rect))
        // While the user drags or sizes the window the frame steps aside, and comes back where it rests.
        soon = !!this.seen.rect && !!seen.rect && seen.windowId === this.seen.windowId && !sameRect(seen.rect, this.seen.rect)
        this.moving = soon
        this.seen = seen
        const first = !this.looked
        this.looked = true
        this.arrange(first)
        this.deps.frame?.raise()
      }
    } catch (error) {
      if (token !== this.lookToken) return
      this.log('[cua-live] windows not listed', error instanceof Error ? error.message : String(error))
      this.killProxy()
      if (++this.lookMisses === 2) {
        this.seen = NOTHING_SEEN
        this.moving = this.looked = false
        this.arrange(true)
      }
    }
    if (token === this.lookToken) this.lookAgain(soon ? LOOK_SOON_MS : LOOK_MS)
  }

  // --- indicator --------------------------------------------------------

  private openIndicator() {
    if (this.indicatorOpen() || this.indicatorRetryPolls > 0) return
    const bounds = this.plateBounds()
    let win: IndicatorWindow
    try {
      win = this.deps.newIndicator({
        ...bounds,
        frame: false, transparent: true, hasShadow: false, resizable: false, movable: true,
        minimizable: false, maximizable: false, fullscreenable: false, closable: true,
        alwaysOnTop: true, skipTaskbar: true, show: false, acceptFirstMouse: true,
        title: 'Gamachine',
        // Clicking Stop or dragging never pulls focus from the user's app: a non-activating panel on macOS,
        // on Windows a tool window that takes none (and so is not in Alt+Tab either).
        ...(this.deps.platform === 'darwin' ? { type: 'panel' } : this.deps.platform === 'win32' ? { type: 'toolbar', focusable: false } : {}),
        // A window shown without focus counts as hidden to Chromium, which then stops painting it
        // (measured live: the tag stayed grey until clicked).
        webPreferences: { preload: this.deps.preload, backgroundThrottling: false },
      })
    } catch (error) {
      this.indicatorRetryPolls = PLATE_RETRY_POLLS
      this.log('[cua-live] indicator failed', error instanceof Error ? error.message : String(error))
      return
    }
    this.indicator = win
    this.placed = bounds
    this.shapePlate(win, bounds)
    this.watchCursor(win)
    try {
      if (this.deps.hideFromCapture) win.setContentProtection?.(true)
      // Above the frame, which lies over everything else.
      win.setAlwaysOnTop(true, 'screen-saver')
      // skipTransformProcessType keeps the Dock icon; without it macOS hides it.
      win.setVisibleOnAllWorkspaces?.(true, { visibleOnFullScreen: true, skipTransformProcessType: true })
    } catch { /* platform without workspaces */ }
    win.once('ready-to-show', () => { if (!win.isDestroyed() && this.indicator === win) win.showInactive() })
    win.on('moved', () => this.plateMoved(win))
    // A page that died would leave an empty plate without a Stop: the next poll opens a new one.
    win.webContents.on?.('render-process-gone', () => { if (this.indicator === win) this.closeIndicator() })
    win.on('closed', () => {
      if (this.indicator === win) {
        this.indicator = null
        if (!this.stopped) this.updateCapture()
      }
    })
    const loadFailed = (error: unknown) => {
      if (this.indicator !== win) return
      this.indicatorRetryPolls = PLATE_RETRY_POLLS
      this.log('[cua-live] indicator page failed', String(error))
      this.closeIndicator()
    }
    try {
      void Promise.resolve(this.deps.loadIndicator(win)).catch(loadFailed)
    } catch (error) {
      loadFailed(error)
    }
    this.updateCapture()
  }

  /** The page has heard that the run is over and fades; then its window goes. */
  private leaveIndicator() {
    if (this.leaving || !this.indicatorOpen()) return
    this.leaving = this.later(() => { this.leaving = null; this.closeIndicator() }, PLATE_OUT_MS)
  }

  private closeIndicator() {
    if (this.leaving) this.clear(this.leaving)
    this.leaving = null
    if (this.hoverTimer) this.clear(this.hoverTimer)
    this.hoverTimer = null
    const win = this.indicator
    this.indicator = null
    if (win && !win.isDestroyed()) {
      // Closing waits for the page, up to a second when it is just opening (measured); the plate must not.
      try { win.hide?.(); win.close() } catch { /* already closing */ }
    }
    this.updateCapture()
  }

  private indicatorOpen() {
    return this.indicator !== null && !this.indicator.isDestroyed()
  }

  // --- frames -----------------------------------------------------------

  private wantsFrames() {
    return this.live && !this.away && this.deps.host.running && !!this.deps.host.socketPath && !!this.target?.pid
      // The Computer tab, a paired browser's Screen tab, the card in the chat or the plate's unfolded picture needs live frames.
      && (this.panelVisible || this.remoteVisible || this.cardVisible || (this.prefs.preview && this.plateForm === 'full' && this.indicatorOpen()))
  }

  private updateCapture() {
    if (this.wantsFrames()) {
      if (!this.capturing) {
        this.capturing = true
        const token = ++this.captureToken
        void this.captureLoop(token)
      }
    } else {
      this.stopCapture()
    }
  }

  private stopCapture() {
    this.captureToken++
    this.capturing = false
    // Looking for the window goes on through the same proxy.
    if (!this.live || !this.deps.frame) this.killProxy()
  }

  private sleep(ms: number) {
    return new Promise<void>(resolve => this.later(resolve, ms))
  }

  private async captureLoop(token: number) {
    while (token === this.captureToken && !this.stopped) {
      const started = this.now()
      try {
        const frame = await this.captureOnce(token)
        if (token !== this.captureToken) break
        if (frame) this.emit(frame)
      } catch (error) {
        if (token !== this.captureToken) break
        this.log('[cua-live] frame failed', error instanceof Error ? error.message : String(error))
        this.killProxy()
        await this.sleep(POLL_MS)
        continue
      }
      const interval = this.panelVisible ? FRAME_MS : INDICATOR_FRAME_MS
      await this.sleep(Math.max(0, interval - (this.now() - started)))
    }
  }

  private async captureOnce(token: number): Promise<string | null> {
    const target = this.target
    if (!target?.pid) return null
    const proxy = await this.ensureProxy()
    if (token !== this.captureToken || this.away) return null
    let windowId = target.window_id
    if (windowId === null) {
      const cached = this.windowCache
      if (cached && cached.pid === target.pid && this.now() - cached.at < WINDOW_LOOKUP_MS) {
        windowId = cached.windowId
      } else {
        const listing = await this.call(proxy, 'list_windows', { pid: target.pid })
        // A listing issued before a target/conversation change must not seed the new target's cache.
        if (token !== this.captureToken) return null
        windowId = pickWindow(listing, target.pid)
        this.windowCache = { pid: target.pid, windowId, at: this.now() }
      }
      if (windowId === null) return null
    }
    const result = await this.call(proxy, 'get_window_state', {
      // Otherwise a preview replaces the agent's action screenshot and pixel clicks fail with screenshot_context_missing.
      pid: target.pid, window_id: windowId, include_accessibility_tree: false, display_only: true, max_dimension: MAX_DIMENSION,
    })
    if (token !== this.captureToken) return null
    const frame = frameOf(result)
    // The window may have closed; look it up again next time.
    if (!frame) this.windowCache = null
    return frame
  }

  // --- driver proxy (MCP over stdio) -------------------------------------

  private proxyEnv(): NodeJS.ProcessEnv {
    // The same minimal environment ComputerUseHost gives the daemon: no app token, no UI secret.
    const home = path.join(this.deps.userData, 'cua', 'home')
    const env = {} as NodeJS.ProcessEnv
    const win = this.deps.platform === 'win32'
    for (const key of win ? WIN_ENV_KEYS : ['PATH', 'HOME', 'TMPDIR']) {
      if (process.env[key] !== undefined) env[key] = process.env[key]
    }
    Object.assign(env, {
      CUA_DRIVER_EMBEDDED: '1', DO_NOT_TRACK: '1', CUA_DRIVER_RS_TELEMETRY_ENABLED: '0',
      CUA_DRIVER_RS_UPDATE_CHECK: '0', CUA_DRIVER_DISABLE_RUN_SCRIPT: '1',
      CUA_DRIVER_RS_HOME: home, CUA_DRIVER_TELEMETRY_HOME: home,
    })
    if (!win) env.CUA_DRIVER_HOST_BUNDLE_ID = 'com.gamachine.app'
    return env
  }

  private async ensureProxy(): Promise<Proxy> {
    const socketPath = this.deps.host.socketPath
    if (!socketPath) throw new Error('driver socket is not ready')
    if (this.proxy && (this.proxy.dead || this.proxy.socketPath !== socketPath)) this.killProxy()
    if (!this.proxy) this.proxy = this.spawnProxy(socketPath)
    const proxy = this.proxy
    await proxy.ready
    return proxy
  }

  private spawnProxy(socketPath: string): Proxy {
    const child = this.deps.spawn(this.deps.host.driverPath(), ['mcp', '--embedded', '--socket', socketPath],
      { env: this.proxyEnv(), stdio: ['pipe', 'pipe', 'pipe'] })
    const proxy: Proxy = { child, socketPath, nextId: 1, pending: new Map(), buffer: '', ready: Promise.resolve(), dead: false }
    const fail = (why: string) => {
      if (proxy.dead) return
      proxy.dead = true
      for (const entry of proxy.pending.values()) { this.clear(entry.timer); entry.reject(new Error(why)) }
      proxy.pending.clear()
      if (this.proxy === proxy) this.proxy = null
    }
    child.once('exit', () => fail('driver proxy exited'))
    child.stdin?.on('error', () => fail('driver proxy input closed'))
    child.once('error', error => { this.log('[cua-live] proxy error', error.message); fail('driver proxy failed') })
    child.stderr?.on('data', chunk => this.log(`[cua-live] ${chunk.toString().trim().slice(0, 500)}`))
    child.stdout?.on('data', chunk => {
      proxy.buffer += chunk.toString()
      let newline: number
      while ((newline = proxy.buffer.indexOf('\n')) >= 0) {
        const line = proxy.buffer.slice(0, newline).trim()
        proxy.buffer = proxy.buffer.slice(newline + 1)
        if (!line) continue
        let message: any
        try { message = JSON.parse(line) } catch { continue }
        const entry = isInt(message?.id) ? proxy.pending.get(message.id) : undefined
        if (!entry) continue
        proxy.pending.delete(message.id)
        this.clear(entry.timer)
        if (message.error) entry.reject(new Error(String(message.error?.message ?? 'driver error')))
        else entry.resolve(message.result)
      }
    })
    proxy.ready = this.rpc(proxy, 'initialize', {
      protocolVersion: '2024-11-05', capabilities: {}, clientInfo: { name: 'gamachine-live', version: '1' },
    }).then(() => { this.write(proxy, { jsonrpc: '2.0', method: 'notifications/initialized' }) })
    // A failed handshake surfaces on the awaiting call; this keeps it from going unhandled.
    proxy.ready.catch(() => {})
    return proxy
  }

  private write(proxy: Proxy, message: unknown) {
    proxy.child.stdin?.write(JSON.stringify(message) + '\n')
  }

  private rpc(proxy: Proxy, method: string, params: unknown): Promise<any> {
    if (proxy.dead) return Promise.reject(new Error('driver proxy is gone'))
    const id = proxy.nextId++
    return new Promise((resolve, reject) => {
      const timer = this.later(() => {
        proxy.pending.delete(id)
        reject(new Error(`${method} timed out`))
      }, REQUEST_MS)
      proxy.pending.set(id, { resolve, reject, timer })
      try { this.write(proxy, { jsonrpc: '2.0', id, method, params }) } catch (error) {
        proxy.pending.delete(id)
        this.clear(timer)
        reject(error instanceof Error ? error : new Error(String(error)))
      }
    })
  }

  /** The only driver tools this module may call: both read-only. */
  private call(proxy: Proxy, name: 'get_window_state' | 'list_windows', args: Record<string, unknown>) {
    return this.rpc(proxy, 'tools/call', { name, arguments: args })
  }

  private killProxy(force = false) {
    const proxy = this.proxy
    this.proxy = null
    if (!proxy) return
    for (const entry of proxy.pending.values()) { this.clear(entry.timer); entry.reject(new Error('driver proxy stopped')) }
    proxy.pending.clear()
    proxy.dead = true
    try { proxy.child.kill(force ? 'SIGKILL' : 'SIGTERM') } catch { /* already exited */ }
  }

  shutdown(force = false) {
    this.stopped = true
    if (this.pollTimer) this.clear(this.pollTimer)
    this.pollTimer = null
    this.captureToken++
    this.capturing = false
    this.live = false
    this.stopLooking()
    this.unregisterShortcut()
    this.deps.frame?.dispose()
    this.killProxy(force)
    this.closeIndicator()
  }
}
