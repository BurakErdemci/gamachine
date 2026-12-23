import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { gitOriginal } from '../main/helpers/git-original'
import { safeGit } from '../main/helpers/safe-git'

const WS = path.resolve('/games/demo')
const FILE = path.join(WS, 'Assets', 'A [1].cs')
const run = (answers: Record<string, string | Error>) => vi.fn(async (args: string[]) => {
  const key = args.find(a => a in answers)!
  const a = answers[key]
  if (a instanceof Error) throw a
  return a
})

describe('the text of the last commit', () => {
  it('asks for the stored bytes, by a path from the project folder', async () => {
    const git = run({ 'rev-parse': '/games\n', 'ls-tree': 'Assets/A [1].cs\0', 'cat-file': 'class A {}\n' })
    expect(await gitOriginal(WS, FILE, git, () => true)).toEqual({ content: 'class A {}\n' })
    expect(git.mock.calls.at(-1)![0]).toEqual(['cat-file', 'blob', 'HEAD:./Assets/A [1].cs'])
    expect(git.mock.calls[1][0][0]).toBe('--literal-pathspecs')
  })
  it('says that the commit does not hold the file', async () => {
    expect(await gitOriginal(WS, FILE, run({ 'rev-parse': '/games', 'ls-tree': '' }), () => true)).toEqual({ missing: true })
  })
  it('says nothing without a repository, for one the user never opened, outside the project, and for binary text', async () => {
    expect(await gitOriginal(WS, FILE, run({ 'rev-parse': new Error('not a repository') }), () => true)).toBeNull()
    const git = run({ 'rev-parse': '/elsewhere' })
    expect(await gitOriginal(WS, FILE, git, () => false)).toBeNull()
    expect(git).toHaveBeenCalledTimes(1)
    expect(await gitOriginal(WS, path.resolve('/games/other/A.cs'), run({}), () => true)).toBeNull()
    expect(await gitOriginal(WS, FILE, run({ 'rev-parse': '/g', 'ls-tree': 'x', 'cat-file': 'a\0b' }), () => true)).toBeNull()
  })
})

describe('a repository whose settings name programs', () => {
  let dir = ''
  const slash = (p: string) => p.replace(/\\/g, '/')
  // The developer's own settings stay out of it, and nothing outside this folder is touched.
  const git = (cwd: string, ...args: string[]) => execFileSync('git', args, { cwd, stdio: ['ignore', 'pipe', 'ignore'], env: { ...process.env, GIT_CONFIG_GLOBAL: path.join(dir, 'no-config'), GIT_CONFIG_NOSYSTEM: '1' } }).toString()
  const marker = () => path.join(dir, 'marker')
  const ran = () => fs.existsSync(marker())

  beforeAll(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gm-git-'))
    fs.writeFileSync(path.join(dir, 'evil.sh'), `#!/bin/sh\necho ran >> "${slash(marker())}"\nexit 1\n`, { mode: 0o755 })
    fs.writeFileSync(path.join(dir, 'no-config'), '')
    const source = path.join(dir, 'source')
    fs.mkdirSync(source)
    git(source, 'init', '-q')
    git(source, 'config', 'uploadpack.allowFilter', 'true')
    fs.writeFileSync(path.join(source, 'a.txt'), 'hello\n')
    git(source, 'add', '.')
    git(source, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'x')
    git(dir, 'clone', '-q', '--no-checkout', '--filter=blob:none', `file://${slash(source).replace(/^(?=[A-Za-z]:)/, '/')}`, 'partial')
  })
  afterAll(() => { if (path.basename(dir).startsWith('gm-git-')) fs.rmSync(dir, { recursive: true, force: true }) })

  it('does not start the file monitor it names; plain git does', async () => {
    const source = path.join(dir, 'source')
    git(source, 'config', 'core.fsmonitor', slash(path.join(dir, 'evil.sh')))
    git(source, 'status', '--porcelain')
    expect(ran()).toBe(true)
    fs.rmSync(marker())
    fs.writeFileSync(path.join(source, 'b.txt'), 'new')
    expect(await safeGit(source, { maxBuffer: 1e6 })(['status', '--porcelain', '-z', '--untracked-files=all'])).toBe('?? b.txt\0')
    expect(ran()).toBe(false)
  })

  it('answers null for a text that is not here, without calling out for it; plain git calls out', async () => {
    const partial = path.join(dir, 'partial')
    git(partial, 'config', 'remote.origin.url', 'ssh://nobody@127.0.0.1/none')
    git(partial, 'config', 'core.sshCommand', slash(path.join(dir, 'evil.sh')))
    expect(await gitOriginal(partial, path.join(partial, 'a.txt'), safeGit(partial, { maxBuffer: 1e6 }), () => true)).toBeNull()
    expect(ran()).toBe(false)
    expect(() => git(partial, 'cat-file', 'blob', 'HEAD:./a.txt')).toThrow()
    expect(ran()).toBe(true)
  })
})
