/** Replies of a real Auto-mode run, shortened: the agent played through programs and looked at its own pictures. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { stripOf } from '../renderer/components/home/PlayPictures'
import { ToolGroup, summarizeTools } from '../renderer/components/home/ToolGroup'
import { ResultLine } from '../renderer/components/home/ResultLine'
import { nowText } from '../renderer/components/home/NowLine'
import { cevir } from '../renderer/lib/i18n'
import { playCall, playFacts, playGoing, type PlayCall } from '../renderer/lib/playtest'
import { gameShots } from '../renderer/lib/playtest-script'
import { lookedAt } from '../renderer/components/home/ToolBlock'
import shared from './fixtures/capture-paths.json'
import type { ToolCallEntry } from '../renderer/components/home/types'

const WS = 'C:\\Game'
const shot = (name: string) => `${WS}\\Library\\GamachineCaptures\\${name}.png`
let id = 0
const step = (tool: string, args: unknown, output?: string, more: Partial<ToolCallEntry> = {}): ToolCallEntry =>
  ({ tool, args, output, success: output === undefined ? undefined : true, id: `t${++id}`, ...more })
const script = (code: string, output?: string, more?: Partial<ToolCallEntry>) => step('mcp__gamachineScript__run_script', { code }, output, more)
const read = (path: string, output: string | undefined = '') => step('Read', { file_path: path }, output)
const facts = (...entries: ToolCallEntry[]) => playFacts(entries.map(playCall).filter((c): c is PlayCall => !!c))

const FRAMES = [217, 357, 547, 857, 1157, 1447]
const rows = FRAMES.map(frame => ({ frame, path: shot(`step_f${frame}`), hud_canvases: 2 }))
const PLAYED = `run_script finished in 29.0 s · 5 tool call(s) (5 ok)\nTool calls in order:\n1 play_step ok; 2 game_hooks ok; 3-5 play_step ok (3)\nResult:\n${JSON.stringify([rows.slice(0, 3), rows.slice(3)])}`
const BLIND = 'run_script finished in 172.9 s · 48 tool call(s) (48 ok)\nTool calls in order:\n1-2 play_session ok (2); 3 play_step ok; 4 game_hooks ok; 5-48 play_step ok (44)\nResult:\n{"same": 3, "of": 20}'
const BENCH = 'run_script finished in 25.6 s · 5 tool call(s) (5 ok)\nTool calls in order:\n1-2 play_session ok (2); 3 play_step ok; 4 game_hooks ok; 5 play_run ok\nResult:\n{"success": true, "message": "play_run started; poll status or wait.", "data": {"job_id": "87", "runs": 6, "seconds": 60, "headless": true, "capture_every_seconds": null, "status": "running"}}'
const PERSISTED = `<persisted-output>\nOutput too large (76.5KB). Full output saved to: C:\\Users\\x\\tool-results\\toolu_01.txt\n\nPreview (first 2KB):\n{"success":true,"message":"play_run finished.","data":{"job_id":"87","status":"done","run_index":5,"runs":6,"headless":true,"results":[{"index":0,"seed":1,"errors":0,"timeline":[{"t":0,"values":{"Kills":0,"NotesDropped"\n...\n</persisted-output>`

function stubImages(missing: string[] = []) {
  const invoke = vi.fn(async (_channel: string, path: string) => missing.includes(path) ? { error: 'unsupported' } : { data: new Uint8Array([1]) })
  vi.stubGlobal('ipc', { invoke })
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:${invoke.mock.calls.length}`)
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  return invoke
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('a program that plays', () => {
  it('gives its captures in their order, with the game\'s frame numbers', () => {
    const f = facts(script('await tools.play_step({})', PLAYED))
    expect(f.reel.map(s => s.frame)).toEqual(FRAMES)
    expect(f.shot).toBe(shot('step_f1447'))
    expect(f.scripted).toEqual({ stepped: true, ran: false, looked: false, seconds: 29 })
    // What the reply does not hold is not said.
    expect([f.errors, f.frames, f.runs.length, f.busy]).toEqual([null, null, 0, false])
  })

  it('takes a picture only from the captures folder, whole, and without an error', () => {
    expect(gameShots([`${WS}\\Assets\\logo.png`, 'https://x/GamachineCaptures.png', { path: shot('a'), error: 'no camera' }, { image: { path: shot('b'), frame: 3 } }, shot('b')]))
      .toEqual([{ path: shot('b'), frame: 3 }])
    const cut = PLAYED.slice(0, PLAYED.indexOf('step_f857') + 6) + '\n… [çıktı kırpıldı]'
    expect(facts(script('', cut)).reel.map(s => s.frame)).toEqual([217, 357, 547])
  })

  it.each(shared)('the list shared with the backend: $name', ({ value, shots }) => {
    expect(gameShots(value)).toEqual(shots)
  })

  it('a reply cut inside a path or a run holds neither', () => {
    const head = 'run_script finished in 2.0 s · 1 tool call(s) (1 ok)\nTool calls in order:\n1 play_run ok\nResult:\n'
    const paths = JSON.stringify([{ path: shot('intact') }, { path: shot('other') + '.backup' }])
    expect(facts(script('', head + paths.slice(0, paths.indexOf('.backup')))).reel.map(s => s.path)).toEqual([shot('intact')])
    const cut = facts(script('', head + '{"success":true,"data":{"job_id":"87","status":"done","runs":1,"results":[{"index":0,"seed":1'))
    expect(cut).toMatchObject({ runs: [], errors: null, finished: 1 })
  })

  it('says that there were no errors only when every play call in it said so', () => {
    const calls = (list: string) => `run_script finished in 9.0 s · 2 tool call(s) (2 ok)\nTool calls in order:\n${list}\nResult:\n{"errors": 41}`
    const clean = { calls: 2, frames: 60, errors: 0, shots: [] }
    const errors = (list: string, progress?: any, ...more: ToolCallEntry[]) => facts(script('', calls(list), { progress }), ...more).errors
    expect(errors('1-2 play_step ok (2)', clean)).toBe(0)
    expect(errors('1-2 play_step ok (2)', { ...clean, errors: null })).toBeNull()
    expect(errors('1 play_step ok; 2 play_run ok', clean)).toBeNull()
    expect(errors('1 play_step ok; 2 run_playtest ok', clean)).toBeNull()
    expect(errors('1 play_step ok; 2 play_step error (no scene)', clean)).toBeNull()
    expect(errors('1 play_step ok … (list shortened; full list in the file below) … 80 play_step ok', clean)).toBeNull()
    // Another call's clean count does not speak for the program.
    expect(errors('1-2 play_step ok (2)', undefined, step('mcp__unityMCP__play_step', {}, '{"success":true,"data":{"frames_stepped":5,"errors":0}}'))).toBeNull()
    render(<ToolGroup tools={[script('', calls('1 play_step ok; 2 play_run ok'), { progress: clean })]} />)
    expect(screen.getByTestId('playtest-card').textContent).not.toContain(cevir('play.clean'))
  })

  it('an error before the first frame is not lost', () => {
    const direct = step('mcp__unityMCP__play_step', {}, '{"success":true,"data":{"frames_stepped":0,"errors":0}}')
    expect(facts(script('', BLIND, { progress: { calls: 1, frames: 0, errors: 1, shots: [] } }), direct).errors).toBe(1)
  })

  it('is one card with the last frame large and every frame in a strip; a click brings one on the stage', async () => {
    stubImages()
    render(<ToolGroup tools={[script('', PLAYED)]} workspacePath={WS} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.querySelector('.play-title')?.textContent).toBe(cevir('play.stepped'))
    const strip = await within(card).findByTestId('film-strip')
    await waitFor(() => expect(strip.querySelectorAll('img')).toHaveLength(6))
    expect(card.querySelector('.play-at')?.textContent).toBe(cevir('play.frameAt', { n: 1447 }))
    fireEvent.click(within(strip).getAllByRole('button')[1])
    expect(card.querySelector('.play-at')?.textContent).toBe(cevir('play.frameAt', { n: 357 }))
    fireEvent.click(card.querySelector('.play-shot button')!)
    expect(within(screen.getByRole('dialog')).getByText('2 / 6')).toBeTruthy()
  })

  it('without a picture it is one line that says how long it played, with the program one click away', () => {
    render(<ToolGroup tools={[script('', BLIND)]} workspacePath={WS} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.hasAttribute('data-full')).toBe(false)
    expect(card.textContent).toContain(cevir('play.stepped'))
    expect(card.textContent).toContain(cevir('play.took', { sure: '2 dk 53 sn' }))
    expect(within(card).getByTestId('script-block')).toBeTruthy()
  })

  it('a program that did not play, or whose play calls all failed, keeps its own row', () => {
    render(<ToolGroup tools={[
      script('', 'run_script finished in 2.0 s · 2 tool call(s) (2 ok)\nTool calls in order:\n1 play_session ok; 2 find_gameobjects ok\nResult:\n1'),
      script('', 'run_script stopped: the script threw an error after 3.1 s. 0 of 1 tool call(s) ok\nError:\nError: no\nTool calls in order:\n1 play_step error (no)'),
    ]} />)
    expect(screen.queryByTestId('playtest-card')).toBeNull()
    expect(screen.getAllByTestId('script-block')).toHaveLength(2)
  })

  it('one that stopped half way says so on the card', () => {
    render(<ToolGroup tools={[script('', 'run_script stopped: the script threw an error after 3.1 s. 1 of 2 tool call(s) ok\nError:\nError: door is stuck\nTool calls in order:\n1 play_step ok; 2 game_hooks error (door is stuck)')]} />)
    const card = screen.getByTestId('playtest-card')
    expect(card.hasAttribute('data-bad')).toBe(true)
    expect(card.querySelector('.play-error')?.textContent).toContain('door is stuck')
  })

  it('a deleted frame leaves the others; with none left the words stay', async () => {
    stubImages([shot('step_f1447')])
    const { unmount } = render(<ToolGroup tools={[script('', PLAYED)]} workspacePath={WS} />)
    await waitFor(() => expect(screen.getByTestId('playtest-card').querySelector('.play-at')?.textContent).toBe(cevir('play.frameAt', { n: 1157 })))
    expect(screen.getByTestId('film-strip').querySelectorAll('button')).toHaveLength(5)
    unmount()
    stubImages(rows.map(r => r.path))
    render(<ToolGroup tools={[script('', PLAYED)]} workspacePath={WS} />)
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(screen.getByTestId('playtest-card').querySelector('img')).toBeNull()
  })
})

describe('while a program runs', () => {
  it('its code says that it plays; then the steps and pictures reported on the way', async () => {
    stubImages()
    const running = script('const r = await tools.play_step({frames: 60})')
    const { rerender } = render(<ToolGroup live tools={[running]} workspacePath={WS} />)
    expect(screen.getByTestId('playtest-card').textContent).toContain(cevir('play.now'))
    expect(playGoing([running], '')?.busy).toBe(true)
    expect(nowText(cevir as any, { steps: [running], activity: { detail: '🔧 run_script' } as any })).toBe(cevir('now.play'))
    running.progress = { calls: 4, frames: 1260, errors: 0, shots: rows.slice(0, 1) }
    rerender(<ToolGroup live tools={[running]} workspacePath={WS} />)
    expect(screen.getByTestId('playtest-card').textContent).toContain(cevir('play.frames', { n: 1260 }))
    await waitFor(() => expect(screen.getByTestId('playtest-card').querySelector('.play-shot img')).toBeTruthy())
    expect(playCall(script('await tools.manage_scene({})'))).toBeNull()
  })

  it('the pictures reported on the way stay when the program returned none', () => {
    const f = facts(script('', BLIND, { progress: { calls: 48, frames: 2410, errors: 0, shots: rows.slice(0, 2) } }))
    expect([f.reel.length, f.frames, f.errors]).toEqual([2, 2410, 0])
  })

  it('an open session is not play once the program is over', () => {
    const open = step('mcp__unityMCP__play_session', { action: 'start' }, '{"success":true,"data":{"playing":true,"paused":true}}')
    expect(facts(open, script('', BLIND)).busy).toBe(false)
  })
})

describe('runs whose rows did not fit', () => {
  const wait = step('mcp__unityMCP__play_run', { action: 'wait', full: true }, PERSISTED)

  it('a program that set runs going says that, and the job counts as played when it is over', () => {
    expect(facts(script('', BENCH))).toMatchObject({ launched: 6, asked: 6, busy: true, bench: true })
    render(<ToolGroup tools={[script('', BENCH)]} />)
    expect(screen.getByTestId('playtest-card').textContent).toContain(cevir('play.launched', { n: 6 }))
  })

  it('a reply kept in a file: the runs that are over, no outcome', () => {
    expect(facts(wait)).toMatchObject({ finished: 6, asked: 6, runs: [], errors: null, busy: false })
    render(<>
      <ToolGroup tools={[wait]} />
      <ResultLine msg={{ id: 1, role: 'assistant', content: '', timestamp: '', smells: [], took_ms: 8000, tool_calls: [script('', BENCH), wait] }} />
    </>)
    const card = screen.getByTestId('playtest-card')
    expect(card.textContent).toContain(cevir('play.benchMany', { n: 6 }))
    expect(card.textContent).toContain(cevir('play.long'))
    expect(card.textContent).not.toContain(cevir('play.clean'))
    expect(card.querySelectorAll('.play-pips li[data-o=over]')).toHaveLength(6)
    expect(screen.getByTestId('result-line').textContent).toContain(cevir('play.benchMany', { n: 6 }))
  })
})

describe('pictures the agent looked at', () => {
  const sheet = `${WS}\\Library\\GamachineCaptures\\sheet_before.png`

  it('stand in their own place, once, between the tests around them', async () => {
    const invoke = stubImages()
    render(<ToolGroup tools={[script('', PLAYED), read(sheet), read(shot('step_f357')), read(`${WS}\\t.png`), script('', BLIND)]} workspacePath={WS} />)
    const looks = screen.getByTestId('looks')
    expect(looks.textContent).toBe(cevir('tool.look.many', { n: 2 }))
    await waitFor(() => expect(looks.querySelectorAll('img')).toHaveLength(2))
    expect(screen.getAllByTestId('playtest-card')).toHaveLength(2)
    // The frame that is on the card already is an ordinary step.
    expect(screen.getByTestId('tool-summary').textContent).toContain('step_f357.png')
    expect(new Set(invoke.mock.calls.map(c => c[0]))).toEqual(new Set(['read-image-file']))
  })

  it('inside the wrapper calls of Codex and agy too', () => {
    const path = `${WS}\\a.png`
    expect(lookedAt({ tool: 'mcpToolCall', args: { server: 's', tool: 'view_image', arguments: JSON.stringify({ path }) }, success: true })).toBe(path)
    expect(lookedAt({ tool: 'call_mcp_tool', args: { ToolName: 'read_file', Arguments: { file_path: path } }, success: true })).toBe(path)
    expect(lookedAt({ tool: 'mcpToolCall', args: { tool: 'write_file', arguments: { path } }, success: true })).toBeNull()
  })

  it('a picture that is gone leaves one quiet line', async () => {
    stubImages([sheet])
    render(<ToolGroup tools={[read(sheet)]} workspacePath={WS} />)
    const looks = screen.getByTestId('looks')
    await waitFor(() => expect(looks.hasAttribute('data-settling')).toBe(false))
    expect(looks.querySelector('img')).toBeNull()
    expect(looks.textContent).toBe(cevir('tool.look.one', { ad: 'sheet_before.png' }))
  })
})

it('a long film keeps its first and last frame, a running one its newest', () => {
  const paths = Array.from({ length: 21 }, (_, i) => String(i))
  expect(stripOf(paths, false)).toEqual(['0', '3', '6', '9', '11', '14', '17', '20'])
  expect(stripOf(paths, true)).toEqual(paths.slice(-8))
})

it('notes, model lists and other servers are not Unity steps', () => {
  const parts = summarizeTools([{ tool: 'mcp__gamachineHarness__harness_read' }, { tool: 'mcp__gamachineAgents__agent_models' }, { tool: 'mcp__unityMCP__refresh_unity' }, { tool: 'mcp__unityai__read_file' }])
  expect(parts).toEqual([{ key: 'tool.sum.unity', values: { sayi: 2 } }, { key: 'tool.sum.other', values: { sayi: 2 } }])
})
