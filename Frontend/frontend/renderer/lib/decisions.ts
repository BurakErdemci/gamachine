/**
 * What the user decided on a card, kept in the chat as one line where the card stood. The backend stores
 * the message text only, so these live as long as the window does, like a turn's steps.
 */
export type Verdict = 'approved' | 'rejected' | 'answered';
export interface Decision {
  /** The card's own key (its gate id): the line takes over from that card. */
  key: string;
  verdict: Verdict;
  /** What was decided on, in the card's own words: a command, a file, the answer. */
  what: string;
  /** `what` is code (a command): drawn as such. */
  code?: boolean;
  /** Who asked, when it was a helper of this chat. */
  who?: string;
  /** Its place: the length of the answer and the number of finished steps when the card was decided. */
  at: number;
  steps: number;
}

const NONE: Decision[] = [];
const kept = new Map<number, Decision[]>();
const listeners = new Set<() => void>();

export const decisionsOf = (messageId: number): Decision[] => kept.get(messageId) ?? NONE;
export function addDecision(messageId: number, decision: Decision) {
  const list = decisionsOf(messageId);
  if (list.some(d => d.key === decision.key)) return;
  kept.set(messageId, [...list, decision]);
  listeners.forEach(l => l());
}
/** The same answer under another id (the stored row instead of the live one). */
export function moveDecisions(from: number, to: number) {
  const list = kept.get(from);
  if (!list || from === to) return;
  kept.delete(from);
  kept.set(to, list);
}
export function onDecisions(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export const resetDecisionsForTests = () => { kept.clear(); };
