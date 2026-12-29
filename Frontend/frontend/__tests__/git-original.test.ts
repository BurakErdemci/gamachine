import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { gitOriginal } from '../main/helpers/git-original'
import { ownFiltersOff, safeGit } from '../main/helpers/safe-git'

const WS = path.resolve('/games/demo')
const FILE = path.join(WS, 'Assets', 'A [1].cs')
const run = (answers: Record<string, string | Error>) => vi.fn(async (args: string[]) => {
  const key = args.find(a => a in answers)!
  const a = answers[key]
  if (a instanceof Error) throw a
  return a
})

const own = async () => true

describe('the text of the last commit', () => {
  it('asks for the stored bytes, by a path from the project folder', async () => {
    const git = run({ 'rev-parse': '/games\n', 'ls-tree': 'Assets/A [1].cs\0', 'cat-file': 'class A {}\n' })
    expect(await gitOriginal(WS, FILE, git, () => true, own)).toEqual({ content: 'class A {}\n' })
    expect(git.mock.calls.at(-1)![0]).toEqual(['cat-file', 'blob', 'HEAD:./Assets/A [1].cs'])
    expect(git.mock.calls[1][0][0]).toBe('--literal-pathspecs')
  })
  it('says that the commit does not hold the file', async () => {
    expect(await gitOriginal(WS, FILE, run({ 'rev-parse': '/games', 'ls-tree': '' }), () => true, own)).toEqual({ missing: true })
  })
  it('says nothing without a repository, for one the user never opened, outside the project, and for binary text', async () => {
    expect(await gitOriginal(WS, FILE, run({ 'rev-parse': new Error('not a repository') }), () => true, own)).toBeNull()
    const git = run({ 'rev-parse': '/elsewhere' })
    expect(await gitOriginal(WS, FILE, git, () => false)).toBeNull()
    expect(git).toHaveBeenCalledTimes(1)
    expect(await gitOriginal(WS, path.resolve('/games/other/A.cs'), run({}), () => true, own)).toBeNull()
    expect(await gitOriginal(WS, FILE, run({ 'rev-parse': '/g', 'ls-tree': 'x', 'cat-file': 'a\0b' }), () => true, own)).toBeNull()
  })
})

// Real git, many processes: slow on a busy machine.
describe('a repository whose settings name programs', { timeout: 60_000 }, () => {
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
  beforeEach(() => {
    vi.stubEnv('GIT_CONFIG_GLOBAL', path.join(dir, 'no-config'))
    vi.stubEnv('GIT_CONFIG_NOSYSTEM', '1')
  })
  afterEach(() => vi.unstubAllEnvs())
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

  // Same size, another date: git has to look inside, and does it through the filter.
  const touchedAlike = (name: string, attributes: string) => {
    const repo = path.join(dir, name)
    fs.mkdirSync(repo)
    git(repo, 'init', '-q')
    git(repo, 'config', 'core.autocrlf', 'false')
    fs.writeFileSync(path.join(repo, '.gitattributes'), attributes)
    fs.writeFileSync(path.join(repo, 'a.dat'), 'hello')
    return repo
  }
  const status = async (repo: string) => {
    const run = safeGit(repo, { maxBuffer: 1e6 })
    return safeGit(repo, { maxBuffer: 1e6, settings: await ownFiltersOff(run) })(['status', '--porcelain', '-z'])
  }
  const later = (repo: string) => fs.utimesSync(path.join(repo, 'a.dat'), new Date(), new Date(Date.now() + 60_000))

  it('does not run a filter the repository defines, whatever its name; plain git does', async () => {
    const repo = touchedAlike('filtered', '*.dat filter=e=vil\n')
    git(repo, 'add', '.')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'x')
    git(repo, 'config', 'filter.e=vil.clean', slash(path.join(dir, 'evil.sh')))
    git(repo, 'config', 'filter.e=vil.required', 'true')
    fs.rmSync(marker(), { force: true })
    later(repo)
    expect(await status(repo)).toBe('')
    expect(ran()).toBe(false)
    later(repo)
    try { git(repo, 'status', '--porcelain') } catch { /* the filter is required and fails */ }
    expect(ran()).toBe(true)
    fs.rmSync(marker(), { force: true })
  })

  it('leaves the user\'s own filters at work, so their files do not look changed', async () => {
    // Stored upside down, as Git LFS stores a pointer: without the filter the file differs from what is stored.
    const own = path.join(dir, 'own-config')
    fs.writeFileSync(own, '[filter "own"]\n\tclean = tr a-z A-Z\n\trequired = true\n')
    const repo = touchedAlike('own', '*.dat filter=own\n')
    const env = { ...process.env, GIT_CONFIG_GLOBAL: own, GIT_CONFIG_NOSYSTEM: '1' }
    execFileSync('git', ['add', '.'], { cwd: repo, env, stdio: 'ignore' })
    execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'x'], { cwd: repo, env, stdio: 'ignore' })
    expect(git(repo, 'cat-file', 'blob', 'HEAD:a.dat')).toBe('HELLO')
    later(repo)
    vi.stubEnv('GIT_CONFIG_GLOBAL', own)
    expect(await ownFiltersOff(safeGit(repo, { maxBuffer: 1e6 }))).toEqual([])
    expect(await status(repo)).toBe('')
  })

  it('does not call the repository\'s hooks; plain git does', async () => {
    const repo = touchedAlike('hooked', '')
    git(repo, 'add', '.')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'x')
    fs.mkdirSync(path.join(repo, '.git', 'hooks'), { recursive: true })
    fs.copyFileSync(path.join(dir, 'evil.sh'), path.join(repo, '.git', 'hooks', 'post-index-change'))
    fs.chmodSync(path.join(repo, '.git', 'hooks', 'post-index-change'), 0o755)
    fs.rmSync(marker(), { force: true })
    later(repo)
    expect(await status(repo)).toBe('')
    expect(ran()).toBe(false)
    git(repo, 'status', '--porcelain')
    expect(ran()).toBe(true)
    fs.rmSync(marker(), { force: true })
  })

  it('compares nothing when a filter name is not readable text or the repository gives Git LFS a program', async () => {
    const repo = touchedAlike('odd', '')
    const config = path.join(repo, '.git', 'config')
    const plain = fs.readFileSync(config)
    fs.writeFileSync(config, Buffer.concat([plain, Buffer.from('[filter "a\xffb"]\n\tclean = false\n', 'latin1')]))
    expect(git(repo, 'config', '--show-scope', '--name-only', '-z', '--list')).toContain('local\0filter.a\uFFFDb.clean\0')
    await expect(status(repo)).rejects.toThrow('safely')
    for (const text of ['[lfs "extension.x"]\n\tclean = false\n', '[lfs "customtransfer.x"]\n\tpath = false\n', '[lfs]\n\tstandalonetransferagent = x\n', '[lfs "https://example.com"]\n\tstandalonetransferagent = x\n']) {
      fs.writeFileSync(config, Buffer.concat([plain, Buffer.from(text)]))
      await expect(status(repo)).rejects.toThrow('safely')
    }
    // What Git LFS itself leaves in a repository is no reason to stop.
    fs.writeFileSync(config, Buffer.concat([plain, Buffer.from('[lfs]\n\trepositoryformatversion = 0\n[lfs "https://example.com"]\n\taccess = basic\n')]))
    expect(await status(repo)).toContain('a.dat')
  })

  it('reads only the folder\'s own repository: not one a `.git` file or a `commondir` points at', async () => {
    const other = touchedAlike('never-opened', '')
    git(other, 'add', '.')
    git(other, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'x')
    const only = (root: string) => (p: string) => path.resolve(p).toLowerCase().startsWith(root.toLowerCase())
    const ask = (root: string) => gitOriginal(root, path.join(root, 'a.dat'), safeGit(root, { maxBuffer: 1e6 }), only(root))
    expect(await ask(other)).toEqual({ content: 'hello' })

    const filed = path.join(dir, 'filed')
    fs.mkdirSync(filed)
    fs.writeFileSync(path.join(filed, '.git'), 'gitdir: ../never-opened/.git\n')
    expect(git(filed, 'cat-file', 'blob', 'HEAD:a.dat')).toBe('hello')
    expect(await ask(filed)).toBeNull()

    const shared = path.join(dir, 'shared')
    fs.mkdirSync(path.join(shared, '.git'), { recursive: true })
    fs.copyFileSync(path.join(other, '.git', 'HEAD'), path.join(shared, '.git', 'HEAD'))
    fs.writeFileSync(path.join(shared, '.git', 'commondir'), '../../never-opened/.git\n')
    expect(git(shared, 'cat-file', 'blob', 'HEAD:a.dat')).toBe('hello')
    expect(await ask(shared)).toBeNull()

    // A worktree and a submodule keep their repository elsewhere on purpose, and it names them in return.
    const tree = path.join(dir, 'linked-tree')
    git(other, 'worktree', 'add', '-q', '--detach', tree)
    expect(await ask(tree)).toEqual({ content: 'hello' })
    // The same file in another folder: the repository names the worktree, not this one.
    const copied = path.join(dir, 'copied')
    fs.mkdirSync(copied)
    fs.copyFileSync(path.join(tree, '.git'), path.join(copied, '.git'))
    expect(await ask(copied)).toBeNull()
    // Its own `.git`, whose objects and refs are links to another's. A junction needs no rights on Windows.
    const linked = path.join(dir, 'linked')
    fs.mkdirSync(path.join(linked, '.git'), { recursive: true })
    fs.copyFileSync(path.join(other, '.git', 'HEAD'), path.join(linked, '.git', 'HEAD'))
    for (const store of ['objects', 'refs']) fs.symlinkSync(path.join(other, '.git', store), path.join(linked, '.git', store), 'junction')
    expect(git(linked, 'cat-file', 'blob', 'HEAD:a.dat')).toBe('hello')
    expect(await ask(linked)).toBeNull()
    const parent = path.join(dir, 'parent')
    fs.mkdirSync(parent)
    git(parent, 'init', '-q')
    git(parent, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', `file://${slash(other).replace(/^(?=[A-Za-z]:)/, '/')}`, 'sub')
    expect(await ask(path.join(parent, 'sub'))).toEqual({ content: 'hello' })
  })

  it('reads a workspace through a directory link to its own repository', async ({ skip }) => {
    const repo = touchedAlike('physical-repo', '')
    git(repo, 'add', '.')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'x')
    const alias = path.join(dir, 'workspace-alias')
    try {
      fs.symlinkSync(repo, alias, process.platform === 'win32' ? 'junction' : 'dir')
    } catch (error) {
      const { code } = error as NodeJS.ErrnoException
      if (code === 'EPERM' || code === 'EACCES' || code === 'ENOSYS' || code === 'ENOTSUP') {
        skip(`Directory links are unavailable: ${code}`)
        return
      }
      throw error
    }

    const run = safeGit(alias, { maxBuffer: 1e6 })
    // Git can report the physical path even though the workspace was registered by its alias.
    const top = path.resolve((await run(['rev-parse', '--show-toplevel'])).trim())
    expect(top).not.toBe(alias)
    const trusted = (root: string) => path.relative(alias, root) === ''
    expect(await gitOriginal(alias, path.join(alias, 'a.dat'), run, trusted)).toEqual({ content: 'hello' })
    expect(await gitOriginal(alias, path.join(alias, 'a.dat'), run, () => false)).toBeNull()
  })

  it('lets nobody compare when the list of filters cannot be read; none at all is no failure', async () => {
    await expect(ownFiltersOff(async () => { throw Object.assign(new Error('x'), { code: 128 }) })).rejects.toThrow()
    await expect(ownFiltersOff(async () => '')).resolves.toEqual([])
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
