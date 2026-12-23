import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import axios from 'axios'
import { useChat } from '../renderer/hooks/home/useChat'
import { useDesk } from '../renderer/hooks/home/useDesk'
import { useHelpers } from '../renderer/hooks/home/useHelpers'
import { chatWork, WorkBook } from '../renderer/lib/chatWork'
import type { AIConfig, Message } from '../renderer/components/home/types'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))

const P = '/project-a'
const B = '/project-b'
const FILE = P + '/A.cs'
const user = { id: 1, name: 'User', sessionToken: 'token' }
const config = { provider_type: 'api', model_name: 'test' } as AIConfig
const noop = () => {}
const helper = {
  agent_id: 'helper', chat_id: 10, parent_conv: 1, name: 'Helper', status: 'done',
  progress: { last_steps: [{ tool: 'Edit', target: FILE, ok: true }] },
}

beforeEach(() => chatWork.keep([]))

it.each([FILE, 'A.cs'])('records %s under the chat and project where the turn started', async file => {
  vi.mocked(axios.get).mockResolvedValue({ data: [] })
  const { result, rerender } = renderHook(({ workspace }) =>
    useChat('', user, config, workspace, noop, noop, name => name),
  { initialProps: { workspace: P } })
  act(() => {
    result.current.setActiveConvId(1)
    result.current.setLoading(true)
    result.current.setMessages([{
      id: 17, role: 'assistant', content: '', timestamp: '', smells: [],
      tool_calls: [{ tool: 'Edit', success: true, args: { file_path: file, old_string: 'before', new_string: 'after' } }],
    }])
  })
  expect(result.current.loading).toBe(true)
  rerender({ workspace: B })
  act(() => {
    result.current.setLoading(false)
    result.current.setActiveConvId(2)
  })
  expect(chatWork.lay(1, P).files.map(f => f.path)).toEqual([FILE])
  expect(chatWork.lay(1, B).files).toEqual([])
  expect(chatWork.get(2)).toBeNull()
})

it('never attributes a helper to the next chat, even in the first render', async () => {
  const book = new WorkBook()
  const http = {
    get: async (url: string) => ({ data: { agents: url.endsWith('=1') ? [helper] : [] } }),
    post: async () => { throw new Error('Unexpected POST') },
  }
  const seen = new Map<number, string[][]>()
  const { rerender } = renderHook(({ chat }) => {
    const { helpers } = useHelpers({ API: 'http://example.invalid', conversationId: chat, http })
    const desk = useDesk({ chat, project: P, messages: [], loading: false, helpers, book })
    seen.set(chat, [...(seen.get(chat) ?? []), desk.files.map(f => f.path)])
    return desk
  }, { initialProps: { chat: 1 } })
  await act(async () => {})
  expect(book.get(1)?.files.map(f => f.path)).toEqual([FILE])
  await act(async () => { rerender({ chat: 2 }) })
  expect(seen.get(2)?.flat()).toEqual([])
  expect(book.get(2)).toBeNull()
  expect(new WorkBook().get(2)).toBeNull()
})

it('does not read the results of old steps again for streamed text', () => {
  let reads = 0
  const steps = Array.from({ length: 400 }, (_, i) => ({
    tool: 'Read', id: String(i), get success() { reads++; return true },
  }))
  const book = new WorkBook()
  const { rerender } = renderHook(({ content }) => {
    const messages: Message[] = [{ id: 1, role: 'assistant', content, timestamp: '', smells: [], tool_calls: steps }]
    return useDesk({ chat: 1, project: P, messages, loading: true, helpers: [], book })
  }, { initialProps: { content: '' } })
  reads = 0
  for (let i = 1; i <= 25; i++) rerender({ content: 'a'.repeat(i) })
  expect(reads).toBe(0)
})
