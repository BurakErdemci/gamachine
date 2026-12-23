import { beforeEach, describe, expect, it } from 'vitest'
import { CHAT_WORK_KEY, endOf, fileKey, helperFiles, inProject, joinFiles, touched, WorkBook, writes } from '../renderer/lib/chatWork'
import { changeInChat, changeSinceCommit } from '../renderer/lib/fileChange'
import { changeGroups, withoutTwins } from '../renderer/lib/changeGroups'
import type { Message, ToolCallEntry } from '../renderer/components/home/types'
import type { Helper } from '../renderer/hooks/home/useHelpers'

const P = 'C:\\Games\\Demo'
const at = (rel: string) => `${P}\\${rel}`
let n = 0
const edit = (rel: string, old: string, next: string, more: Partial<ToolCallEntry> = {}): ToolCallEntry => ({ tool: 'Edit', id: `s${++n}`, args: { file_path: at(rel), old_string: old, new_string: next }, success: true, ...more })
const create = (rel: string, content: string): ToolCallEntry => ({ tool: 'Write', id: `s${++n}`, args: { file_path: at(rel), content }, success: true, output: `File created successfully at: ${at(rel)}` })
const answer = (steps: ToolCallEntry[], more: Partial<Message> = {}): Message => ({ id: ++n, role: 'assistant', content: 'ok', smells: [], timestamp: '', tool_calls: steps, ...more })

beforeEach(() => localStorage.clear())

describe('what a step wrote', () => {
  it('takes a path inside the project, absolute or relative, and no scratch file', () => {
    expect(writes(edit('Assets\\A.cs', 'a', 'b'), P)).toBe(at('Assets\\A.cs'))
    expect(writes({ tool: 'write_file', args: { path: 'Assets/A.cs' } }, P)).toBe(at('Assets\\A.cs'))
    expect(inProject('C:\\Temp\\x.cs', P)).toBeNull()
    expect(inProject('C:\\Games\\DemoTwo\\x.cs', P)).toBeNull()
    expect(inProject('..\\x.cs', P)).toBeNull()
  })
  it('is silent about reads, commands and deletions', () => {
    expect(writes({ tool: 'Read', args: { file_path: at('Assets\\A.cs') } }, P)).toBeNull()
    expect(writes({ tool: 'Bash', args: { command: 'touch Assets/A.cs' }, summary: 'Assets/A.cs' }, P)).toBeNull()
    expect(writes({ tool: 'delete_file', args: { path: 'Assets/A.cs' } }, P)).toBeNull()
  })
  it('counts lines over all edits of a file: one that came and went again is not counted', () => {
    const { files } = touched([edit('A.cs', 'x', 'x\ny'), edit('A.cs', 'x\ny', 'x\nz'), create('B.cs', 'one\ntwo\n')], P)
    expect(files.map(f => [f.path, f.size, !!f.fresh])).toEqual([[at('A.cs'), { add: 1, del: 0 }, false], [at('B.cs'), { add: 2, del: 0 }, true]])
  })
  it('gives no number when one step did not say what it wrote', () => {
    expect(touched([edit('A.cs', 'x', 'y'), { tool: 'Edit', args: { file_path: at('A.cs') }, success: true }], P).files[0].size).toBeUndefined()
  })
  it('names the file being written now, and only while nothing came after it', () => {
    const open = edit('A.cs', 'x', 'y', { success: undefined })
    expect(touched([open], P).now).toBe(at('A.cs'))
    expect(touched([open, edit('B.cs', 'x', 'y')], P).now).toBeNull()
    expect(touched([edit('A.cs', 'x', 'y', { success: false })], P).files).toEqual([])
  })
})

describe('the record of a chat', () => {
  it('is written at the end of a turn, once for each step, and survives a restart', () => {
    const book = new WorkBook()
    const first = answer([edit('A.cs', 'x', 'y')])
    book.turnOver(1, [first], P, 'done', 5)
    book.turnOver(1, [first, answer([edit('B.cs', 'x', 'y\nz')])], P, 'fail', 6)
    const now = book.get(1)!
    expect(now.files.map(f => f.size)).toEqual([{ add: 1, del: 1 }, { add: 2, del: 1 }])
    expect([now.end, now.at]).toEqual(['fail', 6])
    const later = new WorkBook()
    expect(later.get(1)!.files.map(f => f.path)).toEqual([at('A.cs'), at('B.cs')])
    later.turnOver(1, [answer([edit('A.cs', 'y', 'y\nw')])], P, 'done', 7)
    expect(later.get(1)!.files[0].size).toEqual({ add: 2, del: 1 })
  })
  it('keeps the same objects when a helper says what is known, and its name when it was the first', () => {
    const book = new WorkBook()
    const h = { agent_id: '1', chat_id: 9, name: 'theatre', status: 'running', provider_type: 'subscription', model_name: 'gpt-6-luna', progress: { last_steps: [{ tool: 'Edit', target: 'Assets/A.cs', ok: true }, { tool: 'Read', target: 'Assets/B.cs' }, { tool: 'Edit', target: 'Assets/Very…', ok: true }] } } as Helper
    book.add(1, P, helperFiles(h, P), [])
    const was = book.get(1)
    expect(was!.files.map(f => [f.path, f.by?.name, f.by?.cast])).toEqual([[at('Assets\\A.cs'), 'theatre', 'codex']])
    let told = 0
    book.subscribe(() => { told++ })
    book.add(1, P, helperFiles(h, P), [])
    expect(book.get(1)).toBe(was)
    expect(told).toBe(0)
    book.turnOver(1, [answer([edit('Assets\\C.cs', 'x', 'y')])], P, 'done')
    expect(book.get(1)!.files.map(f => f.by?.name)).toEqual(['theatre', undefined])
  })
  it('lets go of chats that are gone and reads broken storage as nothing', () => {
    const book = new WorkBook()
    book.turnOver(1, [], P, 'done'); book.turnOver(2, [], P, 'done')
    book.keep([2])
    expect([book.get(1), !!book.get(2)]).toEqual([null, true])
    localStorage.setItem(CHAT_WORK_KEY, '[[1,{"files":7}],null,"x"]')
    expect(new WorkBook().get(1)).toBeNull()
  })
  it('says how a turn ended', () => {
    expect(endOf([answer([])], false)).toBe('done')
    expect(endOf([answer([])], true)).toBe('fail')
    expect(endOf([answer([], { stopped: true })], true)).toBe('stop')
  })
  it('gives the same list back when there is nothing new', () => {
    const files = [{ path: at('A.cs') }]
    expect(joinFiles(files, [{ path: at('a.CS') }])).toBe(files)
  })
})

describe('what changed in a file', () => {
  it('takes this chat\'s edits back from the text on disk, whatever its line ends', () => {
    const steps = [edit('A.cs', 'int a = 1;', 'int a = 2;'), edit('A.cs', 'int b;', 'int b;\nint c;')]
    expect(changeInChat(steps, at('A.cs').toUpperCase(), 'int a = 2;\r\nint b;\r\nint c;\r\n', P)).toEqual({ before: 'int a = 1;\nint b;\n', after: 'int a = 2;\nint b;\nint c;\n', source: 'chat' })
  })
  it('claims nothing when the text went on without it, stands there twice, or was only removed', () => {
    expect(changeInChat([edit('A.cs', 'x', 'y')], at('A.cs'), 'z', P)).toBeNull()
    expect(changeInChat([edit('A.cs', 'x', 'y')], at('A.cs'), 'y y', P)).toBeNull()
    expect(changeInChat([edit('A.cs', 'x', '')], at('A.cs'), 'z', P)).toBeNull()
  })
  it('knows a file this chat made', () => {
    expect(changeInChat([create('A.cs', 'a'), edit('A.cs', 'a', 'b')], at('A.cs'), 'b', P)).toEqual({ before: '', after: 'b', source: 'new' })
  })
  it('compares with the last commit otherwise', () => {
    expect(changeSinceCommit({ content: 'a\n' }, 'b\r\n')).toEqual({ before: 'a\n', after: 'b\n', source: 'git' })
    expect(changeSinceCommit({ content: 'a\n' }, 'a\r\n')).toBeNull()
    expect(changeSinceCommit({ missing: true }, 'a')?.source).toBe('new')
    expect(changeSinceCommit(null, 'a')).toBeNull()
  })
})

describe('git changes as somebody reads them', () => {
  const f = (rel: string) => ({ path: rel, rel, status: 'modified' })
  it('folds a .meta into its own file or folder and keeps one that changed alone', () => {
    expect(withoutTwins([f('Assets/A.cs'), f('Assets/A.cs.meta'), f('Assets/B.meta'), f('Assets/B/C.cs'), f('Assets/Alone.png.meta')]).map(x => x.rel)).toEqual(['Assets/A.cs', 'Assets/B/C.cs', 'Assets/Alone.png.meta'])
  })
  it('groups by the first two folders, the game first and packages last', () => {
    expect(changeGroups([f('Packages/x/a.cs'), f('dev/film/a.mp4'), f('Assets/Scripts/Deep/a.cs'), f('Assets/Scripts/b.cs'), f('README.md')]).map(g => [g.dir, g.files.length]))
      .toEqual([['Assets/Scripts', 2], ['', 1], ['dev/film', 1], ['Packages/x', 1]])
  })
  it('compares paths by one key', () => { expect(fileKey('C:\\A\\b.cs')).toBe('c:/a/b.cs') })
})

it('counts two added blank lines in a replacement', () => {
  const steps = [edit('A.cs', 'value', 'value\n\n')]
  expect(touched(steps, P).files[0].size).toEqual({ add: 2, del: 0 })
  expect(touched([create('B.cs', '\n')], P).files[0].size).toEqual({ add: 1, del: 0 })
})

it('omits the number when two fragments may belong to the same line', () => {
  const steps = [edit('A.cs', 'foo', 'bar'), edit('A.cs', 'baz', 'qux')]
  expect(touched(steps, P).files[0].size).toBeUndefined()
})

it('keeps the end of a surviving chat even after its heavy record ages out', () => {
  const book = new WorkBook()
  book.turnOver(1, [answer([edit('A.cs', 'x', 'y')])], P, 'fail', 1)
  for (let i = 2; i <= 151; i++) book.turnOver(i, [answer([create('B.cs', 'x')])], P, 'done', i)
  for (const copy of [book, new WorkBook()]) {
    expect(copy.get(1)?.end).toBe('fail')
    expect(copy.get(1)?.files).toEqual([])
    expect(copy.get(151)?.files).toHaveLength(1)
  }
})

it('records a failed turn without a project, retaining any earlier files', () => {
  const book = new WorkBook()
  book.turnOver(1, [answer([create('A.cs', 'x')])], P, 'done')
  book.turnOver(1, [], null, 'fail')
  book.turnOver(2, [], null, 'stop')
  expect(book.get(1)?.end).toBe('fail')
  expect(book.lay(1, P).files).toHaveLength(1)
  expect(new WorkBook().get(2)?.end).toBe('stop')
})

it('counts each newly reported helper write once, invalidating the old line count', () => {
  const book = new WorkBook()
  book.turnOver(1, [answer([create('A.cs', 'x')])], P, 'done')
  const report = (done: number) => helperFiles({
    agent_id: '1', chat_id: 9, name: 'helper', status: 'running',
    progress: { steps_done: done, last_steps: [{ tool: 'Edit', target: 'A.cs', ok: true }] },
  }, P)
  book.add(1, P, report(1), [])
  expect(book.lay(1, P).files[0]).toMatchObject({ n: 2 })
  expect(book.lay(1, P).files[0].size).toBeUndefined()
  book.add(1, P, report(2), [])
  expect(book.lay(1, P).files[0]).toMatchObject({ n: 3 })
  const was = book.get(1)
  book.add(1, P, report(2), [])
  expect(book.get(1)).toBe(was)
})
