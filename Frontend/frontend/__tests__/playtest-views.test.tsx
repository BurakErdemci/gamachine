import { afterEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ToolGroup } from '../renderer/components/home/ToolGroup'
import type { ToolCallEntry } from '../renderer/components/home/types'
import { LangContext, ceviriUygula, type Lang } from '../renderer/lib/i18n'

const workspace = 'C:\\Game'
const png = (name: string) => `${workspace}\\Library\\GamachineCaptures\\${name}.png`
const views = [
  { number: 1, path: png('failed'), error: 'Camera not found' },
  { number: 2, path: png('front'), eye: [0, 2, -5], yaw: 0, center: [0, 0, 0] },
  { number: 3, path: png('side'), eye: [5, 2, 0], yaw: -90, random: true },
]
const call = (tool: string, reply: unknown, args = {}): ToolCallEntry =>
  ({ tool: `mcp__unityMCP__${tool}`, args, output: JSON.stringify(reply), success: true })

const run = (extra = {}) => ({
  success: true,
  data: { job_id: 'j', status: 'done', runs: 1, results: [
    { index: 0, seed: null, frames: 60, game_seconds: 1, stopped_by: 'seconds', errors: 0, final_state: {}, ...extra },
  ] },
})

const faultRows = [
  { number: 1, kind: 'camera_jump', object: '/Camera', frame: 30, t: 0.5, message: 'The camera moved 2.00 m and turned 0.0 degrees in one frame. If this was a cut or snap turn, nothing is wrong.', severity: 2, path: png('jump') },
  { number: 2, kind: 'stuck', object: '/Player', frame: 45, t: 0.75, message: 'The driven actor stayed within 0.00 m for 0.5 s.', severity: 1 },
]

function stubImages() {
  const invoke = vi.fn(async (_channel: string, path: string) => ({ data: new Uint8Array([path.length]) }))
  vi.stubGlobal('ipc', { invoke })
  let next = 0
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:test-${++next}`)
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  return invoke
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('playtest views', () => {
  it.each(['play_capture', 'execute_code'])('shows only successful %s views and opens the next full-size picture', async tool => {
    const invoke = stubImages()
    const reply = tool === 'play_capture'
      ? { success: true, data: { views, width: 1280, height: 720, mime: 'image/jpeg', no_effect: ['Ignored camera setting'] } }
      : { success: true, message: 'Code executed', data: null, capture: { views, width: 1280, height: 720, mime: 'image/jpeg' } }
    // Codex stores the image block beside the MCP text block.
    render(<ToolGroup tools={[{
      tool: 'mcpToolCall',
      args: { server: 'unityMCP', tool, arguments: JSON.stringify({ views: ['Missing', 'Front', 'Side'] }) },
      output: JSON.stringify({ content: [{ type: 'text', text: JSON.stringify(reply) }, { type: 'image', data: 'AA==', mimeType: 'image/jpeg' }] }),
      success: true,
    }]} workspacePath={workspace} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.textContent).toContain('Oyuna 2 yerden baktı')
    expect(card.textContent).not.toContain('Ignored camera setting')
    await waitFor(() => expect(card.querySelector('img')?.getAttribute('src')).toBe('blob:test-1'))
    fireEvent.click(within(card).getByRole('button', { name: /büyüt/i }))
    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /sonraki/i }))
    await waitFor(() => expect(within(dialog).getByRole('img').getAttribute('src')).toBe('blob:test-2'))
    expect(invoke.mock.calls).toEqual([
      ['read-image-file', png('front'), workspace],
      ['read-image-file', png('side'), workspace],
    ])
    fireEvent.keyDown(document, { key: 'ArrowLeft' })
    expect(within(dialog).getByRole('img').getAttribute('src')).toBe('blob:test-1')
    fireEvent.keyDown(document, { key: 'ArrowRight' })
    await waitFor(() => expect(within(dialog).getByRole('img').getAttribute('src')).toBe('blob:test-3'))
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(within(card).getByRole('button', { name: /büyüt/i }))
  })

  it.each(['play_capture', 'execute_code'])('keeps the single-picture behavior for %s', async tool => {
    const invoke = stubImages()
    const shot = { path: png('main'), width: 640, height: 360 }
    render(<ToolGroup tools={[call(tool,
      tool === 'play_capture' ? { success: true, data: shot } : { success: true, data: null, capture: shot },
    )]} workspacePath={workspace} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.textContent).toContain('Oyundan bir kare aldı')
    await waitFor(() => expect(card.querySelector('img')?.getAttribute('src')).toBe('blob:test-1'))
    expect(invoke.mock.calls).toEqual([['read-image-file', shot.path, workspace]])
  })

  it('keeps ordinary execute_code calls and malformed or failed view rows out of a card', () => {
    render(<ToolGroup tools={[
      call('execute_code', { success: true, data: { path: png('unrelated') } }),
      call('play_capture', { success: true, data: { views: [null, [], 42, { number: 1 }, views[0], { path: 'bogus.svg' }] } }),
    ]} />)
    expect(screen.queryByTestId('playtest-card')).toBeNull()
  })
})

describe('playtest motion faults', () => {
  it.each([
    ['tr', '2 hareket kusuru: kamera sıçraması, takılan oyuncu'],
    ['en', '2 motion faults: camera jump, stuck player'],
  ] as const)('shows a single neutral line in %s, with the tool sentences and a fault picture', async (lang: Lang, line) => {
    const invoke = stubImages()
    const reply = run({
      motion_faults: faultRows,
      captures: [{ frame: 30, why: 'fault', fault: 1, path: png('jump') }, { frame: 60, why: 'end', path: png('end') }],
      busy_with: ['Private process'], trust: false, trust_reason: 'Private reason',
    })
    const partial = { success: true, data: { job_id: 'j', status: 'running', runs: 1, completed_results: reply.data.results } }
    render(
      <LangContext.Provider value={{ lang, setLang: () => {}, t: (key, values) => ceviriUygula(lang, key, values) }}>
        <ToolGroup tools={[call('play_run', partial, { action: 'status' }), call('play_run', reply, { action: 'wait' })]} workspacePath={workspace} />
      </LangContext.Provider>,
    )
    const card = screen.getByTestId('playtest-card')
    const note = within(card).getByText(line)
    expect(note.title).toContain(faultRows[0].message)
    expect(note.title).toContain(faultRows[1].message)
    expect(card.hasAttribute('data-bad')).toBe(false)
    const visibleText = card.querySelector('.play-main')?.textContent
    expect(visibleText).not.toContain('Private process')
    expect(visibleText).not.toContain('Private reason')
    await waitFor(() => expect(card.querySelector('img')?.getAttribute('src')).toBe('blob:test-1'))
    expect(invoke.mock.calls[0]).toEqual(['read-image-file', png('jump'), workspace])
  })

  it('keeps repeated pop occurrences and their picture when a compact poll supplies only a final frame', async () => {
    const invoke = stubImages()
    const message = 'The player moved in one frame. If this was a teleport or respawn, nothing is wrong.'
    const reported = run({ motion_faults: [{ kind: 'pop', object: '/Player', frame: 15, message, count: 3, path: png('pop') }] })
    const final = run()
    const tools = [
      call('play_run', { ...reported, data: { ...reported.data, status: 'running', completed_results: reported.data.results, results: undefined } }, { action: 'status' }),
      call('play_run', { ...final, data: { ...final.data, last_frame: { path: png('end') } } }, { action: 'wait' }),
    ]
    render(<ToolGroup tools={tools} workspacePath={workspace} />)
    const card = screen.getByTestId('playtest-card')
    expect(within(card).getByText('3 hareket kusuru: ani konum değişimi').title).toBe(message)
    expect(card.hasAttribute('data-bad')).toBe(false)
    await waitFor(() => expect(card.querySelector('img')?.getAttribute('src')).toBe('blob:test-1'))
    expect(invoke.mock.calls).toEqual([['read-image-file', png('pop'), workspace]])
  })

  it.each([
    { motion_faults: undefined },
    { motion_faults: [] },
    { motion_faults: [null, 'fault', { kind: 8, message: [] }] },
  ])('does not add a motion line to a clean or old run (%#)', ({ motion_faults }) => {
    render(<ToolGroup tools={[call('play_run', run({ motion_faults }))]} />)
    const text = screen.getByTestId('playtest-card').querySelector('.play-main')?.textContent
    expect(text).toContain('Hata çıkmadı')
    expect(text).not.toMatch(/hareket kusuru/i)
  })
})
