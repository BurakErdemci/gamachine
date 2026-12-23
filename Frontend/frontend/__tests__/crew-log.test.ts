/** What the crew screen knows beyond a helper's last record: its steps, its words, its job. */
import { describe, expect, it } from 'vitest'
import { briefOf, didOf, followSteps, jobOf } from '../renderer/lib/crewLog'
import { cevir } from '../renderer/lib/i18n'

const step = (tool: string, target = '', ok = true) => ({ tool, target, ok })
const rec = (steps_done: number, last_steps: any[], over = {}) => ({ phase: 'thinking' as const, steps_done, steps_failed: 0, elapsed_s: steps_done * 3, last_steps, ...over })

describe('the steps of a turn', () => {
  it('are kept after the record has forgotten them, and the same record twice adds nothing', () => {
    const all = Array.from({ length: 8 }, (_, i) => step('Read', `a/${i}.cs`))
    let log = followSteps(undefined, rec(4, all.slice(0, 4)))
    log = followSteps(log, rec(8, all.slice(3)))
    expect(followSteps(log, rec(8, all.slice(3)))).toBe(log)
    expect(log.steps.map(s => s.target)).toEqual(all.map(s => s.target))
  })
  it('stay when the helper has finished, with its last words and its time', () => {
    const log = followSteps(undefined, rec(1, [step('Bash', 'ls')], { last_said: ' Bakıyorum. ', elapsed_s: 41 }))
    expect(followSteps(log, null)).toBe(log)
    expect(followSteps(log, { phase: 'queued', steps_done: 0, elapsed_s: 0, last_steps: [] })).toBe(log)
    expect([log.said, log.seconds]).toEqual(['Bakıyorum.', 41])
  })
  it('begin anew with a new turn, also one that has already done as much', () => {
    const log = followSteps(undefined, rec(2, [step('Read', 'x/a.cs'), step('Read', 'x/b.cs')], { elapsed_s: 90 }))
    expect(followSteps(log, rec(1, [step('Edit', 'x/c.cs')])).steps.map(s => s.target)).toEqual(['x/c.cs'])
    expect(followSteps(log, rec(2, [step('Edit', 'x/c.cs'), step('Edit', 'x/d.cs')], { elapsed_s: 10 })).steps.map(s => s.target)).toEqual(['x/c.cs', 'x/d.cs'])
  })
  it('are told in the past, and one that repeats is told once with its count', () => {
    const did = didOf([step('Read', 'x/a.cs'), step('Bash', 'npm test'), step('Bash', 'npm run build'), step('Bash', 'npm test', false)])
    expect(did.map(d => [cevir(d.key, d.values), d.times, d.ok])).toEqual([['a.cs okudu', 1, true], ['Komut çalıştırdı', 2, true], ['Komut çalıştırdı', 1, false]])
  })
  it('every word for a running step has one for a finished step, in both languages', async () => {
    const src = (await import('node:fs')).readFileSync('renderer/lib/i18n.tsx', 'utf8')
    const keys = (p: string) => [...src.matchAll(new RegExp(`'${p}\\.(\\w+)':`, 'g'))].map(m => m[1])
    const now = new Set(keys('now')); ['playWait', 'playEnd', 'yours', 'think'].forEach(k => now.delete(k))
    expect([...now].filter(k => keys('did').filter(d => d === k).length !== 2)).toEqual([])
  })
})

describe('the job', () => {
  const contract = '\n\nIn the main editor, edit only your assigned scenes through scene_visit. More.\n\n[GAMACHINE SUB-AGENT] You are a sub-agent.'
  it('is the first sentence of the brief, without what the backend adds for the helper', () => {
    expect(jobOf(`# Çan\n\nİkinci paragraf.${contract}`)).toEqual({ line: 'Çan', whole: '# Çan\n\nİkinci paragraf.', more: true })
    expect(jobOf(`- **BellGlow.cs** dosyasını yaz. Sonra dene.${contract}`)?.line).toBe('BellGlow.cs dosyasını yaz.')
    expect(jobOf(`Tek cümle.${contract}`)?.more).toBe(false)
    expect(briefOf(`Yap.\n\nYou work in an editorless Unity worktree on x.`)).toBe('Yap.')
  })
  it('is cut between two words when it never ends, and there is none without a brief', () => {
    const line = jobOf('kelime '.repeat(60))!.line
    expect(line.length).toBeLessThan(182)
    expect(line.endsWith('kelime…')).toBe(true)
    expect([jobOf(null), jobOf('  '), jobOf(contract)]).toEqual([null, null, null])
  })
})
