import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Message } from './types';
import { DeferredBody } from './DeferredBody';
import { MarkdownRenderer } from './MarkdownRenderer';
import { ToolGroup } from './ToolGroup';
import { ThinkingBlock } from './ThinkingBlock';
import { HelperWork, OwnWork, WorkPlace } from './LiveWork';
import { playCall, type PlayCall } from '../../lib/playtest';
import { DecisionLine } from './CardSlot';
import { ResultLine } from './ResultLine';
import { answerFlow, wordEnd } from '../../lib/answerFlow';
import type { Decision } from '../../lib/decisions';
import { NewsContext, useNews } from '../../lib/arrival';
import { Ink } from '../../lib/ink';
import { calm } from '../../lib/motion';
import { streamDraw } from '../../lib/streamDraw';

/** Slowest and fastest the words come, and how long the page may be behind what has arrived. */
const MIN_CHARS_PER_S = 70;
const BEHIND_S = 0.42;
const ENDING_S = 0.24;
/** A card waits for the user: the sentence before it is finished at once. */
const CARD_S = 0.06;
/** The stream has been silent this long: its last, maybe unfinished word is shown too. */
const QUIET_MS = 220;
/** Something is still taking its place: a picture on its way, a card or a step line opening. */
const STILL_COMING = '[data-settling], .is-gliding';
/** A picture gets this long to be ready; the words after it wait no longer. */
const SETTLE_MS = 1800;
const PICTURE = /!\[[^\]\n]*(?:\](?:\([^)\n]*(\))?)?)?/g;

/**
 * How much of the answer is on the page. The stream comes in lumps of any size; the words leave here at
 * an even pace, whole, a little behind it. A picture or a step that comes into view is a stop: what
 * follows it is shown once it stands. Draws at most every
 * `streamDraw.everyMs`, like the stream itself. Text that was there when the answer came on screen is
 * simply there.
 */
function usePace(text: string, stops: number[], live: boolean, card: boolean, root: React.RefObject<HTMLElement>): number {
  const ran = useRef(live);
  if (live) ran.current = true;
  const paced = ran.current && streamDraw.everyMs > 0 && !calm();
  const [shown, setShown] = useState(text.length);
  const now = useRef({ text, stops, live, card, shown, at: text.length, speed: MIN_CHARS_PER_S, grew: 0, timer: 0, last: 0, held: 0 });
  const p = now.current;
  if (p.text.length !== text.length) p.grew = performance.now();
  Object.assign(p, { text, stops, live, card });
  const cut = paced ? Math.min(shown, text.length) : text.length;
  p.shown = cut;

  useEffect(() => {
    if (!paced || p.timer || p.shown >= text.length) return;
    p.last = performance.now();
    const step = () => {
      p.timer = 0;
      const t = performance.now();
      const dt = Math.min(200, t - p.last) / 1000;
      p.last = t;
      const waiting = root.current?.querySelector(STILL_COMING);
      if (waiting) p.held ||= t; else p.held = 0;
      if (!waiting || t - p.held > SETTLE_MS) {
        const want = Math.max(MIN_CHARS_PER_S, (p.text.length - p.at) / (p.card ? CARD_S : p.live ? BEHIND_S : ENDING_S));
        p.speed += (want - p.speed) * 0.35;
        p.at = Math.min(p.text.length, Math.max(p.at, p.shown) + p.speed * dt);
        const open = p.live && !p.card && t - p.grew < QUIET_MS;
        const reach = wordEnd(p.text, open ? Math.min(p.at, p.text.length - 0.5) : p.at);
        let next = reach;
        for (const stop of p.stops) if (stop > p.shown && stop < next) next = stop;
        // A picture comes as one thing: not before its address is whole, and nothing with it.
        for (const picture of p.text.matchAll(PICTURE)) {
          const end = picture.index! + picture[0].length;
          const unfinished = !picture[1] && end === p.text.length;
          if (end <= p.shown || (!picture[1] && !unfinished)) continue;
          if (picture.index! < next) next = unfinished && p.live ? picture.index! : end;
          break;
        }
        if (next < reach) p.at = next;
        if (next > p.shown) setShown(next);
      }
      if (p.shown < p.text.length) p.timer = window.setTimeout(step, streamDraw.everyMs);
    };
    p.timer = window.setTimeout(step, streamDraw.everyMs);
  });
  useEffect(() => () => { clearTimeout(p.timer); p.timer = 0; }, [p]);
  return cut;
}

/**
 * One answer in the order it happened: words, steps, a decision, words again (lib/answerFlow.ts), and a
 * closing line when the work is done. An answer that is not being written now is drawn as it always was.
 */
export const AnswerBody: React.FC<{
  msg: Message;
  text: string;
  live: boolean;
  /** A decision card stands under this answer. */
  card: boolean;
  /** Among the newest messages: drawn with the chat instead of when it comes near. */
  now: boolean;
  decisions: Decision[];
  workspacePath: string | null;
  onExportToUnity: (code: string) => void;
  onOpenFile: (path: string) => void;
  /** The page is still behind what has arrived (true) or shows all of it. */
  onWriting?: (messageId: number, on: boolean) => void;
}> = ({ msg, text, live, card, now, decisions, workspacePath, onExportToUnity, onOpenFile, onWriting }) => {
  const root = useRef<HTMLDivElement>(null);
  const news = useNews();
  const steps = msg.tool_calls ?? [];
  const cut = usePace(text, [...steps.map(s => s.at ?? 0), ...decisions.map(d => d.at)], live, card, root);
  const whole = cut >= text.length;
  const flow = answerFlow(whole ? text : text.slice(0, cut),
    whole ? steps : steps.filter(s => (s.at ?? 0) <= cut), whole ? decisions : decisions.filter(d => d.at <= cut));

  useLayoutEffect(() => {
    if (whole || !onWriting) return;
    onWriting(msg.id, true);
    return () => onWriting(msg.id, false);
  }, [whole, msg.id, onWriting]);

  const ink = useRef<Ink | null>(null);
  const seen = useRef<number | null>(null);
  useLayoutEffect(() => {
    const before = seen.current;
    if (before === cut) return;
    seen.current = cut;
    if (before === null && !live) return;
    const bodies = root.current?.querySelectorAll<HTMLElement>(':scope > .msg-body');
    const body = bodies?.[bodies.length - 1];
    if (!body || flow[flow.length - 1]?.kind !== 'text' || calm()) return;
    ink.current ??= new Ink();
    ink.current.write(body, before === null ? 0 : cut - before);
  });
  useEffect(() => () => ink.current?.clear(), []);

  return (
    <NewsContext.Provider value={news}>
      <div ref={root} className="msg-flow" data-behind={whole ? undefined : ''}>
        {msg.thinking && <ThinkingBlock thinking={msg.thinking} durationMs={msg.thinking_duration_ms} going={live && !text && !steps.length} />}
        {msg.tools && <ToolGroup tools={msg.tools} onOpenFile={onOpenFile} live={live} workspacePath={workspacePath} />}
        {flow.map(piece => piece.kind === 'steps' ? (
          <WorkPlace key={piece.key} steps={piece.steps}><ToolGroup tools={piece.steps} onOpenFile={onOpenFile} live={live} last={piece.last} workspacePath={workspacePath}
            earlier={steps.slice(0, steps.indexOf(piece.steps[0])).map(playCall).filter((c): c is PlayCall => c !== null)} /></WorkPlace>
        ) : piece.kind === 'decision' ? (
          <DecisionLine key={piece.key} decision={piece.decision} />
        ) : (
          <div key={piece.key} className="msg-body">
            <DeferredBody now={now} text={piece.text}>
              <MarkdownRenderer
                content={piece.text}
                workspacePath={workspacePath}
                onExportToUnity={onExportToUnity}
                onOpenFile={onOpenFile}
                streaming={piece.last && (live || !whole)}
              />
            </DeferredBody>
          </div>
        ))}
        <OwnWork msg={msg} flow={flow} live={live} />
        <HelperWork msg={msg} />
        {!live && whole && <ResultLine msg={msg} onOpenFile={onOpenFile} />}
      </div>
    </NewsContext.Provider>
  );
};
