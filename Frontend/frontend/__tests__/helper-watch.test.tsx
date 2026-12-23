/** What a helper saw: beside the chat's end while it works, on its result card after, in its own pane. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { HelperWatch, WATCH_MOST } from '../renderer/components/home/HelperWatch'
import { HelperResultCard, namedPictures } from '../renderer/components/home/HelperResultCard'
import { HelperPane } from '../renderer/components/home/HelperPane'
import { helperNudge, helperStarts, parseHelperList, type Helper } from '../renderer/hooks/home/useHelpers'
import { cevir } from '../renderer/lib/i18n'

const WS = 'C:\\Game'
const shot = (name: string) => `${WS}\\Library\\GamachineCaptures\\lanes\\boss\\${name}.png`
const helper = (n: number, over: Partial<Helper> = {}): Helper => ({
  agent_id: String(n), chat_id: 40 + n, name: `player-${n}`, model_name: 'claude-sonnet-5-6', provider_type: 'subscription', status: 'running',
  progress: { phase: 'running_tool', step: { tool: 'mcp__unityMCP__play_step', target: '', seconds: 4 } }, pictures: [{ path: shot(`a${n}`), kind: 'game' }], ...over,
})
const result = (body: string, id = 1) => `[SUB-AGENT RESULT] #${id} "player-${id}" (claude-sonnet-5-6): done\nNot the user.\n\n${body}`

function images(missing: string[] = []) {
  const invoke = vi.fn(async (_channel: string, path: string, _ws?: string) => missing.includes(path) ? null : { data: new Uint8Array([1]) })
  vi.stubGlobal('ipc', { invoke })
  vi.spyOn(URL, 'createObjectURL').mockImplementation(blob => `blob:${(blob as Blob).size}-${Math.random()}`)
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  return invoke
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('while helpers work', () => {
  it('a robot for each at work, with what it does and the newest picture; a click opens its conversation', async () => {
    const invoke = images()
    const onOpen = vi.fn()
    const h = helper(1, { pictures: [{ path: shot('old') }, { path: shot('new') }] })
    render(<HelperWatch helpers={[h, helper(2, { pictures: [] }), helper(3, { status: 'done' })]} workspacePath={WS} onOpen={onOpen} />)
    const tile = await screen.findByTestId('helper-watch-1')
    const cell = screen.getByTestId('crew-cell-1')
    expect(cell.contains(tile)).toBe(true)
    expect(within(cell).getByText(cevir('now.play'))).toBeTruthy()
    expect(cell.querySelector('.rb')?.getAttribute('data-phase')).toBe('play')
    // Without a picture it is there all the same; one that was done before we looked is not.
    expect(screen.getByTestId('crew-cell-2')).toBeTruthy()
    expect(screen.queryByTestId('helper-watch-2')).toBeNull()
    expect(screen.queryByTestId('crew-cell-3')).toBeNull()
    expect(invoke.mock.calls.every(c => c[0] === 'read-image-file' && c[2] === WS)).toBe(true)
    fireEvent.click(within(cell).getByText('player-1'))
    expect(onOpen).toHaveBeenCalledWith(h, within(cell).getByText('player-1').closest('button'))
  })

  it('a refused picture gives way to the one before it, and with none there is nothing', async () => {
    images([shot('new')])
    const { unmount } = render(<HelperWatch helpers={[helper(1, { pictures: [{ path: shot('old') }, { path: shot('new') }] })]} workspacePath={WS} />)
    expect(await screen.findByTestId('helper-watch-1')).toBeTruthy()
    unmount()
    images([shot('new')])
    render(<HelperWatch helpers={[helper(1, { pictures: [{ path: shot('new') }] })]} workspacePath={WS} />)
    await new Promise(r => setTimeout(r, 10))
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('the picture stays until a newer one is in hand, though the list has moved on', async () => {
    images()
    const { rerender } = render(<HelperWatch helpers={[helper(1)]} workspacePath={WS} />)
    const src = (await screen.findByRole('img')).getAttribute('src')
    let arrive = (_: unknown) => {}
    vi.stubGlobal('ipc', { invoke: () => new Promise(r => { arrive = r }) })
    // One read at a time: the first to be asked for answers when told to, the others at once.
    rerender(<HelperWatch helpers={[helper(1, { pictures: ['b', 'c', 'd', 'e'].map(n => ({ path: shot(n) })) })]} workspacePath={WS} />)
    expect(screen.getByRole('img').getAttribute('src')).toBe(src)
    images()
    arrive({ data: new Uint8Array([1]) })
    await waitFor(() => expect(screen.getByRole('img').getAttribute('src')).not.toBe(src))
  })

  it('at most three at once', async () => {
    images()
    render(<HelperWatch helpers={[1, 2, 3, 4, 5].map(n => helper(n))} workspacePath={WS} />)
    await waitFor(() => expect(screen.getAllByRole('img')).toHaveLength(WATCH_MOST))
  })

  it('drops what is not a picture path from the list', () => {
    const { helpers } = parseHelperList({ agents: [{ id: 1, name: 'a', child_conv: 2, pictures: [{ path: 'x.exe' }, null, { path: shot('a') }] }, { id: 2, name: 'b', child_conv: 3, pictures: 'no' }] })
    expect(helpers.map(h => h.pictures)).toEqual([[{ path: shot('a') }], []])
  })
})

it('a helper set going in the middle of a turn is read at once, whoever started it', () => {
  const calls = [
    { tool: 'mcp__gamachineAgents__agent_start', success: true }, { tool: 'mcpToolCall', args: { tool: 'agent_send' }, success: true },
    { tool: 'mcp__gamachineAgents__agent_start' }, { tool: 'mcp__gamachineAgents__agent_models', success: true },
  ]
  expect(helperStarts([{ tool_calls: calls }])).toBe(2)
  expect(helperStarts([])).toBe(0)
})

it('an opened picture stays, whatever the list does and when the helper is done', async () => {
  images()
  const at = (names: string[], status: Helper['status'] = 'running') => <HelperWatch helpers={[helper(1, { status, pictures: names.map(n => ({ path: shot(n) })) })]} workspacePath={WS} />
  const { rerender } = render(at(['a', 'b', 'c']))
  fireEvent.click((await screen.findByRole('img')).parentElement!)
  const dialog = () => screen.getByRole('dialog')
  const src = dialog().querySelector('img')!.getAttribute('src')!
  rerender(at(['d', 'e', 'f', 'g']))
  await new Promise(r => setTimeout(r, 20))
  rerender(at(['g'], 'done'))
  expect(dialog().querySelector('img')!.getAttribute('src')).toBe(src)
  expect(within(dialog()).getByText('3 / 3')).toBeTruthy()
  expect(URL.revokeObjectURL).not.toHaveBeenCalledWith(src)
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(URL.revokeObjectURL).toHaveBeenCalledWith(src)
})

it('the page reads the helper list again when a helper is set going', () => {
  const chat = (calls: any[]) => ({ activeConvId: 7, loading: true, messages: [{ tool_calls: calls }] })
  const start = { tool: 'mcp__gamachineAgents__agent_start', success: true }
  expect(helperNudge(chat([]))).toBe('7:true:1')
  expect(helperNudge(chat([start]))).toBe('7:true:2')
})

describe('the result card', () => {
  it('a later turn that was stopped leaves the card its own pictures', async () => {
    images()
    const at = (h: Partial<Helper>) => <HelperResultCard content={result('Bitti.')} helper={helper(1, h)} latest workspacePath={WS} />
    const { rerender, container, unmount } = render(at({ status: 'done', last_result: 'Bitti.' }))
    await waitFor(() => expect(container.querySelectorAll('.looks-row img')).toHaveLength(1))
    rerender(at({ status: 'stopped', pictures: [{ path: shot('two') }] }))
    await new Promise(r => setTimeout(r, 10))
    expect(container.querySelector('.looks-row button')!.getAttribute('aria-label')).toContain('a1.png')
    unmount()
    const again = render(at({ status: 'done', last_result: 'Başka iş.', pictures: [{ path: shot('two') }] }))
    await new Promise(r => setTimeout(r, 10))
    expect(again.container.querySelector('.looks-row')).toBeNull()
  })

  it('a web address is not a file, and a named file that cannot be opened gives way to what it saw', async () => {
    expect(namedPictures('Bak: https://example.com/ref.png ve file:///C:/Game/a.png')).toEqual(['C:/Game/a.png'])
    images(['C:/Game/gone.png'])
    const { container } = render(<HelperResultCard content={result('Kare: C:/Game/gone.png')} helper={helper(1, { status: 'done' })} latest workspacePath={WS} />)
    await waitFor(() => expect(container.querySelector('.looks-row button')?.getAttribute('aria-label')).toContain('a1.png'))
  })

  it('pictures appear once the project folder is known', async () => {
    images()
    const at = (ws: string | null) => <HelperResultCard content={result('Bitti.')} helper={helper(1, { status: 'done' })} latest workspacePath={ws} />
    const { rerender, container } = render(at(null))
    await new Promise(r => setTimeout(r, 10))
    rerender(at(WS))
    await waitFor(() => expect(container.querySelectorAll('.looks-row img')).toHaveLength(1))
  })

  it('shows the pictures the report names, or the last ones the helper saw', async () => {
    images()
    const named = result(`Kapı düzeldi. Kareler: \`${shot('kapi')}\`, C:/Game/dev/son hal.png.`)
    expect(namedPictures(named)).toEqual([shot('kapi'), 'C:/Game/dev/son hal.png'])
    const { rerender, container } = render(<HelperResultCard key="1" content={named} helper={helper(1, { status: 'done' })} latest workspacePath={WS} />)
    await waitFor(() => expect(container.querySelectorAll('.looks-row img')).toHaveLength(2))
    const plain = (h: Helper, latest: boolean) => <HelperResultCard key="2" content={result('Bitti.')} helper={h} latest={latest} workspacePath={WS} />
    rerender(plain(helper(1, { status: 'done' }), true))
    await waitFor(() => expect(container.querySelectorAll('.looks-row img')).toHaveLength(1))
    // The helper goes on to other work: this card keeps its own picture.
    rerender(plain(helper(1, { pictures: [{ path: shot('later') }] }), true))
    expect(container.querySelector('.looks-row button')!.getAttribute('aria-label')).toContain('a1.png')
  })

  it('an older result, a running helper and a missing file give no picture', async () => {
    const invoke = images([shot('a1')])
    const { container } = render(<>
      <HelperResultCard content={result('Bir.')} helper={helper(1, { status: 'done' })} workspacePath={WS} />
      <HelperResultCard content={result('İki.')} helper={helper(1)} latest workspacePath={WS} />
    </>)
    expect(invoke).not.toHaveBeenCalled()
    render(<HelperResultCard content={result('Üç.')} helper={helper(1, { status: 'done' })} latest workspacePath={WS} />)
    await waitFor(() => expect(invoke).toHaveBeenCalledTimes(1))
    expect(container.ownerDocument.querySelector('.looks-row')).toBeNull()
  })
})

it('the helper\'s own pane shows what it saw, newest first', async () => {
  images()
  const http = { get: vi.fn(async () => ({ data: [{ id: 1, role: 'assistant', content: 'Oynuyorum.', timestamp: '' }] })) }
  render(<HelperPane API="http://x" http={http} helper={helper(1, { pictures: [{ path: shot('old') }, { path: shot('new') }] })} parentId={1} onStop={() => {}} workspacePath={WS} />)
  const looks = await screen.findByTestId('looks')
  await waitFor(() => expect(looks.querySelectorAll('img')).toHaveLength(2))
  expect(looks.querySelector('button')!.getAttribute('aria-label')).toContain('new.png')
})
