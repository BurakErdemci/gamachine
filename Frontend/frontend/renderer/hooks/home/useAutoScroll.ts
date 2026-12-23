import { useCallback, useEffect, useRef, useState } from 'react';
import { calm, FOLLOWED, GLIDE_PX_PER_MS, gliding, HOLD_ROOM, HOLD_VIEW } from '../../lib/motion';

/**
 * "Stick to bottom" scrolling for an append-only list (chat, console log).
 *
 * Why this is a shared hook and not an inline effect: the same pattern existed
 * three times in this tree and only ONE of them was guarded. `home.tsx:318` and
 * `TerminalPanel.tsx:101` scrolled unconditionally on every new item, so a user
 * reading older output was yanked back to the bottom; `TerminalPanel.tsx:55`
 * had the guard. Fixing one call site would have left the other two — this
 * repo's recorded failure shape is a fix that closes one of several paths.
 */

/**
 * Distance from the bottom (px) still counted as "at the bottom".
 *
 * Not zero: smooth scrolling lands a pixel or two short and sub-pixel layout
 * makes an exact comparison flip to `false` on its own, which would silently
 * disarm following forever. 40 is the value the terminal console already used.
 *
 * INCLUSIVE: exactly this distance still counts as "at the bottom". The
 * comparison was `<`, so the one position the constant names as the boundary
 * was the one position it excluded — a value documented as the tolerance that
 * was not itself tolerated.
 */
export const BOTTOM_TOLERANCE_PX = 40;

export interface AutoScroll {
  /** Sentinel element ref — render a zero-height div at the end of the list. */
  endRef: React.RefObject<HTMLDivElement>;
  /** Wire to the scrollable container's `onScroll`. */
  onScroll: (e: React.UIEvent<HTMLElement>) => void;
  /** `false` while the user is reading further up. Drives the "jump" affordance. */
  isPinned: boolean;
  /** Scrolls only when the user is still at the bottom. Returns whether it scrolled. */
  followIfPinned: () => boolean;
  /** Scrolls regardless and re-arms following — for content the user MUST see. */
  scrollToBottom: (behavior?: ScrollBehavior) => void;
  /** Re-arms following without scrolling (e.g. when switching conversations). */
  repin: () => void;
}

/** The nearest ancestor that actually scrolls vertically, or null (also in jsdom, which has no layout). */
const scrollingAncestor = (el: HTMLElement | null): HTMLElement | null => {
  for (let node = el?.parentElement ?? null; node; node = node.parentElement) {
    if (node.scrollHeight > node.clientHeight) return node;
  }
  return null;
};

interface Room {
  /** Height the list had before the fold; the room is what is missing to it. 0: nothing is kept. */
  until: number;
  given: number;
  asked: number;
  /** The empty box at the end of the thread. */
  box: HTMLElement | null;
  /** Nothing has filled it: the timer, then the frame, that gives it back. */
  waits: number;
  frame: number;
}
const NO_ROOM: Room = { until: 0, given: 0, asked: 0, box: null, waits: 0, frame: 0 };
/** Room that nothing has begun to fill for this long is given back: the last words come down to the end of the view, at the reading pace. */
const ROOM_WAITS_MS = 1200;
const stopRoom = (room: Room) => { clearTimeout(room.waits); cancelAnimationFrame(room.frame); room.waits = 0; room.frame = 0; };
/** A fold that was announced starts within this time. */
const FOLD_STARTS_MS = 700;

/** A pinned list further than this from its end was opened, not grown: it goes there at once. */
const FAR_VIEWS = 1.5;
/** After a chat is opened its messages and pictures still arrive; none of that is news to glide after. */
const OPENING_MS = 1200;
/** Room kept free for a folded card leaves at least this much of the chat in view (its own line and the text before it). */
const STAYS_IN_VIEW_PX = 160;

/**
 * Follows the end of `el` at a reading pace: it speeds up softly, never passes GLIDE_PX_PER_MS and stops
 * on the last pixel. A card or picture that is opening already moves at that pace, so the view goes with
 * it step for step: its lower edge stays where it is and nothing below it is cut or shifted. One frame
 * loop, alive only while there is a distance left or something is opening.
 */
class Follower {
  private frame = 0;
  private last = 0;
  private x = 0;
  private speed = 0;
  /** Where the end was at the last step. */
  private was = 0;
  private trip: { from: number; start: number; ms: number } | null = null;
  /** `settle` brings the kept room up to date: a step taken before the observers ran would aim at an end that is not there. */
  constructor(readonly el: HTMLElement, private readonly pinned: () => boolean, private readonly settle: () => void) {}

  private end = () => this.el.scrollHeight - this.el.clientHeight;
  jump() { this.stop(); this.el.scrollTop = this.end(); }
  stop() { cancelAnimationFrame(this.frame); this.frame = 0; this.speed = 0; this.trip = null; }
  follow() {
    if (this.frame) return;
    const away = this.end() - this.el.scrollTop;
    const opening = gliding(this.el);
    if (away < 1 && !opening) return;
    this.x = this.el.scrollTop;
    this.last = performance.now();
    // The first step of an opening is part of it, not a distance to catch up with.
    this.was = this.end() - (opening && away < GLIDE_PX_PER_MS * 20 ? Math.max(0, away) : 0);
    this.frame = requestAnimationFrame(this.step);
  }
  /** The user asked for the end from further up: a short trip whatever the distance. */
  travel() {
    const away = this.end() - this.el.scrollTop;
    this.stop();
    if (away < 1) return;
    this.trip = { from: this.el.scrollTop, start: performance.now(), ms: Math.min(480, 220 + away * 0.2) };
    this.frame = requestAnimationFrame(this.step);
  }
  private step = (now: number) => {
    this.frame = 0;
    if (!this.pinned() || !this.el.isConnected) { this.stop(); return; }
    this.settle();
    const end = this.end();
    if (this.trip) {
      const p = Math.min(1, Math.max(0, now - this.trip.start) / this.trip.ms);
      this.x = this.trip.from + (end - this.trip.from) * (1 - (1 - p) ** 3);
      if (p === 1) this.trip = null;
    } else {
      // Counted in 60 Hz frames at most: after a slow frame it goes on at its pace instead of catching up in one leap.
      const real = Math.max(1, now - this.last);
      const dt = Math.min(17, real);
      // The browser moved it (the list got shorter): go on from there.
      if (Math.abs(this.el.scrollTop - this.x) > 1.5) this.x = this.el.scrollTop;
      const along = gliding(this.el) ? Math.max(0, Math.min(end - this.was, GLIDE_PX_PER_MS * real + 1)) : 0;
      const want = Math.min(Math.max(0, GLIDE_PX_PER_MS - along / dt), Math.max(0, end - this.x - along) / 90);
      this.speed += (want - this.speed) * (1 - Math.exp(-dt / 45));
      this.x = Math.min(end, this.x + along + this.speed * dt);
    }
    this.last = now;
    this.was = end;
    const there = end - this.x < 0.6 && !this.trip;
    this.el.scrollTop = there ? end : this.x;
    if (there) this.speed = 0;
    if (!there || gliding(this.el)) this.frame = requestAnimationFrame(this.step);
    this.el.dispatchEvent(new Event(FOLLOWED));
  };
}

/**
 * `glide`: the chat thread. Growth is followed at a reading pace instead of a jump, a card that folds
 * away leaves its room behind until new text fills it, and one turn of the wheel upwards is enough to
 * stay where you are.
 */
export const useAutoScroll = ({ glide = false }: { glide?: boolean } = {}): AutoScroll => {
  const endRef = useRef<HTMLDivElement>(null);
  // A ref as well as state: the follow decision is read inside effects that must
  // NOT re-run when it flips (re-running would scroll on the very render that
  // recorded "user scrolled away"). The state copy exists only for rendering.
  const pinnedRef = useRef(true);
  const [isPinned, setIsPinned] = useState(true);
  // Last scroll position seen on the container, to tell "the user went up" from
  // "our own follow scroll has not caught up with the content yet".
  const lastTopRef = useRef<{ el: HTMLElement; top: number } | null>(null);
  const growthRef = useRef<{ observer: ResizeObserver; target: Element } | null>(null);
  const followerRef = useRef<Follower | null>(null);
  const openedAtRef = useRef(0);
  // The user went up with the wheel or a key; coming back down to the end takes it away.
  const heldRef = useRef(false);
  const roomRef = useRef<Room>({ ...NO_ROOM });

  const setPinned = useCallback((value: boolean) => {
    pinnedRef.current = value;
    if (followerRef.current) followerRef.current.el.dataset.follow = value ? 'on' : 'off';
    setIsPinned(prev => (prev === value ? prev : value));
  }, []);

  // Records where the container is before a programmatic scroll, so the first
  // scroll event that scroll produces is compared with a real starting point.
  const scrollEnd = useCallback((behavior: ScrollBehavior, asked = false) => {
    const f = followerRef.current;
    if (f?.el.isConnected && endRef.current && f.el.contains(endRef.current)) {
      lastTopRef.current = { el: f.el, top: f.el.scrollTop };
      const away = f.el.scrollHeight - f.el.clientHeight - f.el.scrollTop;
      const opening = performance.now() - openedAtRef.current < OPENING_MS;
      if (calm() || (asked ? behavior === 'auto' : opening || away > f.el.clientHeight * FAR_VIEWS)) f.jump();
      else if (asked && !pinnedRef.current) f.travel();
      else f.follow();
      return;
    }
    // The container `onScroll` already reported wins over the layout guess: an
    // inner box that overflows by a pixel must not take its place.
    const seen = lastTopRef.current?.el;
    const container = seen?.isConnected && endRef.current && seen.contains(endRef.current)
      ? seen : scrollingAncestor(endRef.current);
    if (container) lastTopRef.current = { el: container, top: container.scrollTop };
    endRef.current?.scrollIntoView({ behavior });
  }, []);

  /**
   * What a fold took away stays as empty room at the end until the next words fill it. Runs between
   * layout and paint: the browser has already pulled the view up by then, so its place is put back.
   */
  const keepRoom = useCallback((thread: HTMLElement, list: HTMLElement) => {
    const room = roomRef.current;
    if (!room.until || !room.box) return;
    const content = list.offsetHeight;
    const give = Math.round(Math.min(Math.max(0, room.until - content), Math.max(0, thread.clientHeight - STAYS_IN_VIEW_PX)));
    // The list is as tall as before: filled again, or the fold has not begun yet.
    if (content >= room.until && (room.given || performance.now() - room.asked > FOLD_STARTS_MS)) room.until = 0;
    if (give === room.given) return;
    if (!room.frame) {
      clearTimeout(room.waits);
      room.waits = give ? window.setTimeout(() => giveBack.current(thread, list), ROOM_WAITS_MS) : 0;
    }
    const top = lastTopRef.current?.el === thread ? Math.max(lastTopRef.current.top, thread.scrollTop) : thread.scrollTop;
    room.given = give;
    room.box.style.height = `${give}px`;
    if (pinnedRef.current && thread.scrollTop < top) thread.scrollTop = top;
    // What stands at the end measured itself before the view was put back: it would be drawn out of place for a frame.
    thread.dispatchEvent(new Event(FOLLOWED));
  }, []);
  const stopRef = useRef<AbortController | null>(null);
  const dropRoom = useCallback(() => {
    const { box } = roomRef.current;
    stopRoom(roomRef.current);
    if (box) box.style.height = '0px';
    roomRef.current = { ...NO_ROOM, box };
  }, []);

  const giveBack = useRef((_thread: HTMLElement, _list: HTMLElement) => {});
  giveBack.current = (thread, list) => {
    const room = roomRef.current;
    const from = room.given;
    if (!from) return;
    if (calm()) { dropRoom(); return; }
    const start = performance.now();
    const ms = 120 + 1.5 * from / GLIDE_PX_PER_MS;
    const step = (now: number) => {
      room.frame = 0;
      if (roomRef.current !== room || !room.given) return;
      const p = Math.min(1, Math.max(0, now - start) / ms);
      if (p === 1) { dropRoom(); thread.dispatchEvent(new Event(FOLLOWED)); return; }
      room.frame = requestAnimationFrame(step);
      // Soft at both ends. Words that come in meanwhile take their part of it as before.
      room.until = Math.min(room.until, list.offsetHeight + from * (1 - p * p * (3 - 2 * p)));
      keepRoom(thread, list);
    };
    room.frame = requestAnimationFrame(step);
  };

  /**
   * Follows growth that is not a new message: an image that finishes loading, a
   * tool card that expands. Neither changes `messages`, so the follow effect in
   * the caller never ran for them and the bottom drifted out of view (measured
   * on 4.0.0, 12 Nov 2026: the view stopped following after the first image).
   * Observes the list the sentinel sits in; re-attaches when that list changes
   * (empty chat -> thread). `auto`, not `smooth`: a smooth animation aims at the
   * bottom as it was when it started and lands short while content keeps growing.
   */
  const watchGrowth = useCallback(() => {
    const target = endRef.current?.parentElement;
    if (!target || typeof ResizeObserver === 'undefined') return;
    if (growthRef.current?.target === target) return;
    growthRef.current?.observer.disconnect();
    stopRef.current?.abort();
    followerRef.current?.stop();
    followerRef.current = null;
    const thread = glide ? target.closest<HTMLElement>('.thread') : null;
    if (thread) {
      followerRef.current = new Follower(thread, () => pinnedRef.current, () => keepRoom(thread, target as HTMLElement));
      thread.dataset.follow = pinnedRef.current ? 'on' : 'off';
    }
    stopRoom(roomRef.current);
    roomRef.current.box?.remove();
    roomRef.current = { ...NO_ROOM };
    if (thread) {
      // After the list, not in it: its size is watched, and a watcher that changes it is told off by the browser.
      const box = document.createElement('div');
      box.setAttribute('aria-hidden', 'true');
      box.className = 'thread-room';
      thread.append(box);
      roomRef.current.box = box;
    }
    const observer = new ResizeObserver(() => {
      if (thread) keepRoom(thread, target as HTMLElement);
      if (pinnedRef.current) scrollEnd('auto');
    });
    observer.observe(target);
    if (thread) {
      observer.observe(thread); // the message box growing takes from the view
      const up = () => {
        if (thread.scrollHeight <= thread.clientHeight) return;
        heldRef.current = true;
        setPinned(false);
      };
      const on = { passive: true, signal: (stopRef.current = new AbortController()).signal };
      thread.addEventListener('wheel', e => { if (e.deltaY < 0) up(); }, on);
      thread.addEventListener('keydown', e => { if (/^(PageUp|ArrowUp|Home)$/.test(e.key) && e.target === thread) up(); }, on);
      thread.addEventListener(HOLD_ROOM, () => {
        const room = roomRef.current;
        if (!pinnedRef.current) return;
        room.until = Math.max(room.until, (target as HTMLElement).offsetHeight);
        room.asked = performance.now();
        // The card and its line change places in one pass; a layout asked for in between is short by a
        // card and pulls the view up. The end result is as tall as before, so no observer would say so.
        const top = thread.scrollTop;
        queueMicrotask(() => { if (pinnedRef.current && thread.scrollTop < top) thread.scrollTop = top; });
      }, on);
      thread.addEventListener(HOLD_VIEW, e => {
        const below = thread.scrollHeight - thread.scrollTop - thread.clientHeight;
        if ((e as CustomEvent).detail) setPinned(false);
        else if (below <= BOTTOM_TOLERANCE_PX && !heldRef.current) setPinned(true);
      }, on);
    }
    growthRef.current = { observer, target };
  }, [scrollEnd, glide, keepRoom, setPinned]);

  useEffect(() => { watchGrowth(); });
  useEffect(() => () => {
    growthRef.current?.observer.disconnect();
    growthRef.current = null;
    stopRef.current?.abort();
    followerRef.current?.stop();
    stopRoom(roomRef.current);
    roomRef.current.box?.remove();
  }, []);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'smooth') => {
    watchGrowth();
    scrollEnd(behavior, true);
    heldRef.current = false;
    setPinned(true);
  }, [setPinned, scrollEnd, watchGrowth]);

  const followIfPinned = useCallback(() => {
    watchGrowth();
    if (!pinnedRef.current) return false;
    scrollEnd('smooth');
    return true;
  }, [scrollEnd, watchGrowth]);

  /**
   * Following stops only when the user moves UP. The position alone used to
   * decide, so the follow scroll's own frames switched following off whenever
   * the content grew faster than the animation (an image arriving mid-scroll
   * left the last frame hundreds of px above the new bottom), and the
   * "new messages" notice appeared for a user who never scrolled. Content growth
   * fires no scroll event and a follow scroll only moves down, so "moved up and
   * is away from the bottom" is a user's act. With no earlier position for this
   * container the position alone decides, as before.
   */
  const onScroll = useCallback((e: React.UIEvent<HTMLElement>) => {
    const el = e.currentTarget;
    const top = el.scrollTop;
    const prev = lastTopRef.current?.el === el ? lastTopRef.current.top : null;
    lastTopRef.current = { el, top };
    const below = el.scrollHeight - top - el.clientHeight;
    if (below <= BOTTOM_TOLERANCE_PX) {
      if (heldRef.current && (below > 1 || (prev !== null && top < prev))) return;
      heldRef.current = false;
      setPinned(true);
    } else {
      if (prev === null || top < prev) setPinned(false);
      // The kept room is out of sight here: giving it back moves nothing on screen.
      if (!pinnedRef.current && roomRef.current.given && below > roomRef.current.given + BOTTOM_TOLERANCE_PX) dropRoom();
    }
  }, [setPinned, dropRoom]);

  const repin = useCallback(() => {
    openedAtRef.current = performance.now();
    heldRef.current = false;
    dropRoom();
    setPinned(true);
  }, [setPinned, dropRoom]);

  return { endRef, onScroll, isPinned, followIfPinned, scrollToBottom, repin };
};
