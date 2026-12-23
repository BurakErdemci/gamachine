import type { Helper } from '../hooks/home/useHelpers';
import type { TKey } from './i18n';
import { stripBidi } from './modelText';

const NAME_CHARS = 40;
/** Everything but letters, digits and the plainest marks: nothing left can open a mention, an attachment, a command, a quote or a new line. */
const NOT_PLAIN = /[^\p{L}\p{M}\p{N} ._-]+/gu;

/** A helper's name for use inside a message sent as the user's own words. An agent chose it; here it may only name. */
export const plainName = (name: string): string =>
  stripBidi(name).replace(NOT_PLAIN, ' ').replace(/\s+/g, ' ').trim().slice(0, NAME_CHARS).trim();

/** Which helper is meant: its number, which the main agent's tools know it by, with its name as a reminder. */
export function helperRef(h: Pick<Helper, 'agent_id' | 'name'>, t: (key: TKey, values?: Record<string, string | number>) => string): string {
  const id = plainName(h.agent_id);
  const name = plainName(h.name);
  return name ? t('crewView.ref', { id, ad: name }) : t('crewView.refBare', { id });
}
