import React, { forwardRef, useImperativeHandle, useLayoutEffect, useMemo, useRef } from 'react';
import type { Cast, RobotPhase } from '../../lib/robotPhase';
import { robotMarkup, stillRobot, type Mood } from './robotArt';
import { Rig, stage } from './stage';

/**
 * One agent as a robot that acts out what it really does (lib/robotPhase.ts). Its width is the CSS variable
 * `--rb`; everything else follows from it. `full`: the whole body, for a place with room; otherwise its face,
 * two gloves and the thing in its hands. Decoration for the eye: whoever places it says the same in words.
 */
export const Robot = React.memo(forwardRef<Rig | null, {
  cast: Cast;
  phase: RobotPhase;
  /** On its temple, when another of its kind is around (`numbersOf`). */
  no?: number;
  full?: boolean;
  className?: string;
  /** Lets others find it on the page: `data-robot`. */
  name?: string;
}>(function Robot({ cast, phase, no, full = false, className = '', name }, ref) {
  const root = useRef<HTMLSpanElement>(null);
  const rig = useRef<Rig | null>(null);
  const html = useMemo(() => ({ __html: `<span class="rb-x"><span class="rb-y"><span class="rb-body">${robotMarkup(cast, full)}</span></span></span>` }), [cast, full]);
  const now = useRef(phase);
  now.current = phase;

  useLayoutEffect(() => {
    const mine = new Rig(root.current!, full);
    rig.current = mine;
    mine.pose(now.current, true);
    stage.join(mine);
    return () => { stage.leave(mine); rig.current = null; };
  }, [html, full]);
  // Not part of the drawing: another of its kind may come while it is on its way.
  useLayoutEffect(() => {
    const mark = root.current!.querySelector<SVGGElement>('.rb-no')!;
    mark.style.display = no ? '' : 'none';
    mark.querySelector('text')!.textContent = no ? String(no) : '';
  }, [html, no]);
  useLayoutEffect(() => { if (rig.current && rig.current.phase !== phase) rig.current.pose(phase); }, [phase]);
  useImperativeHandle(ref, () => rig.current!, [html, full]);

  return <span ref={root} className={`rb${full ? ' is-full' : ''}${className && ` ${className}`}`} data-cast={cast} data-robot={name} aria-hidden="true" dangerouslySetInnerHTML={html} />;
}));

/** A robot at rest beside something that is over: a picture, nothing in it ever runs. */
export const StillRobot: React.FC<{ cast: Cast; mood?: Mood; no?: number; className?: string; name?: string }> = ({ cast, mood, no, className = '', name }) =>
  <span className={`rb-still${className && ` ${className}`}`} data-cast={cast} data-robot={name} aria-hidden="true" style={{ backgroundImage: stillRobot(cast, mood, no) }} />;

/**
 * The place at an author's name: the dot that says which model wrote, with the robot over it, hanging into the
 * margin so that no word moves. `away`: its body is somewhere else, and only the dot is left. `home`: the newest
 * answer, where a robot that has finished comes back to.
 */
export const NameSeat: React.FC<{ cast: Cast; mood?: Mood; away?: boolean; home?: boolean }> = ({ cast, mood, away, home }) => (
  <span className={`model-dot who-dot${away ? '' : ' is-taken'}`} aria-hidden="true">
    <span className="who-seat" data-lead-home={home ? '' : undefined}>{!away && <StillRobot cast={cast} mood={mood} />}</span>
  </span>
);
