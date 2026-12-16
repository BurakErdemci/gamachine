import { useEffect, useState } from 'react';

import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import type { createTeamLink, TeamBoardEntry, TeamSide } from '../../lib/teamLink';
import { SetCard, SetRow } from './settings/controls';

const POLL_MS = 15_000;

function relativeAge(timestamp: string, format: Intl.RelativeTimeFormat, now: number) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(timestamp)) / 1000));
  if (!Number.isFinite(seconds)) return null;
  if (seconds < 60) return format.format(-seconds, 'second');
  if (seconds < 3600) return format.format(-Math.floor(seconds / 60), 'minute');
  if (seconds < 86400) return format.format(-Math.floor(seconds / 3600), 'hour');
  return format.format(-Math.floor(seconds / 86400), 'day');
}

export function TeamBoard({ team, side }: { team: ReturnType<typeof createTeamLink>; side?: TeamSide }) {
  const { lang, t } = useLang();
  const [entries, setEntries] = useState<TeamBoardEntry[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [releaseFailed, setReleaseFailed] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let loading = false;
    const poll = async () => {
      if (loading) return;
      loading = true;
      const result = await team.getBoard(controller.signal);
      loading = false;
      if (controller.signal.aborted) return;
      if (result.ok && Array.isArray(result.data?.entries)) {
        setEntries(result.data.entries);
        setLoadFailed(false);
      } else {
        setLoadFailed(true);
      }
    };
    void poll();
    const timer = setInterval(poll, POLL_MS);
    return () => { clearInterval(timer); controller.abort(); };
  }, [team, refresh]);

  const release = async (entry: TeamBoardEntry) => {
    if (releasing || entry.side !== side) return;
    setReleasing(true);
    setReleaseFailed(false);
    const result = await team.releaseBoardEntry(entry.chat_id);
    if (result.ok) setRefresh(value => value + 1);
    else setReleaseFailed(true);
    setReleasing(false);
  };

  const error = releaseFailed ? t('team.board.releaseError') : loadFailed ? t('team.board.loadError') : null;
  const format = new Intl.RelativeTimeFormat(lang, { numeric: 'auto' });
  const now = Date.now();

  return (
    <section aria-label={t('team.board.title')}>
      <SetCard>
        <SetRow name={t('team.board.title')} />
        {error && <SetRow name={<span className="set-msg-err" role="alert">{error}</span>} />}
        {entries === null && !loadFailed && <SetRow name={t('team.loading')} />}
        {entries?.length === 0 && !loadFailed && <SetRow name={t('team.board.empty')} />}
        {entries?.map(entry => {
          const age = relativeAge(entry.updated_at, format, now);
          return (
            <SetRow key={entry.id} name={stripBidi(entry.owner_name)} testId="team-board-entry"
              hint={(
                <>
                  <div>{stripBidi(entry.chat_title)}</div>
                  <div>{stripBidi(entry.doing)}</div>
                  <div className="[overflow-wrap:anywhere]">{stripBidi(entry.paths.join(', '))}</div>
                  {age && <time dateTime={entry.updated_at}>{age}</time>}
                </>
              )}
              control={entry.side === side && (
                <button type="button" className="btn btn-ghost btn-sm" disabled={releasing} onClick={() => void release(entry)}>
                  {t('team.board.release')}
                </button>
              )} />
          );
        })}
        <SetRow name={<span className="set-hint">{t('team.board.advisory')}</span>} />
      </SetCard>
    </section>
  );
}
