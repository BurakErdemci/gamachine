import { afterEach, describe, expect, it, vi } from 'vitest'
import { assertAllowedInvokeChannel } from '../main/helpers/ipc-whitelist'
import { createTeamLink } from '../main/helpers/team-link'
import { createTeamLink as createRendererLink } from '../renderer/lib/teamLink'

const base = 'http://127.0.0.1:9'
const headers = { 'X-Session-Token': 'local', 'X-Gamachine-UI-Secret': 'desktop' }
const join = { link: 'invite', project_path: 'Game', name: 'Ada' }

function setup() {
  const request = vi.fn().mockResolvedValue({ data: { link: 'invite' } })
  const main = createTeamLink({
    baseUrl: () => base, appToken: 'local', uiSecret: 'desktop', http: { request },
  })
  return { main, request }
}

afterEach(() => vi.unstubAllGlobals())

describe('team-link IPC', () => {
  it('creates an invite through the allowed channel with credentials supplied by main', async () => {
    const { main, request } = setup()
    const invoke = vi.fn((channel: string, action: unknown, arg: unknown) => {
      assertAllowedInvokeChannel(channel)
      return main.invoke(action, arg)
    })
    vi.stubGlobal('ipc', { invoke })
    const renderer = createRendererLink('http://renderer.invalid', 'renderer-token')
    expect(await renderer.invite('Game')).toEqual({ ok: true, data: { link: 'invite' } })
    expect(invoke).toHaveBeenCalledWith('team-link', 'invite', 'Game')
    expect(request).toHaveBeenCalledWith(expect.objectContaining({
      method: 'post', url: base + '/team/invite', data: { project_path: 'Game' }, headers,
    }))
  })

  it.each([
    ['approve', undefined, 'post', '/approve', undefined],
    ['reject', undefined, 'post', '/reject', undefined],
    ['join', join, 'post', '/join', join],
    ['unlink', undefined, 'delete', '', undefined],
    ['set-auto-wake', false, 'put', '/auto-wake', { enabled: false }],
    ['release', { conversation_id: 4 }, 'post', '/release', { conversation_id: 4, from_ui: true }],
    ['release', { conversation_id: 4, paths: ['A'], from_ui: false }, 'post', '/release',
      { conversation_id: 4, paths: ['A'], from_ui: true }],
  ])('sends both headers and a fixed request for %s', async (action, arg, method, path, data) => {
    const { main, request } = setup()
    await main.invoke(action, arg)
    expect(request).toHaveBeenCalledOnce()
    expect(request.mock.calls[0][0]).toMatchObject({ method, url: base + '/team' + path, headers, data })
  })

  it.each([
    ['unknown', undefined], ['toString', undefined], [null, undefined],
    ['invite', 1], ['approve', false], ['reject', {}], ['unlink', 'url'],
    ['join', null], ['join', { ...join, name: 1 }], ['join', { ...join, link: false }],
    ['join', { ...join, project_path: [] }], ['set-auto-wake', 'false'],
    ['release', { conversation_id: 0 }], ['release', { conversation_id: 1.2 }],
    ['release', { conversation_id: 1, paths: [2] }], ['release', { conversation_id: 1, paths: 'A' }],
  ])('refuses an invalid %s call before HTTP', async (action, arg) => {
    const { main, request } = setup()
    await expect(main.invoke(action, arg)).rejects.toThrow('team-link')
    expect(request).not.toHaveBeenCalled()
  })

  it('preserves backend error codes and keeps transport errors private', async () => {
    const { main, request } = setup()
    request.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'remote_off' } } } })
      .mockRejectedValueOnce({ response: { status: 404, data: { error: 'no_pending_pairing' } } })
      .mockRejectedValueOnce({ config: { headers } })
    expect(await main.invoke('invite', 'Game')).toEqual({ ok: false, status: 409, code: 'remote_off' })
    expect(await main.invoke('approve')).toEqual({ ok: false, status: 404, code: 'no_pending_pairing' })
    expect(await main.invoke('reject')).toEqual({ ok: false, code: 'unreachable' })
  })
})
