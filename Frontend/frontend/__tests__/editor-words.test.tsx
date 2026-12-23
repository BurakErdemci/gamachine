import { act, renderHook } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const { invoke, asked } = vi.hoisted(() => {
  const invoke = vi.fn()
  ;(window as any).ipc = { invoke, on: vi.fn(() => () => {}) }
  return { invoke, asked: vi.fn(async (..._args: string[]) => false) }
})
vi.mock('../renderer/components/ui/ConfirmDialog', () => ({ confirmDialog: asked }))

import { useFileSystem } from '../renderer/hooks/home/useFileSystem'
import { useReview } from '../renderer/hooks/home/useReview'

const P = '/project'
const A = P + '/A.cs'
const B = P + '/B.cs'
const toast = vi.fn()

function deferred() {
  let resolve!: () => void
  const promise = new Promise<void>(done => { resolve = done })
  return { promise, resolve }
}

async function mount() {
  const disk = { text: 'v1', a: null as Promise<void> | null, b: null as Promise<void> | null }
  invoke.mockImplementation(async (channel: string, path: string, content: string) => {
    if (channel === 'path-exists') return true
    if (channel === 'read-directory') return []
    if (channel === 'open-file-dialog') return { path: B, content: 'B' }
    if (channel === 'read-file') {
      const before = path === A ? disk.text : 'B'
      await (path === A ? disk.a : disk.b)
      return { path, content: before }
    }
    if (channel === 'write-file') { disk.text = content; return { success: true } }
    return null
  })
  const h = renderHook(() => {
    const fs = useFileSystem('', null, toast)
    const [n, touch] = useState(1)
    const [on, setOn] = useState(false)
    useReview({
      chat: 1, desk: { files: [{ path: A, n }], now: new Set(), shots: [] },
      path: fs.openedFilePath, code: fs.code, project: P, git: false,
      on, setOn, open: fs.openFile, steps: [],
    })
    return { fs, touch }
  })
  await act(async () => { await h.result.current.fs.selectWorkspace(P) })
  await act(async () => { await h.result.current.fs.openFile(A) })
  return { ...h, disk }
}

beforeEach(() => { invoke.mockReset(); asked.mockReset().mockResolvedValue(false) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

it('drops the reply of a quiet read when the user has since typed', async () => {
  const { result, disk } = await mount()
  const slow = deferred()
  disk.a = slow.promise
  disk.text = 'agent v2'
  await act(async () => { result.current.touch(2) })
  act(() => result.current.fs.setCode('my words'))
  await act(async () => { slow.resolve() })
  expect(result.current.fs.code).toBe('my words')
  expect(result.current.fs.isDirty).toBe(true)
  expect(result.current.fs.diskChanged).toBe(true)
})

it('loads the disk text when undo makes the buffer clean again', async () => {
  const { result, disk } = await mount()
  act(() => result.current.fs.setCode('my words'))
  disk.text = 'agent v2'
  await act(async () => { result.current.touch(2) })
  expect(result.current.fs.code).toBe('my words')
  await act(async () => { result.current.fs.setCode('v1') })
  expect(result.current.fs.code).toBe('agent v2')
  expect(result.current.fs.isDirty).toBe(false)
})

it('lets the user decline loading disk text and dismiss the notice while keeping their words', async () => {
  const { result, disk } = await mount()
  act(() => result.current.fs.setCode('my words'))
  disk.text = 'agent v2'
  await act(async () => { result.current.touch(2) })
  expect(result.current.fs.diskChanged).toBe(true)
  await act(async () => { await result.current.fs.loadDiskText() })
  expect(asked).toHaveBeenCalledTimes(1)
  expect(result.current.fs.code).toBe('my words')
  act(() => result.current.fs.keepMine())
  expect(result.current.fs.diskChanged).toBe(false)
  await act(async () => { expect(await result.current.fs.saveFile()).toBe(false) })
  expect(asked).toHaveBeenCalledTimes(2)
  expect(disk.text).toBe('agent v2')
})

it('lets the user load disk text after confirming the discard', async () => {
  const { result, disk } = await mount()
  act(() => result.current.fs.setCode('my words'))
  disk.text = 'agent v2'
  await act(async () => { result.current.touch(2) })
  expect(result.current.fs.diskChanged).toBe(true)
  asked.mockResolvedValue(true)
  await act(async () => { await result.current.fs.loadDiskText() })
  expect(asked).toHaveBeenCalledTimes(1)
  expect(result.current.fs.code).toBe('agent v2')
  expect(result.current.fs.diskChanged).toBe(false)
})

it.each([true, false])('asks before saving over a disk write, with agent event %s', async seen => {
  const { result, disk } = await mount()
  act(() => result.current.fs.setCode('my words'))
  disk.text = 'agent v2'
  if (seen) await act(async () => { result.current.touch(2) })
  await act(async () => { expect(await result.current.fs.saveFile()).toBe(false) })
  expect(asked.mock.calls[0]?.[0]).toContain('A.cs')
  expect(disk.text).toBe('agent v2')
  expect(result.current.fs.code).toBe('my words')
  asked.mockResolvedValue(true)
  await act(async () => { expect(await result.current.fs.saveFile()).toBe(true) })
  expect(disk.text).toBe('my words')
  expect(result.current.fs.code).toBe('my words')
  expect(result.current.fs.isDirty).toBe(false)
})

it('does not let a quiet read take ownership from a pending file click', async () => {
  const { result, disk } = await mount()
  const slow = deferred()
  disk.b = slow.promise
  disk.text = 'agent v2'
  act(() => { void result.current.fs.openFile(B) })
  await act(async () => { result.current.touch(2) })
  await act(async () => { slow.resolve() })
  expect(result.current.fs.openedFilePath).toBe(B)
  expect(result.current.fs.code).toBe('B')
})

it.each(['closeFile', 'openFilePicker'] as const)('%s asks and leaves the buffer open on decline', async action => {
  const { result } = await mount()
  act(() => result.current.fs.setCode('my words'))
  await act(async () => { await result.current.fs[action]() })
  expect(asked).toHaveBeenCalledTimes(1)
  expect(result.current.fs.openedFilePath).toBe(A)
  expect(result.current.fs.code).toBe('my words')
})

it('stops git status calls while hidden and refreshes once on visibility', async () => {
  vi.useFakeTimers()
  let hidden = false
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
  await mount()
  const calls = () => invoke.mock.calls.filter(([name]) => name === 'git-status').length
  const initial = calls()
  expect(initial).toBeGreaterThan(0)
  hidden = true
  act(() => document.dispatchEvent(new Event('visibilitychange')))
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
  expect(calls()).toBe(initial)
  hidden = false
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  expect(calls()).toBe(initial + 1)
})
