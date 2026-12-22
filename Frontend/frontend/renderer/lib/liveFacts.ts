import type { Message } from '../components/home/types';
import { decisionsOf, moveDecisions } from './decisions';

/** Map each live answer to its stored index, reserving exact ids before pairing repeated text. */
export function matchAnswers(before: Message[], stored: Message[]): Map<Message, number> {
  const matches = new Map<Message, number>();
  const liveAnswers = before.filter(m => m.role === 'assistant');
  const byId = new Map(liveAnswers.map(m => [m.id, m]));
  const storedIds = new Set(stored.filter(m => m.role === 'assistant').map(m => m.id));
  const unmatched = liveAnswers.filter(m => !storedIds.has(m.id) && typeof m.content === 'string');
  // Work backwards so the newest matching answer gets the newest unclaimed row.
  for (let i = stored.length - 1; i >= 0; i--) {
    const row = stored[i];
    if (row.role !== 'assistant') continue;
    let live = byId.get(row.id);
    if (!live) {
      const k = unmatched.findLastIndex(m => m.content.startsWith(row.content) && !m.content.slice(row.content.length).trim());
      if (k >= 0) [live] = unmatched.splice(k, 1);
    }
    if (live) matches.set(live, i);
  }
  return matches;
}

/**
 * The backend stores an answer's text and nothing of how it came about: no steps, no play test, no
 * decided cards. A chat is read again every time it is opened, so all of that used to be gone after one
 * look at another chat. Here a stored answer takes over what this window knows about the same answer,
 * recognised by id first and otherwise by text (the stored one may have lost blank space at its end;
 * the steps' places count from the start). Only for as long as the window lives.
 */
export function keepLiveFacts(before: Message[], stored: Message[]): Message[] {
  if (!Array.isArray(stored)) return stored;
  const hasFacts = (m: Message) => decisionsOf(m.id).length || (m.content && (m.tool_calls?.length || m.took_ms != null || m.thinking));
  if (!before.some(m => m.role === 'assistant' && hasFacts(m))) return stored;
  const out = [...stored];
  for (const [live, i] of matchAnswers(before, stored)) {
    if (!hasFacts(live)) continue;
    const row = stored[i];
    moveDecisions(live.id, row.id);
    out[i] = {
      ...row,
      ...(!row.tool_calls?.length && live.tool_calls?.length ? { tool_calls: live.tool_calls } : {}),
      ...(live.took_ms != null ? { took_ms: live.took_ms } : {}),
      ...(row.thinking == null && live.thinking != null ? { thinking: live.thinking } : {}),
      ...(row.thinking_duration_ms == null && live.thinking_duration_ms != null ? { thinking_duration_ms: live.thinking_duration_ms } : {}),
    };
  }
  return out;
}
