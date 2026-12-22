import { createContext, useContext, useLayoutEffect, useRef } from 'react';
import { calm, glideHeight } from './motion';

/**
 * Whether what is being drawn now is news. False while a chat is first drawn (opened, switched back to,
 * scrolled to), true afterwards, so an old message never replays its arrival.
 */
export const NewsContext = createContext<{ readonly current: boolean }>({ current: false });

/** The value for NewsContext.Provider: turns true once this part has been on screen. */
export function useNews(from = false) {
  const news = useRef(from);
  useLayoutEffect(() => {
    const id = requestAnimationFrame(() => { news.current = true; });
    return () => cancelAnimationFrame(id);
  }, []);
  return news;
}

const FADE = { duration: 200, easing: 'ease-out' } as const;

/** A row that arrives while the chat is watched opens its own place and fades in; otherwise it is just there. */
export function useArrival<T extends HTMLElement>(open = true) {
  const ref = useRef<T>(null);
  const news = useContext(NewsContext);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !news.current || calm()) return;
    if (open) glideHeight(el, 0, el.offsetHeight);
    el.animate([{ opacity: 0 }, { opacity: 1 }], { ...FADE, delay: 60, fill: 'backwards' });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return ref;
}
