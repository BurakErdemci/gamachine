import type { RobotPhase } from '../../lib/robotPhase';
import { FACE, FULL, GLOVE, type Eyes, type Held, type Mouth } from './robotArt';

/**
 * How a robot stands in each phase, and the one small thing it does there. All numbers are in the drawing's
 * own units. A pose is reached with the `translate`, `rotate` and `scale` properties and a gesture runs on
 * `transform` over it, so either can be cut off at any moment and nothing jumps.
 */
export type Part = 'body' | 'upper' | 'head' | 'gear' | 'eyes' | 'mouth' | 'held' | 'thought' | 'left' | 'right' | 'armL' | 'armR' | 'foreL' | 'foreR' | 'legL' | 'legR';
/** `o`: opacity; a hand that is only there for a gesture waits unseen. */
export interface Place { x?: number; y?: number; r?: number; s?: number; o?: number }

export interface Pose {
  eyes: Eyes;
  mouth: Mouth;
  held?: Held;
  thought?: boolean;
  /** Hands with stretched fingers instead of fists. */
  open?: boolean;
  parts: Partial<Record<Part, Place>>;
}

const GONE: Place = { y: 34, s: 0 };
/** A small robot's glove at a point of the left half; the right one is its mirror image. */
const hand = (x: number, y: number, s: number, r = 0): Place => ({ x: x - GLOVE.left[0], y: y - GLOVE.left[1], s, r });
const mirrored = (p: Place): Place => ({ ...p, x: -(p.x ?? 0), r: -(p.r ?? 0) });
const both = (p: Place) => ({ left: p, right: mirrored(p) });

const DEG = 180 / Math.PI;
/** Shoulder and elbow for a hand at x, y of the left half (the right arm lives in a mirrored space). */
export function reach(x: number, y: number, out = 1): [shoulder: number, elbow: number] {
  const dx = x - 206;
  const dy = y - 402;
  const d = Math.min(103, Math.max(18, Math.hypot(dx, dy)));
  const at = Math.atan2(-dx, dy);
  const bend = Math.acos(Math.min(1, Math.max(-1, (46 * 46 + d * d - 58 * 58) / (92 * d))));
  const up = at + out * bend;
  const w = d / (Math.hypot(dx, dy) || 1);
  const low = Math.atan2(-(dx * w + 46 * Math.sin(up)), dy * w - 46 * Math.cos(up));
  let elbow = (low - up) * DEG;
  if (elbow > 180) elbow -= 360;
  if (elbow < -180) elbow += 360;
  return [up * DEG, elbow];
}
const arms = (l: [number, number], r: [number, number] = l) => ({ armL: { r: l[0] }, foreL: { r: l[1] }, armR: { r: r[0] }, foreR: { r: r[1] } });
const HANGING: [number, number] = [12, -8];

export const POSES: Record<RobotPhase, Pose> = {
  idle: { eyes: 'open', mouth: 'calm', parts: { left: GONE, right: GONE, ...arms(HANGING) } },
  think: { eyes: 'up', mouth: 'small', thought: true, parts: { left: GONE, right: mirrored(hand(246, 366, 0.8, -20)), head: { r: -3, y: 2 }, eyes: { x: 5, y: -4 }, ...arms(reach(286, 470), reach(262, 369)) } },
  say: { eyes: 'open', mouth: 'open', parts: { left: GONE, right: GONE, ...arms(HANGING, reach(196, 466)) } },
  read: { eyes: 'busy', mouth: 'small', held: 'book', parts: { ...both(hand(190, 362, 0.74)), head: { y: 5 }, eyes: { y: 7 }, ...arms(reach(214, 470)) } },
  write: { eyes: 'busy', mouth: 'small', held: 'keys', parts: { ...both(hand(236, 336, 0.7)), head: { y: 4 }, eyes: { y: 8 }, ...arms(reach(238, 462)) } },
  run: { eyes: 'busy', mouth: 'calm', held: 'button', parts: { left: GONE, right: mirrored(hand(246, 322, 0.86, -16)), head: { y: 3 }, eyes: { y: 5 }, ...arms(reach(222, 470), reach(256, 440)) } },
  play: { eyes: 'wide', mouth: 'open', held: 'pad', parts: { ...both(hand(176, 356, 0.84)), eyes: { y: -3 }, ...arms(reach(224, 470)) } },
  browse: { eyes: 'busy', mouth: 'small', held: 'window', parts: { left: hand(176, 362, 0.72), right: mirrored(hand(250, 370, 0.78, -24)), head: { y: 4 }, eyes: { y: 7 }, ...arms(reach(214, 470), reach(250, 462)) } },
  lead: { eyes: 'open', mouth: 'calm', held: 'plan', parts: { ...both(hand(196, 364, 0.76)), eyes: { x: 6 }, ...arms(reach(218, 474)) } },
  wait: { eyes: 'open', mouth: 'small', parts: { ...both(hand(266, 376, 0.68)), eyes: { y: -3 }, ...arms(reach(262, 470)) } },
  ask: { eyes: 'wide', mouth: 'open', open: true, parts: { left: GONE, right: mirrored(hand(146, 150, 1.04, -12)), head: { r: -4 }, ...arms(reach(213, 476), [128, 14]) } },
  done: { eyes: 'glad', mouth: 'glad', open: true, parts: { left: { o: 0 }, right: { o: 0 }, ...arms(HANGING) } },
  fail: { eyes: 'hurt', mouth: 'down', parts: { left: GONE, right: GONE, gear: { r: 10 }, head: { y: 6 }, ...arms([6, -4]) } },
  stop: { eyes: 'shut', mouth: 'small', parts: { left: GONE, right: GONE, gear: { r: 6 }, head: { y: 5 }, ...arms([6, -4]) } },
};
/** What a helper brings back is in its hands on the way. */
export const CARRYING: Pose = { ...POSES.done, held: 'card', open: false, parts: { ...both(hand(178, 366, 0.8)), ...arms(reach(214, 470)) } };

// ---- gestures ----

export interface Step extends Place { at?: number; sy?: number; sx?: number }
export type Move = [part: Part, steps: Step[]];
export interface Gesture { ms: number; moves: Move[] }

const g = (ms: number, ...moves: Move[]): Gesture => ({ ms, moves });
const blink: Move = ['eyes', [{}, { at: 0.3, sy: 0.08 }, { at: 0.6 }, {}]];
const taps = (n: number, from: number, down: number): Step[] => [{ y: 0 }, ...Array.from({ length: n * 2 }, (_, i) => ({ at: from + (i + 1) * (0.92 - from) / (n * 2), y: i % 2 ? 0 : down })), { y: 0 }];

/** What it does again and again while the phase lasts; one of them each time, in turn. */
export const HABITS: Record<RobotPhase, { every: [number, number]; does: Gesture[] }> = {
  idle: { every: [3600, 6400], does: [g(260, blink), g(1500, ['eyes', [{}, { at: 0.2, x: 13 }, { at: 0.75, x: 13 }, {}]], ['head', [{}, { at: 0.3, r: 1.6 }, { at: 0.8, r: 1.6 }, {}]])] },
  think: { every: [700, 1700], does: [
    g(2100, ['eyes', [{}, { at: 0.2, x: 0 }, { at: 0.34, x: -16 }, { at: 0.8, x: -16 }, {}]], ['head', [{}, { at: 0.4, r: 5 }, { at: 0.8, r: 5 }, {}]], ['right', [{}, { at: 0.2, y: -7 }, { at: 0.4, y: 0 }, { at: 0.6, y: -7 }, {}]], ['foreR', [{}, { at: 0.2, r: 7 }, { at: 0.4 }, { at: 0.6, r: 7 }, {}]]),
    g(1500, blink, ['gear', [{}, { at: 0.3, r: -7 }, { at: 0.6, r: 5 }, {}]]),
  ] },
  say: { every: [500, 1100], does: [g(1250, ['mouth', [{}, { at: 0.15, sy: 0.35 }, { at: 0.3, sy: 1.25 }, { at: 0.48, sy: 0.3 }, { at: 0.64, sy: 1.15 }, { at: 0.8, sy: 0.4 }, {}]], ['head', [{}, { at: 0.3, y: 4, r: 1.4 }, { at: 0.64, y: 2, r: -1 }, {}]], ['foreR', [{}, { at: 0.4, r: -18 }, {}]]), g(260, blink)] },
  read: { every: [350, 800], does: [g(2300, ['eyes', [{ x: -14 }, { at: 0.42, x: 15 }, { at: 0.5, x: -14, y: 5 }, { at: 0.92, x: 15, y: 5 }, { x: -14 }]], ['head', [{}, { at: 0.42, r: 1.8 }, { at: 0.5, r: -1.2 }, { at: 0.92, r: 1.8 }, {}]]), g(700, ['right', [{}, { at: 0.4, x: -46, y: -26, r: -14 }, {}]], ['armR', [{}, { at: 0.4, r: 12 }, {}]], ['held', [{}, { at: 0.45, y: -4 }, {}]], blink)] },
  write: { every: [280, 720], does: [g(1700, ['left', taps(5, 0, -22)], ['right', taps(5, 0.1, -22)], ['foreL', taps(5, 0, 0).map((s, i) => ({ ...s, r: i % 2 ? 11 : 0 }))], ['foreR', taps(5, 0.1, 0).map((s, i) => ({ ...s, r: i % 2 ? 11 : 0 }))], ['head', [{}, { at: 0.25, y: 3 }, { at: 0.5, y: 0, r: 1 }, { at: 0.75, y: 3 }, {}]], ['eyes', [{ x: -9 }, { at: 0.9, x: 10 }, { x: -9 }]]), g(1100, ['eyes', [{}, { at: 0.25, y: -13 }, { at: 0.75, y: -13 }, {}]], ['head', [{}, { at: 0.3, y: -4 }, { at: 0.75, y: -4 }, {}]])] },
  run: { every: [900, 1700], does: [g(1000, ['right', [{}, { at: 0.38, x: 34, y: -84, r: 20 }, { at: 0.5, x: 0, y: 12 }, { at: 0.62, y: 6 }, {}]], ['armR', [{}, { at: 0.38, r: 62 }, { at: 0.5, r: -6 }, {}]], ['foreR', [{}, { at: 0.38, r: 40 }, { at: 0.5 }, {}]], ['held', [{}, { at: 0.46 }, { at: 0.53, y: 12 }, { at: 0.75, y: 6 }, {}]], ['head', [{}, { at: 0.38, y: -5 }, { at: 0.53, y: 7 }, {}]]), g(900, ['eyes', [{}, { at: 0.3, x: 12, y: -8 }, { at: 0.75, x: 12, y: -8 }, {}]])] },
  play: { every: [260, 620], does: [
    g(1700, ['head', [{}, { at: 0.25, r: 6, x: 6 }, { at: 0.42, r: 5, x: 5, y: 4 }, { at: 0.72, r: -7, x: -7 }, {}]], ['held', [{}, { at: 0.25, r: 5 }, { at: 0.72, r: -6 }, {}]], ['left', [{}, { at: 0.25, x: 3, y: -16 }, { at: 0.5, y: 6 }, { at: 0.72, x: -3, y: 14 }, {}]], ['right', [{}, { at: 0.25, x: 3, y: 14 }, { at: 0.5, y: -6 }, { at: 0.72, x: -3, y: -16 }, {}]], ['upper', [{}, { at: 0.25, r: 3 }, { at: 0.72, r: -4 }, {}]], ['gear', [{}, { at: 0.35, r: -8 }, { at: 0.8, r: 8 }, {}]]),
    g(900, ['left', taps(3, 0, -12)], ['right', taps(4, 0.05, -12)], ['foreL', taps(3, 0, 0).map((s, i) => ({ ...s, r: i % 2 ? 6 : 0 }))], ['foreR', taps(4, 0, 0).map((s, i) => ({ ...s, r: i % 2 ? 6 : 0 }))], ['eyes', [{}, { at: 0.3, x: 7, sy: 1.08, sx: 1.05 }, { at: 0.7, x: -7, sy: 1.08, sx: 1.05 }, {}]]),
  ] },
  browse: { every: [450, 1000], does: [g(1500, ['right', [{}, { at: 0.35, x: 40, y: -12 }, { at: 0.5, x: 40, y: 0 }, { at: 0.58, x: 40, y: -10 }, {}]], ['armR', [{}, { at: 0.35, r: 10 }, {}]], ['eyes', [{}, { at: 0.35, x: 12 }, { at: 0.6, x: 12 }, {}]], ['head', [{}, { at: 0.35, r: 2 }, { at: 0.6, r: 2 }, {}]]), g(260, blink)] },
  lead: { every: [900, 1800], does: [g(1500, ['eyes', [{}, { at: 0.2, x: -4, y: 9 }, { at: 0.55, x: -4, y: 9 }, { at: 0.7 }, {}]], ['head', [{}, { at: 0.2, y: 5 }, { at: 0.55, y: 5 }, {}]], ['right', [{}, { at: 0.25, x: -44, y: -12 }, { at: 0.4, x: -36, y: -4 }, { at: 0.5, x: -44, y: -12 }, {}]], ['armR', [{}, { at: 0.3, r: 14 }, {}]])] },
  wait: { every: [2600, 4600], does: [g(1900, ['eyes', [{}, { at: 0.18, x: -15 }, { at: 0.45, x: -15 }, { at: 0.6, x: 15 }, { at: 0.85, x: 15 }, {}]], ['head', [{}, { at: 0.25, r: -3 }, { at: 0.45, r: -3 }, { at: 0.65, r: 3 }, { at: 0.85, r: 3 }, {}]]), g(260, blink), g(1100, ['left', [{}, { at: 0.25, y: -8 }, { at: 0.5 }, { at: 0.75, y: -8 }, {}]], ['foreL', [{}, { at: 0.25, r: 6 }, { at: 0.5 }, { at: 0.75, r: 6 }, {}]])] },
  ask: { every: [1000, 1700], does: [g(1200, ['right', [{}, { at: 0.18, r: 20, x: 8 }, { at: 0.38, r: -14, x: -8 }, { at: 0.58, r: 20, x: 8 }, { at: 0.78, r: -10, x: -4 }, {}]], ['foreR', [{}, { at: 0.18, r: 24 }, { at: 0.38, r: -18 }, { at: 0.58, r: 24 }, { at: 0.78, r: -12 }, {}]], ['head', [{}, { at: 0.3, y: -7 }, { at: 0.45 }, { at: 0.62, y: -4 }, {}]])] },
  done: { every: [4200, 7000], does: [g(1000, ['head', [{}, { at: 0.3, r: 3 }, { at: 0.7, r: -3 }, {}]])] },
  fail: { every: [4200, 7000], does: [g(1200, ['head', [{}, { at: 0.4, y: 5 }, {}]])] },
  stop: { every: [6000, 9000], does: [g(1400, ['head', [{}, { at: 0.5, y: 4 }, {}]])] },
};

/** What marks the moment a phase begins, where the new pose alone would be too quiet. */
export const ENTERS: Partial<Record<RobotPhase, Gesture>> = {
  ask: g(520, ['body', [{ sy: 1 }, { at: 0.2, sy: 0.92, sx: 1.05 }, { at: 0.55, y: -44, sy: 1.04 }, { at: 0.85, sy: 0.95, sx: 1.03 }, {}]]),
  done: g(1150,
    ['body', [{}, { at: 0.1, sy: 0.9, sx: 1.06 }, { at: 0.3, y: -40, sy: 1.04 }, { at: 0.46, sy: 0.93, sx: 1.04 }, { at: 0.6 }, {}]],
    ['left', [{ x: -58, y: 0, s: 0, o: 1 }, { at: 0.24, x: -62, y: -206, s: 1.02, o: 1, r: -8 }, { at: 0.42, x: -62, y: -206, s: 1.02, o: 1, r: 12 }, { at: 0.6, x: -62, y: -206, s: 1.02, o: 1, r: -8 }, { at: 0.8, x: -58, y: -20, s: 0.4, o: 1 }, { x: -58, y: 0, s: 0, o: 1 }]],
    ['right', [{ x: 58, y: 0, s: 0, o: 1 }, { at: 0.24, x: 62, y: -206, s: 1.02, o: 1, r: 8 }, { at: 0.42, x: 62, y: -206, s: 1.02, o: 1, r: -12 }, { at: 0.6, x: 62, y: -206, s: 1.02, o: 1, r: 8 }, { at: 0.8, x: 58, y: -20, s: 0.4, o: 1 }, { x: 58, y: 0, s: 0, o: 1 }]],
    ['armL', [{}, { at: 0.24, r: 140 }, { at: 0.62, r: 140 }, {}]], ['armR', [{}, { at: 0.24, r: 140 }, { at: 0.62, r: 140 }, {}]]),
  fail: g(620, ['head', [{}, { at: 0.16, x: -13 }, { at: 0.34, x: 12 }, { at: 0.52, x: -8 }, { at: 0.72, x: 5 }, {}]]),
};
/** Something was handed to it: a nod. */
export const NOD = g(640, ['head', [{}, { at: 0.3, y: 13 }, { at: 0.52, y: 0 }, { at: 0.74, y: 8 }, {}]]);
/** It gives something away: a lean towards where it goes. */
export const SEND = g(620, ['head', [{}, { at: 0.35, y: -9, r: 4 }, { at: 0.6, y: -9, r: 4 }, {}]], ['held', [{}, { at: 0.35, y: -26 }, { at: 0.6, y: -26 }, {}]]);
export const LAND = g(260, ['body', [{ sy: 0.86, sx: 1.08 }, { at: 0.5, sy: 1.04, sx: 0.98 }, {}]]);

const known = (o: number | undefined) => (o === undefined ? {} : { opacity: o });
/** A gesture's steps as keyframes. */
export const frames = (steps: Step[], full: boolean): Keyframe[] => steps.map(s => ({ transform: css(s, full), ...known(s.o), ...(s.at === undefined ? {} : { offset: s.at }) }));

/** A step as CSS. Shares of the sheet, so the same numbers hold at every size. */
export function css(step: Step, full: boolean): string {
  const box = full ? FULL : FACE;
  const { x = 0, y = 0, r = 0, s = 1, sx = 1, sy = 1 } = step;
  return `translate(${(x / box.w * 100).toFixed(2)}%,${(y / box.h * 100).toFixed(2)}%) rotate(${r}deg) scale(${(s * sx).toFixed(3)},${(s * sy).toFixed(3)})`;
}
