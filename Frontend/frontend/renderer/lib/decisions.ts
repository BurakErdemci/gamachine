/**
 * What the user decided on a card, kept in the chat as one line where the card stood. The backend stores
 * the message text only, so these live as long as the window does, like a turn's steps.
 */
import type { GateFailure } from '../hooks/home/gateResponse';

type Delivered = 'approved' | 'rejected' | 'answered';
export type Verdict = Delivered | 'undelivered' | 'unsure';

export const verdictKey = (verdict: Verdict) => `decided.${verdict}` as const;

export function deliveryVerdict(verdict: Delivered, failure?: GateFailure | null | void): Verdict | null {
  if (!failure) return verdict;
  if (failure.answeredElsewhere) return null;
  return failure.uncertain ? 'unsure' : 'undelivered';
}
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
  if (list.some(d => d.key === decision.key)) return false;
  kept.set(messageId, [...list, decision]);
  listeners.forEach(l => l());
  return true;
}

export function forgetDecisions(messageIds: Iterable<number>) {
  let changed = false;
  for (const id of messageIds) if (kept.delete(id)) changed = true;
  if (changed) listeners.forEach(l => l());
}
/** The same answer under another id (the stored row instead of the live one). */
export function moveDecisions(from: number, to: number) {
  const list = kept.get(from);
  if (!list || from === to) return;
  kept.delete(from);
  const already = decisionsOf(to);
  kept.set(to, already.length ? [...list.filter(d => !already.some(a => a.key === d.key)), ...already] : list);
}
export function onDecisions(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export const resetDecisionsForTests = () => { kept.clear(); };
