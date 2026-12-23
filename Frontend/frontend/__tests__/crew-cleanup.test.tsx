import React from 'react'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import axios from 'axios'
import { CrewBranches, useCrewGroup } from '../renderer/components/home/CrewBranches'
import { HelperPane } from '../renderer/components/home/HelperPane'
import { GeneralPage, HelperRetentionContext } from '../renderer/components/home/settings/SettingsPages'
import { useCrewTree } from '../renderer/hooks/home/useCrewTree'
import type { Helper } from '../renderer/hooks/home/useHelpers'
import { CrewStore, saveCrewChoice } from '../renderer/lib/crewTree'

const noop = () => {}
const helper = (id: number, extra: Partial<Helper> = {}): Helper => ({
  agent_id: String(id), parent_conv: 7, chat_id: 100 + id,
  name: 'Review ' + id, model_name: 'gpt-6-luna', status: 'done', ...extra,
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  localStorage.clear()
})

function Branches({ store }: { store: CrewStore }) {
  const group = useCrewGroup({ store, chats: '7', root: 7, here: true, held: false })
  return <CrewBranches id="crew-cleanup" group={group} active={null} onOpen={noop} />
}

describe('older crew branches', () => {
  it('keeps the old rows folded until requested, and loads another page with the returned cursor', async () => {
    const store = new CrewStore()
    store.putAll([helper(1)], { 7: 2 })
    const load = vi.fn()
      .mockResolvedValueOnce({ helpers: [helper(3, { older: true })], cursor: 'previous' })
      .mockResolvedValueOnce({ helpers: [helper(2, { older: true })], cursor: null })
    store.loadOlder = load
    render(<Branches store={store} />)

    expect(screen.queryByTestId('branch-3')).toBeNull()
    // Folded, the line only counts: the older ones are offered once the group is open.
    if (!screen.queryByRole('button', { name: '+2 eski' })) fireEvent.click(screen.getByTestId('crew-cleanup-line'))
    fireEvent.click(await screen.findByRole('button', { name: '+2 eski' }))
    expect(await screen.findByTestId('branch-3')).toBeTruthy()
    expect(load).toHaveBeenNthCalledWith(1, 7, undefined)
    fireEvent.click(screen.getByRole('button', { name: '+1 eski' }))
    expect(await screen.findByTestId('branch-2')).toBeTruthy()
    expect(load).toHaveBeenNthCalledWith(2, 7, 'previous')
    expect(screen.queryByRole('button', { name: '+1 eski' })).toBeNull()
  })

  it('ignores an older page that was already in flight when the user cleared finished helpers', async () => {
    const store = new CrewStore()
    store.putAll([], { 7: 1 })
    let respond!: () => void
    store.loadOlder = () => new Promise(resolve => {
      respond = () => resolve({ helpers: [helper(3, { older: true })], cursor: null })
    })
    const page = store.moreOlder(7)
    store.hide(7, [], true)
    expect(store.olderRemaining(7)).toBe(0)
    store.putAll([], {})
    store.settleHide(7, ['3'], true)
    store.settleHide(7, [], false)
    respond()
    await page
    expect(store.get(7)).toHaveLength(0)
  })

  it('offers the fold action and a keyboard-focusable action only on eligible helper rows', () => {
    const store = new CrewStore()
    const action = vi.fn(async () => {})
    store.clearFinished = action
    store.put(7, [helper(1), helper(2, { status: 'running' }), helper(3, { protected: true })])
    saveCrewChoice(7, 'open')
    render(<Branches store={store} />)
    const first = screen.getByRole('button', { name: 'Review 1 adlı alt ajanı temizle' })
    first.focus()
    expect(document.activeElement).toBe(first)
    expect(first.tabIndex).toBe(0)
    fireEvent.click(first)
    expect(action).toHaveBeenCalledWith([7], expect.objectContaining({ agent_id: '1' }))
    expect(screen.queryByRole('button', { name: /Review [23] adl/ })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Bitenleri temizle' }))
    expect(action).toHaveBeenLastCalledWith([7], undefined)
  })

  it('hides a helper before dismissal responds and sends undo for the matching batch', async () => {
    const selected = helper(1)
    const kept = helper(2, { protected: true })
    let cleared = false
    let respond!: () => void
    const get = vi.fn(async () => ({ data: { agents: cleared ? [kept] : [selected, kept], older: {} } }))
    const post = vi.fn((url: string) => {
      if (url.endsWith('/dismiss')) return new Promise(resolve => {
        respond = () => { cleared = true; resolve({ data: { dismissed: 1, agent_ids: [1], dismissed_at: 42 } }) }
      })
      cleared = false
      return Promise.resolve({ data: { restored: 1 } })
    })
    const onDismissed = vi.fn()
    const http = { get, post }
    const { result } = renderHook(() => useCrewTree({
      API: 'http://test', token: 'token', chat: 7, status: {}, chats: 1, http, onDismissed,
    }))
    await waitFor(() => expect(result.current.store.get(7)).toHaveLength(2))
    let work: Promise<void> | undefined
    act(() => { work = result.current.store.clearFinished?.([7], selected) })
    expect(result.current.store.get(7).map(h => h.agent_id)).toEqual(['2'])
    await act(async () => { respond(); await work })
    await act(async () => { onDismissed.mock.calls[0][0]() })
    expect(post).toHaveBeenLastCalledWith('http://test/subagents/restore', {
      conversation_id: 7, agent_id: '1', dismissed_at: 42,
    }, { headers: { 'X-Session-Token': 'token' } })
    await waitFor(() => expect(result.current.store.get(7)).toHaveLength(2))
  })

  it('loads the saved result of a compacted helper without asking for deleted steps', async () => {
    const get = vi.fn(async () => ({ data: { agent: helper(1, { compacted_at: 100, last_result: 'Saved result' }) } }))
    render(<HelperPane API="http://test" parentId={7} helper={helper(1, { compacted_at: 100 })}
      http={{ get }} onStop={noop} />)
    expect(screen.getByTestId('helper-cleaned')).toBeTruthy()
    expect(await screen.findByText('Saved result')).toBeTruthy()
    expect(screen.getByText('gpt-6-luna')).toBeTruthy()
    expect(screen.queryByTestId('helper-pane-stop')).toBeNull()
    expect(get.mock.calls).toEqual([['http://test/subagents/list?conversation_id=7&agent_id=1']])
  })
})

describe('helper retention in chat settings', () => {
  const page = (readOnly: boolean) => (
    <HelperRetentionContext.Provider value={{ api: 'http://test', token: 't', readOnly }}>
      <GeneralPage lang="tr" onLangChange={noop} autoTitles autoTitlesSaving={false}
        dictationAutoLang={false} dictationAutoLangSaving={false} saved={noop} />
    </HelperRetentionContext.Provider>
  )

  it('loads the saved period and posts the selected choice on desktop', async () => {
    const get = vi.spyOn(axios, 'get').mockResolvedValue({ data: { days: 90 } })
    const post = vi.spyOn(axios, 'post').mockResolvedValue({ data: { days: 0 } })
    render(page(false))
    const input = screen.getByRole('combobox') as HTMLSelectElement
    await waitFor(() => expect(input.value).toBe('90'))
    expect(input.options.length).toBe(4)
    expect(get).toHaveBeenCalledWith('http://test/subagents/retention', { headers: { 'X-Session-Token': 't' } })
    fireEvent.change(input, { target: { value: '0' } })
    await waitFor(() => expect(input.value).toBe('0'))
    expect(post).toHaveBeenCalledWith('http://test/subagents/retention', { days: 0 }, { headers: { 'X-Session-Token': 't' } })
  })

  it('shows the setting without letting the remote renderer change it', async () => {
    vi.spyOn(axios, 'get').mockResolvedValue({ data: { days: 7 } })
    const post = vi.spyOn(axios, 'post')
    render(page(true))
    const input = screen.getByRole('combobox') as HTMLSelectElement
    await waitFor(() => expect(input.value).toBe('7'))
    expect(input.disabled).toBe(true)
    fireEvent.change(input, { target: { value: '30' } })
    expect(post).not.toHaveBeenCalled()
  })
})
