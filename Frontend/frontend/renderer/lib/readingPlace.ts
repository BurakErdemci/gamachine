/**
 * Where a chat was being read, as a message and its distance from the top of the view. A scroll position alone
 * is off when the chat is drawn anew: bodies far away are placeholders at first and have other heights.
 */
export interface ReadingPlace { message: number; y: number }

const messages = (thread: HTMLElement) => Array.from(thread.querySelectorAll<HTMLElement>('.msg'));

export function readingPlace(thread: HTMLElement | null): ReadingPlace | null {
  if (!thread) return null;
  const top = thread.getBoundingClientRect().top;
  const all = messages(thread);
  const message = all.findIndex(el => el.getBoundingClientRect().bottom > top);
  return message < 0 ? null : { message, y: all[message].getBoundingClientRect().top - top };
}

export function toReadingPlace(thread: HTMLElement, place: ReadingPlace) {
  const go = () => {
    const el = messages(thread)[place.message];
    if (el) thread.scrollTop += el.getBoundingClientRect().top - thread.getBoundingClientRect().top - place.y;
  };
  go();
  // The bodies that came into view with the first step get their real height in the next frame.
  requestAnimationFrame(() => { if (thread.isConnected) go(); });
}
