import { describe, expect, it, vi } from 'vitest'
import path from 'node:path'
import { gitOriginal } from '../main/helpers/git-original'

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
