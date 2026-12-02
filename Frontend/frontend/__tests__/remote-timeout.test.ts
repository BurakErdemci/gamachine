import axios from 'axios'
import { describe, expect, it, vi } from 'vitest'

import { createRemoteAxiosAdapter } from '../renderer/lib/remote/httpShim'
import { RemoteTransport, type RemoteLink } from '../renderer/lib/remote/transport'

function setup() {
  const calls: Array<{ type: string; params: any; opts: any; argCount: number }> = []
  const link: RemoteLink = {
    request: vi.fn(async function (type: string, params: any = {}, opts?: { timeoutMs?: number }) {
      calls.push({ type, params, opts, argCount: arguments.length })
      return { id: calls.length, ok: true, result: { status: 200, content_type: 'application/json', body: '{"status":"success"}' } }
    }),
  }
  const transport = new RemoteTransport(link)
  transport.handleStatus('ready')
  const fallback = vi.fn(async () => ({ data: 'local', status: 200, statusText: '', headers: {}, config: {} as any }))
  const http = axios.create({ adapter: createRemoteAxiosAdapter(transport, fallback as any) })
  return { calls, http }
}

describe('remote timeout propagation', () => {
  it('sends timeout_s: 150 and link opts { timeoutMs: 155000 } for axios timeout 150000', async () => {
    const { http, calls } = setup()
    await http.post('remote://backend/conversations/1/compact', {}, { timeout: 150_000 })
    expect(calls).toHaveLength(1)
    expect(calls[0].type).toBe('ui_http')
    expect(calls[0].params.timeout_s).toBe(150)
    expect(calls[0].opts).toEqual({ timeoutMs: 155_000 })
  })

  it('omits timeout_s and opts when axios has no timeout', async () => {
    const { http, calls } = setup()
    await http.get('remote://backend/conversations/1/messages')
    expect(calls).toHaveLength(1)
    expect('timeout_s' in calls[0].params).toBe(false)
    expect(calls[0].opts).toBeUndefined()
    expect(calls[0].argCount).toBe(2)
  })

  it('caps link timeoutMs at 185000 for axios timeout 400000', async () => {
    const { http, calls } = setup()
    await http.post('remote://backend/conversations/1/compact', {}, { timeout: 400_000 })
    expect(calls).toHaveLength(1)
    expect(calls[0].params.timeout_s).toBe(400)
    expect(calls[0].opts).toEqual({ timeoutMs: 185_000 })
  })

  for (const timeout of [5_000, 15_000, 30_000]) {
    it(`omits timeout_s and opts for short axios timeout ${timeout}`, async () => {
      const { http, calls } = setup()
      await http.post('remote://backend/transcribe', {}, { timeout })
      expect(calls).toHaveLength(1)
      expect('timeout_s' in calls[0].params).toBe(false)
      expect(calls[0].opts).toBeUndefined()
      expect(calls[0].argCount).toBe(2)
    })
  }

  it('carries timeout_s: 31 and link opts { timeoutMs: 35001 } for axios timeout 30001', async () => {
    const { http, calls } = setup()
    await http.post('remote://backend/conversations/1/compact', {}, { timeout: 30_001 })
    expect(calls).toHaveLength(1)
    expect(calls[0].params.timeout_s).toBe(31)
    expect(calls[0].opts).toEqual({ timeoutMs: 35_001 })
  })

  it('rounds fractional seconds up with Math.ceil for axios timeout 150500', async () => {
    const { http, calls } = setup()
    await http.post('remote://backend/conversations/1/compact', {}, { timeout: 150_500 })
    expect(calls).toHaveLength(1)
    expect(calls[0].params.timeout_s).toBe(151)
    expect(calls[0].opts).toEqual({ timeoutMs: 155_500 })
  })
})
