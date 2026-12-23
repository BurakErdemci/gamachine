/** `script_progress` finds its running step by the tool id and stays with it (hooks/home/useChat.ts). */
import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'

vi.mock('axios', () => {
  const answer = vi.fn(async () => ({ data: [] }))
  return { default: { post: answer, get: answer, delete: answer, put: answer } }
})
import { useChat } from '../renderer/hooks/home/useChat'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('goes to the step it names, and to no other', async () => {
  let push: (event: object) => void = () => {}
  const body = new ReadableStream({ start: c => { push = event => c.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`)) } })
  vi.stubGlobal('fetch', vi.fn((url: string) => String(url).endsWith('/chat-stream') ? Promise.resolve({ ok: true, body })
    : String(url).includes('/wake-stream') ? new Promise(() => {}) : Promise.resolve({ ok: true, status: 200, json: async () => ({}) })))
  const { result } = renderHook(() => useChat('http://x', { id: 1, name: 'b', sessionToken: 't' } as any, { provider_type: 'subscription', model_name: 'claude' } as any, '/ws', vi.fn(), vi.fn(), (n: string) => n))
  const flush = () => act(async () => { await new Promise(r => setTimeout(r, 20)) })
  await act(async () => { await result.current.selectConversation({ id: 1 } as any) })
  act(() => { void result.current.sendMessage('oyna', '', 'tr', 'auto', 'medium', vi.fn(), vi.fn()) })
  await flush()
  const script = (tool_id: string) => ({ type: 'tool_call', tool: 'mcp__gamachineScript__run_script', tool_id, arguments: { code: 'play_step' } })
  push(script('a')); push(script('b'))
  const shots = [{ path: '/g/Library/GamachineCaptures/a.png', frame: 60 }]
  push({ type: 'script_progress', tool_id: 'b', calls: 2, frames: 60, errors: null, shots })
  push({ type: 'script_progress', tool_id: 'c', calls: 9, frames: 9, errors: 9, shots: [] })
  await flush()
  const steps = result.current.messages.at(-1)!.tool_calls!
  expect(steps.map(s => s.progress)).toEqual([undefined, { calls: 2, frames: 60, errors: null, shots }])
})
