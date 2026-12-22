import { useLayoutEffect, useRef, type RefObject } from 'react';
import { calm } from './motion';

/**
 * Sending: the words leave the message box and become the bubble; under it the answer's place opens.
 * The composer says where they start (`launch`), the thread finds the bubble they became. A message from
 * the phone or another chat has no start and only settles in.
 */
interface Start { left: number; top: number; at: number }
let start: Start | null = null;
/** A send that has not become a bubble by then failed or went elsewhere. */
const STALE_MS = 4000;

export function launch(box: HTMLElement | null) {
  if (!box || calm()) return;
  const r = box.getBoundingClientRect();
  const style = getComputedStyle(box);
  start = { left: r.left + parseFloat(style.paddingLeft), top: r.top + parseFloat(style.paddingTop), at: performance.now() };
}

/** Longer messages rise in place: a page of text crossing the window reads as a glitch. */
const TALLEST_FLIGHT = 260;

function fly(bubble: HTMLElement, from: Start) {
  const body = bubble.querySelector<HTMLElement>('.msg-body');
  const stage = bubble.closest<HTMLElement>('.stage');
  const box = body?.getBoundingClientRect();
  if (!body || !stage || !box || !box.width || box.height > TALLEST_FLIGHT) return settle(bubble);
  // Drawn over the whole stage: inside the thread the flight would be cut at its lower edge.
  const air = document.createElement('div');
  air.className = 'msg msg-user send-air';
  air.setAttribute('aria-hidden', 'true');
  const copy = body.cloneNode(true) as HTMLElement;
  copy.style.width = `${box.width}px`;
  air.append(copy);
  stage.append(air);
  body.style.visibility = 'hidden';
  const who = bubble.querySelector<HTMLElement>('.msg-who');
  if (who) who.style.opacity = '0';
  const base = stage.getBoundingClientRect();
  const pad = getComputedStyle(body);
  const x0 = from.left - parseFloat(pad.paddingLeft);
  const y0 = from.top - parseFloat(pad.paddingTop);
  const begun = performance.now();
  const ms = Math.min(420, 280 + Math.abs(y0 - box.top) * 0.18);
  const land = () => {
    air.remove();
    body.style.visibility = '';
    if (!who) return;
    who.style.opacity = '';
    who.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: 'ease-out' });
  };
  const step = () => {
    const p = Math.min(1, (performance.now() - begun) / ms);
    // The thread moves meanwhile: aim at where the bubble is now.
    const to = body.isConnected ? body.getBoundingClientRect() : null;
    if (!to?.width || p === 1) {
      land();
      if (to?.width) body.animate([{ transform: 'scale(1.012, .955)' }, { transform: 'none' }], { duration: 200, easing: 'cubic-bezier(.34, 1.5, .64, 1)' });
      return;
    }
    const e = p < 0.5 ? 2 * p * p : 1 - (-2 * p + 2) ** 2 / 2;
    air.style.transform = `translate(${x0 + (to.left - x0) * e - base.left}px, ${y0 + (to.top - y0) * e - base.top}px)`;
    // Words first; the bubble's plate comes up around them on the way.
    copy.style.setProperty('--plate', String(Math.min(1, Math.max(0, (p - 0.2) / 0.5))));
    requestAnimationFrame(step);
  };
  step();
}

function settle(bubble: HTMLElement) {
  bubble.classList.add('is-sent');
  bubble.addEventListener('animationend', () => bubble.classList.remove('is-sent'), { once: true });
}

function open(answer: HTMLElement, after: number) {
  answer.style.animationDelay = `${after}ms`;
  answer.classList.add('is-opening');
  answer.addEventListener('animationend', () => { answer.classList.remove('is-opening'); answer.style.animationDelay = ''; }, { once: true });
}

/**
 * Marks what is new at the end of the thread, once. Everything drawn when a chat is opened, switched to
 * or read again from the server counts as seen, so nothing old moves.
 */
export function useSendMotion(column: RefObject<HTMLElement>, chat: number | null, ...drawn: unknown[]) {
  const seen = useRef(new WeakSet<Element>());
  const last = useRef<{ chat: number | null; count: number }>({ chat: null, count: 0 });
  useLayoutEffect(() => {
    const col = column.current;
    if (!col) return;
    const fresh: HTMLElement[] = [];
    const rows = col.querySelectorAll<HTMLElement>(':scope > .msg, :scope > .queued-flow > .msg, :scope > .msg-note, :scope > .msg-event');
    for (let i = rows.length - 1; i >= 0 && !seen.current.has(rows[i]); i--) {
      seen.current.add(rows[i]);
      fresh.push(rows[i]);
    }
    const from = start && performance.now() - start.at < STALE_MS ? start : null;
    // Longer than it was: a list read again from the server has new rows but no more of them.
    const grew = last.current.chat === chat && last.current.count > 0 && rows.length > last.current.count;
    last.current = { chat, count: rows.length };
    // A first message opens its own chat, so it has nothing to compare with.
    if (!fresh.length || calm() || !(from || (grew && fresh.length <= 3))) return;
    const bubble = fresh.find(el => el.classList.contains('msg-user'));
    if (bubble) {
      start = null;
      if (from) fly(bubble, from); else settle(bubble);
    }
    for (const el of fresh) if (el !== bubble && !el.classList.contains('msg-user')) open(el, bubble && from ? 340 : bubble ? 120 : 0);
  }, [chat, ...drawn]); // eslint-disable-line react-hooks/exhaustive-deps
}
