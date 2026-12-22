import { readdirSync, readFileSync } from 'fs';
import path from 'path';
import { describe, expect, it } from 'vitest';

const root = path.join(__dirname, '..', 'renderer');
const files = (dir: string, ext: string): string[] => readdirSync(dir, { withFileTypes: true }).flatMap(e => {
  const p = path.join(dir, e.name);
  if (e.isDirectory()) return e.name === '.next' || e.name === 'public' ? [] : files(p, ext);
  return p.endsWith(ext) ? [p] : [];
});

/** Every `.lex` slot in the source: its class list and the theme words that follow it. */
const slots = files(path.join(root, 'components'), '.tsx').flatMap(file => {
  const parts = readFileSync(file, 'utf8').split(/className="((?:[^"]* )?lex(?: [^"]*)?)"/);
  return parts.slice(1).filter((_, i) => i % 2 === 0).map((cls, i) => ({
    at: `${path.basename(file)} "${cls}"`,
    cls: cls.split(' '),
    words: [...parts[2 * i + 2].matchAll(/^\s*(?:>\s*)?<span className="lex-([a-z])"/gm)].map(m => m[1])
      .concat([...parts[2 * i + 2].split('\n')[0].matchAll(/className="lex-([a-z])"/g)].map(m => m[1])),
  }));
});

describe('lexicon slots', () => {
  it('finds the slots it checks', () => {
    expect(slots.length).toBeGreaterThanOrEqual(11);
    expect(slots.filter(s => s.words.includes('p')).length).toBeGreaterThanOrEqual(6);
  });

  it.each(['p', 'w', 's'])('a slot is marked has-%s exactly when it holds that word', word => {
    for (const slot of slots) expect([slot.at, slot.cls.includes(`has-${word}`)]).toEqual([slot.at, slot.words.includes(word)]);
  });

  it('no stylesheet hides siblings through :has(), which made each inserted element restyle the page', () => {
    for (const file of files(path.join(root, 'styles'), '.css')) {
      const css = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
      expect([path.basename(file), css.match(/:has\([^{]*\)\s*[>+~ ]\s*(?:\*|:not\()[^{]*/g)]).toEqual([path.basename(file), null]);
    }
  });
});
