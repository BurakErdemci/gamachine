import type { RemoteControlDeps, RemoteResult } from './remote-control'

type TeamDeps = Pick<RemoteControlDeps, 'baseUrl' | 'appToken' | 'uiSecret' | 'http'>

function route(action: unknown, arg: unknown) {
  const fields = arg && typeof arg === 'object' && !Array.isArray(arg)
    ? arg as Record<string, unknown> : undefined
  switch (action) {
    case 'invite':
      if (typeof arg !== 'string') break
      return { method: 'post', path: '/invite', data: { project_path: arg } }
    case 'approve':
    case 'reject':
      if (arg !== undefined) break
      return { method: 'post', path: '/' + action }
    case 'join': {
      if (!fields) break
      const { link, project_path, name } = fields
      if (typeof link !== 'string' || typeof project_path !== 'string' || typeof name !== 'string') break
      return { method: 'post', path: '/join', data: { link, project_path, name } }
    }
    case 'unlink':
      if (arg !== undefined) break
      return { method: 'delete', path: '' }
    case 'set-auto-wake':
      if (typeof arg !== 'boolean') break
      return { method: 'put', path: '/auto-wake', data: { enabled: arg } }
    case 'release': {
      if (!fields) break
      const { conversation_id, paths } = fields
      if (typeof conversation_id !== 'number' || !Number.isSafeInteger(conversation_id) || conversation_id <= 0) break
      if (paths !== undefined && (!Array.isArray(paths) || !paths.every(p => typeof p === 'string'))) break
      return { method: 'post', path: '/release', data: { conversation_id, paths, from_ui: true } }
    }
    default:
      throw new Error('Unknown team-link action.')
  }
  throw new Error('Invalid team-link argument.')
}

export function createTeamLink(deps: TeamDeps) {
  async function invoke(action: unknown, arg?: unknown): Promise<RemoteResult> {
    const { method, path, data } = route(action, arg)
    try {
      const config = {
        method, url: `${deps.baseUrl()}/team${path}`, data, timeout: 20_000, maxRedirects: 0,
        headers: { 'X-Session-Token': deps.appToken, 'X-Gamachine-UI-Secret': deps.uiSecret },
      }
      const response = await deps.http.request(config)
      if (method !== 'delete' && (!response.data || typeof response.data !== 'object')) {
        return { ok: false, code: 'unknown' }
      }
      return { ok: true, data: response.data }
    } catch (error) {
      const response = (error as { response?: { status: number; data?: any } })?.response
      if (!response) return { ok: false, code: 'unreachable' }
      const detail = response.data?.detail ?? response.data
      const code = detail?.code ?? detail?.error ?? detail
      return { ok: false, status: response.status, code: typeof code === 'string' ? code : 'unknown' }
    }
  }
  return { invoke }
}
