import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import axios from 'axios';
import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { calm } from '../../lib/motion';
import { followCrew } from '../../lib/crewLog';
import { useHelperDraft } from '../../lib/helperDrafts';
import { HelperWrite } from '../home/HelperRoom';
import { HelperContextGauge } from '../home/HelperStrip';
import { castOf, helperDoing, helperWaitText, numbersOf, type Cast, type Doing, type RobotPhase } from '../../lib/robotPhase';
import { runningIds, type Helper, type SayHelper } from '../../hooks/home/useHelpers';
import type { ToolCallEntry } from '../home/types';
import { CLI_GROUPS } from '../home/providerGroups';
import { messageAgent, type MessageModelCatalog } from '../home/messageAgent';
import { CLI_NAME } from '../home/HelperWatch';
import { StepText } from '../home/NowLine';
import { Robot } from '../robot/Robot';
import { COLOURS } from '../robot/robotArt';
import { stage, type Rig } from '../robot/stage';
import { LAND, NOD, SEND } from '../robot/poses';
import { useDoing } from '../robot/useDoing';
import { usePaced } from '../robot/usePaced';
import { Clock, HelperWork, Job, Now, Sight, Steps, useStored } from './CrewSheet';
import { PosterName } from './PosterName';
import { LEAD, bodyAround, faceOf, homeOf } from './places';

/** The chat's own agent, as the chat knows it at this moment. */
export interface CrewLead {
  cast: Cast;
  name: string;
  model: string | null;
  phase: RobotPhase;
  text: string;
  /** The user's last words to it. */
  asked: string | null;
  steps: ToolCallEntry[];
  pictures: string[];
  /** Its turn runs since then (ms); null: it does not. */
  since: number | null;
}

export interface CrewScreenProps {
  API?: string;
  chat: number | null;
  lead: CrewLead;
  helpers: Helper[];
  asking?: ReadonlySet<number>;
  fetchedAt?: number;
  modelCatalog?: MessageModelCatalog;
  workspacePath?: string | null;
  /** Who was pressed (`LEAD` or a helper's id), and the thing that was pressed: the focus goes back to it. */
  first: string;
  opener: HTMLElement | null;
  /** The card that waits for the user, and whose it is: a helper's chat, or `LEAD`. */
  card?: { of: number | typeof LEAD; node: React.ReactNode } | null;
  /** The main agent waits for an answer on a card that stands in one of its messages. */
  cardInChat?: boolean;
  onBringCard?: (chatId: number) => void;
  onStop: (agentId: string) => void | boolean | Promise<void | boolean>;
  onStopAll: () => void | boolean | Promise<void | boolean>;
  onClear: () => void;
  onSend: (text: string) => unknown;
  onSay?: SayHelper;
  stale?: boolean;
  onOpenFile?: (path: string) => void;
  /** Shows a helper's whole conversation in the middle of the window, in place of the chat and of this screen. */
  onTalk: (agentId: string) => void;
  /** Opened from such a conversation: there is no chat behind it that it could grow out of. */
  fromTalk?: boolean;
  onClose: () => void;
  http?: { get: (...a: any[]) => Promise<any> };
}

const over = (h: Helper) => h.status !== 'running' && h.status !== 'idle';
/** Who works stands in front of who has finished; otherwise everybody keeps the place they came to. */
export const inOrder = (helpers: Helper[]): Helper[] => helpers.filter(h => !h.dismissed && !h.older)
  .sort((a, b) => (Number(over(a)) - Number(over(b))) || (Number(a.agent_id) - Number(b.agent_id)) || 0);

const helperAgent = (h: Helper, catalog?: MessageModelCatalog) => {
  const group = CLI_GROUPS.find(g => g.matches((h.model_name ?? '').toLowerCase()));
  return messageAgent(group?.availKey ?? h.provider_type, h.model_name, catalog);
};

/** Where a body belongs, read from the layout: hovering, stepping forward or being on its way does not change it. */
function placeOf(rig: Rig, root: HTMLElement) {
  let x = 0;
  let y = 0;
  for (let el: HTMLElement | null = rig.el; el && el !== root; el = el.offsetParent as HTMLElement | null) { x += el.offsetLeft; y += el.offsetTop; }
  return { place: `${x} ${y} ${rig.el.offsetWidth}`, wide: rig.el.offsetWidth, seen: rig.seenAt() };
}

const COME_MS = 560;
const GO_MS = 420;

/** One body, in the row or in front. The screen moves it; here it only stands and works. */
const Body: React.FC<{ id: string; cast: Cast; phase: RobotPhase; no?: number }> = ({ id, cast, phase, no }) => (
  <span className="cs-body" data-body={id}><Robot cast={cast} phase={phase} no={no} full /></span>
);

const Place: React.FC<{
  id: string; name: string; who: string; cast: Cast; no?: number; doing: Doing | { phase: RobotPhase; text: string }; words: string;
  chosen: boolean; done?: boolean; context?: Helper['context']; wait?: string | null; onPick: (id: string) => void;
}> = ({ id, name, who, cast, no, doing, words, chosen, done, context, wait, onPick }) => {
  const { t } = useLang();
  const asks = doing.phase === 'ask';
  return (
    <li className="cs-place" data-id={id} data-chosen={chosen || undefined} data-asks={asks || undefined} data-done={done || undefined} data-phase={doing.phase}>
      <button type="button" aria-current={chosen || undefined} onClick={() => onPick(id)} style={{ '--c': COLOURS[cast][0] } as React.CSSProperties}>
        <span className="cs-stand">
          {asks && !chosen && <span className="cs-flag" aria-hidden="true">{t('crewView.needsYou')}</span>}
          {!chosen && <Body id={id} cast={cast} phase={doing.phase} no={no} />}
        </span>
        <span className="cs-label"><b>{name}</b><span className="sr-only"> · {who}: </span><small data-wait={!!wait || undefined} title={wait || undefined}><StepText text={words} /></small></span>
        <HelperContextGauge context={context} />
      </button>
    </li>
  );
};

function helperWords(h: Helper, doing: Doing, t: (key: TKey, values?: Doing['values']) => string): string {
  return (doing.phase === 'wait' && helperWaitText(h.progress?.wait, t)) || t(doing.key, doing.values);
}

const HelperPlace: React.FC<{ helper: Helper; who: string; no?: number; asking?: ReadonlySet<number>; chosen: boolean; onPick: (id: string) => void; onDoing: (id: string, doing: Doing) => void }> = ({ helper, who, no, asking, chosen, onPick, onDoing }) => {
  const { t } = useLang();
  const paced = useDoing(helper, asking);
  const doing = helper.stale || helper.progress?.wait ? helperDoing(helper, asking) : paced;
  useLayoutEffect(() => { onDoing(helper.agent_id, paced); }, [paced]); // eslint-disable-line react-hooks/exhaustive-deps
  const wait = doing.phase === 'wait' ? helperWaitText(helper.progress?.wait, t) : null;
  return <Place id={helper.agent_id} name={stripBidi(helper.name)} who={who} cast={castOf(helper.provider_type, helper.model_name)} no={no} doing={doing} words={t(doing.key, doing.values)} wait={wait} context={helper.context} chosen={chosen} done={over(helper)} onPick={onPick} />;
};

const StopIc = () => <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><rect className="fill" x="5" y="5" width="10" height="10" rx="1" /></svg>;
const SendIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 10h12M10.5 4.5L16 10l-5.500 5.500" /></svg>;

/** The main chat composer still owns how these messages are sent. */
const Write: React.FC<{ chat: number | null; busy: boolean; onSend: (text: string) => unknown; onSent: (from: HTMLElement) => void }> = ({ chat, busy, onSend, onSent }) => {
  const { t } = useLang();
  const { text, setText, restoreText } = useHelperDraft(chat, 'lead');
  const [note, setNote] = useState<string | null>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { if (!note) return; const id = setTimeout(() => setNote(null), 6000); return () => clearTimeout(id); }, [note]);
  const send = () => {
    const words = text.trim();
    if (!words) return;
    setText('');
    setNote(t(busy ? 'crewView.queued' : 'crewView.sent'));
    onSent(field.current!);
    void Promise.resolve(onSend(words))
      .then(ok => { if (ok === false) { setNote(null); restoreText(words); } })
      .catch(() => { setNote(null); restoreText(words); });
  };
  const label = t('crewView.writeLead');
  return (
    <form className="cs-write" onSubmit={e => { e.preventDefault(); send(); }}>
      <textarea ref={field} rows={1} value={text} placeholder={label} aria-label={label} onChange={e => { setText(e.target.value); setNote(null); }}
        onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
      <button type="submit" disabled={!text.trim()} aria-label={t('crewView.send')} title={t('crewView.send')}><SendIc /></button>
      <span className="cs-note" role="status">{note}</span>
    </form>
  );
};

/** The coloured slope behind whoever is in front. Another one slides over it; the old one goes when it is covered. */
const Slope: React.FC<{ of: string; cast: Cast }> = ({ of, cast }) => {
  const [all, setAll] = useState([{ of, cast }]);
  const top = all[all.length - 1];
  if (top.of !== of || top.cast !== cast) setAll([...all.slice(-1), { of, cast }]);
  useEffect(() => {
    if (all.length < 2) return;
    const id = setTimeout(() => setAll(was => was.slice(-1)), 480);
    return () => clearTimeout(id);
  }, [all]);
  return <div className="cs-slope" aria-hidden="true">{all.map((s, i) => <i key={s.of} data-over={i > 0 || undefined} style={{ '--c': COLOURS[s.cast][0], '--c2': COLOURS[s.cast][1] } as React.CSSProperties}><b /></i>)}</div>;
};

/**
 * The whole crew, full screen: the one that was pressed stands large in front with its work beside it, the
 * others stand in a row and go on. It opens out of the small robot in the chat and closes back into it.
 * Nothing here has a life of its own: who is there, every pose and every word come from the same records the
 * chat's robots are drawn from. Desktop only.
 */
export const CrewScreen: React.FC<CrewScreenProps> = props => {
  const { API, chat, lead, helpers, asking, fetchedAt, modelCatalog, workspacePath, opener, card, cardInChat, fromTalk, onClose, http = axios } = props;
  const { t, lang } = useLang();
  const host = useMemo(() => document.querySelector<HTMLElement>('.app') ?? document.body, []);
  const root = useRef<HTMLDivElement>(null);
  const big = useRef<HTMLDivElement>(null);
  const [picked, setPicked] = useState(props.first);
  const [stopping, setStopping] = useState<ReadonlySet<string>>(new Set());
  const [batchStopping, setBatchStopping] = useState<ReadonlyMap<string, { key: string }>>(new Map());
  const [doings, setDoings] = useState<ReadonlyMap<string, Doing>>(new Map());
  /** Somebody else was called to the front since the screen opened. */
  const [moved, setMoved] = useState(false);
  const stopBatch = useRef<{ key: string } | null>(null);
  const life = useRef<'coming' | 'here' | 'leaving'>('coming');

  const logs = followCrew(helpers);
  const crew = inOrder(helpers);
  const numbers = numbersOf(crew);
  const helper = crew.find(h => h.agent_id === picked) ?? null;
  const front = helper ? helper.agent_id : LEAD;
  const leadNow = usePaced({ phase: lead.phase, text: lead.text }, `${lead.phase}\n${lead.text}`);
  const onDoing = useCallback((id: string, doing: Doing) => setDoings(was => (was.get(id) === doing ? was : new Map(was).set(id, doing))), []);
  const doing: Doing | undefined = helper
    ? (helper.stale || helper.progress?.wait ? undefined : doings.get(helper.agent_id)) ?? helperDoing(helper, asking)
    : undefined;
  const phase = helper ? doing?.phase ?? 'idle' : leadNow.phase;
  const cast = helper ? castOf(helper.provider_type, helper.model_name) : lead.cast;
  const agent = helper ? helperAgent(helper, modelCatalog) : null;
  const name = helper ? stripBidi(helper.name) : lead.name;
  const { outgoing, confirm } = useHelperDraft(chat, helper?.chat_id ?? 'lead');
  const echo = outgoing.at(-1);
  const stored = useStored(API, helper, http, echo?.id);
  useEffect(() => { if (echo && stored.ids.has(echo.id)) confirm(stored.ids); }, [echo, stored.ids, confirm]);
  const waiting = (echo && !stored.ids.has(echo.id)) || stored.pending;
  const brief = echo && !stored.ids.has(echo.id) ? echo.content : stored.brief;
  const jobFrom = t(!helper || echo || stored.fromUser ? 'crewView.youAsked' : 'crewView.leadAsked');
  const running = crew.filter(h => h.status === 'running').length;
  const stopKey = runningIds(crew);
  useEffect(() => {
    if (stopBatch.current && stopBatch.current.key !== stopKey) stopBatch.current = null;
  }, [stopKey]);
  const stopOne = async (agentId: string) => {
    setStopping(was => new Set(was).add(agentId));
    try {
      if (await props.onStop(agentId) !== false) return;
    } catch { /* An unsuccessful request can be retried. */ }
    setStopping(was => {
      const next = new Set(was);
      next.delete(agentId);
      return next;
    });
  };
  const stopAll = async () => {
    if (stopBatch.current?.key === stopKey) return;
    const request = { key: stopKey };
    stopBatch.current = request;
    const ids = crew.filter(h => h.status === 'running').map(h => h.agent_id);
    setBatchStopping(new Map(ids.map(id => [id, request])));
    try {
      if (await props.onStopAll() !== false) return;
    } catch { /* An unsuccessful batch can be retried. */ }
    if (stopBatch.current === request) stopBatch.current = null;
    setBatchStopping(was => new Map([...was].filter(([, batch]) => batch !== request)));
  };
  const asks = phase === 'ask';

  // ---- the bodies: one each, always somewhere ----

  const rigs = () => new Map([...(root.current?.querySelectorAll<HTMLElement>('[data-body]') ?? [])].flatMap(el => {
    const rig = stage.rigOf(el.querySelector('.rb'));
    return rig ? [[el.dataset.body!, rig] as [string, Rig]] : [];
  }));
  /** Whose place is where in the layout, apart from every move over it, and where each was seen after the last drawing. */
  const stood = useRef(new Map<string, { place: string; wide: number; seen: DOMRect }>());
  /** Where one was on its way when it was sent somewhere else. */
  const air = useRef(new Map<string, DOMRect>());
  useLayoutEffect(() => {
    const now = rigs();
    for (const id of [...stood.current.keys()]) if (!now.has(id)) stood.current.delete(id);
    now.forEach((rig, id) => {
      const was = stood.current.get(id);
      const at = placeOf(rig, root.current!);
      stood.current.set(id, at);
      if (life.current === 'leaving' || (life.current === 'coming' && !was)) return;
      if (!was) {
        // Somebody new: it sets off from the one that called it.
        const from = now.get(LEAD);
        if (!from) return;
        from.play(SEND);
        void rig.leap({ from: from.seenAt(), ms: 520, arc: 46 });
      } else if (was.place !== at.place) {
        const far = Math.abs(was.wide - at.wide) > 20;
        void rig.leap({ from: air.current.get(id) ?? was.seen, ms: far ? 480 : 320, arc: far ? 34 : 0 });
      }
    });
    air.current.clear();
  });
  useEffect(() => {
    const still = () => { rigs().forEach((rig, id) => stood.current.set(id, placeOf(rig, root.current!))); };
    window.addEventListener('resize', still);
    return () => window.removeEventListener('resize', still);
  }, []);

  const pick = useCallback((id: string) => {
    if (life.current === 'leaving') return;
    const now = rigs();
    for (const one of [id, front]) { const rig = now.get(one); if (rig?.flying) air.current.set(one, rig.seenAt()); }
    setPicked(id);
    setMoved(true);
  }, [front]);

  /** Something passes from hand to hand: a sheet of paper in the colour of whose it is. */
  const hand = (from: DOMRect | undefined, to: string, colour: string) => {
    const target = rigs().get(to);
    if (!from || !target || calm() || !root.current) return;
    const r = target.seenAt();
    const paper = document.createElement('i');
    paper.className = 'cs-hand';
    paper.style.setProperty('--c', colour);
    root.current.append(paper);
    const a = { x: from.left + from.width / 2, y: from.top + from.height * 0.6 };
    const b = { x: r.left + r.width / 2, y: r.top + r.height * 0.66 };
    const lift = Math.min(a.y, b.y) - 60;
    const move = paper.animate([
      { transform: `translate(${a.x}px,${a.y}px) rotate(-8deg) scale(.5)`, opacity: 0, easing: 'cubic-bezier(.2,.6,.4,1)' },
      { opacity: 1, offset: 0.15 },
      { transform: `translate(${(a.x + b.x) / 2}px,${lift}px) rotate(6deg) scale(1)`, offset: 0.5, easing: 'cubic-bezier(.5,0,.7,1)' },
      { opacity: 1, offset: 0.92 },
      { transform: `translate(${b.x}px,${b.y}px) rotate(0) scale(.6)`, opacity: 0 },
    ], { duration: 640 });
    move.finished.then(() => { paper.remove(); target.play(NOD); }, () => paper.remove());
  };
  // Who has just finished hands over what it found to the one that asked for it.
  const ended = useRef<ReadonlySet<string> | null>(null);
  const endedNow = crew.filter(h => h.status === 'done').map(h => h.agent_id).join();
  useEffect(() => {
    const now = new Set(endedNow.split(',').filter(Boolean));
    const fresh = ended.current ? [...now].filter(id => !ended.current!.has(id)) : [];
    ended.current = now;
    const timers = fresh.map((id, i) => window.setTimeout(() => {
      const h = helpers.find(x => x.agent_id === id);
      if (h && life.current === 'here') hand(rigs().get(id)?.seenAt(), LEAD, COLOURS[castOf(h.provider_type, h.model_name)][0]);
    }, 1100 + i * 260));
    return () => timers.forEach(clearTimeout);
  }, [endedNow]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- coming and going ----

  /** Everybody's place in the chat, emptied while its robot is here. */
  const homes = () => {
    const found = new Map<string, HTMLElement>();
    for (const id of [LEAD, ...crew.map(h => h.agent_id)]) { const home = homeOf(id); if (home) found.set(id, home); }
    return found;
  };
  const away = useRef<HTMLElement[]>([]);
  const empty = (found: Map<string, HTMLElement>) => { away.current.forEach(el => el.removeAttribute('data-away')); away.current = [...found.values()]; away.current.forEach(el => el.setAttribute('data-away', '')); };
  const slit = (face: DOMRect | null) => {
    const el = root.current!;
    el.style.setProperty('--slit-x', `${face ? face.left + face.width / 2 : window.innerWidth / 2}px`);
    el.style.setProperty('--slit-y', `${face ? face.top + face.height / 2 : window.innerHeight / 2}px`);
  };
  const timer = useRef(0);
  const last = useRef(onClose);
  last.current = onClose;
  const finish = useCallback((then?: () => void) => {
    clearTimeout(timer.current);
    away.current.forEach(el => el.removeAttribute('data-away'));
    const landed = [...away.current];
    away.current = [];
    last.current();
    then?.();
    if (!calm()) landed.forEach(el => stage.rigOf(el)?.play(LAND));
  }, []);

  useLayoutEffect(() => {
    const el = root.current!;
    const beside = [...host.children].filter((c): c is HTMLElement => c instanceof HTMLElement && c !== el && !c.matches('.gm-toasts') && !c.inert);
    beside.forEach(c => { c.inert = true; });
    stage.scene(el, big.current);
    el.focus({ preventScroll: true });
    const found = homes();
    const faces = new Map([...found].map(([id, home]) => [id, fromTalk ? null : faceOf(home)]));
    if (fromTalk) el.dataset.dark = '';
    empty(found);
    slit(faces.get(front) ?? opener?.getBoundingClientRect() ?? null);
    if (!calm()) {
      void el.offsetWidth; // the closed state is a real one: everything opens from it
      let turn = 0;
      rigs().forEach((rig, id) => {
        const face = faces.get(id);
        const late = id === front ? 0 : 70 + turn++ * 40;
        if (face) { void rig.leap({ from: bodyAround(face), ms: COME_MS, late, arc: id === front ? 50 : 24 }); rig.unfold(true, COME_MS, late); return; }
        rig.el.animate([{ transform: 'translateY(26%)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 340, delay: 260 + late, easing: 'cubic-bezier(.2,.8,.3,1)', fill: 'backwards' });
      });
    }
    el.dataset.open = '';
    timer.current = window.setTimeout(() => { life.current = 'here'; el.dataset.here = ''; delete el.dataset.dark; host.dataset.crew = 'here'; }, calm() ? 0 : COME_MS + 160);
    return () => {
      clearTimeout(timer.current);
      beside.forEach(c => { c.inert = false; });
      delete host.dataset.crew;
      away.current.forEach(a => a.removeAttribute('data-away'));
      stage.scene(null);
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const leave = useCallback((then?: () => void, toTalk = false) => {
    if (life.current === 'leaving') return;
    life.current = 'leaving';
    const back = () => {
      then?.();
      // Looked up once what comes next is drawn.
      requestAnimationFrame(() => {
        if (document.activeElement && document.activeElement !== document.body) return;
        const to = toTalk ? document.querySelector<HTMLElement>('.hroom button') : opener?.isConnected ? opener : document.querySelector<HTMLElement>('.composer textarea');
        to?.focus({ preventScroll: true });
      });
    };
    const el = root.current;
    if (!el || calm()) { finish(back); return; }
    clearTimeout(timer.current);
    if (toTalk) {
      // The stage goes dark where it is, and the conversation comes out of the dark.
      el.dataset.dark = '';
      delete el.dataset.here;
      delete el.dataset.open;
      rigs().forEach(rig => rig.el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 170, easing: 'ease-in', fill: 'forwards' }));
      timer.current = window.setTimeout(() => {
        const curtain = document.createElement('div');
        curtain.className = 'cs-curtain';
        host.append(curtain);
        finish(back);
        curtain.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 260, delay: 40, easing: 'ease-out', fill: 'backwards' }).finished.then(() => curtain.remove(), () => curtain.remove());
      }, 260);
      return;
    }
    // The chat has gone on meanwhile: everybody goes to where their place is now.
    delete host.dataset.crew;
    const found = homes();
    const faces = new Map([...found].map(([id, home]) => [id, faceOf(home)]));
    empty(found);
    slit(faces.get(front) ?? faces.get(LEAD) ?? null);
    delete el.dataset.here;
    delete el.dataset.open;
    let turn = 0;
    rigs().forEach((rig, id) => {
      const face = faces.get(id);
      const late = id === front ? 0 : Math.min(120, turn++ * 26);
      if (face) { void rig.leap({ to: bodyAround(face), ms: GO_MS, late, arc: id === front ? 30 : 12 }); rig.unfold(false, GO_MS, late); return; }
      rig.el.animate([{ transform: 'none', opacity: 1 }, { transform: 'translateY(18%)', opacity: 0 }], { duration: 180, easing: 'ease-in', fill: 'forwards' });
    });
    timer.current = window.setTimeout(() => finish(back), GO_MS + 130);
  }, [front, crew, finish]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- keys ----

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = root.current;
      // A picture is open over the screen, or another window asks something: the keys are theirs.
      if (!el || document.querySelector('.chat-img-lightbox, [role="alertdialog"]')) return;
      if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); leave(); return; }
      const at = e.target as HTMLElement;
      if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !e.altKey && !e.ctrlKey && !e.metaKey && !at.closest?.('input, textarea, [contenteditable], .cs-paper, .film')) {
        const all = [LEAD, ...crew.map(h => h.agent_id)];
        const next = all[all.indexOf(front) + (e.key === 'ArrowLeft' ? -1 : 1)];
        e.preventDefault();
        if (next === undefined) return;
        pick(next);
        [...el.querySelectorAll<HTMLElement>('.cs-place')].find(at => at.dataset.id === next)?.querySelector('button')?.focus({ preventScroll: true });
        return;
      }
      if (e.key !== 'Tab') return;
      const stops = [...el.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, [tabindex]')].filter(c => c.tabIndex >= 0 && !c.matches(':disabled') && c.getClientRects().length > 0);
      const edge = e.shiftKey ? stops[0] : stops[stops.length - 1];
      if (!el.contains(document.activeElement) || document.activeElement === edge || (e.shiftKey && document.activeElement === el)) {
        e.preventDefault();
        (e.shiftKey ? stops[stops.length - 1] : stops[0])?.focus();
      }
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [leave, pick, front, crew]);

  // The card on hand belongs to somebody else: ask for the one of whoever stands in front.
  const wantsCard = asks && helper ? helper.chat_id : null;
  const cardHere = !!card && (helper ? card.of === helper.chat_id : card.of === LEAD);
  useEffect(() => { if (wantsCard !== null && !cardHere) props.onBringCard?.(wantsCard); }, [wantsCard, cardHere]); // eslint-disable-line react-hooks/exhaustive-deps
  // A decided card takes the focus with it.
  useEffect(() => { if (!cardHere && document.activeElement === document.body) root.current?.focus({ preventScroll: true }); }, [cardHere]);
  useEffect(() => {
    const live = new Set(helpers.filter(h => h.status === 'running').map(h => h.agent_id));
    setStopping(was => {
      const left = [...was].filter(id => live.has(id));
      return left.length === was.size ? was : new Set(left);
    });
    setBatchStopping(was => {
      const left = [...was].filter(([id]) => live.has(id));
      return left.length === was.size ? was : new Map(left);
    });
  }, [helpers]);
  const helperStopping = helper != null && (stopping.has(helper.agent_id) || batchStopping.has(helper.agent_id));

  const seconds = helper ? logs.get(helper.chat_id)?.seconds ?? helper.progress?.elapsed_s ?? null : null;
  const stale = props.stale || crew.some(h => h.stale);
  const summary = stale ? t('helper.st.stale')
    : running ? t('crewView.count', { n: running }) : crew.length ? t('crewView.allDone') : '';
  const busyLead = lead.since !== null;

  return createPortal(
    <div ref={root} className="crew-screen" role="dialog" aria-modal="true" aria-label={t('crewView.title')} tabIndex={-1} data-testid="crew-screen" data-crowd={crew.length > 5 || undefined} data-first={!moved || undefined}
      style={{ '--c': COLOURS[cast][0], '--c2': COLOURS[cast][1], '--n': crew.length + 1, '--row-l': `${crew.length < 4 ? 50 : crew.length < 6 ? 44 : 37}vw` } as React.CSSProperties}>
      <div className="sr-only" role="status">{[[lead.name, leadNow.phase, leadNow.text] as const, ...crew.map(h => { const d = doings.get(h.agent_id); return [stripBidi(h.name), d?.phase, d ? t(d.key, d.values) : ''] as const; })].filter(a => a[1] === 'ask').map(a => `${a[0]}: ${a[2]}`).join('. ')}</div>
      <div className="cs-veil" aria-hidden="true" />
      <div className="cs-floor" aria-hidden="true"><i /></div>
      <Slope of={front} cast={cast} />

      <div className="cs-poster" key={`p${front}`}>
        <PosterName name={name} lang={!helper ? 'en' : /[ğış]/i.test(name) ? 'tr' : lang} />
        <p className="cs-who">{helper ? [agent?.name || CLI_NAME[cast], agent?.model ?? helper.model_name, helper.effort].filter(Boolean).map(s => stripBidi(String(s))).join(' · ') : [t('crewView.lead'), lead.model].filter(Boolean).join(' · ')}</p>
      </div>
      <div ref={big} className="cs-big"><Body key={front} id={front} cast={cast} phase={phase} /></div>

      <header className="cs-top">
        <span className="cs-sum" data-stale={stale || undefined}>{summary}</span>
        {running > 1 && <button type="button" className="cs-quiet" disabled={stopBatch.current?.key === stopKey} onClick={() => { void stopAll(); }}>{t('crewView.stopAll')}</button>}
        {crew.some(over) && <button type="button" className="cs-quiet" onClick={props.onClear}>{t('crewView.clear')}</button>}
        <button type="button" className="cs-back" onClick={() => leave()}><span>{t('crewView.back')}</span><kbd aria-hidden="true">Esc</kbd></button>
      </header>

      <section className="cs-sheet" aria-label={name} data-card={cardHere || undefined}
        data-resource-wait={phase === 'wait' && !!helper?.progress?.wait || undefined}>
        <div className="cs-in" key={front} data-fresh={moved || undefined}>
            <Job from={waiting ? jobFrom + ' · ' + t('helper.messageWaiting') : jobFrom} text={helper ? brief : lead.asked} />
            <Now text={helper ? doing ? helperWords(helper, doing, t) : '' : leadNow.text} asks={asks}>
              {helper ? !!seconds && <Clock seconds={seconds} since={!helper.stale && helper.status === 'running' && helper.progress ? fetchedAt ?? null : null} />
                : busyLead && <Clock seconds={0} since={lead.since} />}
            </Now>
            {cardHere && <div className="cs-paper cs-card custom-scrollbar" data-testid="crew-card">{card!.node}</div>}
            {!cardHere && !helper && asks && cardInChat && <button type="button" className="cs-go" onClick={() => leave()}>{t('helper.showApproval')}</button>}
            {!cardHere && (helper
              ? doing && <HelperWork helper={helper} doing={doing} log={logs.get(helper.chat_id)} stored={stored} workspacePath={workspacePath} onOpenFile={props.onOpenFile && (path => leave(() => props.onOpenFile!(path)))} />
              : <>
                <Sight name={lead.name} chat={chat} pictures={lead.pictures} workspacePath={workspacePath} />
                {crew.length > 0 ? (
                  <ul className="cs-crew">
                    {crew.map(h => {
                      const d = h.stale || h.progress?.wait ? helperDoing(h, asking) : doings.get(h.agent_id);
                      return (
                        <li key={h.agent_id} data-asks={d?.phase === 'ask' || undefined}>
                          <button type="button" onClick={() => pick(h.agent_id)} style={{ '--c': COLOURS[castOf(h.provider_type, h.model_name)][0] } as React.CSSProperties}>
                            <b>{stripBidi(h.name)}</b>
                            <span data-wait={d?.phase === 'wait' && !!h.progress?.wait || undefined}>{d && helperWords(h, d, t)}</span>
                            {!!logs.get(h.chat_id)?.seconds && <Clock seconds={logs.get(h.chat_id)!.seconds} since={!h.stale && h.status === 'running' && h.progress ? fetchedAt ?? null : null} />}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : <Steps steps={lead.steps.filter(s => s.success !== undefined).map(s => ({ tool: s.tool, args: s.args, target: s.summary, ok: s.success }))} most={lead.pictures.length ? 2 : 9} />}
              </>)}
        </div>
        <footer className="cs-foot">
          {helper ? <HelperWrite key={front} helper={helper} parentId={chat} onSay={props.onSay} />
            : <Write key={LEAD} chat={chat} busy={busyLead} onSend={props.onSend} onSent={from => hand(from.getBoundingClientRect(), LEAD, '#F1EEE6')} />}
          {helper && <button type="button" className="cs-act" onClick={() => leave(() => props.onTalk(helper.agent_id), true)}>{t('crewView.talk')}</button>}
          {helper?.status === 'running' && (
            <button type="button" className="cs-act" data-testid="crew-stop" disabled={helperStopping} onClick={() => { void stopOne(helper.agent_id); }}>
              <StopIc />{t(helperStopping ? 'crewView.stopping' : 'helper.stop')}
            </button>
          )}
        </footer>
      </section>

      <nav className="cs-row" aria-label={t('crewView.members')}>
        <ul>
          <Place id={LEAD} name={t('crewView.lead')} who={lead.name} cast={lead.cast} doing={leadNow} words={leadNow.text} chosen={!helper} onPick={pick} />
          {crew.map(h => <HelperPlace key={h.agent_id} helper={h} who={helperAgent(h, modelCatalog)?.name ?? CLI_NAME[castOf(h.provider_type, h.model_name)]} no={numbers.get(h.agent_id)} asking={asking} chosen={h.agent_id === front} onPick={pick} onDoing={onDoing} />)}
        </ul>
        {!crew.length && <p className="cs-alone">{t('crewView.none')}</p>}
      </nav>
    </div>,
    host,
  );
};
