import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ComputerUsePage } from '../renderer/components/home/settings/ComputerUsePage'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'

/** Settings > Bilgisayar: the light frame is on unless turned off, and main keeps the choice. */
let frameOn: boolean
let refuse: boolean
const saved = vi.fn()
const invoke = vi.fn(async (channel: string, req: any) => {
  if (channel !== 'computer-use-live') return { available: true, running: false, platform: 'win32', settings: { enabled: true, grants: [] }, permissions: {} }
  if (req.op === 'status') return { active: false, frameOn }
  if (req.op === 'frame-on' && !refuse) { frameOn = req.visible; return { frameOn } }
  return { error: 'no' }
})

beforeEach(() => {
  aktifDilAyarla('tr')
  frameOn = true
  refuse = false
  saved.mockClear()
  ;(window as any).ipc = { invoke }
})
afterEach(() => { cleanup(); delete (window as any).ipc })

const box = () => screen.getByTestId('cu-frame-switch')
const on = () => box().getAttribute('aria-checked') ?? String((box() as HTMLInputElement).checked)

describe('the light frame setting', () => {
  it('is on, goes off, and says what still shows', async () => {
    render(<ComputerUsePage saved={saved} />)
    expect(on()).toBe('true')
    expect(screen.getByTestId('cu-frame-row').textContent).toContain(cevir('cu.set.frameOn'))
    fireEvent.click(box())
    await waitFor(() => expect(on()).toBe('false'))
    expect(invoke).toHaveBeenCalledWith('computer-use-live', { op: 'frame-on', visible: false })
    expect(screen.getByTestId('cu-frame-row').textContent).toContain(cevir('cu.set.frameOff'))
    expect(saved).toHaveBeenCalledTimes(1)
  })
  it('shows what main has kept', async () => {
    frameOn = false
    render(<ComputerUsePage saved={saved} />)
    await waitFor(() => expect(on()).toBe('false'))
  })
  it('does not move when main did not take it', async () => {
    refuse = true
    render(<ComputerUsePage saved={saved} />)
    fireEvent.click(box())
    await waitFor(() => expect(screen.getByTestId('cu-msg')).toBeTruthy())
    expect(on()).toBe('true')
    expect(saved).not.toHaveBeenCalled()
  })
})
