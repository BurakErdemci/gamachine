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
export function safeGit(cwd: string, { maxBuffer, timeout = 8000, settings = [] }: { maxBuffer: number; timeout?: number; settings?: [key: string, value: string][] }): RunGit {
  // Through the environment, not `-c`: a filter's name may hold a `=`.
  const given: Record<string, string> = { GIT_CONFIG_COUNT: String(settings.length) }
  settings.forEach(([key, value], i) => { given[`GIT_CONFIG_KEY_${i}`] = key; given[`GIT_CONFIG_VALUE_${i}`] = value })
  return args => new Promise((resolve, reject) => {
    execFile('git', ['-c', 'core.fsmonitor=false', '-C', cwd, ...args], {
      timeout, maxBuffer, windowsHide: true,
      env: { ...process.env, GIT_NO_LAZY_FETCH: '1', GIT_TERMINAL_PROMPT: '0', GIT_ALLOW_PROTOCOL: '', ...given },
    }, (err, stdout) => (err ? reject(err) : resolve(stdout)))
  })
}

/**
 * `git status` compares a file whose date changed but whose size did not by running the project's `clean` filter
 * over it. This names the filters the repository itself defines and answers the settings that switch them off for
 * one run; the ones in the user's own settings (Git LFS, as a rule) stay, or every LFS file would look changed.
 * Rejects when the list cannot be read: then nothing may be compared.
 */
export async function ownFiltersOff(run: RunGit): Promise<[key: string, value: string][]> {
  let listed = ''
  try {
    listed = await run(['config', '--show-scope', '--name-only', '-z', '--get-regexp', '^filter\\..*\\.(clean|smudge|process|required)$'])
  } catch (error) {
    // 1 is git's word for "no such setting".
    if ((error as { code?: unknown })?.code !== 1) throw error
  }
  const parts = listed.split('\0').filter(Boolean)
  const names = new Set<string>()
  for (let i = 0; i + 1 < parts.length; i += 2) {
    if (parts[i] === 'local' || parts[i] === 'worktree') names.add(parts[i + 1].slice('filter.'.length, parts[i + 1].lastIndexOf('.')))
  }
  return [...names].flatMap((name): [string, string][] => [[`filter.${name}.clean`, ''], [`filter.${name}.process`, ''], [`filter.${name}.required`, 'false']])
}
