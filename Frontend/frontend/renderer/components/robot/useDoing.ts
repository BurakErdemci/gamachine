import { useRef } from 'react';
import { helperDoing, missedSteps, type Doing } from '../../lib/robotPhase';
import { isScriptTool } from '../../lib/scriptReply';
import type { Helper } from '../../hooks/home/useHelpers';
import { usePaced } from './usePaced';

/** What it does now, and the steps nobody saw because they began and ended between two reads of its record. */
export function useDoing(h: Helper, asking?: ReadonlySet<number>): Doing {
  const before = useRef(h.progress ?? null);
  const seen = useRef({ step: '', picture: h.pictures?.at(-1)?.path, plays: false });
  const step = h.progress?.phase === 'running_tool' ? h.progress.step?.tool ?? '' : '';
  const picture = h.pictures?.at(-1);
  // A program says nothing about itself, but a new picture of the game while it runs does: it plays.
  if (step !== seen.current.step) seen.current = { step, picture: seen.current.picture, plays: false };
  if (picture && picture.path !== seen.current.picture) {
    seen.current = { step, picture: picture.path, plays: picture.kind === 'game' && isScriptTool(step) };
  }
  let truth = helperDoing(h, asking);
  if (seen.current.plays && truth.phase === 'run') truth = { phase: 'play', key: 'now.play' };
  return usePaced(truth, `${truth.phase} ${truth.key} ${truth.values?.ad ?? truth.values?.n ?? ''} ${h.progress?.steps_done ?? ''}`, () => {
    const missed = missedSteps(before.current, h.progress);
    before.current = h.progress ?? null;
    return missed;
  });
}
