import { useSyncExternalStore } from 'react';

export interface QuestionDraft {
  picks: Record<number, string[]>;
  custom: Record<number, string>;
  skipped: Record<number, boolean>;
}

const emptyDraft: QuestionDraft = { picks: {}, custom: {}, skipped: {} };
type Status = 'open' | 'in-flight' | 'decided' | 'failed';
const initial: { status: Status; draft: QuestionDraft } = { status: 'open', draft: emptyDraft };

export class GateCardState {
  private snapshot = initial;
  private listeners = new Set<() => void>();

  constructor(private onUnused?: () => void) {}

  read = () => this.snapshot;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
      this.releaseIfUnused();
    };
  };

  private releaseIfUnused() {
    if (!this.listeners.size && this.snapshot.status !== 'in-flight') this.onUnused?.();
  }

  private update(snapshot: typeof initial) {
    this.snapshot = snapshot;
    for (const listener of this.listeners) listener();
    this.releaseIfUnused();
  }

  begin() {
    const { status, draft } = this.snapshot;
    if (status === 'in-flight') return 'in-flight';
    if (status !== 'open') return 'already-decided';
    this.update({ status: 'in-flight', draft });
    return null;
  }

  finish(status: Status) {
    // A poll or a remote decision can retire the card before the POST returns.
    if (this.snapshot.status !== 'in-flight') return;
    this.update({ status, draft: status === 'open' ? this.snapshot.draft : emptyDraft });
  }

  editDraft(edit: (draft: QuestionDraft) => QuestionDraft) {
    if (this.snapshot.status === 'open') this.update({ status: 'open', draft: edit(this.snapshot.draft) });
  }

  retire() {
    this.update({ status: 'decided', draft: emptyDraft });
  }
}

// The polling hook owns these entries until the backend stops listing the gate.
// The state object is also its lifetime token, so an old reply can never change
// a new gate that uses the same id.
const pendingCards = new Map<string, GateCardState>();
const stateByPresentation = new WeakMap<object, GateCardState>();

function pendingGateCard(gateId: string) {
  let state = pendingCards.get(gateId);
  const status = state?.read().status;
  if (!state || status === 'failed' || status === 'decided') {
    state?.retire();
    state = new GateCardState();
    pendingCards.set(gateId, state);
  }
  return state;
}

export function bindPendingGateCard(gate: { gateId: string }, state = pendingGateCard(gate.gateId)) {
  stateByPresentation.set(gate, state);
  return state;
}

export function stateForGate(gate?: object | null) {
  return gate ? stateByPresentation.get(gate) : undefined;
}

export function retirePendingGate(gateId: string) {
  const state = pendingCards.get(gateId);
  pendingCards.delete(gateId);
  state?.retire();
}

export function prunePendingGateCards(pending: Record<string, unknown>) {
  for (const id of pendingCards.keys()) {
    if (!Object.prototype.hasOwnProperty.call(pending, id)) retirePendingGate(id);
  }
}

// Cards supplied directly have only a mounted lifetime to go on.
const presentedCards = new Map<string, GateCardState>();

export function presentedGateCard(gateId: string) {
  let state = presentedCards.get(gateId);
  if (!state) {
    state = new GateCardState(() => {
      if (presentedCards.get(gateId) === state) presentedCards.delete(gateId);
    });
    presentedCards.set(gateId, state);
  }
  return state;
}

const emptyState = new GateCardState();
export function useGateCardState(state?: GateCardState) {
  const store = state ?? emptyState;
  return useSyncExternalStore(store.subscribe, store.read, store.read);
}
