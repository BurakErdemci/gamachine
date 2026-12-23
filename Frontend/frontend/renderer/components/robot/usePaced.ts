import { useEffect, useRef, useState } from 'react';
import { createPacer, HOLD_MS, type RobotPhase } from '../../lib/robotPhase';
import { stage } from './stage';

/** Where nothing can be animated there is nothing to hold for. */
const holdMs = () => (typeof Element !== 'undefined' && typeof Element.prototype.animate === 'function' ? HOLD_MS : 0);

/**
 * What to show of `truth` right now: poses and their words at a pace the eye can follow (`createPacer`).
 * `sign` says whether it is still the same thing. `passed`: steps that came and went unseen before this one.
 */
export function usePaced<T extends { phase: RobotPhase }>(truth: T, sign: string, passed?: () => T[]): T {
  const pacer = useRef<ReturnType<typeof createPacer<T>>>();
  pacer.current ??= createPacer(truth, performance.now(), holdMs());
  const [shown, setShown] = useState(truth);
  const last = useRef(shown);
  const timer = useRef(0);
  const undo = useRef(() => {});

  useEffect(() => {
    const p = pacer.current!;
    const show = (next: T) => {
      if (next !== last.current) {
        const change = () => { last.current = next; setShown(next); };
        undo.current();
        undo.current = () => {};
        // New words inside one pose, a question and an end do not wait for anybody else.
        if (next.phase === last.current.phase || !holdMs() || ['ask', 'done', 'fail', 'stop'].includes(next.phase)) change();
        else undo.current = stage.inTurn(change);
      }
      clearTimeout(timer.current);
      const due = p.due();
      if (due !== null) timer.current = window.setTimeout(() => show(p.at(performance.now())), Math.max(0, due - performance.now()) + 4);
    };
    show(p.tell(truth, performance.now(), passed?.()));
  }, [sign]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { clearTimeout(timer.current); undo.current(); }, []);
  return shown;
}
