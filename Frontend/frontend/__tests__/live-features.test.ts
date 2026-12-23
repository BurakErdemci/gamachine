// @vitest-environment jsdom
import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLiveFeatures } from '../renderer/lib/liveFeatures'

const STATUS = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('../renderer/lib/computerUse', () => ({
  computerUseStatus: STATUS.read,
  isComputerUseError: (v: any) => typeof v?.error === 'string',
}))

const on = { available: true, settings: { enabled: true } }
const settle = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

describe('useLiveFeatures', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { cleanup(); vi.useRealTimers(); delete (window as any).ipc; STATUS.read.mockReset() })

  it('asks again while the local server is still starting', async () => {
    const invoke = vi.fn().mockResolvedValueOnce({ error: 'Browser settings request failed.' }).mockResolvedValue({ enabled: true })
    ;(window as any).ipc = { invoke }
    STATUS.read.mockResolvedValueOnce({ error: 'starting' }).mockResolvedValue(on)
    const { result } = renderHook(() => useLiveFeatures())
    await settle(0)
    expect(result.current).toEqual({ computer: false, browser: false })
    await settle(1600)
    expect(result.current).toEqual({ computer: true, browser: true })
    await settle(10_000)
    expect(invoke).toHaveBeenCalledTimes(2)
  })

  it('does not ask again when a switch is simply off, or without the desktop app', async () => {
    const invoke = vi.fn().mockResolvedValue({ enabled: false })
    ;(window as any).ipc = { invoke }
    STATUS.read.mockResolvedValue({ error: 'no_desktop' })
    renderHook(() => useLiveFeatures())
    await settle(10_000)
    expect(invoke).toHaveBeenCalledTimes(1)
  })
})
