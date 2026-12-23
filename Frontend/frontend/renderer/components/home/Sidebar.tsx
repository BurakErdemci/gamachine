import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { motion } from 'framer-motion';
import { useLang } from '../../lib/i18n';
import { Edit3, Trash2 } from 'lucide-react';
import { Conversation, UserData } from './types';
import { platformKeys } from '../../lib/platformKeys';
import type { ChatNow, ConvStatus } from '../../hooks/home/useChat';
import type { UnityMCPStatus } from '../../hooks/home/useAIConfig';
import { STATUS_DOT, familyRootId, familyStatusesOf, rootIdOf, rootsOf } from '../../lib/convFamily';
import { withCrew, type CrewStore } from '../../lib/crewTree';
import { treeKeys, useSmoothOrder } from '../../lib/chatTree';
import type { Helper } from '../../hooks/home/useHelpers';
import { CrewBranches, useCrewGroup, useLineText } from './CrewBranches';
import { AwaitingChip } from '../phone/ChatRow';
import { ChatSign, ProjectFace, RowNow, useChatWork, useEndText } from './ChatRowParts';
import { chatDays, findChats, FIND_FROM } from '../../lib/chatDays';
import { BrandLogo } from './BrandLogo';
import { useShownUnityStatus, useUnityLinkPulse } from './UnityMcpToggle';
import { confirmDialog } from '../ui/ConfirmDialog';
import { displayName } from '../../lib/displayName';
import type { AchievementId } from '../../lib/profileStats';
import type { RemoteStatus } from '../../lib/remoteControl';
import { RemoteBadge } from './RemoteBadge';
import { AwaitingBadge } from './AwaitingBadge';
import { useSceneEditorSetting } from '../../lib/sceneEditor';

interface SidebarProps {
  hierarchy?: React.ReactNode;
  onHierarchyVisible?: (visible: boolean) => void;
  isSidebarOpen: boolean;
  conversations: Conversation[];
  activeConvId: number | null;
  convStatus?: Record<number, ConvStatus>;
  selectConversation: (conv: Conversation) => void;
  createNewConversation: () => void;
  deleteConversation: (e: React.MouseEvent, id: number) => void;
  editingId: number | null;
  setEditingId: (id: number | null) => void;
  tempTitle: string;
  setTempTitle: (val: string) => void;
  saveRename: (id: number) => void;
  workspacePath: string | null;
  closeWorkspace: () => void;
  /** The open editor file has unsaved changes: switching project asks first. */
  isDirty?: boolean;
  user: UserData | null;
  userName?: string;
  setShowSettings: (val: boolean) => void;
  handleLogout: () => void;
  /** Drives the brand head's visor blink when Unity connects (mockup round 7). */
  unityStatus?: UnityMCPStatus;
  /** Remote control state for the phone button in the foot; hidden while remote control is off. */
  remoteStatus?: RemoteStatus | null;
  /** The phone button opens the settings screen on "Uzaktan kontrol" (falls back to Settings). */
  onOpenRemote?: () => void;
  /** Level and XP from GET /profile/stats (all-time whatever the range); null until it answers. */
  profileLevel?: { level: number; xp: number; levelXp: number; levelNeed: number; xp_partial?: boolean; lastAch?: AchievementId | null } | null;
  /** The maker profile is on screen (the card is marked active). */
  profileOpen?: boolean;
  /** The card opens the maker profile. */
  onOpenProfile?: () => void;
  /** The guide (Rehber) is on screen: its `?` button in the foot is marked active. */
  guideOpen?: boolean;
  onOpenGuide?: () => void;
  /** The chat whose helpers' results the fuse (or a Stop) holds back: it reads "Paused" with the waiting mark. */
  pausedChat?: number | null;
  /** The helpers of every chat: they hang under it as branches. */
  crew?: CrewStore;
  /** Chats with a helper at work (`useCrewTree`). */
  crewWorking?: ReadonlySet<number>;
  /** Chat ids of helpers whose request waits for the user. */
  crewAsking?: ReadonlySet<number>;
  /** The helper whose conversation is in the middle, by its `agent_id`. */
  openHelperId?: string | null;
  onOpenBranch?: (helper: Helper) => void;
  /** What each working chat does at this moment. */
  chatNow?: Record<number, ChatNow>;
  /** The Unity version the open project was made with; its line falls back to "Unity project". */
  unityVersion?: string | null;
}

const NONE: ReadonlySet<number> = new Set();

/** Sidebar width from the mockup (base.css `.app` first track). */
export const SIDEBAR_WIDTH = 240;

const baseName = (p: string | null | undefined) => (p ? p.split(/[\\/]/).filter(Boolean).pop() : undefined);

type RowActions = Pick<SidebarProps,
  'selectConversation' | 'deleteConversation' | 'setEditingId' | 'setTempTitle' | 'saveRename' | 'onOpenBranch'>;

/**
 * One chat in the list. Memoised, with the page's callbacks read through a ref: the page redraws many
 * times a second while an answer streams, and hundreds of unchanged rows were redrawn with it.
 */
const ConversationRow = React.memo(({
  conv, quest, isActive, status, paused, waits, editing, draft, actions, chats, crew, asking, helperId, tabStop, now,
}: {
  conv: Conversation; quest: boolean; isActive: boolean; status: ConvStatus | undefined;
  paused: boolean; editing: boolean;
  /** Its own turn is over, its helpers still work. */
  waits: boolean;
  /** The rename input's text; empty while this row is not being renamed. */
  draft: string;
  actions: React.MutableRefObject<RowActions>;
  /** Its own id and those of its branches, joined: whose helpers hang here. */
  chats: string;
  crew?: CrewStore; asking?: ReadonlySet<number>; helperId: string | null; tabStop: boolean;
  now?: ChatNow;
}) => {
  const { t } = useLang();
  const group = useCrewGroup({ store: crew, chats, root: conv.id, here: isActive, held: helperId !== null, asking });
  const lineText = useLineText();
  const work = useChatWork(chats);
  const endText = useEndText();
  const treeId = `crew-${conv.id}`;
  const has = group.helpers.length > 0 || (group.older ?? 0) > 0;
  const open = group.shape === 'open';
  // While a helper's conversation is in the middle its row is the marked one, and this is where it belongs.
  const isParent = isActive && helperId !== null;
  const cls = ['chat', quest ? 'chat-quest' : '', isParent ? 'is-parent' : isActive ? 'is-active' : ''].filter(Boolean).join(' ');
  const state = paused ? t('sidebar.paused') : waits ? t('now.crew') : status ? t(STATUS_DOT[status].label) : '';
  const ended = status === 'running' || status === 'awaiting' ? '' : endText(work);
  const title = editing ? (
    <input
      autoFocus
      className="chat-rename"
      value={draft}
      onChange={e => actions.current.setTempTitle(e.target.value)}
      onBlur={() => actions.current.saveRename(conv.id)}
      onKeyDown={e => e.key === 'Enter' && actions.current.saveRename(conv.id)}
      onClick={e => e.stopPropagation()}
    />
  ) : (
    <span className="chat-title" title={[conv.title, ended, t('mention.chatNumber', { no: conv.id })].filter(Boolean).join('\n')}>{conv.title}</span>
  );
  const onOpen = useCallback((h: Helper) => actions.current.onOpenBranch?.(h), [actions]);
  return (
    <li role="none" data-place={conv.id} data-list={quest ? 'tasks' : 'chats'}>
      <div
        role="treeitem" aria-level={1} tabIndex={tabStop ? 0 : -1}
        aria-expanded={has ? open : undefined} aria-owns={open ? treeId : undefined}
        aria-label={[conv.title, state, ended, has && !open ? lineText(group.line) : ''].filter(Boolean).join(', ')}
        data-testid={`conv-row-${conv.id}`}
        data-active={isActive || undefined}
        aria-current={isActive && !isParent ? 'page' : undefined}
        onClick={() => actions.current.selectConversation(conv)}
        className={cls}
        data-guide={status === 'running' ? 'chat-running' : undefined}
      >
        <ChatSign convId={conv.id} status={status} work={work} />
        {quest && !editing ? (
          <span className="chat-text">
            {title}
            {status && (
              <span className="chat-sub" data-testid={`conv-sub-${conv.id}`}>
                {now && status === 'running' && !paused && !waits ? <RowNow now={now} /> : state}
              </span>
            )}
          </span>
        ) : title}
        {!editing && (
          <span
            data-testid={`conv-number-${conv.id}`}
            title={t('mention.chatNumber', { no: conv.id })}
            className="chat-meta chat-no"
          >#{conv.id}</span>
        )}
        {/* An old chat with helpers keeps one line in the list: how many hang here, and a press shows them. */}
        {!editing && has && group.shape === 'none' && (
          <button type="button" tabIndex={-1} className="br-chip" title={lineText(group.line)} aria-label={`${lineText(group.line)}. ${t('tree.unfold')}`}
            onClick={e => { e.stopPropagation(); group.toggle(); }}>
            <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1V6L6 9H11" /></svg>{group.helpers.length}
          </button>
        )}
        {status === 'awaiting' && <AwaitingChip />}
        {!editing && (
          <span className="chat-actions">
            <button
              type="button"
              className="chat-act"
              title={t('sidebar.rename')}
              aria-label={t('sidebar.rename')}
              onClick={(e) => { e.stopPropagation(); actions.current.setEditingId(conv.id); actions.current.setTempTitle(conv.title); }}
            ><Edit3 size={13} /></button>
            <button
              type="button"
              className="chat-act"
              title={t('sidebar.delete')}
              aria-label={t('sidebar.delete')}
              onClick={(e) => actions.current.deleteConversation(e, conv.id)}
            ><Trash2 size={13} /></button>
          </span>
        )}
      </div>
      <CrewBranches id={treeId} group={group} asking={asking} active={helperId} onOpen={onOpen} />
    </li>
  );
});
ConversationRow.displayName = 'ConversationRow';

/** The heading over the chats. In a long list its glass turns the heading itself into the place to write in. */
const ChatsHead: React.FC<{ count: number; find: string | null; onFind?: (text: string | null) => void }> = ({ count, find, onFind }) => {
  const { t } = useLang();
  const glass = useRef<HTMLButtonElement>(null);
  const close = () => { onFind?.(null); requestAnimationFrame(() => glass.current?.focus()); };
  if (find !== null && onFind) {
    return (
      <div className="side-label side-find" data-place="chats">
        <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="9" cy="9" r="5" /><path d="M13 13l3.5 3.5" /></svg>
        <input autoFocus value={find} placeholder={t('sidebar.find')} aria-label={t('sidebar.find')} spellCheck={false} autoComplete="off"
          onChange={e => onFind(e.target.value)} onKeyDown={e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } }} />
        <button type="button" className="side-glass" aria-label={t('sidebar.findClose')} title={t('sidebar.findClose')} onClick={close}>
          <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M5.5 5.5l9 9M14.5 5.5l-9 9" /></svg>
        </button>
      </div>
    );
  }
  return (
    <div className="side-label" data-place="chats">
      <span>{t('sidebar.chats')}</span><span className="side-count">{count}</span>
      {onFind && (
        <button ref={glass} type="button" className="side-glass" aria-label={t('sidebar.find')} title={t('sidebar.find')} onClick={() => onFind('')}>
          <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="9" cy="9" r="5" /><path d="M13 13l3.5 3.5" /></svg>
        </button>
      )}
    </div>
  );
};

export const Sidebar: React.FC<SidebarProps> = (props) => {
  const {
    isSidebarOpen, conversations, activeConvId,
    createNewConversation, editingId, tempTitle, workspacePath,
    closeWorkspace, user, userName, setShowSettings,
    convStatus, unityStatus, isDirty, remoteStatus, onOpenRemote,
    profileLevel, profileOpen, onOpenProfile, guideOpen, onOpenGuide, pausedChat,
    crew, crewWorking = NONE, crewAsking, openHelperId = null, chatNow, unityVersion,
  } = props;

  const { t, lang } = useLang();
  const actions = useRef<RowActions>(props);
  actions.current = props;
  const roots = useMemo(() => rootsOf(conversations), [conversations]);
  const familyStatuses = useMemo(() => familyStatusesOf(conversations, withCrew(convStatus ?? {}, crewWorking)), [conversations, convStatus, crewWorking]);
  // Without the helpers: a chat that is only here because of them says that it waits for them.
  const ownStatuses = useMemo(() => familyStatusesOf(conversations, convStatus), [conversations, convStatus]);
  const families = useMemo(() => {
    const of = new Map<number, number[]>();
    for (const c of conversations) { const root = rootIdOf(conversations, c); if (root !== c.id) of.set(root, [...(of.get(root) ?? []), c.id]); }
    return new Map(rootsOf(conversations).map(c => [c.id, [c.id, ...(of.get(c.id) ?? []).sort((a, b) => a - b)].join()]));
  }, [conversations]);
  const list = useRef<HTMLDivElement>(null);
  const linked = useUnityLinkPulse(useShownUnityStatus(unityStatus));
  const [sceneEditorSetting] = useSceneEditorSetting();
  const editorOn = sceneEditorSetting && unityStatus !== 'off';
  const [sideTab, setSideTab] = useState<'chats' | 'hierarchy'>('chats');
  useEffect(() => { if (!editorOn) setSideTab('chats'); }, [editorOn]);
  useEffect(() => {
    props.onHierarchyVisible?.(editorOn && isSidebarOpen && sideTab === 'hierarchy');
    return () => props.onHierarchyVisible?.(false);
  }, [editorOn, isSidebarOpen, sideTab, props.onHierarchyVisible]);
  // Which list the row being renamed sat in when its input opened (see `inTasks` below).
  const renameListRef = useRef<{ id: number; task: boolean } | null>(null);

  const name = displayName(userName ?? user?.name);

  // Closing the workspace drops the editor buffer; a dirty file must not vanish on one click.
  const switchProject = async () => {
    if (isDirty && !(await confirmDialog(t('sidebar.switchProjectDirty'), t('sidebar.switchProjectConfirm'), t('confirm.cancel')))) return;
    closeWorkspace();
  };

  // Branches live in the chat column's tabs; a row stands for its whole family.
  const activeRootId = familyRootId(conversations, activeConvId);
  // A chat the fuse held waits on the user exactly like an approval does (4.1.0 C3).
  const pausedOf = (id: number) => pausedChat === id;
  const statusOf = (id: number): ConvStatus | undefined =>
    pausedOf(id) ? 'awaiting' : familyStatuses.get(id);
  // Mockup: work that is running or waiting on the user is an "active task" with a second line;
  // everything else (unread included) stays in the plain chat list, in the same order as before.
  const isTask = (s: ConvStatus | undefined) => s === 'running' || s === 'awaiting';
  // A row whose status changes while its rename input is open would jump between the two
  // lists, and the move remounts the input (focus and draft lost). It stays put until the
  // rename ends.
  if (editingId == null) renameListRef.current = null;
  const inTasks = (c: Conversation) => {
    if (editingId !== c.id) return isTask(statusOf(c.id));
    if (renameListRef.current?.id !== c.id) renameListRef.current = { id: c.id, task: isTask(statusOf(c.id)) };
    return renameListRef.current.task;
  };
  const [find, setFind] = useState<string | null>(null);
  const canFind = roots.length >= FIND_FROM;
  const wanted = canFind && find ? findChats(roots, find, lang) : roots;
  // The one being renamed stays in the list whatever is looked for.
  const listed = editingId == null || wanted === roots ? wanted : roots.filter(c => c.id === editingId || wanted.includes(c));
  const tasks = listed.filter(inTasks);
  const chats = listed.filter(c => !inTasks(c));
  const days = chatDays(chats, lang);
  const nowOf = (id: number) => (families.get(id) ?? String(id)).split(',').map(one => chatNow?.[Number(one)]).find(Boolean);
  const projectName = baseName(workspacePath) || 'Workspace';

  useSmoothOrder(list, `${tasks.map(c => c.id)}|${days.map(d => `${d.key}:${d.chats.map(c => c.id)}`)}`);
  if (!user) return null;
  const tabStop = listed.some(c => c.id === activeRootId) ? activeRootId : (tasks[0] ?? chats[0])?.id;

  const row = (conv: Conversation, quest: boolean) => (
    <ConversationRow
      key={conv.id}
      conv={conv}
      quest={quest}
      isActive={activeRootId === conv.id}
      status={statusOf(conv.id)}
      paused={pausedOf(conv.id)}
      waits={!pausedOf(conv.id) && familyStatuses.get(conv.id) === 'running' && ownStatuses.get(conv.id) !== 'running'}
      chats={families.get(conv.id) ?? String(conv.id)}
      crew={crew}
      asking={crewAsking}
      helperId={activeRootId === conv.id ? openHelperId : null}
      now={nowOf(conv.id)}
      tabStop={conv.id === tabStop}
      editing={editingId === conv.id}
      draft={editingId === conv.id ? tempTitle : ''}
      actions={actions}
    />
  );

  return (
    <motion.aside
      className="sidebar-slot"
      animate={{ width: isSidebarOpen ? SIDEBAR_WIDTH : 0, opacity: isSidebarOpen ? 1 : 0 }}
      transition={{ duration: 0.2 }}
    >
      <div className={`sidebar shell${editorOn ? ' has-scene-editor' : ''}`} aria-label={t('sidebar.chats')}>
        <div className="tex tex-shell" aria-hidden="true" />
        <div className={`brand${linked ? ' is-linked' : ''}`}><BrandLogo /></div>

        {/* The project switcher: closing the workspace returns to the project picker, which is
            how a different project is opened today. */}
        <button type="button" className="project" onClick={() => { void switchProject(); }} title={t('sidebar.switchProject')}>
          <ProjectFace name={projectName} path={workspacePath} />
          <span className="project-text">
            <span className="project-name">{projectName}</span>
            <span className="project-meta">{unityVersion ? `Unity ${unityVersion}` : t('sidebar.projectMeta')}</span>
          </span>
          <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg>
        </button>

        {editorOn && <div className="side-tabs" role="tablist" aria-label={t('sceneEditor.sidebarTabs')}>
          {(['chats', 'hierarchy'] as const).map(tab => <button key={tab} type="button" className="side-tab" role="tab"
            id={`side-tab-${tab}`} aria-controls={`side-panel-${tab}`} aria-selected={sideTab === tab} tabIndex={sideTab === tab ? 0 : -1}
            onClick={() => setSideTab(tab)} onKeyDown={event => {
              if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
              event.preventDefault();
              const next = sideTab === 'chats' ? 'hierarchy' : 'chats';
              setSideTab(next); document.getElementById(`side-tab-${next}`)?.focus();
            }}>
            {t(tab === 'chats' ? 'sidebar.chats' : 'sceneEditor.hierarchy')}
            {tab === 'chats' && sideTab === 'hierarchy' && <AwaitingBadge count={roots.filter(c => statusOf(c.id) === 'awaiting').length}
              testId="sidebar-tab-awaiting" className="side-tab-mark" />}
          </button>)}
        </div>}
        {editorOn && <div className="side-hierarchy" id="side-panel-hierarchy" role="tabpanel" hidden={sideTab !== 'hierarchy'} aria-labelledby="side-tab-hierarchy">{props.hierarchy}</div>}
        {/* Outside the scroll: far down a list of sixty it used to be gone. */}
        {!(editorOn && sideTab === 'hierarchy') && (
          <button type="button" className="new-chat" data-guide="new-chat" onClick={() => createNewConversation()}>
            <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 4v12M4 10h12" /></svg>
            <span>{t('sidebar.newChat')}</span>
            <kbd>{platformKeys(t('sidebar.newChatKey'))}</kbd>
          </button>
        )}
        <div className="side-scroll custom-scrollbar" id={editorOn ? 'side-panel-chats' : undefined}
          role={editorOn ? 'tabpanel' : undefined} aria-labelledby={editorOn ? 'side-tab-chats' : undefined}
          hidden={editorOn && sideTab === 'hierarchy'}>
          <div ref={list} role="tree" aria-label={t('sidebar.chats')} onKeyDown={treeKeys}>
          {tasks.length > 0 && (
            <>
              <div className="side-label" data-place="tasks">
                <span className="lex">
                  <span className="lex-d">{t('sidebar.now')}</span>
                  <span className="lex-q">{t('sidebar.activeTasks')}</span>
                </span>
                <span className="side-count">{tasks.length}</span>
              </div>
              <ul role="group" aria-label={t('sidebar.activeTasks')} className="chat-list" data-guide="chat-list-active">{tasks.map(c => row(c, true))}</ul>
            </>
          )}

          <ChatsHead count={chats.length} find={canFind ? find : null} onFind={canFind ? setFind : undefined} />
          {!roots.length && <p className="side-none">{t('sidebar.none')}</p>}
          {find && roots.length > 0 && !listed.length && <p className="side-none" role="status">{t('sidebar.findNone')}</p>}
          {days.map((d, i) => {
            const label = d.word ? t(`sidebar.day.${d.word}`) : d.month ?? t('sidebar.chats');
            return (
              <React.Fragment key={d.key}>
                {days.length > 1 && <div className="side-day" data-place={`day-${d.key}`} aria-hidden="true">{label}</div>}
                <ul role="group" aria-label={label} className="chat-list" data-guide={i || tasks.length ? undefined : 'chat-list-active'}>{d.chats.map(c => row(c, false))}</ul>
              </React.Fragment>
            );
          })}
          {!days.length && <ul role="group" aria-label={t('sidebar.chats')} className="chat-list" data-guide={tasks.length ? undefined : 'chat-list-active'} />}
          </div>
        </div>

        {/* Level and XP are the profile's own numbers (GET /profile/stats); before the first answer
            the card shows a dash, not a made-up level. Sade hides both (theme-sade.shell.css). */}
        <button
          type="button"
          className={`side-profile${profileOpen ? ' is-active' : ''}`}
          title={profileLevel?.xp_partial ? t('pf.xpPartial') : profileLevel?.lastAch
            ? t('pf.lastAchShort', { ad: t(`pf.ach.${profileLevel.lastAch}.name`) }) : name || undefined}
          aria-current={profileOpen ? 'page' : undefined}
          onClick={onOpenProfile}
          data-testid="sidebar-profile"
          data-guide="side-profile"
        >
          <span className="lvl level" aria-hidden="true"><span className="lvl-n">{profileLevel ? profileLevel.level : '–'}</span></span>
          <svg className="ic side-profile-ic" viewBox="0 0 20 20" aria-hidden="true">
            <circle cx="10" cy="7" r="3.2" />
            <path d="M3.8 17c.8-3.2 3.3-5 6.2-5s5.4 1.8 6.2 5" />
          </svg>
          <span className="side-profile-text">
            <span className="side-profile-name">{t('sidebar.profile')}</span>
            <span className="side-profile-meta">
              <span className="level">{t('sidebar.level', { seviye: profileLevel ? profileLevel.level : '–' })}</span>
              {profileLevel && (
                <span className="xp"> · <span className="num">{t('sidebar.xp', { xp: profileLevel.xp.toLocaleString(lang === 'tr' ? 'tr-TR' : 'en-GB') })}</span></span>
              )}
              <span className="side-profile-plain">{t('sidebar.profilePlain')}</span>
            </span>
            <span className="xp-mini xp" aria-hidden="true">
              <span style={{ width: `${profileLevel ? Math.max(0, Math.min(100, (profileLevel.levelXp / Math.max(1, profileLevel.levelNeed)) * 100)) : 0}%` }} />
            </span>
          </span>
        </button>

        <div className="side-foot">
          <button type="button" className="foot-btn" onClick={() => setShowSettings(true)}>
            <svg className="ic" viewBox="0 0 20 20" aria-hidden="true">
              <circle cx="10" cy="10" r="2.6" />
              <path d="M10 2.5v2.2M10 15.3v2.2M2.5 10h2.2M15.3 10h2.2M4.7 4.7l1.6 1.6M13.7 13.7l1.6 1.6M4.7 15.3l1.6-1.6M13.7 6.3l1.6-1.6" />
            </svg>
            <span>{t('sidebar.settings')}</span>
          </button>
          {/* The guide (round 12b): also F1, /rehber in the composer, Settings > General. */}
          {onOpenGuide && (
            <button
              type="button"
              className={`foot-btn foot-help${guideOpen ? ' is-active' : ''}`}
              data-testid="sidebar-guide"
              data-guide="guide-entry"
              aria-label={t('guide.entry')}
              aria-current={guideOpen ? 'page' : undefined}
              title={t('guide.entryTitle')}
              onClick={onOpenGuide}
            >
              <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7" /><path d="M7.9 8a2.2 2.2 0 114.2.9c-.5 1-2.1 1.3-2.1 2.7" /><path d="M10 14.2v.1" /></svg>
            </button>
          )}
          {name && <span className="foot-user" title={name}>{name}</span>}
          <RemoteBadge status={remoteStatus ?? null} onClick={() => (onOpenRemote ? onOpenRemote() : setShowSettings(true))} />
        </div>
      </div>
    </motion.aside>
  );
};
