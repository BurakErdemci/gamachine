import { execFile } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import type { RunGit } from './git-original'

/**
 * Reads a project's repository without letting its own settings run anything. The folder may come from anywhere,
 * and `.git/config` inside it is as untrusted as its files:
 * - `core.fsmonitor` names a program that `git status` starts;
 * - in a partial clone a missing object is fetched on the way, and the remote's settings (`core.sshCommand`, an
 *   `ext::` address) start programs too. No lazy fetch, and no protocol at all if something still tries one: an
 *   empty GIT_ALLOW_PROTOCOL refuses ssh, https, http, git, file and ext (measured, git 2.52 on Windows,
 *   23 Dec 2026; `protocol.ext.allow=always` in the repository does not bring it back);
 * - its hooks: `git status` rewrites the index on the way and then calls `post-index-change`. No optional locks,
 *   so nothing is written, and no folder to take a hook from.
 */
export function safeGit(cwd: string, { maxBuffer, timeout = 8000, settings = [] }: { maxBuffer: number; timeout?: number; settings?: [key: string, value: string][] }): RunGit {
  // Through the environment, not `-c`: a filter's name may hold a `=`.
  const given: Record<string, string> = { GIT_CONFIG_COUNT: String(settings.length) }
  settings.forEach(([key, value], i) => { given[`GIT_CONFIG_KEY_${i}`] = key; given[`GIT_CONFIG_VALUE_${i}`] = value })
  return args => new Promise((resolve, reject) => {
    execFile('git', ['--no-optional-locks', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', '-C', cwd, ...args], {
      timeout, maxBuffer, windowsHide: true,
      env: { ...process.env, GIT_NO_LAZY_FETCH: '1', GIT_TERMINAL_PROMPT: '0', GIT_ALLOW_PROTOCOL: '', ...given },
    }, (err, stdout) => (err ? reject(err) : resolve(stdout)))
  })
}

/** Settings with which a repository names a program for Git LFS to start. */
const LFS_PROGRAM = /^lfs\.(extension|customtransfer)\.|^lfs\..*standalonetransferagent$/i
const FILTER_SETTING = /^filter\.[\s\S]*\.(clean|smudge|process|required)$/

/**
 * `git status` compares a file whose date changed but whose size did not by running the project's `clean` filter
 * over it. This names the filters the repository itself defines and answers the settings that switch them off for
 * one run; the ones in the user's own settings (Git LFS, as a rule) stay, or every LFS file would look changed.
 * Rejects when nothing may be compared:
 * - the list cannot be read, or a name in it did not survive the reading (bytes that are not UTF-8): the setting
 *   answered for it would switch off another name;
 * - the repository names a program for Git LFS, which the user's own LFS filter would start.
 */

export async function ownFiltersOff(run: RunGit): Promise<[key: string, value: string][]> {
  // Git's regexp can omit malformed UTF-8 before we have a chance to reject it.
  const listed = await run(['config', '--show-scope', '--name-only', '-z', '--list'])
  const parts = listed.split('\0').filter(Boolean)
  const names = new Set<string>()
  for (let i = 0; i + 1 < parts.length; i += 2) {
    if (parts[i] !== 'local' && parts[i] !== 'worktree') continue
    const key = parts[i + 1]
    const filter = FILTER_SETTING.test(key)
    if (!filter && !key.startsWith('lfs.')) continue
    if (key.includes('\uFFFD') || LFS_PROGRAM.test(key)) throw new Error('the repository cannot be compared safely')
    if (filter) names.add(key.slice('filter.'.length, key.lastIndexOf('.')))
  }
  return [...names].flatMap((name): [string, string][] => [[`filter.${name}.clean`, ''], [`filter.${name}.process`, ''], [`filter.${name}.required`, 'false']])
}

const real = (p: string) => { const r = fs.realpathSync.native(p); return process.platform === 'win32' ? r.toLowerCase() : r }
const within = (child: string, parent: string) => child === parent || child.startsWith(parent.endsWith(path.sep) ? parent : parent + path.sep)

/**
 * Whether the repository git found for `top` is that folder's own. `.git` may be a file or a link, and `commondir`
 * inside it a path: each can point at a repository the user never opened, whose text would then be shown as this
 * project's. One that lies elsewhere counts only when it names `top` in return, as git writes it for a linked
 * worktree and for a submodule.
 */
export async function ownRepository(run: RunGit, top: string, trusted: (root: string) => boolean): Promise<boolean> {
  try {
    const [gitDir, common] = (await run(['rev-parse', '--path-format=absolute', '--git-dir', '--git-common-dir'])).split(/\r?\n/).filter(Boolean).map(real)
    const home = real(top)
    const known = (dir: string) => within(dir, home) || trusted(dir)
    // Its own stores, not links to another's. Alternates stay allowed: git writes them for a shared clone.
    for (const store of ['HEAD', 'objects', 'refs']) {
      const at = path.join(common, store)
      if (fs.existsSync(at) && !within(real(at), common)) return false
    }
    if (known(gitDir) && known(common)) return true
    if (gitDir !== common) {
      if (path.dirname(gitDir) !== path.join(common, 'worktrees')) return false
      // The folder is compared, not its `.git`: that one may itself be a link to another worktree's.
      const back = path.resolve(gitDir, fs.readFileSync(path.join(gitDir, 'gitdir'), 'utf8').trim())
      return path.basename(back) === '.git' && real(path.dirname(back)) === home
    }
    const tree = (await run(['config', '--file', path.join(gitDir, 'config'), 'core.worktree'])).trim()
    return !!tree && real(path.resolve(gitDir, tree)) === home
  } catch { return false }
}
