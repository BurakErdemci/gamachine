import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { parseModel } from '../renderer/components/model-viewer/loaders'

/** A .glb holding only the JSON chunk; `extra` adds the resource under test to one triangle. */
function glb(extra: Record<string, unknown>): ArrayBuffer {
  const positions = new Uint8Array(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]).buffer)
  const json = JSON.stringify({
    asset: { version: '2.0' }, scene: 0, scenes: [{ nodes: [0] }], nodes: [{ mesh: 0 }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0 }, material: 0 }] }],
    materials: [{ pbrMetallicRoughness: { baseColorTexture: { index: 0 } } }],
    textures: [{ source: 0 }],
    images: [{ uri: 'data:image/png;base64,iVBORw0KGgo=' }],
    accessors: [{ bufferView: 0, componentType: 5126, count: 3, type: 'VEC3', min: [0, 0, 0], max: [1, 1, 0] }],
    bufferViews: [{ buffer: 0, byteLength: 36 }],
    buffers: [{ byteLength: 36, uri: `data:application/octet-stream;base64,${btoa(String.fromCharCode(...positions))}` }],
    ...extra,
  })
  const body = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4))
  const out = new ArrayBuffer(20 + body.length)
  const view = new DataView(out)
  ;[0x46546c67, 2, out.byteLength, body.length, 0x4e4f534a].forEach((n, i) => view.setUint32(i * 4, n, true))
  new Uint8Array(out, 20).set(body)
  return out
}

const requested: string[] = []

beforeEach(() => {
  requested.length = 0
  // With createImageBitmap present GLTFLoader fetches its images, as it does in Chromium.
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ width: 1, height: 1, close() {} })))
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input)
    requested.push(url)
    const data = url.startsWith('data:') ? url.split(',')[1] : ''
    return new Response(Uint8Array.from(atob(data), (c) => c.charCodeAt(0)))
  }))
})
afterEach(() => vi.unstubAllGlobals())

it.each([
  ['a local service', 'http://127.0.0.1:8123/admin'],
  ['a remote host', 'https://example.com/pixel.png'],
  ['a sibling file', 'textures/wood.png'],
])('a model that names %s as its texture sends no request there', async (_name, uri) => {
  const parsed = await parseModel('.glb', glb({ images: [{ uri }] }))
  expect(parsed.object).toBeTruthy()
  expect(requested.filter((url) => !/^(data|blob):/.test(url))).toEqual([])
})

it('a model that names a local service as its geometry sends no request there', async () => {
  await parseModel('.glb', glb({ buffers: [{ byteLength: 36, uri: 'http://localhost:8123/x.bin' }] })).catch(() => null)
  expect(requested.filter((url) => !/^(data|blob):/.test(url))).toEqual([])
})

it('an embedded texture still loads', async () => {
  await parseModel('.glb', glb({}))
  expect(requested.some((url) => url.startsWith('data:image/png'))).toBe(true)
})
