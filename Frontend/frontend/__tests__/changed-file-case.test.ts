import { createElement } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import ts from 'typescript'
import { afterEach, expect, it, vi } from 'vitest'
import { collectMtimes } from '../main/helpers/stat-mtimes'
import { ChangedFiles } from '../renderer/components/home/Workspace'
import { isUnseen, saveSeen } from '../renderer/lib/changesSeen'

afterEach(() => {
  cleanup()
  localStorage.clear()
})

const main = readFileSync(path.resolve('main/background.ts'), 'utf8')
const home = readFileSync(path.resolve('renderer/pages/home.tsx'), 'utf8')
const handlerSource = main.slice(main.indexOf("handleSecure('git-status'"), main.indexOf("handleSecure('read-file'"))
const listSource = home.slice(home.indexOf('const changedFiles = useMemo('), home.indexOf('// --- Desktop notifications'))

it.each([
  ['Windows', path.win32, 'C:\\Workspace\\İstanbul'],
  ['POSIX', path.posix, '/Workspace/İstanbul'],
] as const)('keeps Git casing through the list and open action for %s', async (_platform, paths, root) => {
  const rel = 'Assets/Gameplay/Player Controller.cs'
  const original = paths.join(root, rel)
  const key = original.toLowerCase()
  const stat = vi.fn(async () => ({ mtimeMs: 100 }))
  const gitStatus = await vm.runInNewContext(ts.transpileModule(handlerSource, {}).outputText, {
    handleSecure: (_channel: string, handler: (event: object, workspace: string) => unknown) => handler({}, root),
    fs: { existsSync: () => true, promises: { stat } },
    untrustedWorkspace: () => false,
    isTrustedRoot: () => true,
    require: () => ({
      execFile: (_bin: string, args: string[], _opts: object, done: (err: null, stdout: string) => void) => {
        done(null, args.includes('rev-parse') ? root + '\n' : ' M ' + rel + '\0')
      },
    }),
    path: paths,
    collectMtimes,
  })
  expect(gitStatus.files).toEqual({ [key]: 'modified' })
  expect(gitStatus.dirs[paths.dirname(key)]).toBe('contains')
  expect(gitStatus.mtimes).toEqual({ [key]: 100 })
  expect(stat).toHaveBeenCalledWith(original)

  const makeList = (seen: ReturnType<typeof saveSeen> | null) => vm.runInNewContext(
    ts.transpileModule(listSource + '\nchangedFiles', {}).outputText,
    { fs: { workspacePath: root, gitStatus, fileTree: [], dirContents: {} }, seen, isUnseen, useMemo: (run: () => unknown) => run() },
  )
  const result = makeList(null)
  expect(result.shown).toEqual([{ path: original, rel, status: 'modified' }])

  const onOpen = vi.fn()
  render(createElement(ChangedFiles, {
    change: null, changed: result.shown, changedTotal: result.total, isRepo: true,
    workspacePath: root, onOpen, onShowChange: vi.fn(),
  }))
  fireEvent.click(screen.getByText('Player Controller.cs'))
  expect(onOpen).toHaveBeenCalledWith(original)
  expect(makeList(saveSeen(root, gitStatus.files, 100))).toEqual({ shown: [], total: 0, seenHidden: 1 })
})
