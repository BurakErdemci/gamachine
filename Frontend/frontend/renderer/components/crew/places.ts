import { FACE, FULL } from '../robot/robotArt';

/**
 * Where a robot of the crew screen comes from in the chat and goes back to. Everything is looked up at the
 * moment it is needed: while the screen is open the chat goes on and its robots change their places.
 */
export const LEAD = 'lead';

/** The robot of `id` in the chat: at work, else on the newest card with its result; the main agent's at rest is the one at its name. */
export function homeOf(id: string): HTMLElement | null {
  const col = document.querySelector('.thread-col');
  if (!col) return null;
  if (id === LEAD) return col.querySelector<HTMLElement>('.rb[data-robot="lead"]') ?? col.querySelector<HTMLElement>('[data-lead-home] .rb-still');
  return [...col.querySelectorAll<HTMLElement>('.crew-cell')].find(cell => cell.dataset.id === id)?.querySelector<HTMLElement>('.rb')
    ?? [...col.querySelectorAll<HTMLElement>('.note-bot')].reverse().find(bot => bot.dataset.robot === `h${id}`) ?? null;
}

/** Its face as the chat draws it, if somebody could see it there. */
export function faceOf(home: HTMLElement | null): DOMRect | null {
  if (!home) return null;
  const view = home.closest('.thread')?.getBoundingClientRect();
  const r = (home.querySelector('.rb-y') ?? home).getBoundingClientRect();
  return r.width > 0 && (!view || (r.bottom > view.top && r.top < view.bottom)) ? r : null;
}

/** The box a whole body has when its face lies exactly on `face`. */
export function bodyAround(face: DOMRect): DOMRect {
  const k = face.width / FACE.w;
  return new DOMRect(face.left - (FACE.x - FULL.x) * k, face.top - (FACE.y - FULL.y) * k, FULL.w * k, FULL.h * k);
}
