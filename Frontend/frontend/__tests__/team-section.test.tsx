import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { TeamSection } from '../renderer/components/home/TeamSection'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'
import { createTeamLink, teamErrorKey, type TeamStatus } from '../renderer/lib/teamLink'
import { confirmDialog } from '../renderer/components/ui/ConfirmDialog'

vi.mock('../renderer/components/ui/ConfirmDialog', () => ({ confirmDialog: vi.fn() }))

const API = 'http://desktop.local'
const TOKEN = 'test-token'
const LINK = 'https://team.example/p#invite'
const PROJECT = { backendPath: 'projects/Island', name: 'Island' }
const OFF: TeamStatus = { state: 'off' }
const ONLINE: TeamStatus = { state: 'online', role: 'hub', teammate: 'Deniz', project: 'Island' }
const PENDING = { device_name: 'Deniz', sas: '0123', source: 'team', expires_at: Date.now() + 60_000 }

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status })
const request = vi.fn<(url: string, init: RequestInit) => Promise<Response>>()
const invoke = vi.fn()
let status: TeamStatus
let pending: typeof PENDING | null
let inviteError: string | null
let autoWake: boolean

beforeEach(() => {
  aktifDilAyarla('en')
  status = OFF
  pending = null
  inviteError = null
  autoWake = true
  vi.mocked(confirmDialog).mockReset()
  request.mockReset().mockImplementation(async (url, init) => {
    const path = url.slice(API.length)
    switch (`${init.method} ${path}`) {
      case 'GET /team/status': return json(status)
      case 'GET /team/auto-wake': return json({ enabled: autoWake })
      case 'GET /team/pending': return json({ pending })
      default: throw new Error(`Unexpected team call: ${init.method} ${path}`)
    }
  })
  invoke.mockReset().mockImplementation(async (channel, action, arg) => {
    if (channel !== 'team-link') throw new Error(channel)
    switch (action) {
      case 'set-auto-wake':
        autoWake = arg
        return { ok: true, data: { enabled: autoWake } }
      case 'invite': return inviteError ? { ok: false, status: 409, code: inviteError } : { ok: true, data: { link: LINK } }
      case 'approve':
        pending = null
        status = ONLINE
        return { ok: true, data: { device: { name: 'Deniz' } } }
      case 'reject':
        pending = null
        return { ok: true, data: { rejected: true } }
      case 'join': return { ok: true, data: { sas: '0123' } }
      case 'unlink':
        status = OFF
        return { ok: true, data: undefined }
      default: throw new Error(action)
    }
  })
  vi.stubGlobal('ipc', { invoke })
  vi.stubGlobal('fetch', request)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  aktifDilAyarla('tr')
})

const show = (props: Partial<React.ComponentProps<typeof TeamSection>> = {}) => render(
  <TeamSection api={API} token={TOKEN} projects={[PROJECT]} statusPollMs={30} pendingPollMs={20} {...props} />,
)

const called = (path: string, method: string) => request.mock.calls.find(([url, init]) => url === `${API}${path}` && init.method === method)?.[1]
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement
const pickProject = () => fireEvent.change(screen.getByRole('combobox', { name: 'Choose a project' }), { target: { value: PROJECT.backendPath } })

async function startInvite() {
  fireEvent.click(await screen.findByRole('button', { name: 'Invite' }))
  pickProject()
  fireEvent.click(button('Create invite link'))
}

describe('team settings', () => {
  it('offers invite and join while unlinked and authenticates status requests', async () => {
    show()
    await screen.findByText('Invite a teammate')
    expect(button('Invite').disabled).toBe(false)
    expect(button('Join').disabled).toBe(false)
    expect(called('/team/status', 'GET')?.headers).toMatchObject({ 'X-Session-Token': TOKEN })
    fireEvent.click(button('Invite'))
    expect(button('Create invite link').disabled).toBe(true)
    expect(screen.getByRole('option', { name: 'Island' })).toBeTruthy()
  })

  it('explains remote control is required for invites and still offers joining', async () => {
    show({ remoteEnabled: false })
    await screen.findByText('Turn on remote control to invite a teammate.')
    expect(button('Invite').disabled).toBe(true)
    expect(button('Join').disabled).toBe(false)
    expect(called('/team/invite', 'POST')).toBeUndefined()
    expect(invoke).not.toHaveBeenCalled()
  })

  it('explains remote_off when remote control is turned off before submission', async () => {
    inviteError = 'remote_off'
    show()
    await startInvite()
    expect((await screen.findByRole('alert')).textContent).toBe('Turn on remote control to invite a teammate.')
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('creates a project invite, renders its QR code, copies the link and approves its pending code', async () => {
    const writeText = vi.fn(async () => {})
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    show()
    await startInvite()
    expect(await screen.findByRole('img', { name: 'Team invite QR code' })).toBeTruthy()
    expect(screen.getByText(LINK)).toBeTruthy()
    expect(invoke).toHaveBeenCalledWith('team-link', 'invite', PROJECT.backendPath)
    expect(called('/team/invite', 'POST')).toBeUndefined()
    fireEvent.click(button('Copy link'))
    await screen.findByText('Copied')
    expect(writeText).toHaveBeenCalledWith(LINK)
    pending = PENDING
    expect(await screen.findByText('0123')).toBeTruthy()
    fireEvent.click(button('Approve'))
    await screen.findByText('Deniz')
    expect(invoke).toHaveBeenCalledWith('team-link', 'approve', undefined)
    expect(screen.queryByText('0123')).toBeNull()
  })

  it('rejects a pending invite and returns to the two actions', async () => {
    show()
    await startInvite()
    pending = PENDING
    fireEvent.click(await screen.findByRole('button', { name: 'Reject' }))
    await screen.findByRole('button', { name: 'Invite' })
    expect(invoke).toHaveBeenCalledWith('team-link', 'reject', undefined)
    expect(screen.queryByText('0123')).toBeNull()
  })

  it('joins with a pasted link, project and name, then keeps the code visible until approval', async () => {
    show()
    fireEvent.click(await screen.findByRole('button', { name: 'Join' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Invite link' }), { target: { value: ` ${LINK} ` } })
    fireEvent.change(screen.getByRole('textbox', { name: 'Your name' }), { target: { value: ' Ada ' } })
    pickProject()
    fireEvent.click(button('Join a team'))
    expect(await screen.findByText('0123')).toBeTruthy()
    expect(screen.getByText('Waiting for your teammate to approve')).toBeTruthy()
    expect(invoke).toHaveBeenCalledWith('team-link', 'join', { link: LINK, project_path: PROJECT.backendPath, name: 'Ada' })
    status = { ...ONLINE, role: 'peer', state: 'connecting' }
    await waitFor(() => expect(request.mock.calls.filter(([url]) => url.endsWith('/status')).length).toBeGreaterThan(2))
    expect(screen.getByText('0123')).toBeTruthy()
    status = { ...ONLINE, role: 'peer' }
    await screen.findByText('Deniz')
    expect(screen.queryByText('0123')).toBeNull()
  })

  it('shows the teammate and project, then updates the status lamp while open', async () => {
    status = ONLINE
    const { container } = show()
    await screen.findByText('Deniz')
    expect(screen.getByText('Linked project Island')).toBeTruthy()
    expect(screen.getByText('Online')).toBeTruthy()
    expect(container.querySelector('.lamp-dot')?.getAttribute('data-tone')).toBe('ok')
    status = { ...ONLINE, state: 'teammate_offline' }
    await screen.findByText('Offline')
    expect(container.querySelector('.lamp-dot')?.getAttribute('data-tone')).toBe('warn')
  })

  it('disconnects only after confirmation', async () => {
    status = ONLINE
    const confirm = vi.mocked(confirmDialog).mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    show()
    const disconnect = await screen.findByRole('button', { name: 'Disconnect' })
    fireEvent.click(disconnect)
    expect(confirm).toHaveBeenCalledWith('Disconnect from your teammate?', 'Disconnect')
    expect(called('/team', 'DELETE')).toBeUndefined()
    expect(invoke).not.toHaveBeenCalled()
    fireEvent.click(disconnect)
    await screen.findByRole('button', { name: 'Invite' })
    expect(invoke).toHaveBeenCalledWith('team-link', 'unlink', undefined)
  })

  it('loads and saves auto-wake with the risk sentence visible', async () => {
    autoWake = false
    const onSaved = vi.fn()
    show({ onSaved })
    const toggle = screen.getByRole('switch', { name: 'Let teammate messages wake chats' })
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('false'))
    expect(screen.getByText('When this is on, a note from your teammate can start an idle chat while you’re away.')).toBeTruthy()
    fireEvent.click(toggle)
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('true'))
    expect(invoke).toHaveBeenCalledWith('team-link', 'set-auto-wake', true)
    expect(onSaved).toHaveBeenCalledOnce()
  })

  it('aborts polling when the settings section closes', async () => {
    const { unmount } = show()
    await screen.findByRole('button', { name: 'Invite' })
    const poll = called('/team/status', 'GET')
    unmount()
    expect(poll?.signal?.aborted).toBe(true)
  })
})

describe('team routes', () => {
  it.each([
    ['offline', 'Takım arkadaşın çevrimdışı, mesaj gitmedi.'],
    ['timeout', 'Takım arkadaşının bilgisayarı zamanında yanıt vermedi.'],
    ['not_linked', 'Henüz bir takım bağlantısı yok.'],
    ['version', 'Takım arkadaşının Gamachine sürümü uyumsuz.'],
    ['not_bound', 'Takıma bağlı bir proje yok.'],
    ['remote_off', 'Takım arkadaşını davet etmek için uzaktan kontrolü aç.'],
  ])('translates %s into Turkish', (code, message) => {
    aktifDilAyarla('tr')
    expect(cevir(teamErrorKey(code))).toBe(message)
  })

  it('uses the team tool routes with the originating conversation id', async () => {
    const team = createTeamLink(API, TOKEN)
    request.mockResolvedValueOnce(json({ chats: [{ id: 9, title: 'Derleme', busy: true }] }))
    request.mockResolvedValueOnce(json({ status: 'accepted' }))
    expect(await team.chats(7)).toMatchObject({ ok: true, data: { chats: [{ id: 9 }] } })
    expect(called('/team/chats?conversation_id=7', 'GET')).toBeDefined()
    expect(await team.send(7, 9, 'Merhaba')).toEqual({ ok: true, data: { status: 'accepted' } })
    expect(JSON.parse(called('/team/send', 'POST')?.body as string)).toEqual({ conversation_id: 7, to: 9, body: 'Merhaba' })
  })
})
