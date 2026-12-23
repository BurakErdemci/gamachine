/**
 * The first lines of a report written in markdown, still whole markdown: cut between lines, or at a word
 * when one line is longer than the room, with nothing left half open that would print its own signs.
 */
const FENCE = /^ {0,3}(```|~~~)/;
/** A line that only announces what comes after it. */
const LEADS_IN = /^\s*(?:#{1,6}\s.*|(\*\*|__).+\1:?|\|.*\|)\s*$/;

/** Drops the opening sign of what the cut left open and keeps its words. */
function closeInline(text: string): string {
  let out = text.replace(/!?\[([^\]]*)(?:\](?:\([^)]*)?)?$/, '$1');
  for (const mark of ['`', '**', '__', '~~', '*']) {
    const found = [...out.matchAll(mark === '*' ? /(?<!\*)\*(?!\*|\s)|(?<=\S)(?<!\*)\*(?!\*)/g : new RegExp(mark.replace(/\*/g, '\\*'), 'g'))];
    if (found.length % 2) { const at = found[found.length - 1].index!; out = out.slice(0, at) + out.slice(at + mark.length); }
  }
  return out;
}

function cutAtWord(line: string, room: number): string {
  const end = line.slice(0, room + 1).search(/\s+\S*$/);
  return closeInline(end > 0 ? line.slice(0, end) : [...line].slice(0, room).join('')).trimEnd();
}

export function foldMarkdown(text: string, most: { lines: number; chars: number }): { text: string; folded: boolean } {
  const lines = text.trim().split('\n');
  const kept: string[] = [];
  let count = 0;
  let room = most.chars;
  let i = 0;
  let cut = false;
  for (; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) { kept.push(line); continue; }
    if (count >= most.lines) break;
    if (FENCE.test(line)) {
      // A block of code is shown whole or not at all.
      const close = lines.findIndex((l, n) => n > i && FENCE.test(l));
      const block = lines.slice(i, close < 0 ? lines.length : close + 1);
      const size = block.join('\n').length;
      if (count && (count + block.length > most.lines || size > room)) break;
      kept.push(...block.slice(0, most.lines + 2));
      if (block.length > most.lines + 2 || close < 0) { kept.push('```'); }
      if (block.length > most.lines + 2) { i++; cut = true; break; }
      count += block.length;
      room -= size;
      i += block.length - 1;
      continue;
    }
    if (line.length > room) {
      if (count && room < 60) break;
      kept.push(cutAtWord(line, room));
      i++;
      cut = true;
      break;
    }
    kept.push(line);
    count++;
    room -= line.length;
  }
  const folded = cut || lines.slice(i).some(line => line.trim());
  if (!folded) return { text: text.trim(), folded };
  const tidy = () => { while (kept.length && !kept[kept.length - 1].trim()) kept.pop(); };
  tidy();
  while (!cut && kept.length > 1 && LEADS_IN.test(kept[kept.length - 1])) { kept.pop(); tidy(); }
  const last = kept.length - 1;
  if (/^\s*(?:```|~~~|\|)/.test(kept[last])) kept.push('', '…');
  else kept[last] = `${kept[last].trimEnd().replace(/[.,;:…]+$/, '')}…`;
  return { text: kept.join('\n'), folded };
}
