import type { RobotPhase } from '../../lib/robotPhase';
import { calm } from '../../lib/motion';
import { FACE, FULL } from './robotArt';
import { CARRYING, ENTERS, HABITS, LAND, POSES, css, frames, type Gesture, type Part, type Pose } from './poses';

/**
 * What moves the robots. There is no frame loop: a gesture is handed to the browser's own animation engine,
 * which runs it apart from the page's work, and between two gestures nothing runs at all. The robots take
 * turns, so however many are at work only one of them stirs at a time next to the text somebody reads.
 */
const EASE = 'cubic-bezier(.45,.05,.35,1)';
const PARTS: Record<Exclude<Part, 'body'>, string> = {
  upper: '.rb-upper', head: '.rb-head', gear: '.rb-gear', eyes: '.rb-eyes', mouth: '.rb-mouth', held: '.rb-held', thought: '.rb-thought',
  left: '.rb-glove.rb-left', right: '.rb-glove.rb-right',
  armL: '.rb-side.rb-left > .rb-arm', armR: '.rb-side.rb-right > .rb-arm', foreL: '.rb-side.rb-left .rb-fore', foreR: '.rb-side.rb-right .rb-fore',
  legL: '.rb-leg.rb-left', legR: '.rb-leg.rb-right',
};
const between = ([from, to]: [number, number]) => from + Math.random() * (to - from);

export class Rig {
  phase: RobotPhase = 'idle';
  /** When it may make its next gesture, and until when it is busy with one. */
  ready = 0;
  busy = 0;
  seen = false;
  flying = false;
  private turn = Math.floor(Math.random() * 2);
  private swap = 0;
  private held?: string;
  private readonly at = new Map<Part, HTMLElement>();
  private running: Animation[] = [];
  private way: Animation[] = [];

  constructor(readonly el: HTMLElement, private readonly full: boolean) {
    this.at.set('body', el.querySelector<HTMLElement>('.rb-body')!);
    for (const [part, where] of Object.entries(PARTS)) {
      const found = el.querySelector<HTMLElement>(where);
      if (found) this.at.set(part as Part, found);
    }
  }

  /** Takes the pose of a phase. `quiet`: it stood like this already when it came on the page. */
  pose(phase: RobotPhase, quiet = false, pose: Pose = POSES[phase]) {
    const box = this.full ? FULL : FACE;
    this.phase = phase;
    this.stop();
    clearTimeout(this.swap);
    const still = quiet || calm() || stage.covers(this.el);
    this.el.classList.toggle('is-set', still);
    this.el.dataset.phase = phase;
    this.at.forEach((el, part) => {
      if (part === 'body') return;
      const p = pose.parts[part] ?? {};
      el.style.translate = `${((p.x ?? 0) / box.w * 100).toFixed(2)}% ${((p.y ?? 0) / box.h * 100).toFixed(2)}%`;
      el.style.rotate = `${p.r ?? 0}deg`;
      el.style.scale = String(p.s ?? 1);
      el.style.opacity = p.o === undefined ? '' : String(p.o);
    });
    this.el.dataset.eyes = pose.eyes;
    this.el.dataset.mouth = pose.mouth;
    this.el.toggleAttribute('data-open', !!pose.open);
    this.el.toggleAttribute('data-thought', !!pose.thought);
    const hold = () => { this.held = pose.held; if (pose.held) this.el.dataset.held = pose.held; else delete this.el.dataset.held; };
    if (still) { hold(); return; }
    // The eyes open on what they look at now, and the thing in hand is put down before the next one comes up.
    this.run('eyes', [{ transform: 'scale(1,.1)' }, { transform: 'none' }], 150);
    if (this.held !== pose.held) {
      const thing = this.at.get('held');
      const down = { transform: css({ y: 70, s: 0.8 }, this.full), opacity: 0 };
      const up = () => { away?.cancel(); hold(); if (pose.held) this.run('held', [down, { transform: 'none', opacity: 1 }], 240, 'cubic-bezier(.2,1.2,.4,1)'); };
      const away = this.held && thing ? this.run('held', [{ transform: 'none', opacity: 1 }, down], 110, 'ease-in', 'forwards') : undefined;
      if (away) { this.swap = window.setTimeout(up, 110); } else up();
    }
    const enter = ENTERS[phase];
    if (enter) this.play(enter);
    this.ready = performance.now() + (enter?.ms ?? 260) + between(HABITS[phase].every) * 0.5;
    stage.wake();
  }

  carry() { this.pose('done', false, CARRYING); this.ready = Infinity; }

  play(gesture: Gesture) {
    if (calm() || stage.covers(this.el)) return;
    this.busy = performance.now() + gesture.ms;
    for (const [part, steps] of gesture.moves) this.run(part, frames(steps, this.full), gesture.ms, EASE);
  }

  /** Its next small thing in this phase. */
  habit(now: number): number {
    const { every, does } = HABITS[this.phase];
    const gesture = does[this.turn++ % does.length];
    this.play(gesture);
    this.ready = now + gesture.ms + between(every);
    return gesture.ms;
  }

  private run(part: Part, steps: Keyframe[], ms: number, easing = 'ease-out', fill: FillMode = 'none'): Animation | undefined {
    const el = this.at.get(part);
    if (!el || typeof el.animate !== 'function') return;
    // Every keyframe eases on its own: a hand slows down where it turns round.
    const move = el.animate(steps.map(k => ({ easing, ...k })), { duration: ms, fill });
    this.running = this.running.filter(a => a.playState === 'running');
    this.running.push(move);
    return move;
  }
  private stop() { this.running.forEach(a => a.cancel()); this.running = []; this.busy = 0; }

  /**
   * Goes from one place to another in an arc: sideways and up have their own pace. `from`: it comes from there
   * and lands where it belongs. `to`: it goes there and is gone afterwards. Both ways it crosses near the
   * lower place, so it does not pass over the words of the others.
   */
  fly({ from, to, bow = 0, ms }: { from?: DOMRect; to?: DOMRect; bow?: number; ms?: number }): Promise<void> {
    const across = this.el.querySelector<HTMLElement>('.rb-x');
    const body = this.el.querySelector<HTMLElement>('.rb-y');
    const other = from ?? to;
    if (!across || !body || !other || calm() || typeof body.animate !== 'function') return Promise.resolve();
    const here = this.el.getBoundingClientRect();
    if (!here.width || !other.width) return Promise.resolve();
    const x = other.left + other.width / 2 - here.left - here.width / 2;
    const y = other.bottom - here.bottom;
    const size = other.width / here.width;
    const duration = ms ?? Math.round(Math.min(620, 340 + Math.hypot(x, y) * 0.55));
    const lifted = this.el.closest<HTMLElement>('[data-robots]');
    this.flying = true;
    this.el.classList.add('is-flying');
    lifted?.classList.add('is-lifted');
    const way = (a: Keyframe[]) => (from ? a : [...a].reverse());
    const fill: FillMode = from ? 'backwards' : 'forwards';
    const side = across.animate(way([{ transform: `translateX(${x}px)` }, ...(bow ? [{ transform: `translateX(${x / 2 + bow}px)` }] : []), { transform: 'none' }]), { duration, easing: from ? 'cubic-bezier(.25,.6,.3,1)' : 'cubic-bezier(.65,0,.35,1)', fill });
    const rise = body.animate(way([{ transform: `translateY(${y}px) scale(${size})` }, { transform: 'none' }]), { duration, easing: from ? 'cubic-bezier(.55,0,.25,1)' : 'cubic-bezier(.3,.1,.2,1)', fill });
    return Promise.allSettled([side.finished, rise.finished]).then(() => {
      this.flying = false;
      this.el.classList.remove('is-flying');
      if (!lifted?.querySelector('.is-flying')) lifted?.classList.remove('is-lifted');
      if (from && this.el.isConnected) this.play(LAND);
    });
  }

  /** Where it is seen right now, on its way or at rest: the box of the whole drawing. */
  seenAt(): DOMRect { return (this.el.querySelector('.rb-y') ?? this.el).getBoundingClientRect(); }

  /**
   * A leap across a full-screen scene. `from`: it starts there; without it, from where it is seen at this moment,
   * so a leap can be turned round in mid-air. `to`: it goes there and stays; without it, home to its own place.
   */
  leap({ from, to, ms = 520, late = 0, arc = 0 }: { from?: DOMRect; to?: DOMRect; ms?: number; late?: number; arc?: number }): Promise<void> {
    const across = this.el.querySelector<HTMLElement>('.rb-x');
    const body = this.el.querySelector<HTMLElement>('.rb-y');
    const here = this.el.getBoundingClientRect();
    if (!across || !body || calm() || !here.width || typeof body.animate !== 'function') return Promise.resolve();
    // Its place may be drawn smaller or larger than it is laid out: a step of the body is a step in there.
    const k = here.width / (this.el.offsetWidth || here.width);
    const way = (r: DOMRect) => ({ x: (r.left + r.width / 2 - here.left - here.width / 2) / k, y: (r.bottom - here.bottom) / k, s: r.width / here.width });
    const a = way(from ?? this.seenAt());
    const b = to ? way(to) : { x: 0, y: 0, s: 1 };
    this.way.forEach(w => w.cancel());
    this.flying = true;
    this.el.classList.add('is-flying');
    const timing = { duration: ms, delay: late, fill: to ? 'both' as const : 'backwards' as const };
    const top = { transform: `translateY(${Math.min(a.y, b.y) - arc}px) scale(${a.s + (b.s - a.s) * 0.5})`, offset: 0.42, easing: 'cubic-bezier(.5,0,.6,1)' };
    const mine = this.way = [
      across.animate([{ transform: `translateX(${a.x}px)` }, { transform: `translateX(${b.x}px)` }], { ...timing, easing: 'cubic-bezier(.4,.1,.3,1)' }),
      body.animate([{ transform: `translateY(${a.y}px) scale(${a.s})`, easing: arc ? 'cubic-bezier(.2,.6,.4,1)' : 'cubic-bezier(.4,.1,.2,1)' }, ...(arc ? [top] : []), { transform: `translateY(${b.y}px) scale(${b.s})` }], timing),
    ];
    return Promise.allSettled(mine.map(w => w.finished)).then(() => {
      if (this.way !== mine) return;
      this.flying = false;
      this.el.classList.remove('is-flying');
      if (!to && this.el.isConnected) this.play(LAND);
    });
  }

  /** A whole body comes out of its face, or goes back into it, on the way between a small place and a large one. */
  unfold(open: boolean, ms: number, late = 0) {
    if (!this.full || calm()) return;
    const part = (where: string, folded: string, from: number, to: number) => this.el.querySelectorAll<HTMLElement>(where).forEach(el => {
      const shut = { opacity: 0, transform: folded };
      const steps: Keyframe[] = open ? [shut, { ...shut, offset: from }, { opacity: 1, offset: (from + to) / 2 }, { opacity: 1, transform: 'none', offset: to }, { opacity: 1, transform: 'none' }]
        : [{ opacity: 1, transform: 'none' }, { opacity: 1, offset: 1 - (from + to) / 2 }, { ...shut, offset: 1 - from }, shut];
      if (typeof el.animate === 'function') el.animate(steps, { duration: ms, delay: late, easing: 'ease-out', fill: open ? 'backwards' : 'both' });
    });
    part('.rb-torso, .rb-side > .rb-arm', 'translateY(-14%) scale(.55)', 0.12, 0.5);
    part('.rb-leg', 'translateY(-22%) scale(.6,.35)', 0.24, 0.66);
    part('.rb-held', 'translateY(-10%) scale(.5)', 0.2, 0.6);
    part('.rb-shadow', 'scale(.3)', 0.5, 0.95);
  }

  end() { clearTimeout(this.swap); this.stop(); }
}

/** One gesture at a time, by whoever has waited longest; a robot that waits for the user goes first. */
class Stage {
  private readonly rigs = new Map<Element, Rig>();
  /** Turns are taken in the crowd; the one in front of a scene has turns of its own. */
  private readonly lines = [{ timer: 0, until: 0 }, { timer: 0, until: 0 }];
  private eye: IntersectionObserver | null = null;
  private lastTurn = 0;
  private set: Element | null = null;
  private front: Element | null = null;

  constructor() {
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') this.wake(); else this.rest(); });
  }
  join(rig: Rig) {
    this.rigs.set(rig.el, rig);
    if (typeof IntersectionObserver === 'undefined') return;
    this.eye ??= new IntersectionObserver(all => {
      for (const e of all) { const r = this.rigs.get(e.target); if (r) r.seen = e.isIntersecting; }
      this.wake();
    });
    this.eye.observe(rig.el);
  }
  leave(rig: Rig) { this.rigs.delete(rig.el); this.eye?.unobserve(rig.el); rig.end(); if (!this.rigs.size) this.rest(); }
  rigOf(el: Element | null | undefined): Rig | undefined { return el ? this.rigs.get(el) : undefined; }

  /** A full-screen scene stands over the page: only who is in it moves, and whoever is inside `front` never waits for the others. */
  scene(set: Element | null, front: Element | null = null) { this.set = set; this.front = front; this.wake(); }

  /** It stands behind the scene that is open: it takes its poses, and nobody sees it move. */
  covers(el: Element): boolean { return !!this.set && !this.set.contains(el); }

  /** Two robots never change what they do in the same moment: the second one follows a little later, the last of a crowd within a second. */
  inTurn(change: () => void): () => void {
    const now = performance.now();
    const at = Math.min(Math.max(now, this.lastTurn + 240), now + 960);
    this.lastTurn = at;
    if (at === now) { change(); return () => {}; }
    const id = window.setTimeout(change, at - now);
    return () => clearTimeout(id);
  }

  wake() { this.lines.forEach((line, i) => { clearTimeout(line.timer); line.timer = window.setTimeout(this.next, Math.max(0, line.until - performance.now()), i); }); }
  private rest() { for (const line of this.lines) { clearTimeout(line.timer); line.timer = 0; } }
  private next = (i: number) => {
    const line = this.lines[i];
    line.timer = 0;
    if (calm() || document.visibilityState === 'hidden') return;
    const now = performance.now();
    const there = [...this.rigs.values()].filter(r => r.seen && !r.flying && r.ready !== Infinity
      && (!this.set || this.set.contains(r.el)) && !!this.front?.contains(r.el) === (i === 1));
    if (!there.length) return;
    const free = there.filter(r => r.ready <= now && r.busy <= now).sort((a, b) => Number(b.phase === 'ask') - Number(a.phase === 'ask') || a.ready - b.ready)[0];
    if (free) line.until = now + free.habit(now) + 90;
    else line.until = Math.max(now + 60, Math.min(...there.map(r => Math.max(r.ready, r.busy))));
    line.timer = window.setTimeout(this.next, line.until - now, i);
  };
}
export const stage = new Stage();
