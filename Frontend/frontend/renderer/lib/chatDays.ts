import type { Conversation } from '../components/home/types';
import type { Lang } from './i18n';

/**
 * The chat list cut into days, as one remembers them: today, yesterday, the last seven days, then months. A
 * list of sixty titles was one long column before, and the only thing beside a title was its number.
 */
export interface ChatDay { key: string; /** A fixed word (`sidebar.day.*`), or the month's own name. */ word?: 'today' | 'yesterday' | 'week' | 'older'; month?: string; chats: Conversation[] }

/** The backend stores its own wall clock, "YYYY-MM-DD HH:MM:SS": read as written. */
export function localDay(stamp: string | null | undefined): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(stamp ?? '');
  return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null;
}

/** With this few chats older than a week, one word for all of them: a month over every single title says less. */
const OLD_FEW = 8;

/** Neighbours of one day share a group; the list's own order is never changed. */
export function chatDays(chats: readonly Conversation[], lang: Lang, now = new Date()): ChatDay[] {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const out: ChatDay[] = [];
  const ago = (day: Date | null) => (day ? Math.round((today - day.getTime()) / 86400000) : null);
  const few = chats.filter(c => (ago(localDay(c.updated_at)) ?? 0) >= 7).length <= OLD_FEW;
  for (const chat of chats) {
    const day = localDay(chat.updated_at);
    const back = ago(day);
    const word = back === null ? undefined : back <= 0 ? 'today' as const : back === 1 ? 'yesterday' as const : back < 7 ? 'week' as const : few ? 'older' as const : undefined;
    const key = word ?? (day ? `${day.getFullYear()}-${day.getMonth()}` : 'none');
    const last = out[out.length - 1];
    if (last?.key === key || (last && key === 'none')) { last.chats.push(chat); continue; }
    const month = !word && day
      ? new Intl.DateTimeFormat(lang, { month: 'long', ...(day.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }) }).format(day) : undefined;
    out.push({ key, ...(word ? { word } : {}), ...(month ? { month } : {}), chats: [chat] });
  }
  // A list out of order would name one month twice; the second one needs a key of its own.
  const seen = new Map<string, number>();
  for (const d of out) { const n = seen.get(d.key) ?? 0; seen.set(d.key, n + 1); if (n) d.key += `~${n}`; }
  return out;
}

/** From this many chats on the list can be searched. */
export const FIND_FROM = 9;
/** Titles that hold every word, or the chat with that number ("#21", "21"). */
export function findChats(chats: readonly Conversation[], text: string, lang: Lang): Conversation[] {
  const words = text.toLocaleLowerCase(lang).split(/\s+/).filter(Boolean);
  if (!words.length) return [...chats];
  const no = /^[#@]?(\d+)$/.exec(text.trim())?.[1];
  return chats.filter(c => String(c.id) === no || words.every(w => (c.title ?? '').toLocaleLowerCase(lang).includes(w)));
}
