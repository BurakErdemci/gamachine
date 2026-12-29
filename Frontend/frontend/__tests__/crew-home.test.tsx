import React from 'react'
import axios from 'axios'
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterAll, afterEach, beforeEach, expect, it, vi } from 'vitest'
import { markTourDone } from '../renderer/lib/guide/storage'

// The whole Home tree is loaded and drawn here: on a busy machine that takes longer than the usual second.
vi.setConfig({ testTimeout: 60_000 })
configure({ asyncUtilTimeout: 15_000 })
afterAll(() => configure({ asyncUtilTimeout: 1000 }))

vi.mock('@monaco-editor/react', () => ({
  default: () => null, DiffEditor: () => null, Editor: () => null,
  loader: { config: () => {}, init: () => Promise.resolve({}) },
}))
vi.mock('axios', () => {
  const offline = vi.fn(async () => { throw new Error('No response fixture') })
  return {
    default: {
      get: vi.fn(), post: vi.fn(), put: offline, delete: offline, patch: offline,
      defaults: { headers: { common: {} } }, isAxiosError: () => false,
    },
    isAxiosError: () => false,
  }
})
vi.mock('../renderer/hooks/home/useFileSystem', async importOriginal => {
  const actual = await importOriginal<typeof import('../renderer/hooks/home/useFileSystem')>()
  const useFileSystem: typeof actual.useFileSystem = (...args) => ({
    ...actual.useFileSystem(...args), workspacePath: '/ws', savedWorkspacePath: '/ws',
  })
  return { ...actual, useFileSystem }
})

const chat = 7
const date = '2026-12-23T12:00:00Z'
const row = (id: number, name: string) => ({
  id, child_conv: 40 + id, parent_conv: chat, name, status: 'running', progress: { phase: 'thinking' },
})
const builder = row(1, 'Builder')
const reviewer = row(2, 'Reviewer')
const overviewOnly = row(3, 'Overview only')
const question = 'Which report should the reviewer write?'

async function openHome({ overview = [builder, reviewer], pending = {} }: {
  overview?: ReturnType<typeof row>[]
  pending?: Record<string, unknown>
} = {}) {
  vi.mocked(axios.get).mockImplementation(async (url: string) => {
    switch (url.replace('http://test', '')) {
      case '/conversations/1': return { data: [{ id: chat, title: 'Main chat', parent_id: null, created_at: date, updated_at: date }] }
      case '/conversations/7/messages': return { data: [{ id: 70, role: 'user', content: 'Check the report', timestamp: date }] }
      case '/subagents/list?conversation_id=7': return { data: { agents: [builder, reviewer] } }
      case '/subagents/overview': return { data: { agents: overview } }
      case '/available-models': return { data: { local: [], cloud: [], subscription: [] } }
      case '/mcp-pending': return { data: { pending } }
      default: return { data: [] }
    }
  })
  vi.mocked(axios.post).mockResolvedValue({ data: {} })
  Element.prototype.scrollIntoView = vi.fn()
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 404 })))
  vi.stubGlobal('ipc', {
    invoke: async (channel: string) => {
      if (channel === 'get-backend-base-url') return 'http://test'
      if (channel === 'app-token-get') return 'token'
      if (channel === 'remote-control') return { ok: false, code: 'no_desktop' }
    },
    on: () => () => {},
  })
  const Home = (await import('../renderer/pages/home')).default
  render(<Home />)
  fireEvent.click(await screen.findByTestId('conv-row-7'))
  await screen.findByText('Check the report')
}

// About three seconds in, the first-launch tour leaves the open chat: a slow machine was still in it.
beforeEach(() => markTourDone())
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals() })

it('T1 sends the Stop POST from the crew view of the open chat', async () => {
  await openHome()
  // The robot itself: the pill leads to the robots, not to the crew's screen, once they stand in the chat.
  const cell = await screen.findByTestId(`crew-cell-${builder.id}`)
  const bot = await waitFor(() => {
    const button = cell.querySelector<HTMLButtonElement>('.crew-bot')
    expect(button).not.toBeNull()
    return button!
  })
  fireEvent.click(bot)
  const crew = await screen.findByTestId('crew-screen')
  const place = await waitFor(() => {
    const button = crew.querySelector<HTMLButtonElement>(`.cs-place[data-id="${builder.id}"] button`)
    expect(button).not.toBeNull()
    return button!
  })
  fireEvent.click(place)
  fireEvent.click(await within(crew).findByTestId('crew-stop'))
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith(
    'http://test/subagents/stop', { conversation_id: chat, agent_id: builder.id },
    { headers: { 'X-Session-Token': 'token' } },
  ))
})

it('T2 keeps Reviewer’s pending approval out of Builder’s conversation', async () => {
  await openHome({ pending: {
    'review-question': {
      kind: 'question', tool: 'AskUserQuestion', conversation_id: reviewer.child_conv,
      parent_conversation_id: chat, agent_label: 'Reviewer',
      questions: [{ question, options: [{ label: 'Summary', description: 'Only the findings' }] }],
    },
  } })
  await screen.findByText(question)
  fireEvent.click(await screen.findByTestId('branch-1'))
  const room = await screen.findByTestId('helper-room')
  expect(room.getAttribute('aria-label')).toBe(builder.name)
  expect(room.querySelector('.hroom-card')).toBeNull()
}, 30_000)

it('T3 shows the open chat’s list in the sidebar when the overview disagrees', async () => {
  await openHome({ overview: [overviewOnly] })
  await waitFor(() => {
    expect(screen.getByTestId('branch-1').textContent).toContain(builder.name)
    expect(screen.getByTestId('branch-2').textContent).toContain(reviewer.name)
    expect(screen.queryByTestId('branch-3')).toBeNull()
  })
}, 30_000)
