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
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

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

const dae = (uri: string) => `<?xml version="1.0"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
<asset><unit meter="1" name="meter"/><up_axis>Y_UP</up_axis></asset>
<library_images><image id="img"><init_from>${uri}</init_from></image></library_images>
<library_effects><effect id="fx"><profile_COMMON>
<newparam sid="surf"><surface type="2D"><init_from>img</init_from></surface></newparam>
<newparam sid="samp"><sampler2D><source>surf</source></sampler2D></newparam>
<technique sid="common"><phong><diffuse><texture texture="samp" texcoord="UV"/></diffuse></phong></technique>
</profile_COMMON></effect></library_effects>
<library_materials><material id="mat"><instance_effect url="#fx"/></material></library_materials>
<library_geometries><geometry id="g"><mesh>
<source id="p"><float_array id="pa" count="9">0 0 0 1 0 0 0 1 0</float_array><technique_common><accessor source="#pa" count="3" stride="3"><param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/></accessor></technique_common></source>
<source id="uv"><float_array id="uva" count="6">0 0 1 0 0 1</float_array><technique_common><accessor source="#uva" count="3" stride="2"><param name="S" type="float"/><param name="T" type="float"/></accessor></technique_common></source>
<vertices id="v"><input semantic="POSITION" source="#p"/></vertices>
<triangles count="1" material="m"><input semantic="VERTEX" source="#v" offset="0"/><input semantic="TEXCOORD" source="#uv" offset="1" set="0"/><p>0 0 1 1 2 2</p></triangles>
</mesh></geometry></library_geometries>
<library_visual_scenes><visual_scene id="S"><node id="n"><instance_geometry url="#g"><bind_material><technique_common><instance_material symbol="m" target="#mat"><bind_vertex_input semantic="UV" input_semantic="TEXCOORD" input_set="0"/></instance_material></technique_common></bind_material></instance_geometry></node></visual_scene></library_visual_scenes>
<scene><instance_visual_scene url="#S"/></scene></COLLADA>`

const fbx = (uri: string) => `; FBX 7.3.0 project file
FBXHeaderExtension:  {
	FBXVersion: 7300
}
Objects:  {
	Geometry: 1, "Geometry::Tri", "Mesh" {
		Vertices: *9 {
			a: 0,0,0,1,0,0,0,1,0
		}
		PolygonVertexIndex: *3 {
			a: 0,1,-3
		}
	}
	Model: 2, "Model::Tri", "Mesh" {
		Version: 232
	}
	Material: 3, "Material::M", "" {
		ShadingModel: "phong"
	}
	Texture: 4, "Texture::T", "" {
		Type: "TextureVideoClip"
		FileName: "${uri}"
		RelativeFilename: "${uri}"
	}
	Video: 5, "Video::V", "Clip" {
		Type: "Clip"
		FileName: "${uri}"
		RelativeFilename: "${uri}"
	}
}
Connections:  {
	C: "OO",1,2
	C: "OO",3,2
	C: "OP",4,3,"DiffuseColor"
	C: "OO",5,4
	C: "OO",2,0
}
`

it.each([
  ['.dae', dae],
  ['.fbx', fbx],
] as const)('blocks outside texture sources in %s before they reach the image request', async (extension, fixture) => {
  const imageSource = vi.spyOn(HTMLImageElement.prototype, 'src', 'set').mockImplementation(() => {})
  for (const uri of ['https://example.invalid/texture.png', 'textures/wood.png', '//example.invalid/texture.png']) {
    const model = new TextEncoder().encode(fixture(uri))
    const parsed = await parseModel(extension, model.buffer as ArrayBuffer)
    expect(parsed.object).toBeTruthy()
  }
  const imageRequests = imageSource.mock.calls.map(([src]) => src)
  expect(imageRequests.length).toBeGreaterThanOrEqual(3)
  expect([...imageRequests, ...requested].every((url) => /^(data|blob):/.test(url))).toBe(true)
})

it('loads a texture embedded in a GLB bufferView through its blob URL', async () => {
  const positions = new Uint8Array(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]).buffer)
  const png = atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jQkcAAAAASUVORK5CYII=')
  const bytes = btoa(String.fromCharCode(...positions) + png)
  const objectUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:embedded-texture')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const parsed = await parseModel('.glb', glb({
    images: [{ bufferView: 1, mimeType: 'image/png' }],
    bufferViews: [
      { buffer: 0, byteLength: positions.length },
      { buffer: 0, byteOffset: positions.length, byteLength: png.length },
    ],
    buffers: [{ byteLength: positions.length + png.length, uri: `data:application/octet-stream;base64,${bytes}` }],
  }))
  expect(parsed.object).toBeTruthy()
  expect(objectUrl).toHaveBeenCalledWith(expect.objectContaining({ type: 'image/png', size: png.length }))
  expect(requested).toContain('blob:embedded-texture')
  expect(createImageBitmap).toHaveBeenCalled()
})
