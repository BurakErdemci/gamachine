import React, { useEffect, useId, useMemo, useState } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { castOf, helperDoing } from '../../lib/robotPhase';
import type { Helper, SayHelper } from '../../hooks/home/useHelpers';
import { useHelperDraft } from '../../lib/helperDrafts';
import type { ToolCallEntry } from './types';
import { usePaced } from '../robot/usePaced';
import { HelperPane } from './HelperPane';
import { StatusLamp, clock, shownStatus } from './HelperStrip';
import { NowLine } from './NowLine';
import { ToolGroup } from './ToolGroup';

/** What a helper is at while its turn runs. The stored conversation has nothing of it before the turn ends. */
const LiveTail: React.FC<{ helper: Helper; asking?: ReadonlySet<number>; fetchedAt?: number; workspacePath?: string | null }> = ({ helper, asking, fetchedAt, workspacePath }) => {
  const { t } = useLang();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id); }, []);
  const p = helper.progress;
  const truth = helperDoing(helper, asking);
  const doing = usePaced(truth, `${truth.phase} ${truth.key} ${truth.values?.ad ?? truth.values?.n ?? ''}`);
  const done = p?.steps_done ?? 0;
  // The record keeps the newest five; their place in the turn names them, so a row stays the same row.
  const steps = useMemo<ToolCallEntry[]>(() => {
    const last = p?.last_steps ?? [];
    return last.map((s, i) => ({ id: `h${helper.agent_id}-${done - last.length + i}`, tool: s.tool, summary: s.target ?? '', success: s.ok !== false }));
  }, [done, p?.last_steps?.length, helper.agent_id]); // eslint-disable-line react-hooks/exhaustive-deps
  // A cut piece of an unfinished answer: its marks would show bare, so they go instead of being rendered.
  const said = stripBidi(p?.last_said ?? '').replace(/\*\*|`/g, '').replace(/^\s*(?:[-*]|#{1,6})\s+/, '').trim();
  return <>
    {(said || steps.length > 0) && (
      <article className="msg msg-ai hroom-live" data-role="assistant">
        <div className="msg-stack">
          {done > steps.length && <p className="hroom-newest">{t('tree.newest', { n: steps.length })}</p>}
          <ToolGroup tools={steps} workspacePath={workspacePath} />
          {said && <div className="msg-body"><p>{said}</p></div>}
        </div>
      </article>
    )}
    <NowLine
      text={t(doing.key, doing.values)} waiting={doing.phase === 'ask'}
      robot={{ cast: castOf(helper.provider_type, helper.model_name), phase: doing.phase }}
      tokens={done > 0 ? t('helper.doing.steps', { n: done }) : null}
      elapsed={p?.elapsed_s != null ? clock(p.elapsed_s + (fetchedAt ? Math.max(0, (now - fetchedAt) / 1000) : 0)) : null}
    />
  </>;
};

export function HelperWrite({ helper, parentId, onSay }: { helper: Helper; parentId: number | null; onSay?: SayHelper }) {
  const { t } = useLang();
  const draft = useHelperDraft(parentId, helper.chat_id);
  const hintId = useId();
  if (helper.compacted_at != null) return <p className="helper-write-note">{t('helper.writeCleaned')}</p>;
  const label = t('crewView.write', { ad: stripBidi(helper.name) });
  const send = () => { if (onSay) void draft.send(onSay, helper.agent_id); };
  const hint = helper.stale ? 'helper.st.stale' : helper.status === 'running' ? 'helper.writeRunning' : 'helper.writeResume';
  return (
    <div className="helper-write">
      <form className="cs-write" onSubmit={e => { e.preventDefault(); send(); }}>
        <textarea rows={1} value={draft.text} placeholder={label} aria-label={label} aria-describedby={hintId}
          onChange={e => draft.setText(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send();
            }
          }} />
        <button type="submit" disabled={!onSay || draft.sending || !draft.text.trim()} aria-label={t('crewView.send')} title={t('crewView.send')}>
          <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 10h12M10.5 4.5L16 10l-5.500 5.500" /></svg>
        </button>
      </form>
      <p className="helper-write-note" id={hintId} role={draft.error !== null ? 'alert' : 'status'}>
        {draft.error !== null ? stripBidi(draft.error) || t('helper.writeError') : t(hint)}
      </p>
    </div>
  );
}

/**
 * One helper's conversation in the middle of the window, opened from its branch in the chat list. It is the
 * helper panel's own conversation with a header that leads back to the main chat, its approval card in place,
 * and, where the composer stands, who really listens to whom.
 */
export const HelperRoom: React.FC<{
  API?: string;
  helper: Helper;
  parentId: number | null;
  parentTitle: string;
  /** Something of the main chat itself waits for the user behind this one. */
  parentWaits: boolean;
  asking?: ReadonlySet<number>;
  fetchedAt?: number;
  workspacePath?: string | null;
  /** This helper's card, once it is the one in hand. */
  approval?: React.ReactNode;
  onAskApproval: () => void;
  onBack: () => void;
  /** Back to the crew's own screen, when it was opened from there. */
  onCrew?: () => void;
  onWrite: () => void;
  onSay?: SayHelper;
  onStop: (agentId: string) => void;
}> = ({ API, helper, parentId, parentTitle, parentWaits, asking, fetchedAt, workspacePath, approval, onAskApproval, onBack, onCrew, onWrite, onSay, onStop }) => {
  const { t } = useLang();
  const name = stripBidi(helper.name);
  const title = stripBidi(parentTitle);
  const compacted = helper.compacted_at != null;
  const status = shownStatus(helper, asking);
  const running = !compacted && helper.status === 'running';
  const { outgoing, confirm } = useHelperDraft(parentId, helper.chat_id);
  // Another card may be in hand: this helper's comes forward when its conversation is opened.
  const needsCard = !compacted && !approval && !!asking?.has(helper.chat_id);
  useEffect(() => { if (needsCard) onAskApproval(); }, [needsCard, helper.chat_id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing || e.repeat) return;
      // The message box keeps its words, so Escape leaves from there too, as it does in the crew view.
      if (e.target instanceof Element && !e.target.closest('.helper-write') &&
          e.target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
      // The room stays mounted behind Home's full-page panels.
      if (document.querySelector('.app[data-screen]')) return;
      const overlays = document.querySelectorAll(
        'dialog[open], [aria-modal="true"], [role="dialog"], [role="alertdialog"], [role="menu"], .chat-img-lightbox, .scene-pop, .unity.why-open',
      );
      if ([...overlays].some(el => !el.closest('[hidden], [aria-hidden="true"]'))) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      (onCrew ?? onBack)();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onCrew, onBack]);
  return (
    <section className="hroom" aria-label={name} data-testid="helper-room">
      <header className="hroom-head">
        <div className="hroom-path">
          <button type="button" className="hroom-back" onClick={onBack} aria-label={t('tree.back', { title })} title={t('tree.back', { title })} data-testid="helper-room-back">
            <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M12 5l-5 5 5 5" /></svg>
            <span>{title}</span>
            {parentWaits && <span className="badge" aria-hidden="true"><span className="badge-n">1</span><span className="badge-bang">!</span></span>}
          </button>
          <span className="hroom-cut" aria-hidden="true" />
          <h2 className="hroom-name"><span>{name}</span></h2>
        </div>
        <div className="hroom-meta">
          <StatusLamp status={status} t={t} />
          {helper.model_name && <span className="hroom-model">{stripBidi(helper.model_name)}</span>}
          {(running || onCrew) && <div className="tb-actions">{onCrew && <button type="button" className="tb-act" data-testid="helper-room-crew" onClick={onCrew}>
            <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="7" cy="7.5" r="2.4" /><circle cx="13.5" cy="7.5" r="2" /><path d="M2.8 15.5c.6-2.6 2.2-4 4.2-4s3.6 1.4 4.2 4M12 11.6c2.2-.3 4 1 4.6 3.9" /></svg>{t('crewView.toCrew')}
          </button>}{running && <button type="button" className="tb-act" data-testid="helper-room-stop" onClick={() => onStop(helper.agent_id)}>
            <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><rect x="5.5" y="5.5" width="9" height="9" rx="1.2" /></svg>{t('helper.stop')}
          </button>}</div>}
        </div>
      </header>
      <HelperPane API={API} helper={helper} parentId={parentId} asking={asking} fetchedAt={fetchedAt} workspacePath={workspacePath} onStop={onStop}
        outgoing={outgoing} onHistory={confirm}
        room={running && !helper.stale ? <LiveTail key={helper.agent_id} helper={helper} asking={asking} fetchedAt={fetchedAt} workspacePath={workspacePath} /> : null} />
      <footer className="hroom-foot">
        {!compacted && approval && <div className="hroom-card">{approval}</div>}
        <div className="hroom-told">
          <HelperWrite helper={helper} parentId={parentId} onSay={onSay} />
          <button type="button" className="btn btn-ghost btn-sm" onClick={onWrite} data-testid="helper-room-write">{t('tree.write')}</button>
        </div>
      </footer>
    </section>
  );
};
