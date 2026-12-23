import { execFile } from 'node:child_process'
import type { RunGit } from './git-original'

/**
 * Reads a project's repository without letting its own settings run anything. The folder may come from anywhere,
 * and `.git/config` inside it is as untrusted as its files:
 * - `core.fsmonitor` names a program that `git status` starts;
 * - in a partial clone a missing object is fetched on the way, and the remote's settings (`core.sshCommand`, an
 *   `ext::` address) start programs too. No lazy fetch, and no protocol at all if something still tries one: an
 *   empty GIT_ALLOW_PROTOCOL refuses ssh, https, http, git, file and ext (measured, git 2.52 on Windows,
 *   23 Dec 2026; `protocol.ext.allow=always` in the repository does not bring it back).
 */
export function safeGit(cwd: string, { maxBuffer, timeout = 8000 }: { maxBuffer: number; timeout?: number }): RunGit {
  return args => new Promise((resolve, reject) => {
    execFile('git', ['-c', 'core.fsmonitor=false', '-C', cwd, ...args], {
      timeout, maxBuffer, windowsHide: true,
      env: { ...process.env, GIT_NO_LAZY_FETCH: '1', GIT_TERMINAL_PROMPT: '0', GIT_ALLOW_PROTOCOL: '' },
    }, (err, stdout) => (err ? reject(err) : resolve(stdout)))
  })
}
