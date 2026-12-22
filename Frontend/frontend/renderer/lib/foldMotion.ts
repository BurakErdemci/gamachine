import { calm, holdView } from './motion';

const OPEN_MS = 220;
const CLOSE_MS = 160;

/**
 * One click handler for every `details.fold-host` in the thread: the fold opens and closes on its own
 * height instead of snapping. Without motion the browser's own behaviour is left alone.
 */
export function foldClick(e: MouseEvent | React.MouseEvent) {
  const summary = (e.target as Element | null)?.closest?.('summary');
  const host = summary?.parentElement as HTMLDetailsElement | null | undefined;
  if (!summary || !host?.matches('details.fold-host') || e.defaultPrevented || calm()) return;
  const fold = Array.from(host.children).find(c => c.classList.contains('fold')) as HTMLElement | undefined;
  if (!fold) return;
  e.preventDefault();
  const closing = host.classList.contains('is-folding');
  const opening = !host.open || closing;
  const from = host.open ? fold.offsetHeight : 0;
  fold.getAnimations().forEach(a => a.cancel());
  host.classList.remove('is-folding', 'is-unfolding');
  holdView(host, true);
  if (opening) host.open = true;
  const to = opening ? fold.offsetHeight : 0;
  host.classList.add(opening ? 'is-unfolding' : 'is-folding');
  // A long list takes a little longer, never so long that the click feels unanswered.
  const ms = (opening ? OPEN_MS : CLOSE_MS) + Math.min(120, Math.abs(to - from) / 4);
  const move = fold.animate([{ height: `${from}px`, opacity: from ? 1 : 0 }, { height: `${to}px`, opacity: opening ? 1 : 0 }],
    { duration: ms, easing: opening ? 'cubic-bezier(.2, .7, .2, 1)' : 'cubic-bezier(.5, 0, .3, 1)', fill: 'forwards' });
  move.onfinish = () => {
    if (!opening) host.open = false;
    host.classList.remove('is-folding', 'is-unfolding');
    move.cancel();
    holdView(host, false);
  };
}
