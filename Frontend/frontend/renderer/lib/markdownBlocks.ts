/**
 * Cuts a markdown answer into pieces that parse the same alone as together, so a streamed
 * answer re-parses only its last piece. Without it every arriving chunk parsed and highlighted
 * the whole answer again, and the page did little else while a long answer came in.
 *
 * A cut is made only at a blank line whose next line closes everything before it: not indented
 * (it could belong to a list item or indented code), not a list marker (it could continue a
 * loose list) and not inside a fence. When in doubt there is no cut, which costs time, never
 * correctness.
 */

// Definitions work across the whole document, and a line-start `<` can open an HTML block that
// runs over blank lines: such an answer is never cut.
const WHOLE_ONLY = /^ {0,3}(?:\[[^\]\n]+\]:|<)/m;
const CONTINUES = /^(?:\s|[-*+](?:\s|$)|\d{1,9}[.)](?:\s|$))/;
const FENCE = /^(\s*)(`{3,}|~{3,})(.*)$/;

export function splitMarkdownBlocks(text: string): string[] {
  if (!text.includes('\n\n') || WHOLE_ONLY.test(text)) return [text];
  const lines = text.split('\n');
  const blocks: string[] = [];
  let start = 0;
  let fence: { indent: number; mark: string } | null = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!fence && i > start && line && lines[i - 1] === '' && !CONTINUES.test(line)) {
      blocks.push(lines.slice(start, i).join('\n'));
      start = i;
    }
    const m = FENCE.exec(line);
    if (!m) continue;
    const [, pad, mark, rest] = m;
    if (!fence) {
      if (mark[0] === '~' || !rest.includes('`')) fence = { indent: pad.length, mark };
    } else if (mark[0] === fence.mark[0] && mark.length >= fence.mark.length
        && pad.length <= fence.indent + 3 && !rest.trim()) {
      fence = null;
    }
  }
  blocks.push(lines.slice(start).join('\n'));
  return blocks;
}
