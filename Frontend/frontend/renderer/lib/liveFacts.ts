import type { Message } from '../components/home/types';
import { decisionsOf, moveDecisions } from './decisions';

/**
 * The backend stores an answer's text and nothing of how it came about: no steps, no play test, no
 * decided cards. A chat is read again every time it is opened, so all of that used to be gone after one
 * look at another chat. Here a stored answer takes over what this window knows about the same answer,
 * recognised by its text (the stored one may have lost blank space at its end; the steps' places count
 * from the start). Only for as long as the window lives.
 */
export function keepLiveFacts(before: Message[], stored: Message[]): Message[] {
  if (!Array.isArray(stored)) return stored;
  const known = before.filter(m => m.role === 'assistant' && (
    decisionsOf(m.id).length || (m.content && (m.tool_calls?.length || m.took_ms != null || m.thinking))
  ));
  if (!known.length) return stored;
  const out = [...stored];
  // From the end: the same short answer given twice belongs to the later turn first.
  for (let i = out.length - 1; i >= 0 && known.length; i--) {
    const row = out[i];
    if (row.role !== 'assistant') continue;
    const sameId = known.findIndex(live => live.id === row.id);
    let k = sameId < 0 ? known.length - 1 : sameId;
    if (sameId < 0) {
      while (k >= 0 && !(known[k].content.startsWith(row.content) && !known[k].content.slice(row.content.length).trim())) k--;
    }
    if (k < 0) continue;
    const [live] = known.splice(k, 1);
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
