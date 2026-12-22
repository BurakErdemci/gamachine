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
  const previous = list.find(d => d.key === decision.key);
  if (previous && previous.verdict !== 'undelivered' && previous.verdict !== 'unsure') return false;
  kept.set(messageId, previous
    ? list.map(d => d === previous ? { ...decision, at: d.at, steps: d.steps } : d)
    : [...list, decision]);
  listeners.forEach(l => l());
  return true;
}

// A bridge reply can outlive both its panel and its chat.
export interface DecisionTarget { id?: number }
const posting = new Set<DecisionTarget>();
export function holdDecision(target: DecisionTarget) {
  posting.add(target);
  return () => posting.delete(target);
}
export const hasPendingDecision = (messages: { id: number }[]) =>
  posting.size > 0 && Array.from(posting).some(target => messages.some(m => m.id === target.id));

export function forgetDecisions(messageIds: Iterable<number>) {
  let changed = false;
  for (const id of messageIds) {
    for (const target of posting) if (target.id === id) target.id = undefined;
    if (kept.delete(id)) changed = true;
  }
  if (changed) listeners.forEach(l => l());
}
/** The same answer under another id (the stored row instead of the live one). */
export function moveDecisions(from: number, to: number) {
  for (const target of posting) if (target.id === from) target.id = to;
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
export const resetDecisionsForTests = () => { kept.clear(); posting.clear(); };
