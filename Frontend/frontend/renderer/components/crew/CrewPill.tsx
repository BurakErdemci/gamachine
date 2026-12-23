import React from 'react';
import { useLang } from '../../lib/i18n';
import type { Helper } from '../../hooks/home/useHelpers';
import { shownStatus } from '../home/HelperStrip';

/** Where the helpers' robots are: in sight, on the page but scrolled away, or not on the page because nobody works. */
export type RobotsAre = 'seen' | 'away' | 'none';

const CrewIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="7" cy="7.5" r="2.4" /><circle cx="13.5" cy="7.5" r="2" /><path d="M2.8 15.5c.6-2.6 2.2-4 4.2-4s3.6 1.4 4.2 4M12 11.6c2.2-.3 4 1 4.6 3.9" /></svg>;

/**
 * The way to the helpers' robots when they cannot be seen: to their place in the chat while they work, and to
 * the crew's own screen once they have left it. In sight they need no second sign.
 */
export const CrewPill: React.FC<{ helpers: Helper[]; asking?: ReadonlySet<number>; robots: RobotsAre; onFind: () => void; onOpen: () => void }> = ({ helpers, asking, robots, onFind, onOpen }) => {
  const { t } = useLang();
  const all = helpers.filter(h => !h.dismissed && !h.older);
  if (!all.length || robots === 'seen') return null;
  const waiting = all.filter(h => shownStatus(h, asking) === 'asks').length;
  const working = all.filter(h => h.status === 'running').length;
  const text = waiting ? t('helper.pill.waiting', { n: waiting }) : working ? t('helper.pill.working', { n: working })
    : all.length === 1 ? t('helper.pill.countOne') : t('helper.pill.count', { n: all.length });
  const label = robots === 'away' ? t('crewView.goTo', { text }) : t('crewView.open', { ad: text });
  return (
    <button type="button" className="crew-pill" data-testid="crew-pill" data-attn={waiting ? '1' : undefined} aria-label={label} title={label} onClick={robots === 'away' ? onFind : onOpen}>
      <CrewIc /><span>{text}</span>{waiting > 0 && <span className="crew-pill-dot" aria-hidden="true" />}
    </button>
  );
};
