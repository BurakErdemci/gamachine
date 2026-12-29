import fs from 'node:fs'
import path from 'node:path'
import { ownRepository } from './safe-git'

/** Runs git with these arguments and gives its output; rejects on a non-zero exit. */
export type RunGit = (args: string[]) => Promise<string>

/**
 * A file's text in the last commit, for the change view of the Kod tab. `missing`: the project is a repository
 * and the commit does not hold the file. Null: nothing can be said (no repository, no commit, git failed).
 * The caller has checked that the file may be read; `trusted` keeps a repository around the project, which the
 * user never opened, out of it, as `git-status` does.
 */
export async function gitOriginal(workspacePath: string, fullPath: string, run: RunGit, trusted: (root: string) => boolean, own = ownRepository): Promise<{ content: string } | { missing: true } | null> {
  const rel = path.relative(workspacePath, fullPath).split(path.sep).join('/')
  if (!rel || rel.startsWith('../') || path.isAbsolute(rel)) return null
  try {
    const top = (await run(['rev-parse', '--show-toplevel'])).trim()
    if (!top) return null
    // Git may report the physical spelling of the trusted workspace (a link or a short path).
    if (!trusted(top) && (!trusted(workspacePath) ||
      path.relative(fs.realpathSync.native(workspacePath), fs.realpathSync.native(top)) !== '')) return null
    if (!await own(run, top, trusted)) return null
    // `./` takes the path from the project folder, also when the repository starts above it. Literal: a file
    // name may hold `*` or `[`.
    const listed = await run(['--literal-pathspecs', 'ls-tree', '-z', '--name-only', 'HEAD', '--', `./${rel}`])
    if (!listed) return { missing: true }
    // cat-file gives the stored bytes: no text conversion or program of the repository's own settings runs.
    const content = await run(['cat-file', 'blob', `HEAD:./${rel}`])
    return content.includes('\0') ? null : { content }
  } catch { return null }
}
