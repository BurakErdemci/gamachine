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

const CONTINUES = /^(?:\s|[-*+](?:\s|$)|\d{1,9}[.)](?:\s|$))/;
const LIST_MARKER_PREFIX = /^\d{1,9}$/;
const FENCE = /^([ \t]*(?:(?:>[ \t]*|(?:[-*+]|\d{1,9}[.)])[ \t]+))*)(`{3,}|~{3,})(.*)$/;

export function splitMarkdownBlocks(text: string): string[] {
  // Definitions can affect earlier blocks; a carriage return can change where lines end.
  if (!text.includes('\n\n') || text.includes(']:') || text.includes('\r')) return [text];
  const lines = text.split('\n');
  const blocks: string[] = [];
  let start = 0;
  let fence: string | null = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    // A final line of digits can still grow into a list marker and continue a loose list.
    const pendingMarker = i === lines.length - 1 && LIST_MARKER_PREFIX.test(line);
    if (!fence && i > start && line && lines[i - 1] === '' && !CONTINUES.test(line) && !pendingMarker) {
      blocks.push(lines.slice(start, i).join('\n'));
      start = i;
    }
    if (!fence && /^ {0,3}</.test(line)) break; // HTML can run over later blank lines.
    const match = FENCE.exec(line);
    if (!match) continue;
    const [, prefix, mark, rest] = match;
    if (fence && mark[0] === fence[0] && mark.length >= fence.length
        && /^ {0,3}$/.test(prefix) && /^[ \t]*$/.test(rest)) {
      fence = null;
    } else if (prefix) {
      // In a container we cannot reliably follow the fence state past this block.
      break;
    } else if (!fence && (mark[0] === '~' || !rest.includes('`'))) {
      fence = mark;
    }
  }
  blocks.push(lines.slice(start).join('\n'));
  return blocks;
}
