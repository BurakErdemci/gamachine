import { useLayoutEffect, useRef, type KeyboardEvent, type RefObject } from 'react';
import { calm } from './motion';

/**
 * Arrow keys in the chat list (WAI-ARIA tree): up and down through what is visible, right opens a chat's
 * branches and then steps into them, left goes back up and folds. One tab stop for the whole list.
 */
export function treeKeys(e: KeyboardEvent<HTMLElement>) {
  const item = e.target as HTMLElement;
  if (item.getAttribute('role') !== 'treeitem' || e.altKey || e.ctrlKey || e.metaKey) return;
  const all = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[role="treeitem"]'));
  const at = all.indexOf(item);
  const child = item.getAttribute('aria-level') === '2';
  const open = item.getAttribute('aria-expanded');
  const go = (to: HTMLElement | undefined) => {
    if (!to) return;
    all.forEach(el => { if (el.tabIndex === 0) el.tabIndex = -1; });
    to.tabIndex = 0;
    to.focus();
  };
  const fold = () => item.parentElement?.querySelector<HTMLElement>('.br-line, .br-chip')?.click();
  const chat = () => all.slice(0, at).reverse().find(el => el.getAttribute('aria-level') === '1');
  switch (e.key) {
    case 'ArrowDown': go(all[at + 1]); break;
    case 'ArrowUp': go(all[at - 1]); break;
    case 'Home': go(all[0]); break;
    case 'End': go(all[all.length - 1]); break;
    case 'ArrowRight': if (open === 'false') fold(); else if (open === 'true') go(all[at + 1]); break;
    case 'ArrowLeft':
      if (child) go(chat());
      else if (open === 'true') fold();
      break;
    // From an open branch back to the main chat, as Esc does in the middle of the window.
    case 'Escape': if (!child || item.getAttribute('aria-current') !== 'page') return; { const back = chat(); go(back); back?.click(); } break;
    case 'Enter': case ' ': item.click(); break;
    default: return;
  }
  e.preventDefault();
  e.stopPropagation();
}

/**
 * A chat that changes lists (it began to work, it ended) goes to its new place, and the others make room:
 * without this half the list was somewhere else in the next frame. `key` names the order that is drawn.
 */
export function useSmoothOrder(root: RefObject<HTMLElement>, key: string) {
  const was = useRef(key);
  const tops = useRef<Map<string, { top: number; list?: string }> | null>(null);
  const items = () => Array.from(root.current?.querySelectorAll<HTMLElement>('[data-place]') ?? []);
  // Read while the old order is still on the page; the page is only looked at, never changed, here.
  if (was.current !== key && root.current && !tops.current && !calm()) {
    tops.current = new Map(items().map(el => [el.dataset.place!, { top: el.getBoundingClientRect().top, list: el.dataset.list }]));
  }
  useLayoutEffect(() => {
    was.current = key;
    const before = tops.current;
    tops.current = null;
    if (!before || !root.current) return;
    const view = root.current.getBoundingClientRect();
    for (const el of items()) {
      const old = before.get(el.dataset.place!);
      const top = el.getBoundingClientRect().top;
      // One that changes lists would pass over the words of the others: it appears in its place, they slide.
      if (!old || (el.dataset.list !== old.list || !el.dataset.list) && Math.abs(old.top - top) > 40) { el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 160, easing: 'ease-out' }); continue; }
      if (Math.abs(old.top - top) < 1 || Math.min(old.top, top) > view.bottom) continue;
      el.animate([{ transform: `translateY(${old.top - top}px)` }, { transform: 'none' }], { duration: 260, easing: 'cubic-bezier(.2, .7, .2, 1)' });
    }
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
}
