import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { TeamSection } from '../renderer/components/home/TeamSection'
import { aktifDilAyarla } from '../renderer/lib/i18n'
import { createTeamLink, type TeamBoardEntry, type TeamStatus } from '../renderer/lib/teamLink'

const API = 'http://desktop.local'
const TOKEN = 'test-token'
const HUB_ENTRY: TeamBoardEntry = {
  id: 1, side: 'hub', owner_name: 'Ada', chat_id: 41, chat_title: 'Main scene',
  doing: 'Moving lights', paths: ['Assets/Main.unity', 'Assets/Lighting'],
  updated_at: '2026-12-16T11:58:00Z',
}
const PEER_ENTRY: TeamBoardEntry = {
  id: 2, side: 'peer', owner_name: 'Deniz', chat_id: 42, chat_title: 'UI prefabs',
  doing: 'Updating menus', paths: ['Assets/Menu.prefab'], updated_at: '2026-12-16T11:55:00Z',
}

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status })
const request = vi.fn<(url: string, init: RequestInit) => Promise<Response>>()
const invoke = vi.fn()
const calls = (path: string, method: string) => request.mock.calls
  .filter(([url, init]) => url === `${API}${path}` && init.method === method)
  .map(([, init]) => init)
const show = () => render(<TeamSection api={API} token={TOKEN} projects={[]} />)

let status: TeamStatus
let entries: TeamBoardEntry[]
let boardFailed: boolean
let releaseFailed: boolean

beforeEach(() => {
  aktifDilAyarla('en')
  status = { state: 'online', role: 'hub', teammate: 'Lin', project: 'Island' }
  entries = [HUB_ENTRY, PEER_ENTRY]
  boardFailed = false
  releaseFailed = false
  request.mockReset().mockImplementation(async (url, init) => {
    switch (`${init.method} ${url.slice(API.length)}`) {
      case 'GET /team/status': return json(status)
      case 'GET /team/auto-wake': return json({ enabled: true })
      case 'GET /team/board':
        return boardFailed ? json({ detail: { code: 'offline' } }, 503) : json({ state: status.state, entries, rev: 1 })
      default: throw new Error(`Unexpected team call: ${init.method} ${url}`)
    }
  })
  invoke.mockReset().mockImplementation(async (channel, action, body) => {
    if (channel !== 'team-link' || action !== 'release') throw new Error(action)
    if (releaseFailed) return { ok: false, status: 403, code: 'not_allowed' }
    entries = entries.filter(entry => entry.side !== status.role || entry.chat_id !== body.conversation_id)
    return { ok: true, data: { status: 'released', entry: null } }
  })
  vi.stubGlobal('ipc', { invoke })
  vi.stubGlobal('fetch', request)
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  aktifDilAyarla('tr')
})

describe('team board in settings', () => {
  it.each([
    { side: 'hub', own: 0, other: 1 },
    { side: 'peer', own: 1, other: 0 },
  ] as const)('shows both sides and lets the $side release only its own entry', async ({ side, own, other }) => {
    status.role = side
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-16T12:00:00Z'))
    show()
    const board = within(await screen.findByRole('region', { name: 'Board' }))
    const rows = (await board.findAllByTestId('team-board-entry')).map(row => within(row))
    expect(rows).toHaveLength(2)
    expect(rows[0].getByText('Ada')).toBeTruthy()
    expect(rows[0].getByText('Main scene')).toBeTruthy()
    expect(rows[0].getByText('Moving lights')).toBeTruthy()
    expect(rows[0].getByText('Assets/Main.unity, Assets/Lighting')).toBeTruthy()
    expect(rows[0].getByText('2 minutes ago').getAttribute('datetime')).toBe(HUB_ENTRY.updated_at)
    expect(rows[1].getByText('Deniz')).toBeTruthy()
    expect(rows[own].getByRole('button', { name: 'Release' })).toBeTruthy()
    expect(rows[other].queryByRole('button', { name: 'Release' })).toBeNull()
    expect(calls('/team/board', 'GET')[0]?.headers).toMatchObject({ 'X-Session-Token': TOKEN })
  })

  it('releases the whole entry by conversation ID and refreshes the rows', async () => {
    show()
    fireEvent.click(await screen.findByRole('button', { name: 'Release' }))
    await waitFor(() => expect(screen.queryByText('Main scene')).toBeNull())
    expect(invoke).toHaveBeenCalledWith('team-link', 'release', {
      conversation_id: HUB_ENTRY.chat_id, paths: undefined,
    })
    expect(calls('/team/board', 'GET')).toHaveLength(2)
    expect(screen.getByText('UI prefabs')).toBeTruthy()
  })

  it('passes optional paths when releasing part of an entry', async () => {
    const paths = ['Assets/Main.unity']
    await createTeamLink(API, TOKEN).releaseBoardEntry(HUB_ENTRY.chat_id, paths)
    expect(invoke).toHaveBeenCalledWith('team-link', 'release', {
      conversation_id: HUB_ENTRY.chat_id, paths,
    })
  })

  it('shows the Turkish empty state and advisory sentence', async () => {
    aktifDilAyarla('tr')
    entries = []
    show()
    expect(await screen.findByText('Pano boş. Ajanlar dosya ayırınca burada görünür.')).toBeTruthy()
    expect(screen.getByText('Pano uyarı amaçlıdır; dosya yazmayı engellemez.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Bırak' })).toBeNull()
  })

  it('does not open the board while the team is unlinked', async () => {
    status = { state: 'off' }
    show()
    await screen.findByRole('button', { name: 'Invite' })
    expect(screen.queryByRole('region', { name: 'Board' })).toBeNull()
    expect(calls('/team/board', 'GET')).toHaveLength(0)
  })

  it('refreshes after 15 seconds and clears polling on unmount', async () => {
    vi.useFakeTimers()
    const clear = vi.spyOn(globalThis, 'clearInterval')
    const view = show()
    await act(async () => {})
    expect(calls('/team/board', 'GET')).toHaveLength(1)

    entries = [PEER_ENTRY]
    await act(async () => { await vi.advanceTimersByTimeAsync(14_999) })
    expect(calls('/team/board', 'GET')).toHaveLength(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(calls('/team/board', 'GET')).toHaveLength(2)
    expect(screen.queryByText('Main scene')).toBeNull()
    expect(screen.getByText('UI prefabs')).toBeTruthy()

    view.unmount()
    expect(clear).toHaveBeenCalledOnce()
    expect(calls('/team/board', 'GET')[1]?.signal?.aborted).toBe(true)
    await vi.advanceTimersByTimeAsync(15_000)
    expect(calls('/team/board', 'GET')).toHaveLength(2)
  })

  it('shows a single error line when loading fails', async () => {
    boardFailed = true
    show()
    const board = within(await screen.findByRole('region', { name: 'Board' }))
    expect((await board.findByRole('alert')).textContent).toBe('The board couldn’t be loaded.')
    expect(board.queryByText('The board is empty. Files will appear here when agents claim them.')).toBeNull()
  })

  it('keeps the entry available for retry when release fails', async () => {
    releaseFailed = true
    show()
    const release = await screen.findByRole<HTMLButtonElement>('button', { name: 'Release' })
    fireEvent.click(release)
    expect((await screen.findByRole('alert')).textContent).toBe('The board entry couldn’t be released.')
    expect(screen.getByText('Main scene')).toBeTruthy()
    expect(release.disabled).toBe(false)
  })
})
