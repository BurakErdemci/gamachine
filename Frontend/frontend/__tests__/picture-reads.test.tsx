/** The main process serves two picture reads at once and refuses the rest: none may be lost, and none kept for ever. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { ToolGroup } from '../renderer/components/home/ToolGroup'
import { HelperWatch } from '../renderer/components/home/HelperWatch'
import { readPictureFile } from '../renderer/lib/pictureReads'
import { knownSize, readSize } from '../renderer/lib/imageSize'

const WS = 'C:\\Game'
const shot = (n: number | string) => `${WS}\\Library\\GamachineCaptures\\f${n}.png`
const film = (n: number) => ({ tool: 'mcp__gamachineScript__run_script', args: {}, id: 's', success: true,
  output: `run_script finished in 2.0 s · 1 tool call(s) (1 ok)\nTool calls in order:\n1 play_step ok\nResult:\n${JSON.stringify(Array.from({ length: n }, (_, i) => ({ frame: i, path: shot(i) })))}` })

let others = 0
let atOnce = 0
let most = 0
const asked: string[] = []
const made = new Set<string>()
beforeEach(() => {
  others = atOnce = most = asked.length = 0
  made.clear()
  vi.stubGlobal('ipc', { invoke: async (_: string, path: string) => {
    if (atOnce + others >= 2) return { error: 'busy' }
    asked.push(path)
    most = Math.max(most, ++atOnce)
    await new Promise(r => setTimeout(r, 2))
    atOnce--
    return { data: new Uint8Array([1]) }
  } })
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => { const url = `blob:${Math.random()}`; made.add(url); return url })
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(url => { made.delete(url) })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('one queue for the window', () => {
  it('two cards and a helper lose no picture, the large ones come first and one place stays free', async () => {
    render(<>
      <ToolGroup tools={[film(6)]} workspacePath={WS} />
      <ToolGroup tools={[film(8)]} workspacePath={WS} />
      <HelperWatch helpers={[{ agent_id: '1', chat_id: 2, name: 'a', status: 'running', pictures: [{ path: shot('h') }] }]} workspacePath={WS} />
    </>)
    await waitFor(() => expect(document.querySelectorAll('.film img')).toHaveLength(14))
    expect(document.querySelectorAll('.play-shot img')).toHaveLength(2)
    expect(screen.getByTestId('helper-watch-1')).toBeTruthy()
    expect(most).toBe(1)
    // The first read had begun before the others asked.
    expect(asked.slice(0, 3)).toContain(shot(5))
    expect(asked.slice(0, 3)).toContain(shot(7))
  })

  it('waits while others hold the channel, and gives up in the end', async () => {
    others = 2
    const read = readPictureFile(shot(1), WS)
    setTimeout(() => { others = 0 }, 60)
    expect(await read).toBeTruthy()
    vi.useFakeTimers()
    others = 2
    const lost = readPictureFile(shot(2), WS)
    const after = readPictureFile(shot(3), WS)
    await vi.advanceTimersByTimeAsync(7000)
    expect(await lost).toBeNull()
    others = 0
    await vi.advanceTimersByTimeAsync(3000)
    expect(await after).toBeTruthy()
    vi.useRealTimers()
  })

  it('an answer that never comes does not hold up the others', async () => {
    vi.useFakeTimers()
    const answered = (window as any).ipc.invoke
    vi.stubGlobal('ipc', { invoke: (c: string, path: string) => path === shot(1) ? new Promise(() => {}) : answered(c, path) })
    const stuck = readPictureFile(shot(1), WS)
    const next = readPictureFile(shot(2), WS)
    await vi.advanceTimersByTimeAsync(9000)
    expect(await stuck).toBeNull()
    expect(await next).toBeTruthy()
    vi.useRealTimers()
  })

  it('does not read what nobody waits for any more', async () => {
    const first = readPictureFile(shot(1), WS)
    expect(await readPictureFile(shot(2), WS, { wanted: () => false })).toBeNull()
    await first
    expect(asked).toEqual([shot(1)])
  })
})

describe('what is given back', () => {
  it('every address when the card goes, and those the running film left behind', async () => {
    const run = (n: number) => ({ tool: 'mcp__gamachineScript__run_script', args: { code: 'play_step' }, id: 's',
      progress: { calls: n, frames: n, errors: 0, shots: Array.from({ length: n }, (_, i) => ({ path: shot(i) })) } })
    const { rerender, unmount } = render(<ToolGroup live tools={[run(8)]} workspacePath={WS} />)
    await waitFor(() => expect(document.querySelectorAll('.film img')).toHaveLength(8))
    rerender(<ToolGroup live tools={[run(14)]} workspacePath={WS} />)
    await waitFor(() => expect(document.querySelectorAll('.film img')).toHaveLength(8))
    await waitFor(() => expect(made.size).toBe(9)) // eight in the strip, one on the stage
    unmount()
    expect(made.size).toBe(0)
  })

  it('the bytes of pictures far from the view, with their places kept', async () => {
    const watched: { el: Element; tell: (near: boolean) => void }[] = []
    vi.stubGlobal('IntersectionObserver', class {
      constructor(private tell: (e: any[]) => void) {}
      observe(el: Element) { watched.push({ el, tell: near => act(() => this.tell([{ isIntersecting: near }])) }) }
      disconnect() {}
    })
    const { container } = render(<div className="thread">
      <ToolGroup tools={[film(6)]} workspacePath={WS} />
      <ToolGroup tools={[{ tool: 'Read', args: { file_path: `${WS}\\a.png` }, success: true }]} workspacePath={WS} />
    </div>)
    await waitFor(() => expect(made.size).toBe(8))
    const places = () => container.querySelectorAll('.film button, .play-shot button, .looks-row button').length
    expect(places()).toBe(8)
    watched.forEach(w => w.tell(false))
    expect([made.size, places(), container.querySelectorAll('img').length]).toEqual([0, 8, 0])
    watched.forEach(w => w.tell(true))
    await waitFor(() => expect(container.querySelectorAll('img')).toHaveLength(8))
    expect(made.size).toBe(8)
  })

  it('the reads still on their way when their card turns out to be far', async () => {
    let tell = (_: boolean) => {}
    vi.stubGlobal('IntersectionObserver', class {
      constructor(on: (e: any[]) => void) { tell = near => act(() => on([{ isIntersecting: near }])) }
      observe() {}
      disconnect() {}
    })
    const { container } = render(<div className="thread"><ToolGroup tools={[film(6)]} workspacePath={WS} /></div>)
    tell(false)
    await new Promise(r => setTimeout(r, 60))
    expect([asked.length, made.size]).toEqual([1, 0])
    tell(true)
    await waitFor(() => expect(container.querySelectorAll('.film img')).toHaveLength(6))
  })

  it('a read that was given up and asked for again', async () => {
    const run = (names: number[]) => <HelperWatch helpers={[{ agent_id: '1', chat_id: 2, name: 'a', status: 'running', pictures: names.map(n => ({ path: shot(n) })) }]} workspacePath={WS} />
    const { rerender, unmount } = render(run([1]))
    rerender(run([2]))
    rerender(run([1]))
    await screen.findByRole('img')
    unmount()
    await new Promise(r => setTimeout(r, 20))
    expect(made.size).toBe(0)
  })

  it('the oldest known sizes', async () => {
    vi.stubGlobal('Image', class { src = ''; naturalWidth = 4; naturalHeight = 3; async decode() {} })
    for (let i = 0; i < 1001; i++) await readSize(`p${i}`, 'blob:x')
    expect([knownSize('p0'), knownSize('p1000')]).toEqual([null, { w: 4, h: 3 }])
  })
})
