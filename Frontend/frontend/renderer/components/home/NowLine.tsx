import React, { useEffect, useRef, useState } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm, FOLLOWED, GLIDE_PX_PER_MS, gliding } from '../../lib/motion';
import { toolKind, toolTarget } from './ToolBlock';
import { playCall } from '../../lib/playtest';
import { picturePath } from '../../lib/playtest-motion';
import type { ChatActivity, ToolCallEntry } from './types';

/** A step's words stay this long, so a run of half-second steps reads as steps and not as flicker. */
const DWELL_MS = 520;

const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() || p;

const NOW: Partial<Record<ReturnType<typeof toolKind>, [one: TKey, many: TKey]>> = {
  read: ['now.readOne', 'now.read'],
  wrote: ['now.writeOne', 'now.write'],
  edited: ['now.editOne', 'now.edit'],
  searched: ['now.search', 'now.search'],
  ran: ['now.run', 'now.run'],
  unity: ['now.unity', 'now.unity'],
  script: ['now.unity', 'now.unity'],
  computer: ['now.computer', 'now.computer'],
  browser: ['now.browser', 'now.browser'],
  planned: ['now.plan', 'now.plan'],
  web: ['now.web', 'now.web'],
};

const plain = (s: string) => s.replace(/^\p{Extended_Pictographic}\uFE0F?\s*/u, '').replace(/(…|\.\.\.)$/, '');

/** What the agent is doing right now, in plain words. The provider's own line is kept when it says more than a tool name. */
export function nowText(
  t: (key: TKey, values?: Record<string, string | number>) => string,
  { waiting, playing, decided, activity, steps, text }: { waiting?: boolean; playing?: boolean; decided?: boolean; activity?: ChatActivity | null; steps?: ToolCallEntry[]; text?: string },
): string {
  if (waiting) return t('now.yours');
  // The play test card says that the game is being played; the agent itself waits for how it ends.
  if (playing) return t('now.playWait');
  const detail = activity?.detail ?? '';
  const running = steps?.length ? steps[steps.length - 1] : null;
  if (running && running.success === undefined && (!detail || detail.startsWith('🔧'))) {
    const play = playCall(running);
    if (play) return t(play.args.action === 'stop' ? 'now.playEnd' : 'now.play');
    const words = NOW[toolKind(running.tool)];
    const target = toolTarget(running);
    if (target && picturePath(target) && toolKind(running.tool) === 'read') return t('now.look', { ad: stripBidi(baseName(target)) });
    if (words) return target ? t(words[0], { ad: stripBidi(baseName(target)) }) : t(words[1]);
    return plain(t('activity.working'));
  }
  if (!detail) return plain(t(text ? 'activity.writing' : 'now.think'));
  if (detail.startsWith('🔧')) return t('now.think');
  // The last thing that happened was the user's decision: the agent has not said a word since.
  if (decided && detail === t('activity.writing')) return plain(t('activity.working'));
  // The page's own two lines carry a picture sign; the moving bars already say "at work".
  return plain(stripBidi(detail));
}

/** Old words leave upwards, new ones come from below (approved motion #4), never faster than they can be read. */
const StepText: React.FC<{ text: string }> = ({ text }) => {
  const [shown, setShown] = useState(text);
  const [out, setOut] = useState<string | null>(null);
  const since = useRef(0);
  useEffect(() => { since.current = performance.now(); }, []);
  useEffect(() => {
    if (text === shown) return;
    if (calm()) { setShown(text); return; }
    const wait = Math.max(0, DWELL_MS - (performance.now() - since.current));
    const id = setTimeout(() => { since.current = performance.now(); setOut(shown); setShown(text); }, wait);
    return () => clearTimeout(id);
  }, [text, shown]);
  useEffect(() => {
    if (out === null) return;
    const id = setTimeout(() => setOut(null), 130);
    return () => clearTimeout(id);
  }, [out]);
  return (
    <span className="step">
      {out !== null && <span key={`out-${out}`} className="step-text is-out" aria-hidden="true">{out}</span>}
      <span key={shown} className={`step-text${since.current && !calm() ? ' is-in' : ''}`}>{shown}</span>
    </span>
  );
};

/**
 * The line is the lower edge of the chat: it stands right under the last thing that happened. While
 * something opens or folds it goes with that edge, step for step. A new line of text pushes it down 24 px
 * at once and the thread then glides up by the same 24 px; there it is drawn where it will come to rest
 * and moves at the reading pace. What is still under it comes out from below the line: `--under` is how
 * far its cover has to reach (chat-motion.css), so nothing is ever seen below it.
 */
export function useSteady(ref: React.RefObject<HTMLElement>) {
  useEffect(() => {
    const el = ref.current;
    const thread = el?.closest<HTMLElement>('.thread');
    if (!el || !thread || calm()) return;
    let shown: number | null = null;
    let before = 0;
    let last = performance.now();
    let shift = 0;
    let frame = 0;
    const place = () => {
      const now = performance.now();
      const at = el.getBoundingClientRect().top - shift;
      const following = thread.dataset.follow === 'on';
      const goal = at - (following ? Math.max(0, thread.scrollHeight - thread.clientHeight - thread.scrollTop) : 0);
      const reach = GLIDE_PX_PER_MS * Math.min(17, now - last);
      const step = GLIDE_PX_PER_MS * Math.max(17, now - last) + 1;
      last = now;
      if (shown !== null && gliding(thread)) shown += Math.max(-step, Math.min(step, goal - before));
      before = goal;
      // Opened, scrolled by hand or jumped: it belongs to the page there, there is nothing to ease.
      if (shown === null || !following || Math.abs(goal - shown) > 400) shown = goal;
      else shown += Math.max(-reach, Math.min(reach, (goal - shown) * 0.28));
      if (Math.abs(goal - shown) < 0.4) shown = goal;
      const next = Math.round((shown - at) * 10) / 10;
      if (next !== shift) {
        shift = next;
        el.style.transform = shift ? `translateY(${shift}px)` : '';
        el.style.setProperty('--under', `${Math.max(0, -shift)}px`);
      }
      if (shown !== goal) frame ||= requestAnimationFrame(() => { frame = 0; place(); });
    };
    // Between layout and paint, and right after the thread moved, so no frame shows it out of place.
    const grown = new ResizeObserver(place);
    grown.observe(el.parentElement!);
    thread.addEventListener(FOLLOWED, place);
    return () => {
      grown.disconnect();
      thread.removeEventListener(FOLLOWED, place);
      cancelAnimationFrame(frame);
      el.style.transform = '';
      el.style.removeProperty('--under');
    };
  }, [ref]);
}

/**
 * One line at the end of the thread that says what is happening while a turn runs. It has its own room in
 * the thread's lower margin, so its coming and going moves nothing.
 */
export const NowLine: React.FC<{
  text: string; tokens?: string | null; elapsed: string; waiting?: boolean;
  /** Something above already shows that work goes on: one moving sign is enough. */
  still?: boolean;
}> = ({ text, tokens, elapsed, waiting, still }) => {
  const ref = useRef<HTMLDivElement>(null);
  useSteady(ref);
  // At the start of a turn it waits for the sent words to land; they pass over this place.
  const first = useRef(elapsed === '0:00').current;
  return (
    <div ref={ref} className={`working is-on now-line${first ? ' is-first' : ''}`} data-waiting={waiting || undefined} data-still={still || undefined} aria-live="polite" data-testid="now-line">
      {/* The seat for the agent's face; three slanted bars until it has one. */}
      <span className="now-seat" aria-hidden="true"><i /><i /><i /></span>
      <StepText text={text} />
      {tokens && <span className="working-meta">· {tokens}</span>}
      <span className="working-meta num">{elapsed}</span>
    </div>
  );
};
