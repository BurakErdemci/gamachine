import React, { createContext, useContext, useLayoutEffect, useRef } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm, glideHeight, holdRoom } from '../../lib/motion';
import type { Decision } from '../../lib/decisions';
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
/** What a card looked like when it left, for whoever takes over its place in the same breath. */
const left = new Map<string, { height: number; picture: HTMLElement; fold: HTMLElement }>();

/** False when the card inside was already seen: ApprovalCard then leaves out its own arrival. */
export const CardIsNews = createContext(true);

/** The leaving card stays to be seen while its place closes, so what follows it is never crossing an empty gap. */
const fadeOut = (picture: HTMLElement, closing: Animation | null) => {
  const whole = Number(closing?.effect?.getTiming().duration) || 0;
  return picture.animate([{ opacity: getComputedStyle(picture).opacity }, { opacity: 0 }],
    { duration: Math.max(150, whole * 0.6), easing: 'ease-in', fill: 'forwards' });
};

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
      const height = el.offsetHeight;
      if (calm() || !height || chat !== shownChat || !el.parentNode) return;
      holdRoom(el);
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
      left.set(id, { height, picture, fold });
      const move = glideHeight(fold, height, 0);
      fadeOut(picture, move);
      const done = () => { fold.remove(); left.delete(id); };
      if (move) { move.onfinish = done; move.oncancel = done; } else done();
    };
  }, [id, chat]);
  return (
    <CardIsNews.Provider value={news}>
      <div ref={ref} className={`card-slot ${className}`.trim()} data-card={id}>{children}</div>
    </CardIsNews.Provider>
  );
};

const VERDICT = { approved: 'decided.approved', rejected: 'decided.rejected', answered: 'decided.answered' } as const;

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
    from.fold.getAnimations().forEach(a => { a.onfinish = null; a.oncancel = null; a.cancel(); });
    from.fold.remove();
    left.delete(decision.key);
    el.append(from.picture);
    const move = glideHeight(el, height, el.offsetHeight);
    const fade = fadeOut(from.picture, move);
    fade.onfinish = () => from.picture.remove();
    const delay = Number(fade.effect?.getTiming().duration ?? 0) * 0.7;
    // The card's plate draws itself in to one line (`.is-gliding > .decided` fills the closing place);
    // the words of the line come up through the leaving ones.
    const line = el.querySelector('.decided > summary') ?? el.querySelector('.decided');
    for (const word of Array.from(line?.children ?? [])) word.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, delay, easing: 'ease-out', fill: 'backwards' });
  }, [decision.key, news]);

  const what = stripBidi(decision.what).trim();
  const first = what.split('\n')[0];
  const folded = first !== what || first.length > 72;
  const line = (
    <>
      <span className="tag-cut">{t(VERDICT[decision.verdict])}</span>
      {decision.who && <span className="decided-who">{stripBidi(decision.who)}</span>}
      {decision.code ? <code className="decided-what">{first}</code> : <span className="decided-what">{first}</span>}
    </>
  );
  return (
    <div ref={ref} className="decided-slot">
      {folded ? (
        <details className="decided fold-host" data-verdict={decision.verdict} data-testid="decision-line">
          <summary>{line}<svg className="ic ic-sm tool-chev" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg></summary>
          <div className="fold"><div className="fold-in"><pre className="custom-scrollbar">{what}</pre></div></div>
        </details>
      ) : (
        <div className="decided" data-verdict={decision.verdict} data-testid="decision-line">{line}</div>
      )}
    </div>
  );
};

export const resetCardsForTests = () => { seen.clear(); left.clear(); shownChat = null; };
