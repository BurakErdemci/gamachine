import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useLang } from '../../lib/i18n';
import { remoteSession, type RemoteSession, type RemoteView } from '../../lib/remote/bootstrap';
import type { RemoteTransport } from '../../lib/remote/transport';
import { useMarkPhoneShell, type usePhoneRoute } from '../../lib/mobile';
import type { Conversation } from '../home/types';
import { ComposerDraftContext, type ComposerDraft } from '../ui/animated-ai-chat';
import { PhoneChatList, type PhoneChatListProps } from './PhoneChatList';
import { PhoneChatScreen, type PhoneChatScreenProps } from './PhoneChatScreen';

type Connection = Pick<RemoteView, 'connection' | 'lastSeen'>;
type SessionLike = Pick<RemoteSession, 'subscribe' | 'view'> & Partial<Pick<RemoteSession, 'consumeNotificationChat'>>;
/** The connection the phone shows when it has no remote session (it then talks to nothing remote). */
const READY: Connection = { connection: 'ready', lastSeen: null };
const noSubscribe = () => () => {};

/** The paired link's state (RemoteSession.view), live; `ready` without a session. */
function useConnection(session: SessionLike | null): Connection {
  return useSyncExternalStore(
    session ? (cb: () => void) => session.subscribe(cb) : noSubscribe,
    () => session?.view ?? READY,
    () => session?.view ?? READY,
  );
}

type RefreshConversations = () => Promise<unknown>;

/** Refresh the existing list for new PC chats and after a gap in the connection. */
export function useRemoteConversationRefresh(
  transport: RemoteTransport | undefined,
  conversations: Conversation[],
  refresh: RefreshConversations | undefined,
) {
  const current = useRef({ conversations, refresh });
  current.current = { conversations, refresh };
  useEffect(() => {
    if (!transport) return;
    let ready = transport.ready;
    let hasConnected = ready;
    let lastPushRefresh = -Infinity;
    let pending: ReturnType<typeof setTimeout> | undefined;
    const clearPending = () => {
      clearTimeout(pending);
      pending = undefined;
    };
    const refreshFromPush = () => {
      clearPending();
      if (!transport.ready || !current.current.refresh) return;
      lastPushRefresh = Date.now();
      void current.current.refresh();
    };
    const stopChat = transport.onChatChanged((id) => {
      if (!current.current.refresh || current.current.conversations.some((conv) => conv.id === id)) return;
      const wait = 1000 - (Date.now() - lastPushRefresh);
      if (wait <= 0) refreshFromPush();
      else pending ??= setTimeout(refreshFromPush, wait);
    });
    const stopStatus = transport.onStatus((status) => {
      const nextReady = status === 'ready';
      if (!nextReady) clearPending();
      if (nextReady && !ready && hasConnected) void current.current.refresh?.();
      hasConnected ||= nextReady;
      ready = nextReady;
    });
    return () => { clearPending(); stopChat(); stopStatus(); };
  }, [transport]);
}

/** Wait for the initial list, then give a missing notification chat one fresh list read. A read that
 *  brought no list (`false`: the phone was still waking up) does not count; the next list asks again. */
export function useNotificationChat(
  session: SessionLike | null,
  conversations: Conversation[],
  conversationsReady: boolean,
  open: (conv: Conversation) => unknown,
  refresh?: RefreshConversations,
) {
  const id = useSyncExternalStore(
    session ? (cb: () => void) => session.subscribe(cb) : noSubscribe,
    () => session?.view.notificationChatId ?? null,
    () => null,
  );
  const attempt = useRef<{ session: SessionLike; id: number } | null>(null);
  const [finished, setFinished] = useState<typeof attempt.current>(null);
  useEffect(() => {
    if (id == null || !session) {
      attempt.current = null;
      return;
    }
    const chat = conversations.find(conv => conv.id === id);
    if (!chat && !conversationsReady) return;
    const previous = attempt.current;
    const retried = previous?.id === id && previous.session === session;
    if (chat || !refresh || (retried && previous === finished)) {
      attempt.current = null;
      if (session.consumeNotificationChat?.(id) && chat) void open(chat);
    } else if (!retried) {
      const next = { session, id };
      attempt.current = next;
      void refresh().catch(() => false).then((read) => {
        if (attempt.current !== next) return;
        if (read === false) attempt.current = null;
        else setFinished(next);
      });
    }
  }, [id, session, conversations, conversationsReady, open, refresh, finished]);
}

/** "● Bağlı", or offline with the last time the PC was seen; what is on screen stays, marked as possibly stale. */
function ConnectionLine({ connection, lastSeen }: Connection) {
  const { t, lang } = useLang();
  const time = lastSeen ? new Date(lastSeen).toLocaleTimeString(lang === 'tr' ? 'tr-TR' : 'en-GB', { hour: '2-digit', minute: '2-digit' }) : null;
  const text = connection === 'ready' ? t('phone.connected')
    : connection === 'offline' ? t('remoteWeb.offline') + (time ? t('phone.lastSeen', { time }) : '')
      : connection === 'rejected' ? t('remoteWeb.rejected')
        : t('phone.connecting');
  return (
    <p className="phone-conn" data-testid="phone-conn" data-state={connection} role="status">
      <span className="phone-conn-t">{text}</span>
      {connection !== 'ready' && <span className="phone-conn-stale">{t('phone.stale')}</span>}
    </p>
  );
}

export interface PhoneShellProps {
  route: ReturnType<typeof usePhoneRoute>;
  conversations: Conversation[];
  conversationsReady?: boolean;
  refreshConversations?: RefreshConversations;
  onRevealChat?: () => void;
  activeConvId: number | null;
  convStatus: PhoneChatListProps['convStatus'];
  unknownGates: number;
  projectName: string | null;
  onSwitchProject: () => void;
  onOpenSettings: () => void;
  selectConversation: (conv: Conversation) => unknown;
  /** Resolves to the new chat's id, or null when it could not be created. */
  createNewConversation: () => unknown;
  /** A full-screen page (settings, profile, guide) is drawn over the shell. */
  covered?: boolean;
  /** Half-written messages per chat, owned above the phone branch so a rotation to a wide layout and back keeps them. */
  drafts?: Map<string, ComposerDraft>;
  chat: Pick<PhoneChatScreenProps, 'thread' | 'tray' | 'composer' | 'contextUsage' | 'menu' | 'onThreadShown' | 'onThreadOpened'>;
  /** Tests pass a fake; the page reads the running remote session. */
  session?: SessionLike | null;
}

/**
 * The web remote at phone width (home.tsx, `data-phone`): the chat list or one chat, around the
 * desktop's own pieces (chat rows' lamp, ChatPanel, the composer, the live view). The connection
 * line replaces RemoteGate's fixed banner here.
 */
export function PhoneShell(props: PhoneShellProps) {
  const { route, conversations, activeConvId, convStatus } = props;
  const { t } = useLang();
  useMarkPhoneShell(!props.covered);
  // Half-written messages per chat, kept while the phone shows the list (the page session, not a reload).
  const ownDrafts = useRef(new Map<string, ComposerDraft>()).current;
  const drafts = props.drafts ?? ownDrafts;
  const [creating, setCreating] = useState(false);
  const session = props.session === undefined ? remoteSession() : props.session;
  const conn = useConnection(session);
  const line = <ConnectionLine {...conn} />;
  const open = (conv: Conversation) => {
    props.onRevealChat?.();
    void props.selectConversation(conv);
    route.openChat();
  };
  useNotificationChat(session, conversations, props.conversationsReady ?? true, open, props.refreshConversations);
  // The new chat opens once it exists; until then the list stays, not the chat the user came from.
  const startNew = async () => {
    if (creating) return;
    setCreating(true);
    try {
      if (await props.createNewConversation() !== null) route.openChat();
    } catch { /* stays on the list */ } finally {
      setCreating(false);
    }
  };

  if (route.screen === 'chat') {
    const active = conversations.find(c => c.id === activeConvId) ?? null;
    return (
      <ComposerDraftContext.Provider value={drafts}>
      <div className="phone-shell" data-screen="chat" data-stale={conn.connection !== 'ready' || undefined}>
        <PhoneChatScreen
          {...props.chat}
          connection={line}
          connected={conn.connection === 'ready'}
          covered={props.covered}
          title={active?.title || t('phone.newChatAria')}
          status={activeConvId == null ? undefined : convStatus[activeConvId]}
          convId={activeConvId}
          tab={route.chatTab}
          onTab={route.setChatTab}
          onBack={route.back}
        />
      </div>
      </ComposerDraftContext.Provider>
    );
  }
  return (
    <div className="phone-shell" data-screen="list" data-stale={conn.connection !== 'ready' || undefined}>
      <PhoneChatList
        connection={line}
        conversations={conversations}
        activeConvId={activeConvId}
        convStatus={convStatus}
        unknownGates={props.unknownGates}
        projectName={props.projectName}
        onSwitchProject={props.onSwitchProject}
        onOpenSettings={props.onOpenSettings}
        onOpenChat={open}
        onOpenRequests={() => route.openChat()}
        onNewChat={startNew}
        creating={creating}
      />
    </div>
  );
}
