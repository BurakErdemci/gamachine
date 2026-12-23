import React, { useCallback, useMemo, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import type { Message } from './types';
import type { Helper } from '../../hooks/home/useHelpers';
import { foldMarkdown } from '../../lib/foldMarkdown';
import { MarkdownRenderer } from './MarkdownRenderer';
import { PictureRow } from './PlayPictures';
import { StillRobot } from '../robot/Robot';
import { castOf } from '../../lib/robotPhase';
import { StatusLamp, clock, familyOf, type HelperShown } from './HelperStrip';

/** Backend `subagents.RESULT_MARKER` / `FUSE_MARKER`: how a stored system message says what it is. */
export const HELPER_RESULT_MARKER = '[SUB-AGENT RESULT]';
export const HELPER_FUSE_MARKER = '[SUB-AGENT FUSE]';

export const isHelperResult = (msg: Pick<Message, 'role' | 'content'>) =>
  msg.role === 'system' && typeof msg.content === 'string' && msg.content.startsWith(HELPER_RESULT_MARKER);
export const isHelperFuse = (msg: Pick<Message, 'role' | 'content'>) =>
  msg.role === 'system' && typeof msg.content === 'string' && msg.content.startsWith(HELPER_FUSE_MARKER);

export interface HelperResult { agentId: string; name: string; model: string; status: HelperShown; body: string }

const RESULT_HEAD = /^\[SUB-AGENT RESULT\] #(\S+) "(.*)" \((.*)\): (\w+)[^\n]*\n?/;
const STATUSES = ['running', 'idle', 'done', 'error', 'stopped', 'interrupted'];

/**
 * Backend `subagents.format_result`:
 *   [SUB-AGENT RESULT] #id "name" (model): status
 *   <one line telling the model this is not the user>
 *
 *   <body>
 * The second line is for the model only and never shown.
 */
export function parseHelperResult(content: string): HelperResult | null {
  const m = RESULT_HEAD.exec(content);
  if (!m) return null;
  const rest = content.slice(m[0].length);
  const gap = rest.indexOf('\n\n');
  const body = (gap >= 0 ? rest.slice(gap + 2) : rest).trim();
  return {
    agentId: m[1],
    name: m[2],
    model: m[3],
    status: (STATUSES.includes(m[4]) ? m[4] : 'done') as HelperShown,
    body,
  };
}

const NAMED_PICTURE = /(?:(?<![A-Za-z0-9])[A-Za-z]:[\\/]|(?<![^\s"'`(])\/(?!\/))[^\n:"'`<>|*?()[\]]+?\.(?:png|jpe?g)(?!\w|\.\w)/gi;
const PICTURES_MOST = 3;

/** Whole paths of pictures a report names: what the helper itself chose to show. */
export const namedPictures = (body: string): string[] =>
  [...new Set(body.match(NAMED_PICTURE) ?? [])].slice(0, PICTURES_MOST);

const PREVIEW_LINES = 4;
const PREVIEW_CHARS = 420;

/**
 * A helper's result as it lands in the parent chat (INFO_DESIGN.md D4): a sibling of the mail
 * note, edged in the helper's model colour rather than amber, its first lines with "Show more",
 * and the "Started on its own" line under it when the parent went on because of it.
 */
export const HelperResultCard = ({ content, helper, no, latest, startedTurn, workspacePath, onOpen, onOpenFile }: {
  content: string;
  /** The live row from /subagents/list, when the strip has it: provider and time come from there. */
  helper?: Helper | null;
  /** The number on its forehead (lib/robotPhase.ts `numbersOf`). */
  no?: number;
  /** The helper's newest result: what it saw last belongs to this one and not to an older. */
  latest?: boolean;
  workspacePath?: string | null;
  /** The parent's next turn began because of this result. */
  startedTurn?: boolean;
  onOpen?: (agentId: string) => void;
  onOpenFile?: (path: string) => void;
}) => {
  const { t } = useLang();
  const [more, setMore] = useState(false);
  const parsed = parseHelperResult(content);
  const named = useMemo(() => namedPictures(parsed?.body ?? ''), [content]); // eslint-disable-line react-hooks/exhaustive-deps
  // None of the pictures it names can be opened in this folder: what it saw stands in.
  const [lost, setLost] = useState<string | null>();
  const looked = useCallback((ready: boolean, drawn: number) => { if (ready && !drawn && workspacePath) setLost(workspacePath); }, [workspacePath]);
  // Kept from when they were known: the list forgets them once the helper starts another turn.
  const saw = useRef<string[]>([]);
  // A later turn that was stopped has no card of its own: its pictures are not this one's.
  const mine = latest && parsed && helper?.status === parsed.status && (!helper.last_result || parsed.body.startsWith(helper.last_result.trim().slice(0, 200)));
  if (mine && helper.pictures?.length) saw.current = helper.pictures.slice(-PICTURES_MOST).map(p => p.path);
  if (!parsed) return null;
  const pictures = named.length && lost !== workspacePath ? named : saw.current;
  const body = stripBidi(parsed.body);
  const { text: preview, folded: long } = foldMarkdown(body, { lines: PREVIEW_LINES, chars: PREVIEW_CHARS });
  const ident = { model_name: helper?.model_name ?? parsed.model, provider_type: helper?.provider_type ?? null };
  const elapsed = helper?.progress?.elapsed_s;
  return <>
    <div className="msg-note is-agent" data-m={familyOf(ident)} data-testid="helper-result">
      <div className="msg-note-head">
        <StillRobot cast={castOf(ident.provider_type, ident.model_name)} no={no} mood={parsed.status === 'error' ? 'hurt' : parsed.status === 'done' ? 'glad' : 'shut'} className="note-bot" name={`h${parsed.agentId}`} />
        <span className="nm">{stripBidi(parsed.name)}</span>
        <span className="md">{stripBidi(helper?.model_name || parsed.model)}</span>
        <StatusLamp status={parsed.status} t={t} />
        {elapsed != null && <span className="md num">{clock(elapsed)}</span>}
      </div>
      <div className="msg-note-body msg-body"><MarkdownRenderer content={long && !more ? preview : body} workspacePath={workspacePath} onOpenFile={onOpenFile} /></div>
      {pictures.length > 0 && <PictureRow paths={pictures} workspacePath={workspacePath} onReady={looked} />}
      {(long || onOpen) && (
        <div className="agent-acts">
          {long && <button type="button" className="ev-link" onClick={() => setMore(v => !v)}>{more ? t('helper.showLess') : t('helper.showMore')}</button>}
          {onOpen && <button type="button" className="ev-link" onClick={() => onOpen(parsed.agentId)}>{t('helper.openConv')}</button>}
        </div>
      )}
    </div>
    {startedTurn && (
      <div className="msg-event is-wake" data-role="system" data-testid="helper-wake">
        <RefreshCw size={13} className="shrink-0" aria-hidden="true" />
        <span className="msg-event-k">{t('helper.wakeK')}</span>
        <span className="msg-event-v">· {t('helper.wakeResult', { name: stripBidi(parsed.name) })}</span>
      </div>
    )}
  </>;
};
