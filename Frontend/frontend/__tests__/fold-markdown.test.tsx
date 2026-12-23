/** A helper's report is read as text, folded or not; the signs of its markdown never show. */
import { afterEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { foldMarkdown } from '../renderer/lib/foldMarkdown'
import { HelperResultCard } from '../renderer/components/home/HelperResultCard'
import { cevir } from '../renderer/lib/i18n'

afterEach(cleanup)
const fold = (text: string, chars = 420, lines = 4) => foldMarkdown(text, { lines, chars })

describe('foldMarkdown', () => {
  it('leaves a short text alone and cuts a long one between lines', () => {
    expect(fold('Bir.\n\nİki.')).toEqual({ text: 'Bir.\n\nİki.', folded: false })
    expect(fold('a\nb\nc\nd\ne')).toEqual({ text: 'a\nb\nc\nd…', folded: true })
  })

  it('cuts a long line at a word and leaves no sign open', () => {
    expect(fold('Kapı artık **her zaman kapanıyor** diye', 25).text).toBe('Kapı artık her zaman…')
    expect(fold('Bak: `Assets/Scenes/Hall scene.unity` dosyası', 30).text).toBe('Bak: Assets/Scenes/Hall…')
    expect(fold('Sonuç [uzun bir rapor](C:/Game/rapor uzun.md) içinde', 40).text).toBe('Sonuç uzun bir rapor…')
    expect(fold('Bir *vurgulu söz burada* var', 16).text).toBe('Bir vurgulu söz…')
    expect(fold('x'.repeat(50), 10).text).toBe(`${'x'.repeat(10)}…`)
  })

  it('does not end on a heading, nor inside a block of code', () => {
    expect(fold('Bitti.\n\n**Açmak için**\n1. Aç\n2. Oyna', 420, 2).text).toBe('Bitti…')
    expect(fold('Bitti.\n## Sonuç\nx\ny', 420, 2).text).toBe('Bitti…')
    expect(fold('Bitti.\n```cs\na\nb\nc\nd\n```').text).toBe('Bitti…')
    expect(fold('```cs\n1\n2\n3\n4\n5\n6\n7\n```\nson').text).toBe('```cs\n1\n2\n3\n4\n5\n```\n\n…')
  })
})

it('the card shows text, folded and unfolded, and a file link opens in the workspace', () => {
  const onOpenFile = vi.fn()
  const body = 'Küçük bir hamam yaptım.\n\n**Açıp yürümek için**\n1. `Hamam.unity` sahnesini aç.\n2. **Play**\'e bas.\n3. Yürü.\n\n### Notlar\n- [Hamam.cs](C:/Game/Assets/Hamam.cs) kuruyor.'
  const { container } = render(<HelperResultCard content={`[SUB-AGENT RESULT] #1 "hamam" (m): done\nx\n\n${body}`} onOpenFile={onOpenFile} />)
  const text = () => container.querySelector('.msg-note-body')!
  expect(text().querySelector('strong')?.textContent).toBe('Açıp yürümek için')
  expect(text().querySelectorAll('ol li')).toHaveLength(2)
  expect(text().textContent).not.toMatch(/\*\*|`|1\./)
  expect(text().textContent).not.toContain('Notlar')
  fireEvent.click(screen.getByText(cevir('helper.showMore')))
  expect(text().querySelector('h3')?.textContent).toBe('Notlar')
  expect(text().textContent).not.toMatch(/\*\*|`|###/)
  fireEvent.click(screen.getByText('Hamam.cs'))
  expect(onOpenFile).toHaveBeenCalledWith('C:/Game/Assets/Hamam.cs')
})
