import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { calm } from '../../lib/motion';
import type { Cast, RobotPhase } from '../../lib/robotPhase';
import { stage } from '../robot/stage';
import { usePaced } from '../robot/usePaced';
import { NowLine } from './NowLine';

/** Where the chat's own robot is: at work on the last line, there while its helpers work, or on its way home. */
export type LeadStand = 'work' | 'crew' | 'bye' | null;
/** How the turn ended, as far as the answer says. `null`: it does not. */
export type LeadEnd = 'done' | 'fail' | 'stop' | null;

/** How long the end of a turn is looked at before the robot goes back to its name. */
const BYE_MS: Partial<Record<RobotPhase, number>> = { done: 1250, fail: 1500, stop: 900 };

/**
 * One body: while the robot is on the last line its place at the author's name is empty, and it is back there
 * only when it has arrived. A chat that is opened shows everybody at rest; nothing leaves that was not seen coming.
 */
export function useLeadStand(chat: number | null, working: boolean, crew: boolean): { stand: LeadStand; came: boolean; home: () => void } {
  const now: LeadStand = working ? 'work' : crew ? 'crew' : null;
  const [was, setWas] = useState<{ chat: number | null; stand: LeadStand; came: boolean }>({ chat, stand: now, came: false });
  const stand = now ?? (was.chat === chat && was.stand && !calm() ? 'bye' : null);
  // Seen coming: nobody stood there a moment ago. A new chat gets its number with its first message.
  const came = !!stand && (was.stand ? was.came && was.chat === chat : was.chat === chat || was.chat === null);
  if (was.chat !== chat || was.stand !== stand) setWas({ chat, stand, came });
  const home = useCallback(() => setWas(w => (w.stand === 'bye' ? { ...w, stand: null } : w)), []);
  return { stand, came, home };
}

const inView = (el: HTMLElement) => {
  const view = el.closest('.thread')?.getBoundingClientRect();
  const r = el.getBoundingClientRect();
  return !!view && r.width > 0 && r.top >= view.top && r.bottom <= view.bottom;
};

export const LeadLine: React.FC<{
  cast: Cast; stand: Exclude<LeadStand, null>;
  phase: RobotPhase; text: string;
  waiting?: boolean; still?: boolean; tokens?: string | null; elapsed?: string | null;
  /** It came to the line before our eyes. */
  came?: boolean;
  end: LeadEnd; onHome: () => void;
  onOpen?: (from: HTMLElement) => void;
}> = ({ cast, stand, came, phase, text, waiting, still, tokens, elapsed, end, onHome, onOpen }) => {
  // The end of its own turn is worth a look; after a wait for others it just goes.
  const worked = useRef(false);
  if (stand !== 'bye') worked.current = stand === 'work';
  const truth = stand === 'bye' ? { phase: (worked.current && end) || 'idle' as RobotPhase, text: '' } : { phase, text };
  const paced = usePaced(truth, `${truth.phase}\n${truth.text}`);
  const now = stand === 'bye' ? truth : paced;
  const place = useRef<HTMLDivElement>(null);

  // It comes up from behind the line when the user's words have landed. In a chat that is opened it is simply there.
  useLayoutEffect(() => {
    const robot = place.current?.querySelector<HTMLElement>('.rb-body');
    if (!robot || !came || calm()) return;
    robot.animate([{ transform: 'translateY(70%) scale(.8)', opacity: 0 }, { opacity: 1, offset: 0.4 }, { transform: 'translateY(-7%)', offset: 0.7 }, { transform: 'none' }], { duration: 340, delay: 380, easing: 'cubic-bezier(.3,.7,.3,1)', fill: 'backwards' });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (stand !== 'bye') return;
    let gone = false;
    const id = setTimeout(() => {
      const el = place.current?.querySelector<HTMLElement>('.rb');
      const rig = stage.rigOf(el);
      const seat = place.current?.closest('.thread-col')?.querySelector<HTMLElement>('[data-lead-home]');
      if (!el || !rig) { onHome(); return; }
      // Up along the margin, beside the words and not over them. A name that is out of sight is not flown to.
      const trip = seat && inView(seat) ? rig.fly({ to: seat.getBoundingClientRect(), bow: -22 })
        : Promise.resolve(el.animate([{ transform: 'none', opacity: 1 }, { transform: 'translateY(40%)', opacity: 0 }], { duration: 160, easing: 'ease-in', fill: 'forwards' }).finished).then(() => {});
      void trip.then(() => { if (!gone) onHome(); }, () => {});
    }, BYE_MS[truth.phase] ?? (worked.current ? 260 : 600));
    return () => { gone = true; clearTimeout(id); };
  }, [stand]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <NowLine lineRef={place} text={now.text} waiting={waiting && now.phase === 'ask'} still={still} tokens={stand === 'work' ? tokens : null} elapsed={stand === 'work' ? elapsed : null} robot={{ cast, phase: now.phase }} onRobot={onOpen} />
  );
};
