import type { ToolCallEntry } from '../components/home/types';
import { fileKey, textOf, writes, type TextEdit } from './chatWork';

/**
 * What changed in a file, as two texts. In a chat that works on its own no card ever shows a change, and
 * opening the file showed only the result. The text before is worked out from what is really known: the steps
 * of this chat, taken back one by one from the text on disk, or the last commit.
 */
export interface FileChange {
  before: string;
  after: string;
  /** `chat`: what this chat did to it. `new`: it did not exist before. `git`: since the last commit. */
  source: 'chat' | 'new' | 'git';
}

const lines = (s: string) => s.replace(/\r\n/g, '\n');

/** `text` as it was before `edit`; null when its words are not there (any more): then nothing can be claimed. */
function undo(text: string, { old, next, all }: TextEdit): string | null {
  const now = lines(next);
  const was = lines(old);
  // A plain removal leaves no trace of its place.
  if (!now) return null;
  if (all) return text.includes(now) && !was.includes(now) ? text.split(now).join(was) : null;
  const at = text.indexOf(now);
  // Standing there twice, it cannot be said which one the step wrote.
  return at < 0 || text.indexOf(now, at + 1) >= 0 ? null : text.slice(0, at) + was + text.slice(at + now.length);
}

/** The change this chat made to `path`, whose text is `after` now. Null: not from these steps alone. */
export function changeInChat(steps: readonly ToolCallEntry[], path: string, after: string, project: string | null): FileChange | null {
  const mine = steps.filter(s => { const p = s.success === true ? writes(s, project) : null; return p !== null && fileKey(p) === fileKey(path); });
  if (!mine.length) return null;
  const end = lines(after);
  let text: string | null = end;
  for (const step of [...mine].reverse()) {
    const said = textOf(step);
    if (!said) return null;
    if ('whole' in said) return /created successfully/i.test(step.output ?? '') ? { before: '', after: end, source: 'new' } : null;
    for (const edit of [...said.edits].reverse()) {
      text = undo(text, edit);
      if (text === null) return null;
    }
  }
  return text === end ? null : { before: text, after: end, source: 'chat' };
}

/** Since the last commit. `head`: the text there, or `missing` when the commit does not hold the file. */
export function changeSinceCommit(head: { content?: string; missing?: boolean } | null, after: string): FileChange | null {
  if (!head) return null;
  if (head.missing) return { before: '', after: lines(after), source: 'new' };
  if (typeof head.content !== 'string') return null;
  const before = lines(head.content);
  return before === lines(after) ? null : { before, after: lines(after), source: 'git' };
}
