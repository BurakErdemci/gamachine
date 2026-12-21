import React from 'react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mesh, Scene } from 'three'
import axios from 'axios'
import { ChatFileCard, resetChatFilesForTests } from '../renderer/components/home/ChatFileCard'
import { ModelPreviewPanel } from '../renderer/components/model-viewer/ModelPreviewPanel'
import { resetChatMediaForTests } from '../renderer/lib/chatMedia'
import { aktifDilAyarla, cevir } from '../renderer/lib/i18n'

const webgl = vi.hoisted(() => ({
  scene: null as Scene | null,
  forceContextLoss: vi.fn(),
  dispose: vi.fn(),
}))

vi.mock('three', async (importOriginal) => {
  const three = await importOriginal<typeof import('three')>()
  class TestWebGLRenderer {
    domElement = document.createElement('canvas')
    forceContextLoss = webgl.forceContextLoss
    dispose = webgl.dispose
    setPixelRatio() {}
    setSize() {}
    render(scene: Scene) { webgl.scene = scene }
  }
  return { ...three, WebGLRenderer: TestWebGLRenderer }
})

vi.mock('axios', () => ({ default: { get: vi.fn() } }))

const ID = '1a2b3c4d-1111-2222-3333-444455556666'
const API = 'http://127.0.0.1:9999'
const NAME = 'triangle.GLB'
const FILE_PATH = 'C:/project/Assets/triangle.GLB'
const get = vi.mocked(axios.get)
const invoke = vi.fn()
const bytes = () => {
  const buffer = readFileSync(resolve(__dirname, 'fixtures/triangle.glb'))
  const result = new ArrayBuffer(buffer.length)
  new Uint8Array(result).set(buffer)
  return result
}
const getMesh = () => webgl.scene?.getObjectByProperty('isMesh', true) as Mesh | undefined

function share(name: string, mime = 'application/octet-stream') {
  get.mockResolvedValueOnce({ data: { id: ID, name, mime, kind: 'file' } })
  return render(<ChatFileCard id={ID} />)
}

const previewButton = (name = NAME) => screen.findByRole('button', { name: `Preview: ${name}` })

beforeEach(() => {
  aktifDilAyarla('en')
  resetChatFilesForTests()
  webgl.scene = null
  get.mockReset()
  invoke.mockReset()
  invoke.mockResolvedValue(API)
  vi.stubGlobal('ipc', { invoke })
  vi.stubGlobal('fetch', vi.fn())
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => 'blob:chat-model')
    static revokeObjectURL = vi.fn()
  })
})

afterEach(() => {
  cleanup()
  resetChatMediaForTests()
  vi.restoreAllMocks()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  aktifDilAyarla('tr')
})

describe('a model shared in chat', () => {
  it.each(['desktop', 'remote'])('loads the stored bytes on Preview over %s', async (platform) => {
    const isRemote = platform === 'remote'
    const base = isRemote ? 'remote://backend' : API
    invoke.mockResolvedValue(base)
    const buffer = bytes()
    const arrayBuffer = vi.fn(async () => buffer)
    const blob = Object.assign(new Blob([buffer], { type: 'model/gltf-binary' }), { arrayBuffer })
    const clickDownload = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe(NAME)
    })
    const view = share(NAME, 'image/png')
    if (isRemote) {
      const response = new Response()
      vi.spyOn(response, 'blob').mockResolvedValue(blob)
      vi.mocked(fetch).mockResolvedValue(response)
    } else {
      get.mockResolvedValueOnce({ data: blob })
    }
    const opener = await previewButton()

    expect(get.mock.calls).toEqual([[`${base}/chat-files/${ID}/meta`]])
    expect(fetch).not.toHaveBeenCalled()
    expect(arrayBuffer).not.toHaveBeenCalled()
    expect(view.container.querySelector('canvas')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()

    fireEvent.click(opener)
    const dialog = screen.getByRole('dialog', { name: NAME })
    const close = within(dialog).getByRole('button', { name: 'Close' })
    const save = within(dialog).getByRole('button', { name: 'Save' })
    expect(dialog.parentElement).toBe(document.body)
    expect(document.activeElement).toBe(close)
    await waitFor(() => expect(getMesh()?.geometry.getAttribute('position').count).toBe(3))
    expect(dialog.querySelector('canvas')).toBeTruthy()
    expect(arrayBuffer).toHaveBeenCalledTimes(1)
    expect(invoke.mock.calls.every(([channel]) => channel === 'get-backend-base-url')).toBe(true)
    if (isRemote) {
      expect(fetch).toHaveBeenCalledExactlyOnceWith(`${base}/chat-files/${ID}/stream`, { signal: expect.any(AbortSignal) })
    } else {
      expect(get).toHaveBeenLastCalledWith(`${base}/chat-files/${ID}`, { responseType: 'blob' })
    }

    fireEvent.click(save)
    await waitFor(() => expect(clickDownload).toHaveBeenCalledTimes(1))
    expect(isRemote ? vi.mocked(fetch).mock.calls.length : get.mock.calls.length).toBe(isRemote ? 1 : 2)

    close.focus()
    fireEvent.keyDown(close, { key: 'Tab' })
    expect(document.activeElement).toBe(save)
    fireEvent.keyDown(save, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(close)

    const geometry = getMesh()!.geometry
    const disposeGeometry = vi.spyOn(geometry, 'dispose')
    fireEvent.click(close)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.querySelector('canvas')).toBeNull()
    expect(document.activeElement).toBe(opener)
    expect(webgl.forceContextLoss).toHaveBeenCalledTimes(1)
    expect(webgl.dispose).toHaveBeenCalledTimes(1)
    expect(disposeGeometry).toHaveBeenCalledTimes(1)
  })

  it('closes on Escape without notifying other handlers, and also closes on the backdrop', async () => {
    share(NAME)
    get.mockResolvedValueOnce({ data: Object.assign(new Blob(), { arrayBuffer: bytes }) })
    const opener = await previewButton()
    const outside = vi.fn()
    window.addEventListener('keydown', outside)
    try {
      fireEvent.click(opener)
      const dialog = screen.getByRole('dialog', { name: NAME })
      fireEvent.click(within(dialog).getByTitle(NAME))
      expect(screen.getByRole('dialog')).toBe(dialog)
      const escaped = fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
      expect(escaped).toBe(false)
      expect(outside).not.toHaveBeenCalled()
      expect(screen.queryByRole('dialog')).toBeNull()
      expect(document.activeElement).toBe(opener)
      fireEvent.keyDown(opener, { key: 'Escape' })
      expect(outside).toHaveBeenCalledTimes(1)

      fireEvent.click(opener)
      fireEvent.click(screen.getByRole('dialog', { name: NAME }))
      expect(screen.queryByRole('dialog')).toBeNull()
      expect(document.activeElement).toBe(opener)
    } finally {
      window.removeEventListener('keydown', outside)
    }
  })

  it.each(['scene.blend', 'scene.3DS'])('offers only Save for %s', async (filename) => {
    share(filename, 'text/plain')
    const save = await screen.findByRole('button', { name: `Save: ${filename}` })
    expect(screen.getAllByRole('button')).toEqual([save])
    expect(get).toHaveBeenCalledTimes(1)
  })

  it.each([
    [503, 'preview.loadError'],
    [404, 'chat.file.notFound'],
  ] as const)('reports a rejected stored-file read with HTTP %s', async (status, message) => {
    share(NAME)
    get.mockRejectedValueOnce({ response: { status } })
    fireEvent.click(await previewButton())
    await within(screen.getByRole('dialog')).findByText(cevir(message))
    expect(invoke.mock.calls.every(([channel]) => channel === 'get-backend-base-url')).toBe(true)
    expect(getMesh()).toBeUndefined()
  })
})

describe('the shared viewer', () => {
  it('keeps the parsed scene when the byte callback identity changes', async () => {
    const file = { path: FILE_PATH, name: NAME }
    const firstRead = vi.fn(async () => bytes())
    const secondRead = vi.fn(async () => bytes())
    const view = render(<ModelPreviewPanel file={file} workspacePath={null} readBytes={firstRead} />)
    await waitFor(() => expect(getMesh()).toBeTruthy())
    const mesh = getMesh()
    const canvas = view.container.querySelector('canvas')
    await act(async () => {
      view.rerender(<ModelPreviewPanel file={{ ...file }} workspacePath={null} readBytes={secondRead} />)
    })
    expect(firstRead).toHaveBeenCalledTimes(1)
    expect(secondRead).not.toHaveBeenCalled()
    expect(invoke).not.toHaveBeenCalled()
    expect(getMesh()).toBe(mesh)
    expect(view.container.querySelector('canvas')).toBe(canvas)
  })

  it('keeps the workspace IPC arguments when no byte source is provided', async () => {
    invoke.mockResolvedValue({ data: bytes() })
    render(<ModelPreviewPanel file={{ path: FILE_PATH, name: NAME }} workspacePath="C:/project" />)
    await waitFor(() => expect(getMesh()).toBeTruthy())
    expect(invoke).toHaveBeenCalledExactlyOnceWith('read-model-file', FILE_PATH, 'C:/project')
  })
})
