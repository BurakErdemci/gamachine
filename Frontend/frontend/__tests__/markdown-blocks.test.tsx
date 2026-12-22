import { Profiler } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { render } from '@testing-library/react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { describe, expect, it } from 'vitest';
import { splitMarkdownBlocks } from '../renderer/lib/markdownBlocks';
import { MarkdownRenderer } from '../renderer/components/home/MarkdownRenderer';

const html = (text: string) => renderToStaticMarkup(<ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>);
const pieces = (text: string) => splitMarkdownBlocks(text).map(html).join('\n');
const same = (text: string) => expect({ text, html: pieces(text) }).toEqual({ text, html: html(text) });

describe('splitMarkdownBlocks', () => {
  it('cuts plain blocks at blank lines', () => {
    expect(splitMarkdownBlocks('# A\n\npara\n\n```cs\nx\n\ny\n```\n\nend')).toEqual(['# A\n', 'para\n', '```cs\nx\n\ny\n```\n', 'end']);
  });

  it.each([
    ['a fence in a numbered item after a blank line', '1. Run:\n\n   ```bash\nnpm i\n```\n\nThen add:\n\n```cs\nint a;\n\nint b;\n```\n\nDone.'],
    ['indented code followed by a fence', 'Example:\n\n    ```\n\n```\na\n\nb\n```'],
    ['a definition inside a quote', 'see [docs][d]\n\nmore\n\n> [d]: https://example.com'],
    ['a list definition alone', '- [d]: url'],
    ['a definition inside a list', 'see [d]\n\n- [d]: url'],
    ['a quoted footnote definition alone', '> [^1]: note'],
    ['a footnote inside a quote', 'see[^1]\n\n> [^1]: note'],
    ['a definition with a two-line label', '[one two]\n\nmore\n\n[one\ntwo]: https://example.com'],
    ['a definition with an escaped label', '[a\\]]\n\nmore\n\n[a\\]]: https://example.com'],
    ['a two-space fence with a four-space fence line', '  ```\n    ```\n\nstill code\n\n  ```\n\nDone.'],
    ['a CRLF fence with an LF blank line', 'intro\n\n```text\r\none\r\n\ntwo\r\n```\r\n\nend'],
    ['a loose list', '1. a\n\n2. b\n\n3. c\n\ntext'],
    ['a list with an indented paragraph', '- a\n\n  more a\n\n- b\n\ndone'],
    ['a list with a fence inside', '- a\n\n  ```cs\n  x\n\n  y\n  ```\n\n- b\n\nend\n\nend 2'],
    ['indented code over blank lines', 'a\n\n    x\n\n    y\n\nb'],
    ['a longer fence around a shorter one', '````md\n```cs\n\nx\n```\n\nstill code\n````\n\nafter'],
    ['a tilde fence holding backticks', '~~~\n```\n\nx\n~~~\n\nafter\n\nafter 2'],
    ['an unfinished fence', 'a\n\n```cs\nx\n\ny\n\nz'],
    ['a fence line too deep to close', '```\n     ```\n\nstill code\n\n```\n\nafter'],
    ['link definitions', '[a][x]\n\nb\n\n[x]: https://e.com'],
    ['footnotes', 'a[^1]\n\nb\n\n[^1]: note'],
    ['raw html over blank lines', '<!-- a\n\nb -->\n\nc'],
    ['tables and rules', 'a\n\n| x | y |\n|---|---|\n| 1 | 2 |\n\n---\n\nTitle\n===\n\nb'],
    ['two quotes', '> a\n\n> b\n\nc'],
    ['many blank lines', 'a\n\n\n\nb\n\n\n'],
  ])('draws %s as the whole answer would', (_name, text) => same(text));

  it.each(['- ~~~', '> ```', '    ```'])('keeps earlier cuts and stops at a container fence %s', opening => {
    const text = 'Heading\n\nParagraph\n\nExample:\n\n' + opening + '\n\ncode\n\nDone.\n\nAnother.';
    const blocks = splitMarkdownBlocks(text);
    expect(blocks.slice(0, 2)).toEqual(['Heading\n', 'Paragraph\n']);
    expect(blocks).toHaveLength(opening.startsWith(' ') ? 3 : opening.startsWith('>') ? 4 : 3);
    same(text);
  });

  it('never cuts answers with carriage returns or definition syntax', () => {
    for (const tail of ['- [d]: url', '> [^1]: note', '[one\ntwo]: url', '[a\\]]: url', 'a\r\nb']) {
      const text = 'First.\n\nSecond.\n\n' + tail;
      expect(splitMarkdownBlocks(text)).toEqual([text]);
    }
  });

  it('keeps ordinary answers split as they grow one character at a time', () => {
    const text = [
      '# Build', 'First paragraph.', '## Steps', '1. One\n\n2. Two', '| Key | Value |\n|---|---|\n| A | B |',
      '````ts\nconst x = 1;\n\n```\n````not a close\n\nconst y = 2;\n   ````',
      'Another paragraph.', '~~~text\none\n\ntwo\n~~~', 'Done.',
    ].join('\n\n');
    expect(splitMarkdownBlocks(text).length).toBeGreaterThan(5);
    same(text);
    for (const answer of [text, text + '\n\n> ```\n> code\n\nTail.\n\nMore.']) {
      let finished: string[] = [];
      for (let length = 1; length <= answer.length; length++) {
        const blocks = splitMarkdownBlocks(answer.slice(0, length));
        expect(blocks.slice(0, -1).slice(0, finished.length)).toEqual(finished);
        finished = blocks.slice(0, -1);
      }
    }
  });

  it('draws random mixes as the whole answer would, at every length a stream passes through', () => {
    const parts = ['# H', 'text **b** `c`', 'two\nlines', '- a\n- b', '1. a\n\n2. b', '  indented', '    code', '```cs\nint x;\n\nint y;\n```',
      '  ```\n  x\n  ```', '> q', '> q\n\n> r', '| a |\n|---|\n| 1 |', '---', '* s\n\n  t', '~~~\n```\n~~~', '10) x', '-', '+ y\n  ```\n\n  z\n  ```', '\\- no', '***'];
    let seed = 5;
    const pick = (n: number) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
    for (let i = 0; i < 250; i++) {
      const text = Array.from({ length: 2 + pick(6) }, () => parts[pick(parts.length)]).join(['\n\n', '\n\n\n', '\n'][pick(8) < 6 ? 0 : pick(3)]);
      same(text);
      same(text.slice(0, pick(text.length)));
    }
  });
});

describe('a streamed answer', () => {
  it('keeps the finished blocks on screen untouched while the rest arrives', () => {
    const head = 'First paragraph.\n\n```cs\nint x = 1;\n```\n\n';
    const view = render(<Profiler id="m" onRender={() => {}}><MarkdownRenderer content={`${head}Sec`} streaming /></Profiler>);
    const p = view.container.querySelector('p'), code = view.container.querySelector('figure.code code');
    view.rerender(<Profiler id="m" onRender={() => {}}><MarkdownRenderer content={`${head}Second.\n\nThird.`} /></Profiler>);
    expect(view.container.querySelector('p')).toBe(p);
    expect(view.container.querySelector('figure.code code')).toBe(code);
    expect([...view.container.querySelectorAll('p')].map(e => e.textContent)).toEqual(['First paragraph.', 'Second.', 'Third.']);
  });
});
