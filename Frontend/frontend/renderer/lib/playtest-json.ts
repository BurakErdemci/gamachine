/**
 * JSON as far as `text` goes. An object the text was cut in is in `open`; a number or word cut short is
 * dropped. A string cut short is kept as a sentence is, or dropped too with `whole`, where half of it would
 * be another value (a path).
 */
export function readJson(text: string, { whole = false } = {}): { value: unknown; cut: boolean; open: Set<unknown> } {
  let i = 0;
  let cut = false;
  const open = new Set<unknown>();
  const END = Symbol('end');
  const space = () => { while (i < text.length && ' \t\r\n'.includes(text[i])) i++; };
  const string = (): string => {
    let out = '';
    i++;
    while (i < text.length && text[i] !== '"') {
      if (text[i] === '\\') {
        const code = text[i + 1];
        if (code === 'u') {
          const n = parseInt(text.slice(i + 2, i + 6), 16);
          if (!Number.isNaN(n)) out += String.fromCharCode(n);
          i += 6;
        } else { out += ({ n: '\n', t: '\t', r: '\r', b: '\b', f: '\f' } as Record<string, string>)[code] ?? code ?? ''; i += 2; }
      } else out += text[i++];
    }
    if (i >= text.length) cut = true; else i++;
    return out;
  };
  const value = (): unknown => {
    space();
    if (i >= text.length) { cut = true; return END; }
    const c = text[i];
    if (c === '"') { const s = string(); return whole && cut ? END : s; }
    if (c === '{' || c === '[') {
      const list = c === '[';
      const out: any = list ? [] : {};
      i++;
      for (;;) {
        space();
        if (i >= text.length) { cut = true; open.add(out); return out; }
        if (text[i] === (list ? ']' : '}')) { i++; return out; }
        if (text[i] === ',') { i++; continue; }
        let key = '';
        if (!list) {
          if (text[i] !== '"') throw new Error('not json');
          key = string();
          space();
          if (cut || i >= text.length) { cut = true; open.add(out); return out; }
          if (text[i++] !== ':') throw new Error('not json');
        }
        const v = value();
        if (v !== END) { if (list) out.push(v); else out[key] = v; }
        if (cut) { open.add(out); return out; }
      }
    }
    const word = /^[^,\]}\s]*/.exec(text.slice(i))![0];
    if (!word) throw new Error('not json');
    i += word.length;
    if (i >= text.length && !/^(true|false|null)$/.test(word)) { cut = true; return END; }
    if (word === 'true') return true;
    if (word === 'false') return false;
    if (word === 'null' || word === 'NaN') return null;
    const n = Number(word);
    if (Number.isNaN(n)) throw new Error('not json');
    return n;
  };
  try {
    const v = value();
    return { value: v === END ? undefined : v, cut, open };
  } catch { return { value: undefined, cut: false, open }; }
}
