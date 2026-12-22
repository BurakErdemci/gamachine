import React from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { playCall, playFacts, playShows, type PlayCall } from '../../lib/playtest';
import { useArrival } from '../../lib/arrival';
import { playHeadline, spokenTime } from './PlaytestCard';
import { toolKind, toolTarget } from './ToolBlock';
import type { Message } from './types';

const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() || p;

/** The files this turn wrote and that were not refused, each once, in the order they were first written. */
export function writtenFiles(msg: Pick<Message, 'tool_calls'>): string[] {
  const paths = new Map<string, string>();
  for (const tc of msg.tool_calls ?? []) {
    if (tc.success !== true || !['wrote', 'edited'].includes(toolKind(tc.tool))) continue;
    const path = toolTarget(tc);
    if (path) paths.set(path.replace(/\\/g, '/').toLowerCase(), path);
  }
  return [...paths.values()];
}

/**
 * How a piece of work ends: one line with what changed and how the game did, in the user's words. Only
 * for a turn that changed or played something and finished by itself; an answer to a question ends with
 * its own last sentence.
 */
export const ResultLine: React.FC<{ msg: Message; onOpenFile?: (path: string) => void }> = ({ msg, onOpenFile }) => {
  const { t } = useLang();
  const row = useArrival<HTMLDivElement>();
  const files = writtenFiles(msg);
  const plays = (msg.tool_calls ?? []).map(playCall).filter((c): c is PlayCall => c !== null);
  const facts = plays.length ? playFacts(plays) : null;
  const played = facts && playShows(facts) ? playHeadline(facts, t) : null;
  if (msg.took_ms == null || (!files.length && !played)) return null;
  const canOpen = (p: string) => !!onOpenFile && /^([A-Za-z]:[\\/]|\/)/.test(p);
  const name = (p: string) => canOpen(p)
    ? <button key={p} type="button" className="done-file" onClick={() => onOpenFile!(p)}>{stripBidi(baseName(p))}</button>
    : <b key={p}>{stripBidi(baseName(p))}</b>;
  const [before, after = ''] = t(files.length > 2 ? 'done.files' : 'done.changed', { ad: '\u0000', n: files.length }).split('\u0000');
  return (
    <div ref={row} className="done-slot">
      <div className="done" data-testid="result-line">
        <span className="tag-cut">{t('done.tag')}</span>
        <p className="done-text">
          {files.length > 0 && (
            <span>{files.length > 2 ? before : <>{before}{name(files[0])}{files[1] && <> {t('done.and')} {name(files[1])}</>}{after}</>}</span>
          )}
          {played && <span>{played}</span>}
          <span className="done-time num">{spokenTime(msg.took_ms / 1000, t)}</span>
        </p>
      </div>
    </div>
  );
};
