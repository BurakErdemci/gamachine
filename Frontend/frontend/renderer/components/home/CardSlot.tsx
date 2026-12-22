import React, { createContext, useContext, useLayoutEffect, useRef } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm, glideHeight, holdRoom } from '../../lib/motion';
import { verdictKey, type Decision } from '../../lib/decisions';
import { NewsContext } from '../../lib/arrival';

/**
 * The place a decision card stands in. A card opens from this place, and when it leaves it hands its
 * place over: to the one-line record of the decision (DecisionLine), or, when it was closed from
 * somewhere else, to a short fold. Nothing pops out from under the reader.
 */

/** The chat on screen. A card that leaves because another chat was opened leaves without a fold. */
let shownChat: number | null = null;
export const showChat = (id: number | null) => { shownChat = id; };

/** Cards already seen: going back to a chat with a waiting card must not play its arrival again. */
const seen = new Set<string>();
interface Leaving { height: number; picture: HTMLElement; fade: Animation; fold: HTMLElement; choice: Choice | null }
/** What a card looked like when it left, for whoever takes over its place in the same breath. */
const left = new Map<string, Leaving>();
const deciding = new WeakSet<Element>();

/** Keep track of the starting focus even when the pending request disables its button. */
export function markCardDecision(id: string) {
  const card = document.activeElement?.closest('[data-card]');
  if (card?.getAttribute('data-card') === id) deciding.add(card);
}

function handOffFocus(card: HTMLElement, thread: HTMLElement, id: string, chat: number | null) {
  const focused = document.activeElement;
  if (!card.contains(focused) && !(deciding.has(card) && focused === document.body)) return;
  const preceding = new Set<HTMLElement>();
  for (const slot of Array.from(thread.querySelectorAll<HTMLElement>('.card-slot'))) {
    if (slot === card) break;
    preceding.add(slot);
  }
  queueMicrotask(() => {
    if (card.isConnected || !thread.isConnected || chat !== shownChat || document.activeElement !== document.body) return;
    const line = Array.from(thread.querySelectorAll<HTMLElement>('[data-decision]'))
      .find(el => el.dataset.decision === id);
    if (line) {
      (line.querySelector<HTMLElement>('summary') ?? line).focus({ preventScroll: true });
      return;
    }

    const controls = 'button, input, select, textarea, summary, a[href], [tabindex]';
    const waiting = Array.from(thread.querySelectorAll<HTMLElement>('.card-slot')).flatMap(slot =>
      preceding.has(slot) || slot.querySelector('.approval:not(.is-waiting)')
        ? [] : Array.from(slot.querySelectorAll<HTMLElement>(controls))
    ).find(el => {
      if (el.tabIndex < 0 || el.matches(':disabled, [aria-disabled="true"]')
        || el.closest('[hidden], [inert], [aria-hidden="true"], fieldset:disabled')) return false;
      const closed = el.closest('details:not([open])');
      return !closed || !!closed.querySelector(':scope > summary')?.contains(el);
    });
    const composer = thread.closest('.stage')?.querySelector<HTMLElement>('.composer textarea')
      ?? document.querySelector<HTMLElement>('.composer textarea');
    (waiting ?? composer)?.focus({ preventScroll: true });
  });
}

/** False when the card inside was already seen: ApprovalCard then leaves out its own arrival. */
export const CardIsNews = createContext(true);

/**
 * The words of a leaving card go first, where they stand; only then does its place close. So no button is
 * cut from below, and the line never comes up through a title that can still be read.
 */
const LEAVE_MS = 130;

/** The one thing on the card that outlives it: what was chosen, marked `data-choice` by the card. */
interface Choice { text: string; left: number; middle: number; size: number; color: string; copy: HTMLElement }

/** Its first visual line, measured inside the card. None when several things were chosen, or it is scrolled out of its box. */
function choiceOn(card: HTMLElement): Choice | null {
  const all = card.querySelectorAll<HTMLElement>('[data-choice]');
  if (all.length !== 1) return null;
  const el = all[0];
  const typed = el instanceof HTMLInputElement;
  const style = getComputedStyle(el);
  // Its own words are its last text: a command has a prompt sign before it that does not come along.
  const words = document.createRange();
  if (el.lastChild) words.selectNode(el.lastChild);
  const r = (typed ? el : words).getClientRects()[0];
  if (!r) return null;
  const inset = typed ? parseFloat(style.paddingLeft) + parseFloat(style.borderLeftWidth) || 0 : 0;
  const tall = typed ? r.height : Math.min(r.height, parseFloat(style.lineHeight) || r.height);
  const box = el.closest('.approval-cmd')?.getBoundingClientRect();
  if (box && (r.top < box.top || r.top + tall > box.bottom)) return null;
  const base = card.getBoundingClientRect();
  const text = (typed ? el.value : el.lastChild?.textContent ?? '').trim();
  const copy = document.createElement('span');
  copy.className = 'card-choice';
  copy.textContent = text.split('\n')[0];
  Object.assign(copy.style, {
    left: `${r.left - base.left + inset}px`, top: `${r.top - base.top}px`, width: `${r.width - 2 * inset}px`, height: `${tall}px`,
    lineHeight: `${tall}px`, color: style.color, fontFamily: style.fontFamily, fontSize: style.fontSize, fontWeight: style.fontWeight, letterSpacing: style.letterSpacing,
  });
  return { text, left: r.left - base.left + inset, middle: r.top - base.top + tall / 2, size: parseFloat(style.fontSize) || 1, color: style.color, copy };
}

/** The sentence that explains the card is still being written: the card waits for it, but never longer than this. */
const WORDS_MS = 500;
function openAfterWords(el: HTMLElement) {
  if (calm()) return;
  const thread = el.closest('.thread');
  const behind = () => !!thread?.querySelector('.msg-flow[data-behind]');
  if (!behind()) { glideHeight(el, 0, el.offsetHeight); return; }
  el.classList.add('is-held');
  const since = Date.now();
  // A timer, not a frame: a card must open in a window that is not being painted too.
  const look = () => {
    if (behind() && Date.now() - since < WORDS_MS) { setTimeout(look, 30); return; }
    el.classList.remove('is-held');
    if (el.isConnected) glideHeight(el, 0, el.offsetHeight);
  };
  setTimeout(look, 30);
}

export const CardSlot: React.FC<{ id: string; className?: string; children: React.ReactNode }> = ({ id, className = '', children }) => {
  const ref = useRef<HTMLDivElement>(null);
  const news = useRef(!seen.has(id)).current;
  const chat = useRef(shownChat).current;
  useLayoutEffect(() => {
    const el = ref.current!;
    if (!seen.has(id)) {
      seen.add(id);
      openAfterWords(el);
    }
    // The cleanup runs while the card is still in the page: the last moment to take its measure.
    return () => {
      const thread = el.closest<HTMLElement>('.thread-col');
      if (thread && chat === shownChat) handOffFocus(el, thread, id, chat);
      const height = el.offsetHeight;
      if (calm() || !height || chat !== shownChat || !el.parentNode) return;
      holdRoom(el);
      const choice = choiceOn(el);
      const picture = el.cloneNode(true) as HTMLElement;
      picture.className = 'card-picture';
      picture.querySelectorAll('[data-testid], [id]').forEach(n => { n.removeAttribute('data-testid'); n.removeAttribute('id'); });
      picture.inert = true;
      picture.setAttribute('aria-hidden', 'true');
      const fold = document.createElement('div');
      fold.className = 'card-fold';
      fold.setAttribute('aria-hidden', 'true');
      fold.append(picture);
      el.after(fold);
      const move = glideHeight(fold, height, 0, { delay: LEAVE_MS });
      const fade = picture.animate([{ opacity: 1 }, { opacity: 0 }], { duration: LEAVE_MS, easing: 'ease-out', fill: 'forwards' });
      if (choice) {
        fold.prepend(choice.copy);
        choice.copy.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, delay: LEAVE_MS, fill: 'forwards' });
      }
      left.set(id, { height, picture, fade, fold, choice });
      const done = () => { fold.remove(); left.delete(id); };
      if (move) { move.onfinish = done; move.oncancel = done; } else done();
    };
  }, [id, chat]);
  return (
    <CardIsNews.Provider value={news}>
      <div ref={ref} className={`card-slot ${className}`.trim()} data-card={id}
        onBlur={e => { if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) deciding.delete(e.currentTarget); }}>
        {children}
      </div>
    </CardIsNews.Provider>
  );
};

/** What a decided card becomes: one line that says what you chose and about what. Long text unfolds. */
export const DecisionLine: React.FC<{ decision: Decision }> = ({ decision }) => {
  const { t } = useLang();
  const ref = useRef<HTMLDivElement>(null);
  const news = useContext(NewsContext);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const from = left.get(decision.key);
    // The card had folded away before the answer came back.
    if (!from) { if (news.current) glideHeight(el, 0, el.offsetHeight); return; }
    const height = from.fold.offsetHeight || from.height;
    const shown = from.choice ? getComputedStyle(from.choice.copy).opacity : '1';
    from.fold.getAnimations().forEach(a => { a.onfinish = null; a.oncancel = null; a.cancel(); });
    from.fold.remove();
    left.delete(decision.key);
    el.append(from.picture);
    const gone = Math.max(0, LEAVE_MS - (Number(from.fade.currentTime) || 0));
    from.fade.onfinish = () => from.picture.remove();
    if (!gone) from.picture.remove();
    // The card's plate draws itself in to one line (`.is-gliding > .decided` fills the closing place), and what
    // was chosen goes up with its edge, from where it was chosen to where it is kept.
    const move = glideHeight(el, height, el.offsetHeight, { delay: gone });
    const timing = move?.effect?.getTiming();
    const closing = Number(timing?.duration) || 0;
    const line = el.querySelector('.decided > summary') ?? el.querySelector('.decided');
    const what = line?.querySelector<HTMLElement>('.decided-what');
    const choice = what && from.choice?.text.split('\n')[0].trim() === what.textContent?.trim() ? from.choice : null;
    if (what && choice) {
      const style = getComputedStyle(what);
      const base = el.getBoundingClientRect();
      const to = what.getBoundingClientRect();
      const scale = choice.size / (parseFloat(style.fontSize) || choice.size);
      const half = to.height * scale / 2;
      const middle = Math.min(choice.middle, height - half);
      what.animate([
        { transformOrigin: '0 0', transform: `translate(${choice.left - (to.left - base.left)}px, ${middle - half - (to.top - base.top)}px) scale(${scale})`, color: choice.color, opacity: shown },
        { transformOrigin: '0 0', transform: 'none', color: style.color, opacity: 1 },
      ], { duration: closing, easing: timing?.easing, delay: gone, fill: 'backwards' });
    }
    // Its tag comes once the choice has nearly reached its place; without a choice the line comes when the card has gone.
    for (const word of Array.from(line?.children ?? [])) {
      if (word === what && choice) continue;
      word.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 180, delay: gone + (choice ? closing * 0.7 : 0), easing: 'ease-out', fill: 'backwards' });
    }
  }, [decision.key, news]);

  const what = stripBidi(decision.what).trim();
  const first = what.split('\n')[0];
  const folded = first !== what || first.length > 72;
  const line = (
    <>
      <span className="tag-cut">{t(verdictKey(decision.verdict))}</span>
      {decision.who && <span className="decided-who">{stripBidi(decision.who)}</span>}
      {decision.code ? <code className="decided-what">{first}</code> : <span className="decided-what">{first}</span>}
    </>
  );
  return (
    <div ref={ref} className="decided-slot">
      {folded ? (
        <details className="decided fold-host" data-decision={decision.key} data-verdict={decision.verdict} data-testid="decision-line">
          <summary>{line}<svg className="ic ic-sm tool-chev" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg></summary>
          <div className="fold"><div className="fold-in"><pre className="custom-scrollbar">{what}</pre></div></div>
        </details>
      ) : (
        <div className="decided" tabIndex={-1} data-decision={decision.key} data-verdict={decision.verdict} data-testid="decision-line">{line}</div>
      )}
    </div>
  );
};

export const resetCardsForTests = () => { seen.clear(); left.clear(); shownChat = null; };
