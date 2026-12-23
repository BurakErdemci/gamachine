import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { translations } from '../renderer/lib/i18n'
import { ComputerLivePanel, actionKey, formatElapsed } from '../renderer/components/home/ComputerLivePanel'
import { ComputerLiveIndicator, doingKey } from '../renderer/components/home/ComputerLiveIndicator'
import ComputerLivePage from '../renderer/pages/computer-live'
import { Workspace } from '../renderer/components/home/Workspace'

const tr = translations.tr
const FRAME = 'data:image/png;base64,iVBORw0KGgo='

let listeners: Map<string, (payload: unknown) => void>
let invoke: ReturnType<typeof vi.fn>
let status: Record<string, unknown>
let started: number

function active(over: Record<string, unknown> = {}) {
  return {
    active: true, running: true, conversationId: 7, startedAt: started,
    last: { tool: 'computer_type_text', bundle_id: 'com.apple.TextEdit', app_name: 'TextEdit', pid: 4242, window_id: 55, at: Date.now(), decision: 'allow' },
    target: { bundle_id: 'com.apple.TextEdit', app_name: 'TextEdit', pid: 4242, window_id: 55 },
    frame: null, at: Date.now(), ...over,
  }
}

function push(payload: unknown) {
  act(() => { listeners.get('computer-use-live')?.(payload) })
}

beforeEach(() => {
  started = Date.now() - 83_500
  listeners = new Map()
  status = { active: false, running: true, conversationId: null, startedAt: null, last: null, target: null, panelVisible: false }
  invoke = vi.fn(async (channel: string, req: any) => {
    if (channel === 'computer-use-live' && req?.op === 'status') return status
    if (channel === 'computer-use-live' && req?.op === 'halt') return { halted: true }
    return { ok: true }
  })
  vi.stubGlobal('ipc', {
    invoke,
    on: vi.fn((channel: string, cb: (payload: unknown) => void) => { listeners.set(channel, cb); return () => listeners.delete(channel) }),
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  document.documentElement.classList.remove('cul-window')
})

describe('ComputerLivePanel', () => {
  it('shows the off state when the driver is not running, and reports its visibility to main', async () => {
    status = { ...status, running: false }
    const { unmount, container } = render(<ComputerLivePanel visible />)
    expect(await screen.findByText(tr['cu.live.off'])).toBeTruthy()
    expect(screen.getByText(tr['cu.live.offHint'])).toBeTruthy()
    expect(container.querySelector('.cul-panel')!.getAttribute('data-state')).toBe('off')
    expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'panel-visible', visible: true })
    expect(screen.queryByRole('button', { name: new RegExp(tr['cu.live.stop']) })).toBeNull()
    unmount()
    expect(invoke).toHaveBeenLastCalledWith('computer-use-live', { op: 'panel-visible', visible: false })
  })

  it('shows the idle state while the driver runs but nothing is being driven', async () => {
    const { container } = render(<ComputerLivePanel visible={false} />)
    expect(await screen.findByText(tr['cu.live.idle'])).toBeTruthy()
    expect(container.querySelector('.cul-panel')!.getAttribute('data-state')).toBe('idle')
    expect(container.querySelector('img')).toBeNull()
    expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'panel-visible', visible: false })
  })

  it('tells main when it becomes visible', async () => {
    const { rerender } = render(<ComputerLivePanel visible={false} />)
    rerender(<ComputerLivePanel visible />)
    await waitFor(() => expect(invoke).toHaveBeenLastCalledWith('computer-use-live', { op: 'panel-visible', visible: true }))
  })

  it('draws the live frame, the app, the elapsed time and the last step; keeps the frame on state-only updates', async () => {
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active())
    expect(screen.getByText(tr['cu.live.waiting'])).toBeTruthy()
    push(active({ frame: FRAME }))
    const img = await screen.findByRole('img', { name: 'TextEdit penceresinin canlı görüntüsü' })
    expect(img.getAttribute('src')).toBe(FRAME)
    expect(screen.getByText('TextEdit')).toBeTruthy()
    expect(screen.getByText('01:23')).toBeTruthy()
    expect(screen.getByText(tr['cu.live.act.type'])).toBeTruthy()
    push(active({ frame: null }))
    expect(screen.getByRole('img', { name: /TextEdit/ }).getAttribute('src')).toBe(FRAME)
    push({ ...active(), active: false, frame: null })
    expect(screen.queryByRole('img', { name: /TextEdit/ })).toBeNull()
    expect(screen.getByText(tr['cu.live.idle'])).toBeTruthy()
  })

  it('ignores a frame that is not an image data URL', async () => {
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active({ frame: 'https://example.invalid/x.png' }))
    expect(screen.queryByRole('img', { name: /TextEdit/ })).toBeNull()
  })

  it('zooms only when zoomable: double tap toggles, two fingers pinch, the desktop panel stays as it was', async () => {
    const { container, rerender } = render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active({ frame: FRAME }))
    const img = await screen.findByRole('img', { name: /TextEdit/ })
    const screenEl = container.querySelector('.cul-screen')!
    // Desktop: no zoom wiring at all.
    expect(screenEl.hasAttribute('data-zoomable')).toBe(false)
    expect(img.getAttribute('style')).toBeNull()

    const onFrame = vi.fn()
    rerender(<ComputerLivePanel visible zoomable onFrame={onFrame} />)
    expect(screenEl.hasAttribute('data-zoomable')).toBe(true)
    expect((screenEl as HTMLElement).style.touchAction).toBe('none')
    const tap = (id: number) => {
      fireEvent.pointerDown(screenEl, { pointerId: id, clientX: 50, clientY: 50 })
      fireEvent.pointerUp(screenEl, { pointerId: id, clientX: 50, clientY: 50 })
    }
    tap(1); tap(2)
    expect(img.style.transform).toContain('scale(2.5)')
    expect(screenEl.hasAttribute('data-zoomed')).toBe(true)
    tap(3); tap(4)
    expect(img.style.transform).toContain('scale(1)')

    // Pinch: fingers 100 px apart move to 300 px apart -> 3x.
    fireEvent.pointerDown(screenEl, { pointerId: 5, clientX: 100, clientY: 100 })
    fireEvent.pointerDown(screenEl, { pointerId: 6, clientX: 200, clientY: 100 })
    fireEvent.pointerMove(screenEl, { pointerId: 6, clientX: 400, clientY: 100 })
    expect(img.style.transform).toContain('scale(3)')
    fireEvent.pointerUp(screenEl, { pointerId: 6, clientX: 400, clientY: 100 })
    fireEvent.pointerUp(screenEl, { pointerId: 5, clientX: 100, clientY: 100 })

    push(active({ frame: `${FRAME}AA` }))
    await waitFor(() => expect(onFrame).toHaveBeenCalled())
    // Zooming is a picture transform only: nothing new went to the desktop.
    expect(invoke.mock.calls.every(([channel, req]) => channel !== 'computer-use-live' || ['status', 'panel-visible'].includes(req?.op))).toBe(true)
  })

  const identityChanges = [
    { name: 'conversation', over: { conversationId: 8 } },
    ...[
      { name: 'process', target: { pid: 4343 } },
      { name: 'window', target: { window_id: 66 } },
      { name: 'app name', target: { app_name: 'Preview' } },
      { name: 'app bundle', target: { bundle_id: 'com.apple.Preview' } },
    ].map(({ name, target }) => ({ name, over: { target: { ...active().target, ...target } } })),
  ]

  it.each(identityChanges)('clears the displayed frame on an active $name switch', async ({ over }) => {
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active({ frame: FRAME }))
    expect(await screen.findByRole('img')).toHaveProperty('src', FRAME)

    push(active(over))
    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.getByText(tr['cu.live.waiting'])).toBeTruthy()
  })

  it.each(identityChanges)('discards a pending frame decode on an active $name switch', async ({ over }) => {
    let finishDecode!: () => void
    vi.stubGlobal('Image', class {
      src = ''
      decode() { return new Promise<void>(resolve => { finishDecode = resolve }) }
    })
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active({ frame: FRAME }))
    push(active(over))

    await act(async () => { finishDecode() })
    expect(screen.queryByRole('img')).toBeNull()
    expect(screen.getByText(tr['cu.live.waiting'])).toBeTruthy()
  })

  it('keeps the current frame while decoding the next frame for the same live identity', async () => {
    const decodes: (() => void)[] = []
    vi.stubGlobal('Image', class {
      src = ''
      decode() { return new Promise<void>(resolve => { decodes.push(resolve) }) }
    })
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active({ frame: FRAME }))
    await act(async () => { decodes[0]() })
    expect(screen.getByRole('img')).toHaveProperty('src', FRAME)

    const nextFrame = 'data:image/png;base64,bmV4dA=='
    push(active({ frame: nextFrame }))
    push(active())
    expect(screen.getByRole('img')).toHaveProperty('src', FRAME)
    await act(async () => { decodes[1]() })
    expect(screen.getByRole('img')).toHaveProperty('src', nextFrame)
  })

  it('Stop goes through main\'s halt coordinator, never the host directly', async () => {
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active())
    fireEvent.click(screen.getByRole('button', { name: new RegExp(tr['cu.live.stop']) }))
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'halt' }))
    expect(invoke.mock.calls.some(([channel]) => channel === 'computer-use')).toBe(false)
    expect(screen.getByRole('button', { name: new RegExp(tr['cu.live.stopping']) })).toHaveProperty('disabled', true)
  })

  it('a refused halt re-enables Stop and says so', async () => {
    invoke.mockImplementation(async (channel: string, req: any) => {
      if (channel === 'computer-use-live' && req?.op === 'halt') return { error: 'nope' }
      if (req?.op === 'status') return status
      return { ok: true }
    })
    render(<ComputerLivePanel visible />)
    await screen.findByText(tr['cu.live.idle'])
    push(active())
    fireEvent.click(screen.getByRole('button', { name: new RegExp(tr['cu.live.stop']) }))
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', tr['cu.live.stopFailed'])
    expect(screen.getByRole('button', { name: new RegExp(tr['cu.live.stop']) })).toHaveProperty('disabled', false)
  })
})

describe('ComputerLiveIndicator: the plate', () => {
  const CODEX = { provider: 'subscription', model: 'gpt-6.2-sol', helper: null }
  const using = (ad: string) => tr['cu.plate.using'].replace('{ad}', ad)
  const show = async (over: Record<string, unknown> = {}) => {
    status = { ...active({ who: CODEX, ...over }), panelVisible: false }
    const view = render(<ComputerLiveIndicator />)
    await waitFor(() => expect(view.container.querySelector('.cul-tag')!.getAttribute('data-state')).toBe('active'))
    return view.container
  }

  it('says who, in which app, what, whose the mouse is and how long, with a face that stands still', async () => {
    const c = await show()
    expect(c.querySelector('.cul-tag-title')?.textContent).toBe(using('Codex'))
    expect(c.querySelector('.rb-still')!.getAttribute('data-cast')).toBe('codex')
    expect(c.querySelector('.rb')).toBeNull()
    expect(c.querySelector('.cul-tag-meta')!.textContent).toBe(`TextEdit·${tr['cu.plate.type']}·${tr['cu.plate.yours']}`)
    expect(screen.getByText('01:23')).toBeTruthy()
    expect(c.querySelector('.cul-grip')).toBeTruthy()
  })

  it('names a helper by its own name, and an unknown agent after the app', async () => {
    const c = await show({ who: { ...CODEX, helper: 'Kapı ressamı' }, target: { app_name: 'mspaint.exe', pid: 1 } })
    expect(c.querySelector('.cul-tag-title')?.textContent).toBe(using('Kapı ressamı'))
    expect(c.querySelector('.cul-app')!.textContent).toBe('mspaint')
    push(active({ who: null }))
    expect(c.querySelector('.cul-tag-title')?.textContent).toBe(using('Gamachine'))
  })

  it('is honest about the mouse and the keyboard', async () => {
    const c = await show({ front: true, last: { tool: 'computer_click', at: Date.now(), app_name: 'Paint' } })
    const hands = () => c.querySelector('.cul-hands')!.textContent
    expect(hands()).toBe(tr['cu.plate.itsMouse'])
    push(active({ front: true, last: { tool: 'computer_hotkey', at: Date.now() } }))
    expect(hands()).toBe(tr['cu.plate.itsKeys'])
    push(active({ front: true, last: { tool: 'computer_bring_to_front', at: Date.now() } }))
    expect(hands()).toBe(tr['cu.plate.itsWindow'])
    push(active({ front: false }))
    expect(hands()).toBe(tr['cu.plate.yours'])
    // No step for a while: it is not clicking any more.
    push(active({ last: { tool: 'computer_click', at: Date.now() - 8000 } }))
    expect(c.querySelector('.cul-doing')!.textContent).toBe(tr['cu.plate.think'])
  })

  it.each([
    ['computer_double_click', 'click'], ['mcp__x__computer_set_value', 'type'], ['computer_press_key', 'key'], ['computer_run_steps', 'work'],
    ['computer_bring_to_front', 'front'], ['computer_launch_app', 'launch'], ['computer_invoke_menu', 'menu'], ['computer_zoom', 'look'], [null, 'work'],
  ])('%s has words of its own', (tool, key) => { expect(doingKey(tool)).toBe(`cu.plate.${key}`) })

  it('Stop names the conversation on the plate and the body opens the live tab', async () => {
    await show({ conversationId: 42 })
    fireEvent.click(screen.getByRole('button', { name: new RegExp(tr['cu.live.stop']) }))
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'halt', conversationId: 42 }))
    fireEvent.click(screen.getByRole('button', { name: new RegExp(using('Codex')) }))
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'open-panel' }))
    expect(invoke).not.toHaveBeenCalledWith('computer-use', expect.anything())
  })

  it('a failed halt shows the error line and keeps Stop enabled', async () => {
    await show()
    push(active({ haltError: true }))
    expect(screen.getByRole('alert')).toHaveProperty('textContent', tr['cu.live.stopFailed'])
    expect(screen.getByText(tr['cu.live.stop']).closest('button')).toHaveProperty('disabled', false)
    push(active({ haltError: false }))
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('folds the live picture out and shows each frame; a click on it opens the live tab', async () => {
    const c = await show()
    expect(c.querySelector('.cul-ind-preview')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: tr['cu.plate.showPicture'] }))
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'plate-preview', visible: true }))
    const open = { plate: { form: 'full', preview: true } }
    push(active(open))
    const preview = c.querySelector<HTMLButtonElement>('button.cul-ind-preview')!
    expect(preview.textContent).toBe(tr['cu.live.waiting'])
    push(active({ ...open, frame: FRAME }))
    const img = await screen.findByRole('img', { name: 'TextEdit penceresinin canlı görüntüsü' })
    expect(img.getAttribute('src')).toBe(FRAME)
    fireEvent.click(preview)
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'open-panel' }))
  })

  it('small, it keeps the face and Stop and says the rest to a screen reader', async () => {
    const c = await show({ conversationId: 42, plate: { form: 'small', preview: true } })
    expect(c.querySelector('.cul-ind')!.getAttribute('data-form')).toBe('small')
    expect(c.querySelector('.cul-ind-preview')).toBeNull()
    expect(screen.getAllByRole('button')).toHaveLength(2)
    expect(screen.getByRole('button', { name: new RegExp(using('Codex')) })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: new RegExp(tr['cu.live.stop']) }))
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'halt', conversationId: 42 }))
  })

  it('shows a visible marker and announces a failed Stop on the small plate', async () => {
    await show({ plate: { form: 'small' } })
    push(active({ plate: { form: 'small' }, haltError: true }))
    const alert = screen.getByRole('alert')
    const stop = screen.getByRole('button', { name: new RegExp(tr['cu.live.stop']) })
    expect(stop.querySelector('.cul-small-alert')?.textContent).toBe('!')
    expect(alert.textContent).toBe(tr['cu.live.stopFailed'])
    expect(alert.closest('button')).toBeNull()
    expect(stop).toHaveProperty('disabled', false)
  })

  it('gives the helper name its own element and removes blank filler from it', async () => {
    const c = await show({ who: { ...CODEX, helper: 'A\u3164\u2800\uFFA0B' } })
    const title = c.querySelector('.cul-tag-title')!
    expect(title.querySelector('bdi.cul-agent-name')?.textContent).toBe('AB')
    expect(title.querySelector('span')?.textContent?.trim()).toBe(using('').trim())
  })

  it('keeps its words while it fades after the end', async () => {
    const c = await show({ who: CODEX })
    push({ active: false, running: true, conversationId: null, last: null, target: null, who: null })
    expect(c.querySelector('.cul-ind')!.hasAttribute('data-leaving')).toBe(true)
    expect(c.querySelector('.cul-tag-title')?.textContent).toBe(using('Codex'))
    expect(c.querySelector('.cul-app')!.textContent).toBe('TextEdit')
  })

  it('the indicator page renders the plate on a transparent window', async () => {
    status = { ...active({ who: CODEX }), panelVisible: false }
    render(<ComputerLivePage />)
    expect(await screen.findByText('Codex', { selector: '.cul-agent-name' })).toBeTruthy()
    expect(document.documentElement.classList.contains('cul-window')).toBe(true)
  })
})

describe('Workspace: the Canlı tab', () => {
  it('is the fifth tab and selects its pane', () => {
    const onTab = vi.fn()
    const panes = { sahne: <p>scene</p>, dosyalar: <p>files</p>, kod: <p>code</p>, onizleme: <p>preview</p>, canli: <p>computer</p> }
    const { container } = render(<Workspace open tab="canli" onTab={onTab} width="dar" onWidth={vi.fn()} onClose={vi.fn()} panes={panes} drawer={null} />)
    const tabs = screen.getAllByRole('tab')
    expect(tabs).toHaveLength(5)
    expect(tabs[4].textContent).toBe(tr['ws.tabLive'])
    expect(tabs[4].getAttribute('aria-selected')).toBe('true')
    expect(container.querySelector('[data-pane="canli"]')!.textContent).toBe('computer')
    fireEvent.click(tabs[0])
    expect(onTab).toHaveBeenCalledWith('sahne')
  })
})

describe('helpers', () => {
  it('formats elapsed time and names the last step', () => {
    expect(formatElapsed(0)).toBe('00:00')
    expect(formatElapsed(83_400)).toBe('01:23')
    expect(formatElapsed(3_723_000)).toBe('1:02:03')
    expect(formatElapsed(-5)).toBe('00:00')
    expect(actionKey('computer_click')).toBe('cu.live.act.click')
    expect(actionKey('computer_double_click')).toBe('cu.live.act.click')
    expect(actionKey('computer_hotkey')).toBe('cu.live.act.key')
    expect(actionKey('computer_window_state')).toBe('cu.live.act.look')
    expect(actionKey(null)).toBe('cu.live.act.other')
  })
})
