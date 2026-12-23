import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import axios from 'axios';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { MarkdownRenderer } from './MarkdownRenderer';
import { ToolGroup } from './ToolGroup';
import { Looks } from './PlayPictures';
import { clockOf } from './ChatPanel';
import type { Message } from './types';
import { NameSeat } from '../robot/Robot';
import { castOf } from '../../lib/robotPhase';
import { briefOf } from '../../lib/crewLog';
import type { HelperEcho } from '../../lib/helperDrafts';
import { AddedNote } from './AddedNote';
import { parseHelperList, type Helper } from '../../hooks/home/useHelpers';
import { HelperLogo, StatusLamp, doingLine, familyOf, shownStatus } from './HelperStrip';

export const HELPER_PANE_POLL_MS = 2000;

type Http = { get: (...a: any[]) => Promise<any> };

type HelperMessage = Message & { helper_user?: boolean; helper_user_pending?: boolean };

const EyeIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M2.5 10s2.8-5 7.5-5 7.5 5 7.5 5-2.8 5-7.5 5-7.5-5-7.5-5z" /><circle cx="10" cy="10" r="2.2" /></svg>;

/** "{name}" drawn bold inside the sentence, in the sentence's own word order. */
const withName = (sentence: string, name: string) => {
  const [before, after = ''] = sentence.split('\u0000');
  return <>{before}<b>{name}</b>{after}</>;
};

/**
 * One helper's conversation, read only, as a workspace tab (INFO_DESIGN.md D2): the same
 * message and tool components as the chat, a line on top saying whose work it is and how to
 * reach it, its state and Stop. The workspace tab leaves writing to the helper's room.
 * Re-read every 2 s while the helper works, so the two conversations can be watched side by side.
 */
export const HelperPane = ({ API, helper, parentId, onStop, http = axios as unknown as Http, asking, fetchedAt, onShowApproval, workspacePath, room, outgoing, onHistory }: {
  API?: string;
  helper: Helper;
  parentId: number | null;
  onStop: (agentId: string) => void;
  http?: Http;
  asking?: ReadonlySet<number>;
  fetchedAt?: number;
  onShowApproval?: () => void;
  workspacePath?: string | null;
  /** In the middle of the window (HelperRoom): the room has its own header, and this follows the last message. */
  room?: React.ReactNode;
  outgoing?: readonly HelperEcho[];
  onHistory?: (ids: ReadonlySet<number>) => void;
}) => {
  const { t } = useLang();
  const [messages, setMessages] = useState<HelperMessage[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [cleaned, setCleaned] = useState<Helper | null>(null);
  const compacted = helper.compacted_at != null || cleaned?.agent_id === helper.agent_id;
  const lastResult = cleaned?.agent_id === helper.agent_id ? cleaned.last_result : helper.last_result;
  const chatRef = useRef(helper.chat_id);
  chatRef.current = helper.chat_id;
  const threadRef = useRef<HTMLDivElement>(null);
  const requested = useRef(0);
  const applied = useRef(0);

  const load = useCallback(async () => {
    const id = chatRef.current;
    if (!API || id == null) return;
    const request = ++requested.current;
    const current = () => chatRef.current === id && request > applied.current;
    const readCleaned = async () => {
      if (parentId == null) return false;
      try {
        const response = await http.get(`${API}/subagents/list?conversation_id=${parentId}&agent_id=${encodeURIComponent(helper.agent_id)}`);
        const [agent] = parseHelperList([response?.data?.agent]).helpers;
        if (current() && agent?.compacted_at != null) {
          applied.current = request;
          setCleaned(agent);
          setFailed(false);
          return true;
        }
      } catch { /* A failed detail read is displayed as the usual load failure. */ }
      return false;
    };
    const fail = async () => {
      if (current() && !await readCleaned() && current()) {
        applied.current = request;
        setFailed(true);
      }
    };
    if (helper.compacted_at != null) {
      await fail();
      return;
    }
    try {
      const res = await http.get(`${API}/conversations/${id}/messages`);
      if (!current()) return;
      applied.current = request;
      setMessages(Array.isArray(res?.data) ? res.data : []);
      setFailed(false);
    } catch {
      await fail();
    }
  }, [API, http, parentId, helper.agent_id, helper.compacted_at]);

  useEffect(() => {
    setMessages(null);
    setFailed(false);
    setCleaned(null);
    return () => { applied.current = requested.current; };
  }, [API, http, helper.chat_id]);
  const running = !compacted && helper.status === 'running';
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => { void load(); }, HELPER_PANE_POLL_MS);
    return () => clearInterval(id);
  }, [running, load]);
  useEffect(() => { void load(); }, [load, helper.chat_id, helper.status, helper.last_result, helper.updated_at]);
  const newestSent = outgoing?.at(-1)?.id;
  useEffect(() => { if (newestSent !== undefined) void load(); }, [newestSent, load]);
  const storedIds = useMemo(() => new Set((messages ?? []).flatMap(msg => typeof msg.id === 'number' ? [msg.id] : [])), [messages]);
  useEffect(() => { onHistory?.(storedIds); }, [onHistory, storedIds]);
  const echoes: HelperMessage[] = (outgoing ?? []).filter(row => !storedIds.has(row.id)).map(row => ({
    ...row, role: 'user', timestamp: '', smells: [], helper_user: true, helper_user_pending: true,
  }));
  const history = [...(messages ?? []), ...echoes];
  const count = history.length;
  // Follow the newest message (the pane's own scroller; the chat's scroll hook is the chat's), unless
  // somebody reads further up. Pictures arrive late, so it is the height that is followed.
  const pinned = useRef(true);
  useEffect(() => { pinned.current = true; }, [helper.chat_id]);
  useEffect(() => {
    const el = threadRef.current;
    if (!el) return;
    const follow = () => { if (pinned.current) el.scrollTop = el.scrollHeight; };
    follow();
    if (typeof ResizeObserver === 'undefined' || !el.firstElementChild) return;
    const grown = new ResizeObserver(follow);
    grown.observe(el.firstElementChild);
    return () => grown.disconnect();
  }, [count]);

  const status = shownStatus(compacted && cleaned ? cleaned : helper, asking);
  const line = running ? doingLine(helper, t, fetchedAt ? Math.max(0, (Date.now() - fetchedAt) / 1000) : 0, asking) : null;
  // The stored conversation holds the words only; what the helper saw comes with its progress. Newest first.
  const saw = compacted ? [] : [...(helper.pictures ?? [])].reverse().map(p => p.path);
  const fam = familyOf(helper);
  const who = [helper.name, helper.model_name].filter(Boolean).join(' · ');

  return (
    <div className="helper-pane" data-testid="helper-pane" data-agent={helper.agent_id}>
      {room === undefined && <div className="ro-bar">
        <EyeIc />
        <span className="grow">
          {withName(t('helper.readOnly', { name: '\u0000', n: parentId ?? '' }), stripBidi(helper.name))}
        </span>
        {compacted && helper.model_name && <span>{stripBidi(helper.model_name)}</span>}
        <StatusLamp status={status} t={t} />
        {status === 'asks' && asking?.has(helper.chat_id) && onShowApproval && (
          <button type="button" className="ev-link" onClick={onShowApproval}>{t('helper.showApproval')}</button>
        )}
        {running && (
          <button type="button" className="ro-stop" data-testid="helper-pane-stop" onClick={() => onStop(helper.agent_id)}>
            {t('helper.stop')}
          </button>
        )}
      </div>}
      <div className="helper-thread custom-scrollbar" ref={threadRef}
        onScroll={e => { const el = e.currentTarget; pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40; }}>
        <div className="thread-col">
          {compacted && <>
            <p className="helper-note" data-testid="helper-cleaned">{t('tree.cleanedSteps')}</p>
            {lastResult && <article className="msg msg-ai"><div className="msg-body"><MarkdownRenderer content={lastResult} /></div></article>}
            {failed && <p className="helper-note">{t('helper.loadError')}</p>}
          </>}
          {!compacted && messages === null && !failed && <p className="helper-note" role="status">{t('helper.loading')}</p>}
          {!compacted && failed && messages === null && <p className="helper-note">{t('helper.loadError')}</p>}
          {!compacted && messages && count === 0 && <p className="helper-note">{t('helper.empty')}</p>}
          {!compacted && history.map((msg, i) => msg.role === 'user' ? (
            <article key={msg.id ?? i} className="msg msg-user" data-role="user">
              <div className="msg-who">
                {t(msg.helper_user ? 'helper.you' : 'helper.mainAgent')}
                {clockOf(msg.timestamp) && <time>{clockOf(msg.timestamp)}</time>}
                {msg.helper_user_pending && <span>{t('helper.messageWaiting')}</span>}
              </div>
              <div className="msg-body"><div className="msg-user-text">{msg.helper_user
                ? <p className="helper-user-text">{stripBidi(msg.content)}</p>
                : <><MarkdownRenderer content={briefOf(msg.content).brief} /><AddedNote text={briefOf(msg.content).added} /></>}
              </div></div>
            </article>
          ) : msg.role === 'assistant' ? (
            <article key={msg.id ?? i} className="msg msg-ai" data-role="assistant" data-m={fam}>
              <div className="msg-who">
                <NameSeat cast={castOf(helper.provider_type, helper.model_name)} />
                <span className="who-name">{stripBidi(who)}</span>
                {clockOf(msg.timestamp) && <time>{clockOf(msg.timestamp)}</time>}
              </div>
              <div className="msg-stack">
                <ToolGroup tools={msg.tool_calls} workspacePath={workspacePath} live={running && !helper.stale && i === history.length - 1} />
                <ToolGroup tools={msg.tools} workspacePath={workspacePath} live={running && !helper.stale && i === history.length - 1} />
                {msg.content && <div className="msg-body"><MarkdownRenderer content={msg.content} /></div>}
              </div>
            </article>
          ) : null)}
          {saw.length > 0 && <Looks key={helper.agent_id} paths={saw} line={t('helper.saw')} workspacePath={workspacePath} />}
          {room}
          {room === undefined && line && (
            <div className="working is-on" aria-live="polite">
              <span className="dots" aria-hidden="true"><i /><i /><i /></span>
              <span className="step"><span className="step-text">{line.text}</span></span>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

/** The tab's label: the helper's mark and name (mockup: "✦ LEVEL-DESIGNER"). */
export const HelperTabLabel = ({ helper }: { helper: Helper }) => (
  <span className="ws-tab-helper"><HelperLogo helper={helper} size={12} />{stripBidi(helper.name)}</span>
);
