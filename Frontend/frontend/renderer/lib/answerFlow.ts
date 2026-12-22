/**
 * The order things happened in inside one answer. The stream sends text, steps and cards one after the
 * other, but a message stores the text as one string and the steps as one list, so every step used to be
 * drawn above all the text and pushed down what was being read. A live step and a decision remember how
 * long the answer was when they came (`at`); here the text is cut at those places. Steps without a place
 * (older messages, a turn followed from outside) stay together at the top, as before.
 */
import type { ToolCallEntry } from '../components/home/types';
import type { Decision } from './decisions';

export type FlowPiece =
  | { kind: 'text'; key: string; from: number; text: string; last: boolean }
  | { kind: 'steps'; key: string; at: number; steps: ToolCallEntry[]; last: boolean }
  | { kind: 'decision'; key: string; at: number; decision: Decision };

const FENCE = /^ {0,3}(```|~~~)/gm;

/** The nearest place at or after `at` where the text can be cut without breaking a code block. */
function safeCut(text: string, at: number): number {
  if (at <= 0) return 0;
  if (at >= text.length) return text.length;
  if (((text.slice(0, at).match(FENCE)?.length ?? 0) % 2) === 0) return at;
  const close = /^ {0,3}(```|~~~)[ \t]*$/m.exec(text.slice(at));
  return close ? at + close.index + close[0].length : text.length;
}

export function answerFlow(text: string, steps: ToolCallEntry[] = [], decisions: Decision[] = []): FlowPiece[] {
  const events = [
    ...steps.map((step, i) => ({ at: safeCut(text, step.at ?? 0), order: i, step })),
    // Before the step it let through: that one ends, and shows, after the decision.
    ...decisions.map((decision, i) => ({ at: safeCut(text, decision.at), order: decision.steps - 0.5 + i / 1000, decision })),
  ].sort((a, b) => a.at - b.at || a.order - b.order);

  const out: FlowPiece[] = [];
  let from = 0;
  const say = (to: number) => {
    const part = text.slice(from, to);
    if (part.trim()) out.push({ kind: 'text', key: `t${from}`, from, text: part.replace(/^\n+/, ''), last: false });
    else if (part) return; // only blank space between two steps: they stay one group
    from = to;
  };
  for (const event of events) {
    say(event.at);
    const prev = out[out.length - 1];
    if ('decision' in event) out.push({ kind: 'decision', key: `d${event.decision.key}`, at: event.at, decision: event.decision! });
    else if (prev?.kind === 'steps') prev.steps.push(event.step!);
    else out.push({ kind: 'steps', key: `s${event.step!.id ?? event.order}`, at: event.at, steps: [event.step!], last: false });
  }
  say(text.length);
  const last = out[out.length - 1];
  if (last && last.kind !== 'decision') last.last = true;
  return out;
}

/** The end of the last whole word at or before `length`, so words appear whole. */
export function wordEnd(text: string, length: number): number {
  if (length >= text.length) return text.length;
  let i = Math.max(0, Math.floor(length));
  const from = i;
  while (i > 0 && !/\s/.test(text[i - 1])) i--;
  // A very long run without a space (a link, a path) goes on letter by letter.
  return from - i > 32 ? from : i;
}

/**
 * The answer was replaced by its final text. A place stays where it was while the text before it is the
 * same; otherwise the steps go back to the top, never into the middle of another sentence.
 */
export function keepPlaces(before: string, after: string, steps: ToolCallEntry[] | undefined): ToolCallEntry[] | undefined {
  if (before === after || !steps?.some(s => s.at)) return steps;
  return steps.map(s => (s.at && before.slice(0, s.at) !== after.slice(0, s.at) ? { ...s, at: 0 } : s));
}
