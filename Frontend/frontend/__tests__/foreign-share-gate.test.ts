/**
 * A path on another machine's share is refused without touching it. On Windows even a stat sends the
 * user's sign-in to that server, and the play test card asks for the picture a tool's reply names
 * without a click in between.
 */
import fs from 'fs'
import os from 'os'
import path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  isAllowedUnityScriptPath,
  isAllowedWorkspacePath,
  isAllowedWorkspaceWriteFile,
  isInsideWorkspace,
  okumaKarariVer,
  readImageFileGuarded,
} from '../main/helpers/file-security'

const onNetwork = (p: unknown) => /^[\\/]{2}/.test(String(p))
let ws = ''
let touched: string[] = []

beforeEach(() => {
  ws = fs.mkdtempSync(path.join(os.tmpdir(), 'share-gate-ws-'))
  touched = []
  // The disk is real; only a network path is caught here, so that a failing gate never reaches a server.
  for (const name of ['statSync', 'lstatSync', 'existsSync', 'readlinkSync', 'openSync'] as const) {
    const real = fs[name] as (...a: unknown[]) => unknown
    vi.spyOn(fs, name as 'statSync').mockImplementation(((p: unknown, ...rest: unknown[]) => {
      if (!onNetwork(p)) return real.call(fs, p, ...rest)
      touched.push(`${name} ${String(p)}`)
      throw Object.assign(new Error('ENOENT'), { code: 'ENOENT' })
    }) as never)
  }
})

afterEach(() => {
  vi.restoreAllMocks()
  fs.rmSync(ws, { recursive: true, force: true })
})

describe.runIf(process.platform === 'win32')('a path on a foreign share', () => {
  const spellings = ['\\\\elsewhere.invalid\\s\\Assets\\Scripts\\a', '//elsewhere.invalid/s/Assets/Scripts/a', '\\\\?\\UNC\\elsewhere.invalid\\s\\a', '\\\\.\\pipe\\a']

  it.each(spellings)('is refused by every gate before the disk is asked: %s', async (base) => {
    expect(okumaKarariVer(`${base}.png`, ws, 'image').izinli).toBe(false)
    expect(await readImageFileGuarded(`${base}.png`, ws)).toHaveProperty('error')
    expect(isAllowedWorkspacePath(base, ws)).toBe(false)
    expect(isInsideWorkspace(base, ws)).toBe(false)
    expect(isAllowedWorkspaceWriteFile(`${base}.txt`, ws)).toBe(false)
    expect(isAllowedUnityScriptPath(`${base}.cs`, ws)).toBe(false)
    expect(touched).toEqual([])
  })

  it('leaves a project that itself lives on a share alone', () => {
    const share = '\\\\Elsewhere.invalid\\s\\Game'
    okumaKarariVer(`${share}\\shot.png`, share, 'image')
    expect(touched.length).toBeGreaterThan(0)
  })
})
