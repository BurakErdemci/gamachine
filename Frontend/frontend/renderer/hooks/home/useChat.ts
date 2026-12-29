import { useState, useCallback, useEffect, useRef, useMemo, useSyncExternalStore } from 'react';
import { fileCard, removeFileCard, type FileCard, type FileRequest, type FileSetter } from '../../lib/fileCards';
import axios from 'axios';
import { Message, Conversation, UserData, AIConfig, GenerationMode, toGenerationMode, ChatActivity, ContextUsage, ToolCallEntry } from '../../components/home/types';
import { PendingFile } from '../../components/home/FileCreationApproval';
import { confirmDialog } from '../../components/ui/ConfirmDialog';
import { applyCardClosed, deliveryFromFetch, gateFailure } from './gateResponse';
import { aktifDil, cevir, type TKey } from '../../lib/i18n';
import { parseContextReport } from '../../lib/contextReport';
import { backendWorkspacePath } from '../../lib/backendWorkspacePath';
import { apiHataMesaji } from '../../lib/apiError';
import { stripBidi } from '../../lib/modelText';
import { streamDraw } from '../../lib/streamDraw';
import { keepPlaces } from '../../lib/answerFlow';
import { keepLiveFacts, matchAnswers } from '../../lib/liveFacts';
import { chatWork, endOf, type WorkEnd } from '../../lib/chatWork';
import { decisionsOf, forgetDecisions, hasPendingDecision, moveDecisions } from '../../lib/decisions';
import { isBranchIn, leftTabOf } from '../../lib/convFamily';
import {
  claimRemoteMessage, deliverEffortRequest, onCardClosed, parseEffortRequest, parseChatModelChanged, parseModeChanged, parseRemoteMessage, phoneDeviceName,
  type ModeChanged, type RemoteMessage,
} from '../../lib/remoteControl';
import { handleRemoteIpcFrame } from '../../lib/remote/desktopRunner';
import { isRemotePage, UPLOAD_TOTAL_MAX } from '../../lib/remote/transport';
import { phoneChatSizeError, serializeChatRequest, type PhoneChatSizeError } from '../../lib/chatRequest';
import { addBrowserChips, captureNoteShots, clearBrowserPins, dropChatBrowser, formatBrowserContext, MAX_MESSAGE_IMAGES, notesTab, releaseBrowser, CAPTURE_WAIT_MS, RELEASE_WAIT_MS, takeBrowserChips, withinMs, type BrowserChip } from '../../lib/browserNotes';

const ipc = typeof window !== 'undefined' ? (window as any).ipc : null;

/** One running background task of a chat, from the `bg_tasks` frame. */
export type BgTask = { task_id: string; desc: string; kind: 'agent' | 'bash' | 'other'; started_at: number | null };

// Per-chat running background tasks. Data, not a turn: they never set
// `loading`, so the composer stays free while they run. A store outside the
// runtimes so the chat panel reads it by chat id without a new prop.
const NO_BG_TASKS: BgTask[] = [];
const bgTasksByConv = new Map<number, BgTask[]>();
const bgTasksListeners = new Set<() => void>();

function emitBgTasks(): void {
  for (const fn of bgTasksListeners) fn();
}

function parseBgTasks(raw: unknown): BgTask[] {
  if (!Array.isArray(raw)) return NO_BG_TASKS;
  return raw.filter(t => t && typeof t === 'object').map((t: any) => ({
    task_id: String(t.task_id ?? ''),
    desc: String(t.desc ?? ''),
    kind: t.kind === 'agent' || t.kind === 'bash' ? t.kind : 'other',
    started_at: typeof t.started_at === 'number' ? t.started_at : null,
  }));
}

export function setBgTasks(convId: number, raw: unknown): void {
  const tasks = parseBgTasks(raw);
  if (tasks.length) bgTasksByConv.set(convId, tasks);
  else if (!bgTasksByConv.delete(convId)) return;
  emitBgTasks();
}

function clearAllBgTasks(): void {
  if (!bgTasksByConv.size) return;
  bgTasksByConv.clear();
  emitBgTasks();
}

function subscribeBgTasks(fn: () => void): () => void {
  bgTasksListeners.add(fn);
  return () => { bgTasksListeners.delete(fn); };
}

/** The chat's running background tasks (empty when none). */
export function useBgTasks(convId: number | null | undefined): BgTask[] {
  // The third argument is the server snapshot: without it the static export's prerender of /home
  // fails (React error #407), which jsdom tests do not see.
  return useSyncExternalStore(subscribeBgTasks,
    () => (convId == null ? NO_BG_TASKS : bgTasksByConv.get(convId) ?? NO_BG_TASKS),
    () => NO_BG_TASKS);
}
const LEGACY_MODE_KEY = 'unityai-generation-mode';

type PendingCommand = {
  command: string; gateId: string; messageId: number; kind?: 'shell' | 'unity' | 'mail';
  /** Set only when balanced mode raised the card: why this action counts as critical. */
  riskReason?: string; riskDetail?: string;
};
type PendingQuestion = { questions: any[]; gateId: string; messageId: number };
type ThinkingLevel = 'auto' | 'off' | 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';

export type UserFileAttachment = { name: string; path: string } | { name: string; data: string };

/**
 * A message the user sent while its chat's turn was running. It carries every
 * argument of the send as it stood at that moment, so it goes out unchanged
 * even when the chat is in the background by then.
 */
export type QueuedMessage = {
  id: number;
  /** What is sent: the page has already inlined attached files. */
  text: string;
  /** What the composer held: shown in the list and given back by edit. */
  draft: string;
  code: string; lang: string; genMode: GenerationMode; thinkingLevel: ThinkingLevel;
  setPendingGenFiles: (val: any) => void; setPendingDelete: (val: any) => void;
  images?: string[]; videos?: any[]; files?: UserFileAttachment[]; ultracode: boolean;
  /** Written on a phone (remote control); the bubble shows its device. */
  remote?: RemoteOrigin;
  /** The browser notes and pages the composer held when it was queued; they join the message (text, tab, picture) only when it is sent. */
  chips?: readonly BrowserChip[];
  /** Stable through retries. clientId names just the current attempt. */
  queueId: string;
  state?: 'sent';
  clientId?: string;
  /** The last undecided attempt can still be confirmed before a retry. */
  restoredId?: string;
  sentAt?: number;
  submitted?: boolean;
  opening?: { user: Message; assistantId: number };
  /** The turn it was handed to ended without taking it in: it may be deleted. */
  turnEnded?: boolean;
};

/** Messages a running turn has not taken in: what drains and what blocks a wake. */
const unsentOf = (queue: QueuedMessage[]) => queue.filter(q => q.state !== 'sent');

const queueKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
const SENT_REVERT_MS = 120_000;
const revertAt = (q: QueuedMessage) =>
  q.sentAt != null && (q.turnEnded || !q.submitted) ? q.sentAt + SENT_REVERT_MS : Infinity;
const unsend = (q: QueuedMessage): QueuedMessage =>
  ({ ...q, state: undefined, clientId: undefined, sentAt: undefined, submitted: undefined,
    opening: undefined, turnEnded: undefined });

/** A message that came from a paired phone or a terminal agent (`remote_message` frame); no kind = phone. */
export type RemoteOrigin = { device: string; kind?: 'phone' | 'agent' };
type SetArg<T> = T | ((prev: T) => T);
const resolveArg = <T,>(arg: SetArg<T>, prev: T): T =>
  typeof arg === 'function' ? (arg as (p: T) => T)(prev) : arg;

export type ConvStatus = 'running' | 'awaiting' | 'unread';

/** What a working chat does at this moment, as the words and poses of its last line are read from (NowLine). */
export interface ChatNow {
  detail: string;
  step: ToolCallEntry | null;
  /** The step has its result. Kept apart: the step's object is filled in place. */
  over: boolean;
  /** Frames of the game went by in it. */
  plays: boolean;
  /** Words of the answer are there. */
  wrote: boolean;
}

/** How a chat's last turn ended on its own; a user Stop records nothing. */
export type TurnEnd = { seq: number; failed: boolean };

/**
 * What the desktop notifications watch per chat (`useChatNotifications`).
 * Every id is stable for the request it names, so a re-render or a poll that
 * reports the same state again produces no new id.
 */
export interface ChatAttention {
  /** Approval requests raised by the chat's own stream: gate ids and file-card markers. */
  approvals: string[];
  /** Unity bridge requests this chat owns, as reported by `/mcp-pending`. */
  bridgeGates: string[];
  /** Same predicate as the sidebar's "awaiting approval". */
  awaiting: boolean;
  turnEnd: TurnEnd | null;
}

/**
 * Everything one conversation owns while it runs. Parallel chats (Phase 3):
 * a turn keeps streaming after the user opens another chat, so every write a
 * turn makes goes to ITS conversation's entry. There used to be one shared
 * copy of all of this, and a background turn wrote into whatever was on
 * screen (measured: A's answer under B, Stop in B aborting A).
 */
interface ConvRuntime {
  messages: Message[];
  // The list was read from the server here, so an empty list means an empty
  // chat and not "not read yet" (a frame that adds a message needs to know).
  loaded: boolean;
  loading: boolean;
  startedAt: number | null;
  workScope: { project: string | null; before: ReadonlySet<number> } | null;
  workSteps: readonly ToolCallEntry[];
  // Canlı aktivite: Claude'un o an ne yaptığı (düşünüyor/araç/subagent) + token sayacı.
  // Backend status event'lerinden beslenir; done/error/stop'ta temizlenir.
  activity: ChatActivity | null;
  // `null` means "no reading available", NOT "the context is empty". A truthy
  // `{percent: 0, estimated: true}` placeholder used to sit here and stayed put
  // when the context request failed, so a request that only ever errored was
  // drawn as a confident near-empty gauge. The gauge renders the unavailable
  // state itself (ControlPanel: `usage.noData`).
  contextUsage: ContextUsage | null;
  // Paralel araç çağrılarında (ör. Bash + Write, ya da iki Write) birden fazla
  // onay/soru aynı anda gelebilir. Tek state'te tutarsak ikincisi birincisini EZER
  // ve ezilen gate 300sn bekleyip tıkanır ("düşünüyor"da kalır). Bu yüzden bekleyen
  // ek onay/soruları kuyruğa alıp tek tek gösteririz; biri çözülünce sıradaki açılır.
  pendingCommand: PendingCommand | null;
  commandQueue: PendingCommand[];
  pendingQuestion: PendingQuestion | null;
  questionQueue: PendingQuestion[];
  // The chat owns every unanswered request. Only its screen projection changes on a switch.
  fileCards: { card: FileCard; set: FileSetter }[];
  // Unity MCP requests this chat owns that are still in `/mcp-pending`. The
  // cards themselves are rebuilt from the poll whenever the chat is on screen,
  // so only the ids are kept, for the sidebar's "awaiting approval". Not client
  // state for `hasClientState`: they are bound to no message, and the chat may
  // have been started by a renderer that has since reloaded.
  bridgeGates: string[];
  // Sequence number of the newest file card this chat's stream raised; 0 for
  // none. File cards have no gate id, and a card parked again when its chat
  // is left must not read as a new request.
  lastCard: number;
  turnEnd: TurnEnd | null;
  // A turn finished while another chat was on screen.
  unread: boolean;
  // That turn has not been re-read from the server yet (its ids are client
  // ids), so opening the chat shows the live copy instead of refetching.
  unsynced: boolean;
  // The list holds content the server copy lacks (an error bubble, a notice,
  // a slash card). Unlike `unsynced` this survives being opened and later
  // turns: only replacing the list from the server clears it.
  clientOnly: boolean;
  // Messages sent while a turn ran, oldest first; one goes out per clean
  // turn end. In memory only: an app restart loses them.
  queue: QueuedMessage[];
  // Set when a turn with a queue behind it was stopped or failed: the user
  // stopped for a reason, and after an error every queued turn could fail the
  // same way. Only "send next" / "send now" clear it.
  queuePaused: boolean;
}

const EMPTY_RUNTIME: ConvRuntime = {
  messages: [], loaded: false, loading: false, startedAt: null, workScope: null, workSteps: [], activity: null, contextUsage: null,
  pendingCommand: null, commandQueue: [], pendingQuestion: null, questionQueue: [],
  fileCards: [], bridgeGates: [], lastCard: 0, turnEnd: null,
  unread: false, unsynced: false, clientOnly: false, queue: [], queuePaused: false,
};

// Runtime key while no conversation is selected. Database ids start at 1.
const NO_CONV = 0;
const keyOf = (id: number | null | undefined) => id ?? NO_CONV;

// Ids for messages drawn before the server stores them. `Date.now()` alone
// repeats within a millisecond: two turns started in one shared the assistant
// id and the new turn's text landed in the old bubble too (Codex queueaudit,
// 28 Sep 2026). Server ids are small row numbers, so these never meet them.
let lastClientMsgId = 0;
const nextClientMsgId = () => (lastClientMsgId = Math.max(Date.now(), lastClientMsgId + 1));

// Client ids start at Date.now(); server ids are row numbers far below this.
const LIVE_ID_MIN = 1e12;

// Update the same queue position in the chat and, if present, on screen.
function replaceFileCard(entry: ConvRuntime['fileCards'][number], card: FileCard) {
  entry.set(current => current?.id === card.id ? card : current);
  return { ...entry, card };
}

const hasClientState = (r: ConvRuntime) =>
  r.loading || !!r.pendingCommand || !!r.pendingQuestion || r.fileCards.length > 0
  || r.unsynced || r.clientOnly || hasPendingDecision(r.messages);

const isAwaiting = (r: ConvRuntime) =>
  !!r.pendingCommand || !!r.pendingQuestion || r.fileCards.length > 0 || r.bridgeGates.length > 0;

/** What a turn the client starts by itself (AUTO-WAKE) borrows from the page. */
export type WakeArgs = {
  lang: string; genMode: GenerationMode; thinkingLevel: any;
  setPendingGenFiles: (v: any) => void; setPendingDelete: (v: any) => void;
};

export const useChat = (
  API: string,
  user: UserData | null,
  aiConfig: AIConfig,
  workspacePath: string | null,
  showToast: (msg: string, type: any) => void,
  refreshFileTree: () => void,
  suggestFilePath: (name: string) => string,
  // A phone switched a chat's model: the page re-reads what its picker shows,
  // for the chat on screen (null on the new-chat screen).
  onActiveChatModelChanged?: (convId: number | null) => void,
) => {
  const onActiveChatModelChangedRef = useRef(onActiveChatModelChanged);
  onActiveChatModelChangedRef.current = onActiveChatModelChanged;
  const workspaceStampRef = useRef<{ path: string; workspace: string | null } | null>(null);
  const workspacePathRef = useRef(workspacePath);
  workspacePathRef.current = workspacePath;
  useEffect(() => {
    workspaceStampRef.current = null;
    if (!workspacePath) return;
    let cancelled = false;
    void backendWorkspacePath(workspacePath).then(workspace => {
      if (!cancelled && workspacePathRef.current === workspacePath) {
        workspaceStampRef.current = { path: workspacePath, workspace };
      }
    }).catch(() => {
      if (!cancelled && workspacePathRef.current === workspacePath) workspaceStampRef.current = null;
    });
    return () => { cancelled = true; };
  }, [workspacePath]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const conversationsRef = useRef<Conversation[]>([]);
  conversationsRef.current = conversations;
  const [activeConvId, setActiveConvIdState] = useState<number | null>(null);
  // Stream loops, the Stop button and the wake channel outlive the render that
  // created them; they read the chat on screen from here, never from a closure.
  const activeConvIdRef = useRef<number | null>(null);
  // Bumped by every selection, so an async step that started before one can
  // tell it no longer decides what is on screen.
  const selectionRef = useRef(0);

  // Writes land in the ref first, so consecutive stream events see each
  // other's result in event order (the old per-field updaters needed
  // workarounds for React running them later); the state is the render copy.
  const runtimesRef = useRef<Record<number, ConvRuntime>>({});
  const [runtimes, setRuntimes] = useState<Record<number, ConvRuntime>>({});
  const rt = useCallback((id: number) => runtimesRef.current[id] ?? EMPTY_RUNTIME, []);
  const drawRef = useRef<{ at: number; timer?: ReturnType<typeof setTimeout> }>({ at: 0 });
  // `piece`: a piece of streamed text. The ref has it at once; the page draws it at most every
  // streamDraw.everyMs, together with what arrived meanwhile. Any other change draws at once.
  const patchConv = useCallback((id: number, fn: (r: ConvRuntime) => Partial<ConvRuntime>, piece = false, workEnd?: WorkEnd) => {
    const cur = runtimesRef.current[id] ?? EMPTY_RUNTIME;
    const patch = fn(cur);
    const next = { ...cur, ...patch };
    // A reload can replace the answer's id or compact it away. Only local cards
    // live here. Anchor each displaced card once, before later answers arrive.
    if (!piece && next.fileCards.length && (patch.messages || next.fileCards.length > cur.fileCards.length)) {
      const answers = next.messages.filter(m => m.role === 'assistant');
      let matches: Map<Message, number> | undefined;
      next.fileCards = next.fileCards.map(entry => {
        const { card } = entry;
        if (answers.some(m => m.id === card.messageId)) return entry;
        const old = cur.messages.find(m => m.id === card.messageId);
        matches ??= matchAnswers(cur.messages, next.messages);
        const index = old && matches.get(old);
        const target = index == null ? answers.at(-1) : next.messages[index];
        if (target) return replaceFileCard(entry, { ...card, messageId: target.id });
        // An empty reload has no other row where the decision could land.
        if (old && !next.messages.includes(old)) next.messages = [...next.messages, old];
        return entry;
      });
    }
    if (next.loading && !cur.loading) {
      next.startedAt = patch.startedAt ?? Date.now();
      next.workScope = patch.workScope ?? { project: workspacePathRef.current, before: new Set(cur.messages.map(m => m.id)) };
    } else if (!next.loading && cur.loading) {
      next.startedAt = null;
      next.workScope = null;
      next.workSteps = EMPTY_RUNTIME.workSteps;
    }
    const scope = next.workScope;
    if (!piece && patch.messages && scope) {
      next.workSteps = next.messages.flatMap(m => m.role === 'assistant' && !scope.before.has(m.id) ? m.tool_calls ?? [] : []);
    }
    runtimesRef.current = { ...runtimesRef.current, [id]: next };
    // Every way a turn can end passes here: its own stream, one followed from outside, Stop.
    if (cur.loading && !next.loading && id !== NO_CONV) {
      const started = cur.workScope;
      // A final server read can replace the live messages' ids and omit their steps.
      const turn = cur.messages.filter(m => !started?.before.has(m.id));
      const ending = next.messages.filter(m => !started?.before.has(m.id));
      chatWork.turnOver(id, turn, started?.project ?? null, workEnd ?? endOf(ending, !!patch.turnEnd?.failed));
    }
    const draw = drawRef.current;
    const wait = piece ? draw.at + streamDraw.everyMs - Date.now() : 0;
    // More than the whole wait means the clock was set back.
    if (wait > 0 && wait <= streamDraw.everyMs) {
      draw.timer ??= setTimeout(() => {
        drawRef.current = { at: Date.now() };
        setRuntimes(runtimesRef.current);
      }, wait);
      return;
    }
    clearTimeout(draw.timer);
    drawRef.current = { at: Date.now() };
    setRuntimes(runtimesRef.current);
  }, []);
  useEffect(() => () => clearTimeout(drawRef.current.timer), []);
  // A wake receipt can arrive before earlier frames on our own stream.
  // Remove the tag now, but split that stream only at its ordered receipt.
  const earlySplits = useRef(new Map<number, Map<string, QueuedMessage>>());
  const restoreUnknown = useCallback((convId: number, attempts: Set<string>) => {
    if (!rt(convId).queue.some(q => q.clientId && attempts.has(q.clientId))) return;
    // An unknown delivery is editable again. Automatic retry could send it twice.
    patchConv(convId, r => ({
      queue: r.queue.map(q => q.clientId && attempts.has(q.clientId)
        ? { ...unsend(q), restoredId: q.clientId } : q),
      queuePaused: true,
    }));
  }, [patchConv, rt]);
  const endSentTurn = useCallback((convId: number) => {
    earlySplits.current.delete(convId);
    patchConv(convId, r => ({
      queue: r.queue.map(q => q.state === 'sent' ? { ...q, turnEnded: true } : q),
    }));
  }, [patchConv]);
  const dropConv = useCallback((id: number) => {
    const { [id]: _gone, ...rest } = runtimesRef.current;
    runtimesRef.current = rest;
    setRuntimes(rest);
  }, []);

  const setActiveConvId = useCallback((id: number | null) => {
    const leaving = activeConvIdRef.current;
    selectionRef.current += 1;
    if (leaving !== id) {
      if (leaving) rt(leaving).fileCards.forEach(({ card, set }) => removeFileCard(set, card.id));
      if (id) rt(id).fileCards.forEach(({ card, set }) => set(card));
    }
    activeConvIdRef.current = id;
    setActiveConvIdState(id);
  }, [rt]);

  const screen = runtimes[keyOf(activeConvId)] ?? EMPTY_RUNTIME;
  const messages = screen.messages;
  const loading = screen.loading;
  const activity = screen.activity;
  const contextUsage = screen.contextUsage;
  const bgTasks = useBgTasks(activeConvId);

  const setMessages = useCallback((arg: SetArg<Message[]>) => {
    patchConv(keyOf(activeConvIdRef.current), r => ({ messages: resolveArg(arg, r.messages) }));
  }, [patchConv]);
  const setLoading = useCallback((arg: SetArg<boolean>) => {
    patchConv(keyOf(activeConvIdRef.current), r => ({ loading: resolveArg(arg, r.loading) }));
  }, [patchConv]);
  const setContextUsage = useCallback((arg: SetArg<ContextUsage | null>) => {
    patchConv(keyOf(activeConvIdRef.current), r => ({ contextUsage: resolveArg(arg, r.contextUsage) }));
  }, [patchConv]);
  const setPendingQuestion = useCallback((arg: SetArg<PendingQuestion | null>) => {
    patchConv(keyOf(activeConvIdRef.current), r => ({ pendingQuestion: resolveArg(arg, r.pendingQuestion) }));
  }, [patchConv]);

  // The exported command setter is the bridge path: `useMCPApproval` fills it
  // from `/mcp-pending`, and only with a request of the chat on screen (or one
  // from a backend that names no owner); it takes the card back out when that
  // chat is left. Cards from a chat's own SSE stream never go through here.
  const globalCommandRef = useRef<PendingCommand | null>(null);
  const [globalCommand, setGlobalCommand] = useState<PendingCommand | null>(null);
  const setPendingCommand = useCallback((arg: SetArg<PendingCommand | null>) => {
    globalCommandRef.current = resolveArg(arg, globalCommandRef.current);
    setGlobalCommand(globalCommandRef.current);
  }, []);
  const pendingCommand = globalCommand ?? screen.pendingCommand;

  // Called on every `/mcp-pending` poll. Only chats whose list changed are
  // written, so a steady poll does not re-render anything.
  const setBridgeGates = useCallback((gatesByConv: Record<number, string[]>) => {
    const same = (a: string[], b: string[]) => a.length === b.length && a.every((g, i) => g === b[i]);
    const ids = new Set([
      ...Object.keys(gatesByConv).map(Number),
      ...Object.entries(runtimesRef.current).filter(([, r]) => r.bridgeGates.length > 0).map(([k]) => Number(k)),
    ]);
    ids.forEach(id => {
      const next = gatesByConv[id] ?? [];
      if (!same(rt(id).bridgeGates, next)) patchConv(id, () => ({ bridgeGates: next }));
    });
  }, [patchConv, rt]);
  const pendingQuestion = screen.pendingQuestion;

  const [chatInput, setChatInput] = useState('');
  const [isCompacting, setIsCompacting] = useState(false);
  const [pendingFix, setPendingFix] = useState<{ data: any; messageId?: number; applied?: boolean } | null>(null);
  // The approval mode is global and lives in the backend (closed-loop.md §5):
  // external MCP clients carry no request, so a per-request field could never
  // make them auto. Until the backend answers, the UI shows Safe Auto - the safe side
  // (a fresh install then reads the backend's default; nothing is written here).
  const [generationMode, setGenerationModeState] = useState<GenerationMode>('balanced');
  const [editingId, setEditingId] = useState<number | null>(null);
  const [tempTitle, setTempTitle] = useState('');

  // A title editor whose chat left the list (deleted from another window) has
  // no input left to blur, and selectConversation would refuse every click.
  useEffect(() => {
    if (editingId != null && !conversations.some(c => c.id === editingId)) setEditingId(null);
  }, [conversations, editingId]);

  useEffect(() => {
    if (!API || !user?.sessionToken) return;
    let cancelled = false;
    (async () => {
      try {
        const res = await axios.get(`${API}/approval-mode`, {
          headers: { 'X-Session-Token': user.sessionToken },
        });
        let mode: GenerationMode = toGenerationMode(res.data?.mode);
        let legacy: string | null = null;
        try { legacy = window.localStorage.getItem(LEGACY_MODE_KEY); } catch { /* storage blocked */ }
        // One-time migration: the backend has never stored a mode, so the
        // renderer's old localStorage choice becomes the global one. Without a
        // valid old value nothing is written, so the backend's fresh-install
        // default stays unsaved and a later explicit choice is the first write.
        if (!res.data?.stored && (legacy === 'auto' || legacy === 'step') && ipc?.invoke) {
          // The old 'step' choice becomes Safe Auto, the mode that replaced it.
          const out = await ipc.invoke('approval-mode-set', legacy === 'auto' ? 'auto' : 'balanced', 'migrate');
          mode = toGenerationMode(out?.mode);
          legacy = null;
        }
        if (res.data?.stored || legacy === null) {
          try { window.localStorage.removeItem(LEGACY_MODE_KEY); } catch { /* storage blocked */ }
        }
        if (!cancelled) setGenerationModeState(mode);
      } catch {
        // 401 while the token is still the initial 'local'; the effect reruns
        // when the real token arrives.
      }
    })();
    return () => { cancelled = true; };
  }, [API, user?.sessionToken]);

  // A mode the backend now enforces, whoever set it (this window, or a phone):
  // show it and drop the in-chat cards it approved.
  const adoptGenerationMode = useCallback((applied: GenerationMode) => {
    setGenerationModeState(applied);
    // Only auto clears cards. A switch to balanced keeps them: the backend
    // approves only the MCP cards it can re-classify as routine, and an
    // in-chat card cannot be re-classified, so it stays pending (Burak, 27 Sep 2026).
    if (applied === 'auto') {
      // The backend approved every open card on the switch; drop the in-chat
      // ones - in every chat, since the mode is global.
      setPendingCommand(null);
      for (const id of Object.keys(runtimesRef.current)) {
        patchConv(Number(id), () => ({ pendingCommand: null, commandQueue: [] }));
      }
    }
  }, [patchConv, setPendingCommand]);

  // Writes go renderer -> Electron main -> backend: only main holds the UI
  // secret the backend demands, so model-run processes cannot flip the mode.
  const setGenerationMode = useCallback(async (mode: GenerationMode, source: 'chat' | 'settings' = 'chat') => {
    if (!ipc?.invoke) {
      showToast(cevir('mode.writeUnavailable'), 'error');
      return;
    }
    try {
      const out = await ipc.invoke('approval-mode-set', mode, source);
      if (out?.refused) {
        // The mode did not change; say why in the UI's language when the code is known.
        const refused = out.refused as { code?: string; message?: string; pids?: string };
        showToast(refused.code === 'agy_step_refused'
          ? cevir('mode.agyBalancedRefused', { pids: refused.pids || '?' })
          : cevir('mode.writeFailed', { hata: refused.message || String(refused.code) }), 'error');
        return;
      }
      adoptGenerationMode(toGenerationMode(out?.mode));
    } catch (e) {
      showToast(cevir('mode.writeFailed', { hata: e instanceof Error ? e.message : String(e) }), 'error');
    }
  }, [showToast, adoptGenerationMode]);

  // A phone changed the mode (`approval_mode_changed`): the backend has applied
  // it, so this window only shows it, as after its own switch.
  const applyModeChanged = useCallback((change: ModeChanged) => {
    adoptGenerationMode(change.mode);
    if (change.previous === change.mode && change.approvedPending === 0) return;
    const cihaz = stripBidi(phoneDeviceName(change.by) || '') || cevir('chat.phoneUnnamed');
    const mod = cevir(`mode.${change.mode}` as TKey);
    showToast(change.approvedPending > 0
      ? cevir('mode.changedByPhoneApproved', { cihaz, mod, sayi: change.approvedPending })
      : cevir('mode.changedByPhone', { cihaz, mod }), 'info');
  }, [adoptGenerationMode, showToast]);
  const applyModeChangedRef = useRef(applyModeChanged);
  applyModeChangedRef.current = applyModeChanged;

  // One controller per conversation: Stop in one chat must abort that chat's
  // stream only.
  const controllersRef = useRef<Map<number, AbortController>>(new Map());
  // The turn currently owning each conversation (a per-turn token from
  // `eventSeqRef`). A stopped or superseded stream loop checks it and stops
  // writing, so a late chunk of an old turn cannot touch the next turn's cards
  // or loading flag.
  const turnRef = useRef<Map<number, number>>(new Map());
  // The wake stream can beat even the first byte of the POST response.
  const ownTurnIds = useRef(new Map<number, string>());
  const drainQueueRef = useRef<(convId: number) => boolean>(() => false);
  const applyReceipt = useCallback((convId: number, frame: any, ordered = false) => {
    if (frame?.conversation_id != null && Number(frame.conversation_id) !== convId) return null;
    // Older sessions explicitly return a batch of unread injection attempts.
    if (frame?.type === 'user_injected_dropped' && Array.isArray(frame.client_ids)) {
      const dropped = new Set(frame.client_ids);
      if (!rt(convId).queue.some(q => !q.opening && q.clientId && dropped.has(q.clientId))) return null;
      patchConv(convId, r => ({
        queue: r.queue.map(q => !q.opening && q.clientId && dropped.has(q.clientId) ? unsend(q) : q),
      }));
      drainQueueRef.current(convId);
      return null;
    }
    if (frame?.type !== 'queued_consumed' && frame?.type !== 'queued_returned') return null;
    if (frame.type === 'queued_consumed' && frame.client_id && rt(convId).queue.some(q =>
      !q.state && q.queueId === frame.queue_id && q.restoredId === frame.client_id)) {
      patchConv(convId, r => ({
        queue: r.queue.filter(q => q.queueId !== frame.queue_id || q.restoredId !== frame.client_id),
      }));
      return null;
    }
    const item = rt(convId).queue.find(q => q.state === 'sent' &&
      q.queueId === frame.queue_id && q.clientId === frame.client_id);
    const early = earlySplits.current.get(convId);
    if (!item) {
      const split = early?.get(frame.client_id);
      if (!ordered || frame.type !== 'queued_consumed' || !split || split.queueId !== frame.queue_id) return null;
      early!.delete(frame.client_id);
      return split;
    }
    if (frame.type === 'queued_returned') {
      patchConv(convId, r => ({
        // A live stream can race a still-pending submission. Retain the
        // identity until the end-of-turn replay checks it before draining.
        queue: r.queue.map(q => q.id === item.id
          ? { ...unsend(q), restoredId: !q.opening && !q.turnEnded && q.submitted ? q.clientId : undefined }
          : q),
        // A refused opening turn needs explicit retry, never a drain loop.
        queuePaused: r.queuePaused || !!item.opening,
      }));
      if (!item.opening) drainQueueRef.current(convId);
      return null;
    }
    const opening = item.opening;
    patchConv(convId, r => ({
      queue: r.queue.filter(q => q.id !== item.id),
      ...(opening ? { messages: r.messages.flatMap(m =>
        m.id === opening.assistantId ? [opening.user, m] : [m]) } : {}),
    }));
    if (opening || item.turnEnded) return null;
    if (ordered) return item;
    if (turnRef.current.has(convId)) {
      const splits = early ?? new Map<string, QueuedMessage>();
      splits.set(frame.client_id, item);
      earlySplits.current.set(convId, splits);
    }
    return null;
  }, [patchConv, rt]);

  const replayQueue = useCallback(async (convId: number, expired?: Set<string>) => {
    const sent = rt(convId).queue.filter(q => q.state === 'sent' || q.restoredId);
    if (!sent.length) return;
    try {
      const { data } = await axios.get(`${API}/conversations/${convId}/turn-events?queue_only=true`, { timeout: 10000 });
      if (Array.isArray(data?.queue_events)) {
        for (const frame of data.queue_events) applyReceipt(convId, frame);
        if (Array.isArray(data.queue_pending)) {
          // Only touch attempts present when this snapshot was requested.
          const pending = new Set<string>(data.queue_pending);
          restoreUnknown(convId, new Set(sent.flatMap(q =>
            q.clientId && (q.submitted || expired?.has(q.clientId)) && !pending.has(q.clientId) ? [q.clientId] : [])));
          const renew = new Set(sent.flatMap(q => {
            const id = q.restoredId ?? q.clientId;
            return id && pending.has(id) && (q.restoredId || expired?.has(id)) ? [id] : [];
          }));
          if (renew.size && rt(convId).queue.length) {
            const now = Date.now();
            patchConv(convId, r => ({
              queue: r.queue.map(q => {
                if (q.restoredId && renew.has(q.restoredId)) {
                  return { ...q, state: 'sent', submitted: true, turnEnded: true, sentAt: now,
                    clientId: q.restoredId, restoredId: undefined };
                }
                return q.clientId && renew.has(q.clientId) ? { ...q, sentAt: now } : q;
              }),
            }));
          }
          return;
        }
      }
    } catch { /* Never auto-retry an attempt whose status is unavailable. */ }
    if (sent.some(q => q.restoredId) && rt(convId).queue.some(q => q.restoredId)) {
      patchConv(convId, () => ({ queuePaused: true }));
    }
    if (expired) restoreUnknown(convId, expired);
  }, [API, applyReceipt, patchConv, restoreUnknown, rt]);
  // Only an outstanding provider decision can renew the deadline.
  const nextExpiry = Object.values(runtimes).reduce((earliest, r) =>
    r.queue.reduce((t, q) => Math.min(t, revertAt(q)), earliest), Infinity);
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return;
    const timer = setTimeout(() => {
      const cutoff = Math.max(nextExpiry, Date.now());
      for (const [id, r] of Object.entries(runtimesRef.current)) {
        const expired = r.queue.flatMap(q => revertAt(q) <= cutoff && q.clientId ? [q.clientId] : []);
        if (expired.length) void replayQueue(Number(id), new Set(expired));
      }
    }, Math.max(0, nextExpiry - Date.now()));
    return () => clearTimeout(timer);
  }, [nextExpiry, replayQueue]);
  const markSubmitted = useCallback((convId: number, clientId: string) => {
    const item = rt(convId).queue.find(q => q.clientId === clientId);
    if (!item) return;
    patchConv(convId, r => ({
      queue: r.queue.map(q => q.clientId === clientId ? { ...q, submitted: true } : q),
    }));
    if (item.turnEnded) void replayQueue(convId);
  }, [patchConv, replayQueue, rt]);
  const eventSeqRef = useRef(0);
  // AUTO-WAKE: arguments needed to start a turn that this hook does NOT own
  // (language, generation mode, thinking level, and two card setters live in
  // the page component). Since a wake turn starts without user input, it
  // borrows them from the last real send; if there was no send yet, no wake
  // happens — making up a missing argument would mean starting a turn in a
  // mode the user never chose.
  const lastSendArgsRef = useRef<WakeArgs | null>(null);
  // The same arguments as the page currently shows them (`setWakeDefaults`),
  // so a note can wake a chat before the user has sent anything this session.
  const wakeDefaultsRef = useRef<WakeArgs | null>(null);
  // Phone messages that arrived before the page handed over its choices; sent
  // as soon as it does (`deliverRemote`).
  const flushRemoteRef = useRef<() => void>(() => {});
  const setWakeDefaults = useCallback((args: WakeArgs | null) => {
    wakeDefaultsRef.current = args;
    if (args) flushRemoteRef.current();
  }, []);

  // Only the newest list request may write the list: an older answer was read
  // before a later hide, unhide or branch and would undo it. A local change
  // bumps this too, so reads already in flight cannot overwrite it.
  const listSeqRef = useRef(0);
  // Hide/unhide requests the server may not have stored yet; laid over any
  // list read while they are in flight. The token tells overlapping requests
  // for the same chat apart.
  const pendingHiddenRef = useRef(new Map<number, { hidden: boolean; token: number }>());
  // One chat's hide/unhide PUTs go out one after another: sent in parallel, an
  // older hide could be stored after a newer reopen (Codex verifyf).
  const hiddenWritesRef = useRef(new Map<number, Promise<unknown>>());
  // AI titles pushed by the server, with the newest list request started when
  // each arrived: a read started before a title was written carries the old
  // one and must not put it back. Bumping listSeqRef instead would also drop
  // that read's other news, e.g. a chat just created.
  const liveTitlesRef = useRef(new Map<number, { title: string; seq: number }>());
  // Chats renamed by hand here, renames in flight included. Laid over every
  // list read: one answered before the rename was stored, or from a backend
  // that sends no title_source, must not unmark the chat.
  const userTitledRef = useRef(new Set<number>());
  // Overlapping renames of one chat share one window: the state before the
  // first began, how many are in flight, whether any succeeded. Per-call
  // rollback let an older failed rename unmark a newer successful one, so a
  // late AI title frame replaced it (Codex eveverify, 27 Sep 2026); a per-call
  // "latest token" rule is not enough either, as the second rename's saved
  // state is the first one's mark and two failures would leave the chat marked.
  const renameWindowsRef = useRef(new Map<number, {
    pending: number; succeeded: boolean; before: Conversation['title_source']; wasMarked: boolean;
  }>());

  // False when this read put no list on screen: it failed, or a newer read overtook it.
  const fetchConversations = useCallback(async (userId: number): Promise<boolean> => {
    if (!API) return false;
    const seq = ++listSeqRef.current;
    try {
      const res = await axios.get(`${API}/conversations/${userId}`);
      if (seq !== listSeqRef.current) return false;
      const pending = pendingHiddenRef.current;
      const titles = liveTitlesRef.current;
      const userTitled = userTitledRef.current;
      let list = !Array.isArray(res.data) || pending.size === 0 ? res.data
        : res.data.map((c: Conversation) => (pending.has(c.id) ? { ...c, hidden: pending.get(c.id)!.hidden } : c));
      if (Array.isArray(list) && userTitled.size > 0) {
        list = list.map((c: Conversation) => (userTitled.has(c.id) ? { ...c, title_source: 'user' } : c));
      }
      if (Array.isArray(list) && titles.size > 0) {
        list = list.map((c: Conversation) => {
          const live = titles.get(c.id);
          return live && live.seq >= seq && c.title_source !== 'user' ? { ...c, title: live.title } : c;
        });
        for (const [id, live] of titles) if (live.seq < seq) titles.delete(id);
      }
      setConversations(list);
      return true;
    } catch (err) { console.error("Sohbet listesi hatası:", err); return false; }
  }, [API]);

  // The server never writes an AI title over a user title, so a frame for a
  // user-titled chat left before the rename and is stale; applied, it showed
  // the old AI title until the next list read (Codex eveaudit, 27 Sep 2026).
  const applyServerTitle = useCallback((convId: number, title: unknown) => {
    if (!Number.isSafeInteger(convId) || convId <= 0 || typeof title !== 'string' || !title.trim()) return;
    if (userTitledRef.current.has(convId)
      || conversationsRef.current.some(c => c.id === convId && c.title_source === 'user')) return;
    liveTitlesRef.current.set(convId, { title, seq: listSeqRef.current });
    setConversations(prev => (prev.some(c => c.id === convId && c.title !== title && c.title_source !== 'user')
      ? prev.map(c => (c.id === convId ? { ...c, title } : c))
      : prev));
  }, []);

  // Göstergeyi backend'den TAZELE. Burada bir kopya formül vardı (chars/200k) ve
  // backend'deki asıl formülle sessizce ayrışabiliyordu — aynı kuralın iki
  // bağımsız metni. Artık tek kaynak `GET .../context-usage`.
  const refreshContextUsage = useCallback(async (convId: number) => {
    if (!API) return;
    try {
      const res = await axios.get(`${API}/conversations/${convId}/context-usage`);
      patchConv(convId, () => ({ contextUsage: res.data }));
    } catch (err) {
      // Keeping the previous reading would attribute a number to a request that
      // failed; falling back to zero would invent one. Only `null` says what
      // actually happened — we do not know.
      patchConv(convId, () => ({ contextUsage: null }));
      console.error('Bağlam göstergesi hatası:', err);
    }
  }, [API, patchConv]);

  // `/context` raporu geldiğinde göstergeyi TAHMİNDEN gerçek sayıya çevir.
  // Kaba tahmin (harf/200k) modele giden bağlamın en hacimli parçalarını
  // görmüyor; bu metin ise modelin kendi bildirdiği doluluk.
  const applyContextReport = useCallback((text: string) => {
    const r = parseContextReport(text);
    if (!r) return;
    setContextUsage(prev => ({
      ...prev,
      // `prev` is null until the first successful reading; the report itself
      // carries no message count, so the field needs a base that is a number.
      message_count: prev?.message_count ?? 0,
      percent: Math.round(r.pct),
      should_compact: r.pct >= 85,
      estimated: false,
      real: { used: r.used, total: r.total, model: r.model },
    }));
  }, [setContextUsage]);

  const fetchMessages = useCallback(async (convId: number) => {
    if (!API) return;
    try {
      const res = await axios.get(`${API}/conversations/${convId}/messages`);
      // A turn that started while this request was out owns the list now: the
      // server copy has neither its placeholder nor its streamed text yet.
      const current = rt(convId);
      // A stored copy can still be empty when a bridge decision has already arrived.
      const waitingForStore = !res.data?.length && current.messages.some(m => decisionsOf(m.id).length);
      if (!current.loading && !current.fileCards.length && !hasPendingDecision(current.messages) && !waitingForStore) {
        const f = followsRef.current.get(convId);
        patchConv(convId, r => ({
          messages: f?.helpers.size ? followedRows(f, r.messages, res.data) : keepLiveFacts(r.messages, res.data),
          loaded: true, unsynced: false, clientOnly: false,
        }));
      }
      await replayQueue(convId);
      await refreshContextUsage(convId);
    } catch (err) { console.error("Mesaj hatası:", err); }
  }, [API, patchConv, refreshContextUsage, replayQueue, rt]);

  // Optimistic: the tab moves at once and moves back if the server refuses.
  // Either way the list is read again afterwards, so the server's state wins.
  const setBranchHidden = useCallback(async (convId: number, hidden: boolean) => {
    if (!API) return false;
    const mark = (h: boolean) =>
      setConversations(prev => prev.map(c => (c.id === convId ? { ...c, hidden: h } : c)));
    const pending = pendingHiddenRef.current;
    const token = ++listSeqRef.current;
    pending.set(convId, { hidden, token });
    mark(hidden);
    const settle = () => {
      const latest = pending.get(convId)?.token === token;
      if (latest) pending.delete(convId);
      return latest;
    };
    const writes = hiddenWritesRef.current;
    const write = (writes.get(convId) ?? Promise.resolve())
      .catch(() => undefined)
      .then(() => axios.put(`${API}/conversations/${convId}/hidden`, { hidden }));
    writes.set(convId, write);
    try {
      await write;
      settle();
      return true;
    } catch (err) {
      // A later request for the same chat owns its state; do not roll it back.
      if (settle()) mark(!hidden);
      showToast(apiHataMesaji(err, cevir('branch.hideFailed')), 'error');
      return false;
    } finally {
      if (writes.get(convId) === write) writes.delete(convId);
      if (user) void fetchConversations(user.id);
    }
  }, [API, fetchConversations, showToast, user]);

  // The screen moves here unconditionally; `selectConversation` is the user's
  // click and is refused while a sidebar title is being edited. A handoff
  // after delete, close or branch must not be refused, or the screen is left
  // empty while the chat it should show still exists (Codex tabaudit).
  const openConversation = useCallback(async (conv: Conversation) => {
    // Every way into a chat (closed-branches menu, notification click) lands
    // here. Not awaited: the tab does not depend on it, since the chat on
    // screen is always drawn as a tab (familyOf's activeId), so a failed
    // unhide cannot leave it tabless.
    const listed = conversationsRef.current.find(c => c.id === conv.id) ?? conv;
    if (isBranchIn(conversationsRef.current, listed) && listed.hidden) void setBranchHidden(conv.id, false);
    setActiveConvId(conv.id);
    // Switching never cancels anything. A chat whose client copy holds more
    // than the server's (a running turn, an open card bound to a client
    // message id, a background turn not yet synced) is shown as it is;
    // refetching would replace the live list and orphan its cards.
    const r = rt(conv.id);
    if (hasClientState(r)) {
      patchConv(conv.id, () => ({ unread: false, unsynced: false }));
      return;
    }
    // Nothing has been measured for the new conversation yet — the previous
    // conversation's reading must not carry over, and a zero placeholder would
    // be a claim about a conversation we have not looked at.
    patchConv(conv.id, () => ({ contextUsage: null, unread: false }));
    await fetchMessages(conv.id);
    // No wake notification is owed for a turn already in progress.
    if (API) await turnLiveRef.current.pull(conv.id);
  }, [API, fetchMessages, patchConv, rt, setActiveConvId, setBranchHidden]);

  const selectConversation = useCallback(async (conv: Conversation) => {
    if (editingId) return;
    await openConversation(conv);
  }, [editingId, openConversation]);

  // `next` picks the chat to open when the one on screen is deleted; it runs
  // after the delete, against the list as it stands then. None: empty screen.
  const removeConversation = useCallback(async (
    convId: number, confirmText: string,
    next: () => Conversation | null = () => null, failKey?: TKey,
  ) => {
    if (!user) return false;
    if (!(await confirmDialog(confirmText))) return false;
    try {
      const res = await axios.delete(`${API}/conversations/${convId}`);
      // Deleting a root takes its branches with it; an older backend does not
      // list them, and then only the chat itself is known to be gone.
      const listed = res?.data?.deleted_ids;
      const ids = Array.from(new Set([convId,
        ...(Array.isArray(listed) ? listed.map(Number).filter(Number.isSafeInteger) : [])]));
      for (const id of ids) {
        rt(id).fileCards.forEach(({ card, set }) => removeFileCard(set, card.id));
        // Clearing the turn first makes a still-running loop stop writing, so
        // the deleted chat's entry is not recreated by a late chunk.
        turnRef.current.delete(id);
        ownTurnIds.current.delete(id);
        const follow = followsRef.current.get(id);
        if (follow?.retry) clearTimeout(follow.retry);
        followsRef.current.delete(id);
        earlySplits.current.delete(id);
        controllersRef.current.get(id)?.abort();
        controllersRef.current.delete(id);
        forgetDecisions(rt(id).messages.map(message => message.id));
        dropConv(id);
        dropChatBrowser(id);
        // Its browser tab goes with it; a failure only leaves an idle tab behind.
        Promise.resolve(ipc?.invoke?.('browser-live', { op: 'close', conversationId: id })).catch(() => {});
      }
      const target = activeConvIdRef.current != null && ids.includes(activeConvIdRef.current)
        ? next() : undefined;
      if (target !== undefined) {
        setActiveConvId(null);
        if (target && !ids.includes(target.id)) void openConversation(target);
      }
      setConversations(prev => prev.filter(c => !ids.includes(c.id)));
      fetchConversations(user.id);
      return true;
    } catch (err) {
      console.error("Sohbet silme hatası:", err);
      if (failKey) showToast(apiHataMesaji(err, cevir(failKey)), 'error');
      return false;
    }
  }, [API, dropConv, fetchConversations, openConversation, rt, setActiveConvId, showToast, user]);

  const deleteConversation = useCallback(async (e: React.MouseEvent, convId: number) => {
    e.stopPropagation();
    await removeConversation(convId, cevir('chat.deleteConfirm'));
  }, [removeConversation]);

  // Tab menu: deletes this branch only (the backend leaves the root and its
  // other branches alone). The tab on screen moves to its left neighbour.
  const deleteBranch = useCallback(async (convId: number) => {
    const list = conversationsRef.current;
    const conv = list.find(c => c.id === convId);
    if (!conv || !isBranchIn(list, conv)) return false;
    return removeConversation(convId, cevir('branch.deleteConfirm'),
      () => leftTabOf(conversationsRef.current, convId, activeConvIdRef.current), 'branch.deleteFailed');
  }, [removeConversation]);

  // Title is sent as typed; only an all-blank one is refused.
  const renameConversation = useCallback(async (convId: number, title: string) => {
    if (!API || !title.trim()) return false;
    // Marked before the PUT, so a title frame arriving while it is in flight
    // is dropped too.
    const windows = renameWindowsRef.current;
    let win = windows.get(convId);
    if (!win) {
      win = {
        pending: 0, succeeded: false,
        before: conversationsRef.current.find(c => c.id === convId)?.title_source,
        wasMarked: userTitledRef.current.has(convId),
      };
      windows.set(convId, win);
    }
    const w = win;
    w.pending += 1;
    const markSource = (source: Conversation['title_source']) =>
      setConversations(prev => prev.map(c => (c.id === convId ? { ...c, title_source: source } : c)));
    userTitledRef.current.add(convId);
    markSource('user');
    try {
      await axios.put(`${API}/conversations/${convId}`, { title });
      w.succeeded = true;
      liveTitlesRef.current.delete(convId);
      setConversations(prev => prev.map(c => (c.id === convId ? { ...c, title, title_source: 'user' } : c)));
      if (user) void fetchConversations(user.id);
      return true;
    } catch (err) {
      if (w.pending === 1 && !w.succeeded) {
        if (!w.wasMarked) userTitledRef.current.delete(convId);
        markSource(w.before);
        // A frame dropped during the failed attempt was a real title; re-read it.
        if (user) void fetchConversations(user.id);
      }
      console.error("Yeniden adlandırma hatası:", err);
      showToast(apiHataMesaji(err, cevir('chat.renameFailed')), 'error');
      return false;
    } finally {
      if (--w.pending === 0) windows.delete(convId);
    }
  }, [API, fetchConversations, showToast, user]);

  const saveRename = useCallback(async (convId: number) => {
    if (!tempTitle.trim()) { setEditingId(null); return; }
    if (await renameConversation(convId, tempTitle)) setEditingId(null);
  }, [renameConversation, tempTitle]);

  const createNewConversation = useCallback(async (title?: string) => {
    const baslik = title ?? cevir('sidebar.newChat');
    if (!user || !API) return null;
    const selection = selectionRef.current;
    try {
      const stamp = workspaceStampRef.current;
      const workspace = stamp?.path === workspacePathRef.current ? stamp.workspace : null;
      const res = await axios.post(`${API}/conversations`, {
        user_id: user.id, title: baslik,
        ...(typeof workspace === 'string' && workspace ? { workspace } : {}),
      });
      await fetchConversations(user.id);
      patchConv(res.data.id, () => ({ ...EMPTY_RUNTIME }));
      // A chat the user opened while this was in flight stays on screen; the
      // new chat still exists and is returned to the caller (a send from the
      // empty screen keeps it as its target).
      if (selectionRef.current === selection || activeConvIdRef.current === null) {
        setActiveConvId(res.data.id);
      }
      return res.data.id;
    } catch (err) { console.error("Yeni sohbet hatası:", err); return null; }
  }, [API, fetchConversations, patchConv, setActiveConvId, user]);

  // "Branch from now": the server copies the source chat's text history into a
  // new chat under the same root. A chat mid-turn or waiting on a card is
  // refused here as the server would (409), since the copy would cut the turn.
  const branchConversation = useCallback(async (sourceId: number) => {
    if (!user || !API) return null;
    const src = rt(sourceId);
    if (src.loading || isAwaiting(src)) {
      showToast(cevir('branch.busy'), 'error');
      return null;
    }
    const selection = selectionRef.current;
    try {
      const res = await axios.post(`${API}/conversations/${sourceId}/branch`);
      const created = res.data as Conversation;
      setConversations(prev => (prev.some(c => c.id === created.id) ? prev : [...prev, created]));
      // Started now so it supersedes list reads made before the server had it.
      void fetchConversations(user.id);
      // A chat the user opened meanwhile stays on screen; the tab still appears.
      if (selectionRef.current === selection) await openConversation(created);
      return created.id;
    } catch (err: any) {
      const fallback = err?.response?.status === 409 ? 'branch.busy' : 'branch.failed';
      showToast(apiHataMesaji(err, cevir(fallback)), 'error');
      return null;
    }
  }, [API, fetchConversations, openConversation, rt, showToast, user]);

  // Closing a tab hides the branch; nothing is deleted and a running turn
  // keeps running. Closing the tab on screen moves to its left neighbour.
  const closeBranch = useCallback(async (convId: number) => {
    const list = conversationsRef.current;
    const conv = list.find(c => c.id === convId);
    if (!conv || !isBranchIn(list, conv)) return false;
    if (activeConvIdRef.current === convId) {
      const next = leftTabOf(list, convId, convId);
      if (next) void openConversation(next);
    }
    return setBranchHidden(convId, true);
  }, [openConversation, setBranchHidden]);

  // A turn that finished off screen is re-read from the server once, so its
  // ids and persisted content line up. Only called for a clean finish with
  // nothing client-only on it: the server list carries no notices, error
  // bubbles or slash cards, and re-iding the list would orphan an open card.
  const syncFinished = useCallback(async (convId: number) => {
    const notSyncable = (r: ConvRuntime) =>
      !r.unsynced || r.clientOnly || r.loading || !!r.pendingCommand || !!r.pendingQuestion
      || r.fileCards.length > 0 || hasPendingDecision(r.messages);
    if (!API || notSyncable(rt(convId))) return;
    try {
      const res = await axios.get(`${API}/conversations/${convId}/messages`);
      // Opened in the meantime (the user is reading the live copy) or a new
      // turn started: the server copy would replace what is being looked at.
      if (notSyncable(rt(convId))) return;
      patchConv(convId, r => ({ messages: keepLiveFacts(r.messages, res.data), loaded: true, unsynced: false }));
      await refreshContextUsage(convId);
    } catch {
      // The live copy stays; opening the chat shows it.
    }
  }, [API, patchConv, refreshContextUsage, rt]);

  // Set once `injectQueued` exists: hands a queued message to the running turn.
  const injectQueuedRef = useRef<(convId: number, itemId: number) => Promise<boolean>>(async () => false);
  const sendMessage = useCallback(async (
    messageContent: string, 
    code: string, 
    lang: string, 
    genMode: GenerationMode, 
    thinkingLevel: ThinkingLevel,
    setPendingGenFiles: (val: any) => void,
    setPendingDelete: (val: any) => void,
    images?: string[],
    ultracode: boolean = false,    // Claude-only; mesaja keyword enjekte edilir
    videos?: any[],                // [{kind:'path',path} | {kind:'url',url}] → converted to frames by the backend
    // 'wake' = a turn the client starts BY ITSELF once a background job finishes.
    // The backend stores this with the `system` role and runs the consecutive-wake counter.
    origin: 'user' | 'wake' = 'user',
    // The wake channel names its own conversation; a user send goes to the chat on screen.
    targetOverride?: number,
    // The composer's text before the page inlined attached files; kept only
    // if this send has to wait in the queue.
    draft?: string,
    // Set for a message written on a paired phone (remote control).
    remote?: RemoteOrigin,
    // Set when a queued message is sent: the chips it was queued with (the composer's belong to the next message).
    queuedChips?: readonly BrowserChip[],
    files?: UserFileAttachment[],
    onDispatch?: (sizeError?: PhoneChatSizeError) => void,
    queued?: QueuedMessage,
    source?: 'crew',
  ) => {
    if (!user || !API) return;
    if (files && files.length > 10) {
      showToast(cevir('composer.fileRemoveOverLimit'), 'warning');
      return;
    }
    const requested = targetOverride ?? activeConvIdRef.current;
    const fromComposer = origin === 'user' && source !== 'crew';
    // Queued messages carry their own chips, and Ekip leaves the composer's chips in place.
    const chips = fromComposer && !remote ? (queuedChips ?? takeBrowserChips(requested)) : [];
    const slot = rt(keyOf(requested));
    const onPhone = isRemotePage();
    const turnId = queueKey();
    const requestFields = (convId: number) => ({
      turn_id: turnId,
      conversation_id: convId, language: lang, user_id: user.id, editor_code: code || '',
      // Older backends derive use_thinking from thinking_level. The full effort goes in effort_level.
      thinking_level: thinkingLevel === 'off' || ['low', 'medium', 'high'].includes(thinkingLevel)
        ? thinkingLevel : 'medium',
      generation_mode: genMode, generation_confirmed: false, effort_level: thinkingLevel,
      ultracode: !!ultracode, origin,
      ...(queued ? { queue_id: queued.queueId, client_id: queued.clientId } : {}),
    });
    const browserContext = formatBrowserContext(chips);
    const messageWithContext = browserContext
      ? (messageContent.trim() ? `${messageContent}\n\n${browserContext}` : browserContext)
      : messageContent;
    // Only THIS chat's running turn blocks a send; other chats run independently.
    if (slot.loading) {
      // Owner: a message typed while the agent runs must not stop the turn;
      // it waits and goes out when the turn ends.
      if (origin === 'user') {
        if (onPhone) {
          const content = { message: messageWithContext, images, videos, files };
          const size = new Blob([serializeChatRequest(content, requestFields(requested ?? 0))]).size;
          if (size > UPLOAD_TOTAL_MAX) {
            addBrowserChips(requested, chips);
            const reason = phoneChatSizeError(size, content);
            if (onDispatch) onDispatch(reason);
            else showToast(cevir(reason), 'warning');
            return;
          }
        }
        const item: QueuedMessage = {
          id: ++eventSeqRef.current, queueId: queueKey(), text: messageContent, draft: draft ?? messageContent,
          code, lang, genMode, thinkingLevel, setPendingGenFiles, setPendingDelete,
          images, videos, files, ultracode, remote, ...(chips.length > 0 ? { chips } : {}),
        };
        patchConv(keyOf(requested), r => ({ queue: [...r.queue, item] }));
        if (fromComposer && targetOverride == null && !onDispatch) setChatInput('');
        onDispatch?.();
        // Terminal Claude Code: a message typed while Claude works reaches it
        // at the next tool boundary of the same turn, without stopping it.
        if (requested != null && requested === activeConvIdRef.current) void injectQueuedRef.current(requested, item.id);
      }
      return;
    }
    // A wake never jumps a queued user message (see `startWake`).
    if (origin === 'wake' && unsentOf(slot.queue).length > 0) return;
    messageContent = messageWithContext;
    patchConv(keyOf(requested), () => ({ loading: true }));
    if (origin === 'user') {
      lastSendArgsRef.current = { lang, genMode, thinkingLevel, setPendingGenFiles, setPendingDelete };
    }

    let created: number | null = null;
    if (!requested) {
      // The no-conversation slot held `loading` only to refuse a double send
      // while the conversation is being created; anything queued there in
      // that window belongs to the new chat.
      created = await createNewConversation();
      const { queue: waiting, startedAt, workScope } = rt(NO_CONV);
      patchConv(NO_CONV, () => ({ loading: false, ...(created ? { queue: [] } : { queuePaused: waiting.length > 0 }) }));
      if (!created) { addBrowserChips(requested, chips); return; }
      patchConv(created, r => ({ loading: true, startedAt, workScope, queue: [...waiting, ...r.queue] }));
    }
    const targetConvId: number = requested || created!;
    // A user message hands the chat's browser tab back to the agent (a queued one does the
    // same when it is drained, since the drain sends it through here).
    if (origin === 'user') {
      try {
        // Notes from one tab make that tab the agent's: it is selected before the release adopts the selection.
        const released = releaseBrowser(targetConvId, notesTab(chips));
        if (chips.length > 0) {
          await withinMs(released, RELEASE_WAIT_MS);
          // The picture is taken while the notes' frames and pins are still drawn; the pins of the sent notes go after it.
          // The backend refuses more than MAX_MESSAGE_IMAGES: the user's own pictures come first, the agent tab's shot next.
          const shots = (await withinMs(captureNoteShots(targetConvId, chips), CAPTURE_WAIT_MS)) ?? [];
          const room = Math.max(0, MAX_MESSAGE_IMAGES - (images?.length ?? 0));
          if (shots.length > 0 && room > 0) images = [...(images ?? []), ...shots.slice(0, room)];
        }
      } catch { /* the send must not depend on the browser */ }
    }
    // Yeni tur: bu sohbetin önceki turundan kalmış bekleyen onay/soru ve
    // kuyruklarını temizle - yalnız bu sohbetin; başka sohbetin kartı onun.
    patchConv(targetConvId, () => ({
      pendingCommand: null, commandQueue: [], pendingQuestion: null, questionQueue: [],
      unread: false, unsynced: false,
    }));
    const updateMessages = (fn: (prev: Message[]) => Message[], piece = false) =>
      patchConv(targetConvId, r => ({ messages: fn(r.messages) }), piece);
    const onScreen = () => activeConvIdRef.current === targetConvId;
    // A response and its done event share an offer, even after it has closed.
    let createOffer: { messageId: number; id: string } | undefined;
    const offerFile = (request: FileRequest) => {
      const chat = rt(targetConvId);
      // Stop can end the stream while read-file is pending. Deletion drops the answer too.
      if (!ownsTurn() && !chat.messages.some(m => m.id === request.messageId)) return;
      if ('files' in request && createOffer?.messageId === request.messageId) {
        const entry = chat.fileCards.find(e => e.card.id === createOffer.id);
        if (!entry) return;
        // The user could have acted during the replacement's own IPC reads.
        const { busy, results, current } = entry.card.progress.read();
        if (busy || results.length) return;
        if (!request.files.length) { entry.card.close?.(); return; }
        if (current >= request.files.length) entry.card.progress.update({ current: 0 });
        const updated = replaceFileCard(entry, { ...entry.card, files: request.files });
        patchConv(targetConvId, r => ({ fileCards: r.fileCards.map(e => e === entry ? updated : e) }));
        return;
      }
      const set: FileSetter = 'files' in request ? setPendingGenFiles : setPendingDelete;
      const card = fileCard(request);
      if ('files' in request) createOffer = { messageId: request.messageId, id: card.id };
      card.close = () => {
        if (!rt(targetConvId).fileCards.some(entry => entry.card.id === card.id)) return false;
        removeFileCard(set, card.id);
        patchConv(targetConvId, r => ({
          fileCards: r.fileCards.filter(entry => entry.card.id !== card.id),
          // Keep the live answer for the first return after an off-screen decision.
          unsynced: r.unsynced || !onScreen(),
        }));
        return true;
      };
      if (onScreen()) set(card);
      patchConv(targetConvId, r => ({ fileCards: [...r.fileCards, { card, set }], lastCard: ++eventSeqRef.current }));
    };
    // Anything the server copy will not carry (notice, error text, slash card)
    // makes an off-screen refresh lossy; then the live copy is kept instead.
    let lossy = !!remote;
    let finishedCleanly = false;
    let errored = false;

    const userMsg: Message = { 
      id: nextClientMsgId(),
      role: origin === 'wake' ? 'system' : 'user', 
      content: messageContent, 
      smells: [], 
      timestamp: new Date().toISOString(),
      images: images,
      ...(remote ? { source: remote.kind ?? 'phone', sourceDevice: remote.device } : {}),
    };
    if (!queued?.clientId) updateMessages(prev => [...prev, userMsg]);
    // The message box holds the user's draft for the chat on screen; a wake
    // turn (possibly of a chat in the background) never typed into it.
    if (fromComposer && targetOverride == null && !onPhone) setChatInput('');

    // Özel kart render edilen slash komutları → asistan mesajını etiketle.
    //   /usage   → Claude (Claude Code) + Codex (app-server rateLimits kartı)
    //   /context → yalnızca Claude (Codex/agy'de yok)
    // NOT: /cost bu Claude Code sürümünde YOK (abonelikte session cost /usage'a dahil).
    const _trimmed = messageContent.trim().toLowerCase();
    const _m = (aiConfig?.model_name || '').toLowerCase();
    const _isSub = aiConfig?.provider_type === 'subscription';
    const _isCodex = _isSub && _m.startsWith('gpt-');
    const _isClaude = _isSub && !_m.startsWith('gpt-') && !(_m.startsWith('gemini') || _m.startsWith('agy-'));
    let slashCard: string | undefined;
    if (_trimmed === '/usage' && (_isClaude || _isCodex)) slashCard = 'usage';
    else if (_trimmed === '/context' && _isClaude) slashCard = 'context';

    // A message taken in mid-turn starts a new bubble.
    let aiMsgId = nextClientMsgId();
    if (queued?.clientId) patchConv(targetConvId, r => ({
      queue: r.queue.map(q => q.id === queued.id ? { ...q, opening: { user: userMsg, assistantId: aiMsgId } } : q),
    }));
    let currentAiMsg: Message = { id: aiMsgId, role: 'assistant', content: '', smells: [], timestamp: new Date().toISOString(), thinking: null, tool_calls: [], slashCommand: slashCard };
    updateMessages(prev => [...prev, currentAiMsg]);
    if (slashCard) lossy = true;
    // Not `aiMsgId`: two turns started in one millisecond share it, and the
    // stopped turn's cleanup then cleared the replacement's controller and
    // loading flag (Codex queueaudit, 28 Sep 2026).
    const turnToken = ++eventSeqRef.current;
    turnRef.current.set(targetConvId, turnToken);
    const ownsTurn = () => turnRef.current.get(targetConvId) === turnToken;
    const controller = new AbortController();
    controllersRef.current.set(targetConvId, controller);

    // D4-02 (audit, high): a `{kind:'path', path}` video entry carries a HOST
    // path from the folder picker (`open-video-dialog`). In Docker mode the
    // backend only sees the one bind-mounted tree, so it must be translated
    // exactly like every other filesystem path BEFORE it leaves this process
    // — sending the untranslated host spelling is the defect itself, since
    // `video_extract.py` runs `os.path.isfile()` on it INSIDE the container.
    //
    // A `null` translation means the file is outside the mount and there is
    // no container name for it at all (Docker mounts exactly one tree). That
    // is refused here rather than sent — uploading the file's bytes as a
    // fallback transport is deliberately out of scope. `{kind:'url', ...}`
    // entries are not filesystem paths and pass through untouched. Outside
    // Docker mode `backendWorkspacePath` is an identity function, so this
    // loop is a no-op for the ordinary (non-Docker) user.
    let videosToSend = videos;
    if (videos && videos.length > 0) {
      const resolved: any[] = [];
      for (const v of videos) {
        if (v && v.kind === 'path') {
          const mapped = await backendWorkspacePath(v.path);
          if (mapped === null) {
            showToast(cevir('chat.videoOutsideDockerMount', { ad: v.name || v.path }), 'warning');
            continue;
          }
          resolved.push({ ...v, path: mapped });
        } else {
          resolved.push(v);
        }
      }
      videosToSend = resolved;
    }

    // The chips and pins go only once the server took the message; a refused or failed send gives them back.
    let chipsSettled = chips.length === 0;
    const settleChips = (accepted: boolean) => {
      if (chipsSettled) return;
      chipsSettled = true;
      if (accepted) clearBrowserPins(targetConvId, chips);
      else if (!queued?.clientId) addBrowserChips(targetConvId, chips);
    };
    try {
      const filesToSend: UserFileAttachment[] = [];
      for (const file of files ?? []) {
        if ('path' in file) {
          const mapped = await backendWorkspacePath(file.path);
          if (mapped === null) {
            showToast(cevir('chat.fileOutsideDockerMount', { ad: file.name }), 'warning');
            continue;
          }
          filesToSend.push({ ...file, path: mapped });
        } else {
          filesToSend.push(file);
        }
      }
      const content = { message: messageContent, images, videos: videosToSend, files: filesToSend };
      const body = serializeChatRequest(content, requestFields(targetConvId));
      const bodyBytes = onPhone ? new Blob([body]).size : 0;
      if (bodyBytes > UPLOAD_TOTAL_MAX) {
        // A refused queue item gets its original chips back with the rest of the draft.
        if (queuedChips === undefined || !onDispatch) settleChips(false);
        errored = true;
        const reason = phoneChatSizeError(bodyBytes, content);
        if (onDispatch) {
          updateMessages(prev => prev.filter(msg => msg.id !== userMsg.id && msg.id !== aiMsgId));
          onDispatch(reason);
        } else {
          lossy = true;
          updateMessages(prev => prev.map(msg => msg.id === aiMsgId ? { ...msg, content: cevir(reason) } : msg));
        }
        return;
      }
      if (onPhone && fromComposer && targetOverride == null && !onDispatch && onScreen()) setChatInput('');
      if (source !== 'crew') onDispatch?.();
      ownTurnIds.current.set(targetConvId, turnId);
      const response = await fetch(`${API}/chat-stream`, {
        method: 'POST',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json', 'X-Session-Token': user.sessionToken, 'X-UI-Lang': lang },
        body,
      });

      if (source === 'crew' && response.ok) onDispatch?.();
      settleChips(response.ok);
      if (queued?.clientId) {
        if (response.ok) markSubmitted(targetConvId, queued.clientId);
        else applyReceipt(targetConvId, { type: 'queued_returned', queue_id: queued.queueId, client_id: queued.clientId });
      }
      const reader = response.body?.getReader();
      const decoder = new TextDecoder('utf-8');
      if (reader) {
        let buffer = '';
        while (ownsTurn()) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n\n');
          buffer = lines.pop() || '';
          for (const line of lines) {
            // Stopped, superseded by a new turn, or the chat was deleted.
            if (!ownsTurn()) break;
            if (line.startsWith('data: ')) {
              const data = JSON.parse(line.slice(6));
              // Events carry no conversation id today. If they ever do, one
              // that names another chat is not this stream's to apply.
              if (data.conversation_id != null && Number(data.conversation_id) !== targetConvId) continue;
              if (data.type === 'done' || data.type === 'response') finishedCleanly = true;
              if (data.type === 'error') errored = true;
              if (data.type === 'wake_message' && typeof data.content === 'string') {
                // A mail wake: the server ran the turn on the stored note, not
                // on the notice text this row was drawn with.
                updateMessages(prev => prev.map(msg => (msg.id === userMsg.id ? { ...msg, content: data.content } : msg)));
                if (queued?.clientId) patchConv(targetConvId, r => ({
                  queue: r.queue.map(q => q.clientId === queued.clientId && q.opening
                    ? { ...q, opening: { ...q.opening, user: { ...q.opening.user, content: data.content } } }
                    : q),
                }));
                continue;
              }
              if (data.type === 'user_injected') continue;
              if (data.type === 'queued_consumed' || data.type === 'queued_returned' || data.type === 'user_injected_dropped') {
                // The agent took in a message sent mid-turn: it joins the
                // thread here and the answer after it is a new bubble.
                const taken = applyReceipt(targetConvId, data, true);
                if (taken) {
                  const injected: Message = {
                    id: nextClientMsgId(), role: 'user', content: taken.text,
                    smells: [], timestamp: new Date().toISOString(),
                  };
                  const prevAi = currentAiMsg;
                  const prevEmpty = !prevAi.content && !prevAi.thinking && !(prevAi.tool_calls?.length);
                  if (prevEmpty) {
                    // Nothing answered yet: the message goes before the empty bubble.
                    updateMessages(prev => {
                      const at = prev.findIndex(m => m.id === aiMsgId);
                      return at < 0 ? [...prev, injected] : [...prev.slice(0, at), injected, ...prev.slice(at)];
                    });
                  } else {
                    aiMsgId = nextClientMsgId();
                    currentAiMsg = {
                      id: aiMsgId, role: 'assistant', content: '', smells: [], timestamp: new Date().toISOString(),
                      thinking: null, tool_calls: [], provider: prevAi.provider, model: prevAi.model,
                    };
                    const nextAi = currentAiMsg;
                    updateMessages(prev => [...prev, injected, nextAi]);
                  }
                }
                continue;
              }
              const isPiece = data.type === 'text' || data.type === 'thinking';
              updateMessages(prev => prev.map(msg => {
                if (msg.id === aiMsgId) {
                  const updated = { ...msg };
                  if (data.type === 'turn_meta') {
                    // The agent this turn runs on, labelling the live answer.
                    updated.provider = typeof data.provider === 'string' ? data.provider : null;
                    updated.model = typeof data.model === 'string' ? data.model : null;
                  }
                  else if (data.type === 'thinking') updated.thinking = (updated.thinking || '') + (data.text || '');
                  else if (data.type === 'text') updated.content += data.content;
                  else if (data.type === 'response') {
                    const text = data.content || updated.content;
                    updated.tool_calls = keepPlaces(updated.content, text, updated.tool_calls);
                    updated.content = text;
                  }
                  else if (data.type === 'error' && (data.message || data.code === 'cli_auth_failed')) {
                    // Hata artık chat'te GÖRÜNÜR (eskiden sessizce yutuluyordu → "boş baloncuk")
                    //
                    // Kodu TANIYORSAK kendi dilimizde yazıyoruz, tanımıyorsak
                    // backend'in metnine düşüyoruz. Backend mesajları sabit
                    // Türkçe, yani İngilizce arayüzde Türkçe cümle çıkıyordu;
                    // ama koda göre dallanıp bilinmeyeni YUTMAK da olmaz —
                    // `warning` sözleşmesinin uyardığı tuzak tam olarak o.
                    // Düşüş kuralı ikisini birden kapatıyor.
                    const kodlu: Record<string, string> = {
                      cli_auth_failed: 'error.cliAuthFailed',
                      provider_quota: 'error.providerQuota',
                      provider_unavailable: 'error.providerUnavailable',
                      provider_unreachable: 'error.providerUnreachable',
                      model_no_tools: 'error.modelNoTools',
                      agy_closed_child_alive: 'error.agyClosedChildAlive',
                    };
                    const anahtar = typeof data.code === 'string' ? kodlu[data.code] : undefined;
                    const metin = anahtar
                      ? cevir(anahtar as any, { model: data.model || '', pids: data.pids || '?' })
                      : String(data.message);
                    updated.content += (updated.content ? '\n\n' : '') + `❌ ${metin}`;
                    if (data.code === 'cli_auth_failed' && typeof data.provider === 'string') {
                      updated.authProvider = data.provider;
                    }
                    lossy = true;
                  }
                  // Side-pipeline failure (video download/extract today). The run
                  // is NOT killed — the stream keeps going — but the user has to
                  // learn that a piece of their input never made it in.
                  //
                  // Deliberately NOT switched on `data.code`: the contract says a
                  // machine-readable code plus a ready-to-show `message`, and a
                  // frontend `switch` over today's three codes would swallow
                  // tomorrow's fourth. The code only rides along in the detail.
                  else if (data.type === 'warning' && data.message) {
                    const detail = [data.code ? `code=${data.code}` : null, data.detail || null]
                      .filter(Boolean).join(' · ');
                    updated.notices = [...(updated.notices || []), {
                      kind: 'warning',
                      title: cevir('notice.warningTitle'),
                      message: String(data.message),
                      detail: detail || undefined,
                    }];
                    lossy = true;
                  }
                  // A run that hit the iteration cap looked EXACTLY like a run that
                  // finished: `done` only cleared the activity line. The user was
                  // left with a half-done task and no reason to ask for more.
                  //
                  // Missing `stop_reason` means an older backend → assume
                  // `complete`, except that the pre-contract `max_reached` flag
                  // still carries the same fact and is honoured.
                  else if (data.type === 'done') {
                    const reason = typeof data.stop_reason === 'string'
                      ? data.stop_reason
                      : (data.max_reached ? 'max_iterations' : 'complete');
                    // `wake_deferred`: the backend queued this wake again (busy session); no fault to show.
                    // `wake_stale`: the ticket was gone, no turn ran and the notices stay queued.
                    if (reason !== 'complete' && reason !== 'wake_deferred' && reason !== 'wake_stale') {
                      const detail = [`stop_reason=${reason}`,
                        typeof data.iterations === 'number' ? `iterations=${data.iterations}` : null]
                        .filter(Boolean).join(' · ');
                      // Tekrarlayan aracın adı varsa ONU söyle. "İlerleme
                      // kaydedemedi" bir teşhis değil; hangi çağrının kısır
                      // döndüğü kullanıcının üzerine hareket edebileceği tek
                      // bilgi. Ad gelmiyorsa (eski backend) genel metne düşülür.
                      const message = reason === 'wake_chain_exhausted'
                        // Wake-chain safety valve. A separate text is required:
                        // `stoppedOther` says "the run stopped midway", but here
                        // the run NEVER started, and the reason is a limit, not a fault.
                        ? cevir('notice.wakeChainExhausted')
                        : reason === 'max_iterations'
                        ? cevir('notice.maxIterations')
                        : reason === 'no_progress'
                          ? (typeof data.repeated_tool === 'string' && data.repeated_tool
                            ? cevir('notice.noProgressTool', { arac: data.repeated_tool })
                            : cevir('notice.noProgress'))
                          // An unrecognised reason still gets a notice: "we do not
                          // know why, but it did not finish" beats silence.
                          : cevir('notice.stoppedOther');
                      updated.notices = [...(updated.notices || []), {
                        kind: 'stopped',
                        title: cevir('notice.stoppedTitle'),
                        message,
                        detail,
                      }];
                      lossy = true;
                    } else if (reason === 'complete') {
                      updated.took_ms = Math.max(0, Date.now() - Date.parse(updated.timestamp));
                    }
                  }
                  else if (data.type === 'turn_usage') {
                    updated.usage = { output_tokens: data.output_tokens, duration_ms: data.duration_ms };
                  }
                  else if (data.type === 'tool_call') {
                    const args = typeof data.arguments === 'string' ? JSON.parse(data.arguments) : data.arguments;
                    updated.tool_calls = [...(msg.tool_calls ?? []), { tool: data.tool, args, summary: data.summary || undefined, id: data.tool_id || `c${nextClientMsgId()}`, at: updated.content.length }];
                  }
                  else if (data.type === 'script_progress') {
                    // Cumulative, so one that was missed changes nothing.
                    if (Array.isArray(data.shots)) {
                      updated.tool_calls = msg.tool_calls?.map(t => t.id === data.tool_id ? {
                        ...t, progress: { calls: Number(data.calls) || 0, frames: Number(data.frames) || 0, errors: typeof data.errors === 'number' ? data.errors : null, shots: data.shots },
                      } : t);
                    }
                  }
                  else if (data.type === 'tool_result') {
                    updated.tool_calls = [...(msg.tool_calls ?? [])];
                    // 1) tool_id ile birebir eşle (en güvenilir); 2) sondan geriye ilk
                    // sonuçsuz aynı-isimli chip; 3) hiçbiri yoksa ayrı chip (örn. arka plan görevi).
                    let tc = data.tool_id ? updated.tool_calls.find(t => t.id === data.tool_id) : undefined;
                    if (!tc) {
                      for (let i = updated.tool_calls.length - 1; i >= 0; i--) {
                        const c = updated.tool_calls[i];
                        if (c.tool === data.tool && c.success === undefined) { tc = c; break; }
                      }
                    }
                    if (tc) {
                      updated.tool_calls[updated.tool_calls.indexOf(tc)] = {
                        ...tc, summary: data.summary ?? tc.summary, success: data.success,
                        ...(data.output ? { output: data.output } : {}),
                      };
                    } else {
                      updated.tool_calls.push({ tool: data.tool, summary: data.summary, success: data.success, output: data.output || undefined, at: updated.content.length });
                    }
                  }
                  currentAiMsg = updated;
                  return updated;
                }
                return msg;
              }), isPiece);
              // Canlı aktivite göstergesi: status event'leri + türev sinyaller.
              const setActivity = (fn: (prev: ChatActivity | null) => ChatActivity | null) =>
                patchConv(targetConvId, r => ({ activity: fn(r.activity) }), isPiece);
              if (data.type === 'status') {
                // Different agy chats run their turns at the same time;
                // `agy_queued` means this turn waits (behind this chat's own
                // earlier work, or a stopped side question); `agy_started`
                // replaces that line (the backend's `detail` is Turkish-only).
                const coded = data.code === 'agy_queued' ? cevir('activity.agyQueued')
                  : data.code === 'agy_started' ? cevir('activity.working')
                  : undefined;
                setActivity(prev => ({
                  detail: coded || data.detail || prev?.detail || cevir('activity.working'),
                  tokens: (typeof data.tokens === 'number' && data.tokens > 0) ? data.tokens : prev?.tokens,
                }));
              } else if (data.type === 'thinking') {
                setActivity(prev => ({ detail: cevir('activity.thinking'), tokens: prev?.tokens }));
              } else if (data.type === 'text') {
                setActivity(prev => ({ detail: cevir('activity.writing'), tokens: prev?.tokens }));
              } else if (data.type === 'tool_call' && data.tool !== 'TodoWrite') {
                const s = data.summary ? ` — ${String(data.summary).slice(0, 60)}` : '';
                setActivity(prev => ({ detail: `🔧 ${data.tool}${s}`, tokens: prev?.tokens }));
              } else if (data.type === 'done' || data.type === 'error' || data.type === 'response') {
                // A terminal event ends the turn, and with it every gate the
                // turn was holding. Only the activity line used to be cleared,
                // so a question whose gate had expired stayed on screen: the
                // user could still answer a decision that no longer belonged to
                // anything, and `answerQuestion` posted into a dead gate. The
                // QUEUE goes too — a queued card is just one that has not been
                // shown yet, and it belongs to the same finished turn.
                //
                // The per-chat entry is written synchronously in event order, so
                // a question queued earlier in the same chunk is already there to
                // clear (the old React-updater version needed care here).
                patchConv(targetConvId, () => ({ activity: null, pendingQuestion: null, questionQueue: [] }));
              }
              if (data.type === 'context_usage') patchConv(targetConvId, () => ({ contextUsage: {
                percent: data.percent,
                should_compact: data.should_compact,
                message_count: data.message_count,
                estimated: data.estimated !== false,
                last_turn: data.last_turn,
                real: data.real,
              } }));
              if (data.type === 'command_approval_needed') {
                const item: PendingCommand = { command: data.command, gateId: data.gate_id, messageId: aiMsgId };
                if (typeof data.risk_reason === 'string' && data.risk_reason) {
                  item.riskReason = data.risk_reason;
                  item.riskDetail = typeof data.risk_detail === 'string' ? data.risk_detail : '';
                }
                // Zaten gösterilen bir onay varsa sıraya al (paralel araçlarda ezilmesin)
                patchConv(targetConvId, r => r.pendingCommand
                  ? { commandQueue: [...r.commandQueue, item] }
                  : { pendingCommand: item });
              }
              if (data.type === 'question_needed') {
                const item = { questions: data.questions || [], gateId: data.gate_id, messageId: aiMsgId };
                patchConv(targetConvId, r => r.pendingQuestion
                  ? { questionQueue: [...r.questionQueue, item] }
                  : { pendingQuestion: item });
              }
              if (data.type === 'pending_delete' && data.path) {
                offerFile({ path: data.path, messageId: aiMsgId });
              }
              if (data.type === 'refresh_file_tree') refreshFileTree();
              if (data.type === 'done') refreshFileTree();
              // Subscription (claude/codex/agy) provider'larda dosya yazımı MCP/CLI
              // gate'iyle yapılır (useMCPApproval). Bu provider'lar açıklama metninde
              // kod bloğunu da yazdığı için parseGeneratedFiles burada FAZLADAN diff
              // kartı üretir (agy kodu iki kez yazınca iki kart). O yüzden sadece
              // tool kullanmayan provider'larda (Gemini/OpenAI/Ollama API) metni ayrıştır.
              // The turn's own agent from `turn_meta` (`api-*` = an API loop):
              // models are per chat, so a background chat's turn may run on
              // another model than the one on screen.
              const apiTurn = typeof currentAiMsg.provider === 'string'
                ? currentAiMsg.provider.startsWith('api-')
                : aiConfig.provider_type !== 'subscription';
              if ((data.type === 'done' || data.type === 'response') && apiTurn) {
                const { parseGeneratedFiles } = await import('../../components/home/export-utils');
                // currentAiMsg o anki en güncel mesaj içeriğini tutmalı
                const parsed = parseGeneratedFiles(currentAiMsg.content);
                const previous = createOffer?.messageId === aiMsgId ? createOffer : undefined;
                if (previous) {
                  const card = rt(targetConvId).fileCards.find(e => e.card.id === previous.id)?.card;
                  if (!card || !('files' in card)) continue;
                  const { busy, results } = card.progress.read();
                  if (busy || results.length) continue;
                  if (card.files.length === parsed.length && parsed.every((f, i) =>
                    f.name === card.files[i].name && f.code === card.files[i].code)) continue;
                }
                if (workspacePath && (parsed.length > 0 || previous)) {
                  const withPaths: PendingFile[] = [];
                  for (const f of parsed) {
                    const suggestedPath = suggestFilePath(f.name);
                    const res = await ipc?.invoke('read-file', suggestedPath, workspacePath);
                    withPaths.push({ 
                      name: f.name, 
                      code: f.code, 
                      suggestedPath, 
                      originalCode: (res && res.content) ? res.content : "" 
                    });
                  }
                  // Message ID'yi state'ten doğrula veya doğrudan kullan
                  offerFile({ files: withPaths, messageId: aiMsgId });
                }
              }
            }
          }
        }
      }
      fetchConversations(user.id);
    } catch (err: any) {
      settleChips(false);
      // After `done`/`response` the answer is complete and the server has it;
      // a later failure is not the user's to see, and must not block the refetch.
      if (err?.name !== 'AbortError' && ownsTurn() && !finishedCleanly) {
        lossy = true;
        updateMessages(prev => [...prev, { id: nextClientMsgId(), role: 'assistant', content: cevir('chat.errorOccurred'), smells: [], timestamp: new Date().toISOString() }]);
      }
    } finally {
      // A stopped or deleted turn was already cleaned up by whoever ended it.
      if (ownsTurn()) {
        turnRef.current.delete(targetConvId);
        controllersRef.current.delete(targetConvId);
        // The next autonomous start may already have replaced this bubble.
        const following = followsRef.current.get(targetConvId)?.start != null;
        const visible = onScreen();
        const failed = errored || !finishedCleanly;
        if (!following) patchConv(targetConvId, r => ({
          loading: false, activity: null, unread: !visible, unsynced: !visible,
          clientOnly: r.clientOnly || lossy,
          // Failed = the backend reported an error, or the stream ended without
          // `done`/`response`. A transport error AFTER `done` does not undo a
          // finished turn (Codex notifyaudit, done-then-read-error).
          turnEnd: { seq: ++eventSeqRef.current, failed },
          queuePaused: r.queuePaused || (failed && r.queue.length > 0),
        }));
        endSentTurn(targetConvId);
        const replay = replayQueue(targetConvId);
        if (!following && !failed) {
          // Only a disputed return needs to wait for the ledger. Ordinary
          // queued work takes the next turn synchronously before a wake.
          if (rt(targetConvId).queue.some(q => q.restoredId)) {
            void replay.then(() => drainQueueRef.current(targetConvId));
          } else drainQueueRef.current(targetConvId);
        }
        if (!following && !visible && finishedCleanly && !lossy) void syncFinished(targetConvId);
      }
    }
  }, [API, aiConfig.provider_type, aiConfig.model_name, applyReceipt, createNewConversation, endSentTurn, fetchConversations, markSubmitted, patchConv, replayQueue, rt, suggestFilePath, syncFinished, user, workspacePath]);

  // ── AUTO-WAKE channel ────────────────────────────────────────────────────
  // Once a background task finishes (or a note arrives), the backend sends ONE
  // coalesced `wake` frame per chat; we start the turn from here. There is no
  // server-side loop to resume the turn (one run = one HTTP request), so the
  // client has to be the one deciding to "continue".
  //
  // `fetch`, NOT `EventSource`: like its sibling endpoints, this one wants an
  // `X-Session-Token` header, and EventSource can't send headers. Putting the
  // token in the query string would write it into the address bar and logs.
  //
  // One channel for EVERY chat (`/wake-stream-all`), not only the one on
  // screen: a note from another chat must wake a chat in the background. Each
  // frame names its chat, and the turn runs in that chat's own runtime, so the
  // screen and the message box stay as they are. The server holds a frame
  // back while that chat has a turn in flight or a card open, and sends one
  // frame per chat at a time (ticket); the `loading` check below only covers
  // a turn this renderer started a moment before.
  const sendMessageRef = useRef(sendMessage);
  sendMessageRef.current = sendMessage;

  // Sends the chat's oldest queued message as an ordinary user turn. It goes
  // to that chat by id, so a chat in the background never touches the
  // composer. A busy chat keeps the message at the head for its next turn end.
  const drainQueue = useCallback((convId: number) => {
    const r = rt(convId);
    // A 'sent' message is the running agent's already; it never goes out again.
    const next = r.queue.find(q => q.state !== 'sent');
    if (r.loading || r.queuePaused || !next) return false;
    const opening: QueuedMessage = { ...next, state: 'sent', restoredId: undefined, clientId: queueKey(), sentAt: Date.now() };
    patchConv(convId, rr => ({
      queue: rr.queue.map(q => q.id === next.id ? opening : q),
    }));
    const reportPhoneDispatch = (sizeError?: PhoneChatSizeError) => {
      if (!sizeError) return;
      patchConv(convId, rr => ({ queue: [next, ...rr.queue.filter(q => q.id !== next.id)], queuePaused: true }));
      showToast(cevir(sizeError), 'warning');
    };
    void sendMessageRef.current(
      next.text, next.code, next.lang, next.genMode, next.thinkingLevel,
      next.setPendingGenFiles, next.setPendingDelete,
      next.images, next.ultracode, next.videos, 'user', convId, undefined, next.remote, next.chips ?? [],
      next.files, isRemotePage() ? reportPhoneDispatch : undefined, opening,
    );
    return true;
  }, [patchConv, rt, showToast]);
  drainQueueRef.current = drainQueue;

  // Only a plain typed message goes into a running Claude or Codex turn
  // (Codex: turn/steer): pictures, videos, browser notes, inlined files,
  // editor code and phone messages keep the queue (the turn's /chat-stream is
  // what carries those). Gemini/agy keep the stop-then-send path.
  const canInject = useCallback((item: QueuedMessage) => {
    const m = (aiConfig?.model_name || '').toLowerCase();
    const liveTurn = aiConfig?.provider_type === 'subscription'
      && !(m.startsWith('gemini') || m.startsWith('agy-'));
    return liveTurn && !item.remote && !item.code && !item.images?.length && !item.videos?.length && !item.files?.length
      && !item.chips?.length && !/\[File Attached: /.test(item.draft) && !!item.text.trim();
  }, [aiConfig?.provider_type, aiConfig?.model_name]);

  // An HTTP acceptance leaves the message sent until the provider's receipt.
  const injectQueued = useCallback(async (convId: number, itemId: number) => {
    const item = rt(convId).queue.find(q => q.id === itemId);
    if (!user || !API || !convId || !item || item.state === 'sent' || !canInject(item)) return false;
    const clientId = queueKey();
    const mark = (state: 'sent' | undefined) => patchConv(convId, r => ({
      queue: r.queue.map(q => (q.id !== itemId ? q
        : state ? { ...q, state, clientId, restoredId: undefined, sentAt: Date.now(), turnEnded: undefined } : unsend(q))),
    }));
    mark('sent');
    let injected = false;
    try {
      const res = await fetch(`${API}/chat-inject/${convId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Session-Token': user.sessionToken },
        body: JSON.stringify({ message: item.text, queue_id: item.queueId, client_id: clientId }),
      });
      const body = await res.json().catch(() => null);
      if (res.ok && body?.status !== 'injected' && body?.status !== 'not_running') {
        void replayQueue(convId);
        return false;
      }
      injected = !!res.ok && body?.status === 'injected';
      if (injected) markSubmitted(convId, clientId);
    } catch {
      // A lost HTTP response is not a refusal. The provider might already
      // have the input, so never resubmit it on a transport error.
      void replayQueue(convId);
      return false;
    }
    const now = rt(convId).queue.find(q => q.id === itemId);
    if (!injected && now?.clientId === clientId) {
      mark(undefined);
      // The turn may have ended meanwhile; nothing else would send it then.
      drainQueueRef.current(convId);
    }
    return injected;
  }, [API, canInject, markSubmitted, patchConv, replayQueue, rt, user]);
  injectQueuedRef.current = injectQueued;

  const fetchMessagesRef = useRef(fetchMessages);
  fetchMessagesRef.current = fetchMessages;

  // ── Following turns this renderer did not start (`turn_live` frames) ─────
  // A paired browser's turn runs on this backend but streams to the browser
  // only; the turn-event ring has it, and `/wake-stream-all` names each ring
  // event. The chat then shows the turn as its own: loading, Stop (the
  // ordinary /chat-stop works for any turn), a placeholder the text streams
  // into, and the stored messages once it ends. Per chat: the last ring seq
  // applied, the ring's epoch, and one request at a time. Wake frames are
  // hints only. An interrupted read must leave its events replayable.
  type Follow = {
    seq: number; epoch: string | null; busy: boolean; again: boolean; resync: boolean;
    start: number | null; turnId?: string; aiId: number;
    fails: number; retry: ReturnType<typeof setTimeout> | null;
    helpers: Map<string, { after: number | undefined; row: Message }>;
  };
  const followsRef = useRef<Map<number, Follow>>(new Map());
  const followOf = (convId: number) => {
    let f = followsRef.current.get(convId);
    if (!f) {
      f = {
        seq: 0, epoch: null, busy: false, again: false, resync: false, start: null, aiId: 0,
        fails: 0, retry: null, helpers: new Map(),
      };
      followsRef.current.set(convId, f);
    }
    return f;
  };
  const getMessages = async (convId: number): Promise<Message[] | null> => {
    try { return (await axios.get(`${API}/conversations/${convId}/messages`)).data; } catch { return null; }
  };
  // Standalone helper results have no database row. Anchor each to the
  // preceding stored message and keep its client id across history reads.
  const followedRows = (f: Follow, before: Message[], stored: Message[]) => {
    const helperIds = new Set([...f.helpers.values()].map(h => h.row.id));
    const rows = keepLiveFacts(before, stored.filter(m => !helperIds.has(m.id)));
    for (const { after, row } of [...f.helpers.values()].reverse()) {
      const at = rows.findIndex(m => m.id === after);
      rows.splice(at + 1, 0, row);
    }
    return rows;
  };
  const beginFollow = (convId: number, start: any, text: string, list: Message[]) => {
    const f = followOf(convId);
    f.aiId = nextClientMsgId();
    // Ring timestamps are in seconds. A clock mismatch falls back to receipt time.
    const receivedAt = Date.now();
    const eventTime = typeof start.ts === 'number' ? start.ts * 1000 : NaN;
    const age = receivedAt - eventTime;
    const startedAt = age >= 0 && age <= 24 * 60 * 60 * 1000 ? eventTime : receivedAt;
    const placeholder: Message = {
      id: f.aiId, role: 'assistant', content: text, smells: [], timestamp: new Date().toISOString(),
      thinking: null, tool_calls: [],
      // The turn's agent, as `turn_meta` labels a normal turn's answer.
      provider: typeof start.provider === 'string' ? start.provider : null,
      model: typeof start.model === 'string' ? start.model : null,
    };
    patchConv(convId, r => ({
      messages: [...followedRows(f, r.messages, list), placeholder],
      loading: true, startedAt, loaded: true, unsynced: false, clientOnly: false,
    }));
  };
  const appendFollowed = (convId: number, text: string) => {
    const id = followOf(convId).aiId;
    patchConv(convId, r => ({
      messages: r.messages.map(m => (m.id === id ? { ...m, content: (m.content || '') + text } : m)),
    }), true);
  };
  // Tool and status ring events of a followed turn, shown as the normal
  // stream shows them: tool cards on the bubble, the activity row's step and
  // token count (its timer runs from `loading`).
  const showFollowedLive = (convId: number, events: any[]) => {
    const live = events.filter(e => e?.kind === 'tool_call' || e?.kind === 'tool_result' || e?.kind === 'status' || e?.kind === 'text');
    if (live.length === 0) return;
    const id = followOf(convId).aiId;
    patchConv(convId, r => {
      let activity = r.activity;
      const messages = r.messages.map(m => {
        if (m.id !== id) return m;
        const original = m.tool_calls ?? [];
        let calls = original;
        for (const e of live) {
          if (e.kind === 'tool_call') {
            if (calls === original) calls = [...original];
            const name = String(e.name ?? '');
            calls.push({ tool: name, args: undefined, summary: e.summary || undefined, id: `c${nextClientMsgId()}` });
            if (name !== 'TodoWrite') {
              const s = e.summary ? ` — ${String(e.summary).slice(0, 60)}` : '';
              activity = { detail: `🔧 ${name}${s}`, tokens: activity?.tokens };
            }
          } else if (e.kind === 'tool_result') {
            const name = String(e.name ?? '');
            if (calls === original) calls = [...original];
            let k = calls.length - 1;
            while (k >= 0 && !(calls[k].tool === name && calls[k].success === undefined)) k--;
            if (k >= 0) calls[k] = { ...calls[k], summary: e.summary ?? calls[k].summary, success: !!e.success };
            else calls.push({ tool: name, summary: e.summary, success: !!e.success });
          } else if (e.kind === 'status') {
            activity = {
              detail: e.detail || activity?.detail || cevir('activity.working'),
              tokens: (typeof e.tokens === 'number' && e.tokens > 0) ? e.tokens : activity?.tokens,
            };
          } else {
            activity = { detail: cevir('activity.writing'), tokens: activity?.tokens };
          }
        }
        return calls === original ? m : { ...m, tool_calls: calls };
      });
      return { messages, activity };
    }, !live.some(e => e.kind === 'tool_call' || e.kind === 'tool_result'));
  };
  const endFollow = (convId: number, status: string) => {
    const f = followOf(convId);
    f.start = null;
    f.turnId = undefined;
    const visible = activeConvIdRef.current === convId;
    const failed = status === 'error';
    patchConv(convId, r => ({
      loading: false, activity: null, unread: !visible,
      ...(status === 'stopped'
        ? { queuePaused: r.queuePaused || r.queue.length > 0 }
        : { turnEnd: { seq: ++eventSeqRef.current, failed }, queuePaused: r.queuePaused || (failed && r.queue.length > 0) }),
    }), false, status === 'stopped' ? 'stop' : failed ? 'fail' : 'done');
    endSentTurn(convId);
    void replayQueue(convId);
    if (status === 'done') drainQueueRef.current(convId);
    void refreshContextUsage(convId);
  };

  // Older complete turns in a batch are already stored. Rebuild only the
  // running turn, keeping the newest terminal pending until its row is read.
  const applyFollowed = async (convId: number, data: any, resync: boolean) => {
    const f = followOf(convId);
    const own = ownTurnIds.current.get(convId);
    const events: any[] = data.events.filter((e: any) => e.seq > f.seq);
    const foreign = events.filter(e => !e.standalone && (!own || e.turn_id !== own));
    const active = data.active;
    const wasFollowing = f.start !== null && rt(convId).messages.some(m => m.id === f.aiId);
    const sameTurn = wasFollowing && active && active.turn_id === f.turnId;
    const start = foreign.findLast(e => e.kind === 'turn_start');
    const last = foreign.findLast(e => e.kind === 'turn_end');
    const end = last && (!start || last.seq > start.seq) && (!active || active.turn_id === last.turn_id)
      ? last : undefined;
    const tail = foreign.filter(e => (!start || e.seq > start.seq) && (!active || e.turn_id === active.turn_id));
    const live = tail.find(e => ['text', 'tool_call', 'tool_result', 'status'].includes(e.kind));
    // An ordinary reconnect continues the existing bubble. Only a gap
    // needs the snapshot in place of the deltas already displayed.
    const missing = live && (!wasFollowing || (live.turn_id && live.turn_id !== f.turnId));
    const resume = active && active.turn_id !== own && !sameTurn ? active : undefined;
    const opening = !end && (start || resume || (missing && live));
    const helpers = events.filter(e => e.standalone && e.kind === 'tool_result');
    const lostEnd = resync && f.start !== null && !opening && !end && active === null;
    const refresh = opening || end || lostEnd || (resync && !turnRef.current.has(convId));
    // Reserve the chat while history is in flight, so a send during the
    // read queues behind this turn and the old stream cannot clear loading.
    if (opening) {
      f.start = opening.seq;
      f.turnId = opening.turn_id;
      patchConv(convId, () => ({ loading: true }));
    }
    const list = refresh ? await getMessages(convId) : null;
    if (followsRef.current.get(convId) !== f) return true;
    if (refresh && !list) return false;
    if ((opening || wasFollowing) && f.start === null && !end) return true; // stopped during the read

    for (const e of helpers) {
      const key = `${data.epoch}:${e.seq}`;
      if (f.helpers.has(key)) continue;
      const preceding = events.findLast(p => p.seq < e.seq && p.final_message_id != null);
      const after = preceding?.final_message_id ?? rt(convId).messages.findLast(m => m.id < LIVE_ID_MIN)?.id;
      f.helpers.set(key, { after, row: {
        id: nextClientMsgId(), role: 'assistant', content: '', smells: [], timestamp: new Date().toISOString(),
        tool_calls: [{ tool: String(e.name), success: !!e.success, summary: e.summary }],
      } });
    }

    const text = tail.filter(e => e.kind === 'text').map(e => String(e.content ?? '')).join('');
    if (opening && list) {
      beginFollow(convId, opening, active?.text ?? text, list);
      showFollowedLive(convId, tail);
      return true;
    }
    if (wasFollowing) {
      if (sameTurn && typeof active.text === 'string') {
        patchConv(convId, r => ({
          messages: r.messages.map(m => m.id === f.aiId ? { ...m, content: active.text } : m),
        }));
      } else if (text) appendFollowed(convId, text);
      showFollowedLive(convId, tail);
    }
    if (list || helpers.length) {
      const liveRow = rt(convId).messages.find(m => m.id === f.aiId);
      if (list && end) {
        // Legacy terminals predate store-before-publish. A named answer,
        // however, must be present even if an earlier picture is an assistant.
        const pending = end.final_message_id != null
          ? !list.some(m => m.id === end.final_message_id)
          : !('final_message_id' in end) && end.status === 'done' && liveRow?.content && list.at(-1)?.role !== 'assistant';
        if (pending) {
          // Keep the live text, but replay only the unacknowledged terminal.
          f.seq = events.findLast(e => e.seq < end.seq)?.seq ?? f.seq;
          if (f.start !== null) endFollow(convId, end.status);
          return false;
        }
      }
      patchConv(convId, r => {
        // Pair tools and decisions by the committed id even when the
        // provider's final wording differs from the streamed draft.
        let before = r.messages;
        if (liveRow && end?.final_message_id != null && (!end.turn_id || end.turn_id === f.turnId)) {
          moveDecisions(liveRow.id, end.final_message_id);
          before = before.map(m => m === liveRow ? { ...m, id: end.final_message_id } : m);
        }
        const messages = followedRows(f, before, list ?? r.messages);
        if (list && liveRow && wasFollowing && !end && !lostEnd) messages.push(liveRow);
        return { messages, ...(list ? { loaded: true, unsynced: false, clientOnly: false } : {}),
          ...(helpers.length ? { unread: activeConvIdRef.current !== convId } : {}) };
      });
    }
    if (f.start !== null && (end || lostEnd)) endFollow(convId, end?.status ?? 'stopped');
    return true;
  };

  // A failed read (including an incomplete history) leaves the cursor in
  // place. Any new notification can resume it immediately.
  const pullFollowed = async (convId: number, reconcile = false) => {
    const f = followOf(convId);
    f.resync ||= reconcile;
    if (f.busy) { f.again = true; return; }
    f.busy = true;
    try {
      do {
        f.again = false;
        if (f.retry) { clearTimeout(f.retry); f.retry = null; }
        let data: any;
        try {
          data = (await axios.get(`${API}/conversations/${convId}/turn-events?since=${f.seq}`)).data;
        } catch { /* retry below */ }
        if (followsRef.current.get(convId) !== f) return;
        if (Array.isArray(data?.events)) {
          if (f.epoch !== null && data.epoch !== f.epoch) {
            f.epoch = data.epoch;
            f.seq = 0;
            f.resync = true;
            f.again = true;
            continue;
          }
          f.epoch = data.epoch ?? null;
          const resync = f.resync || !!data.gap;
          f.resync = false;
          if (await applyFollowed(convId, data, resync)) {
            f.seq = Math.max(f.seq, data.events.at(-1)?.seq ?? 0);
            f.fails = 0;
            continue;
          }
          f.resync ||= resync;
        } else if (data != null) {
          // A backend without a ring.
          continue;
        }
        if (f.fails < 8) {
          const wait = Math.min(500 * 2 ** f.fails++, 5000);
          f.retry = setTimeout(() => void pullFollowed(convId), wait);
        } else if (f.start !== null) endFollow(convId, 'stopped');
      } while (f.again);
    } finally {
      f.busy = false;
    }
  };
  const onTurnLive = (convId: number, turnId?: string) => {
    if (turnId && turnId === ownTurnIds.current.get(convId)) return;
    void pullFollowed(convId);
  };
  const turnLiveRef = useRef({ frame: onTurnLive, pull: pullFollowed });
  turnLiveRef.current = { frame: onTurnLive, pull: pullFollowed };

  // A message written on a phone, handed over by the backend as a
  // `remote_message` frame. It goes the way a typed message goes: into that
  // chat's queue while a turn runs, else out as a user turn addressed by id,
  // so the chat on screen and its composer are never touched.
  const pendingRemoteRef = useRef<RemoteMessage[]>([]);
  const sendRemote = useCallback(async (m: RemoteMessage, args: WakeArgs) => {
    if (!rt(m.conversationId).loading && rt(m.conversationId).messages.length === 0) {
      await fetchMessagesRef.current(m.conversationId);
    }
    void sendMessageRef.current(
      m.text, '', args.lang, args.genMode, m.effort ?? args.thinkingLevel,
      args.setPendingGenFiles, args.setPendingDelete,
      undefined, false, undefined, 'user', m.conversationId, undefined, { device: m.deviceName, ...(m.source === 'agent' ? { kind: 'agent' as const } : {}) },
    );
  }, [rt]);
  const compactRef = useRef<(convId?: number) => Promise<void>>(async () => {});
  const deliverRemote = useCallback(async (m: RemoteMessage) => {
    // Every open renderer stream receives the frame; only one window sends it.
    if (!(await claimRemoteMessage(m.requestId))) return;
    // The one command the desktop composer handles itself (home.tsx onCommand):
    // it compacts the addressed chat, needs no send options and is no message.
    if (m.text.trim() === '/compact') { await compactRef.current(m.conversationId); return; }
    const args = wakeDefaultsRef.current ?? lastSendArgsRef.current;
    if (!args) { pendingRemoteRef.current.push(m); return; }
    await sendRemote(m, args);
  }, [sendRemote]);
  flushRemoteRef.current = () => {
    const args = wakeDefaultsRef.current ?? lastSendArgsRef.current;
    if (!args) return;
    const waiting = pendingRemoteRef.current;
    pendingRemoteRef.current = [];
    for (const m of waiting) void sendRemote(m, args);
  };
  const deliverRemoteRef = useRef(deliverRemote);
  deliverRemoteRef.current = deliverRemote;
  const showToastRef = useRef(showToast);
  showToastRef.current = showToast;
  const fetchConversationsRef = useRef(fetchConversations);
  fetchConversationsRef.current = fetchConversations;

  // A card a phone answered first (`card_closed`): the next queued card of
  // that chat takes its place, as after a click. Bridge cards (the global
  // command slot) belong to useMCPApproval, which closes them itself.
  useEffect(() => onCardClosed(gateId => {
    const has = (c: { gateId: string } | null) => c?.gateId === gateId;
    let held = false;
    for (const [key, r] of Object.entries(runtimesRef.current)) {
      if (!has(r.pendingCommand) && !r.commandQueue.some(has)
        && !has(r.pendingQuestion) && !r.questionQueue.some(has)) continue;
      held = true;
      patchConv(Number(key), cur => ({
        ...(has(cur.pendingCommand)
          ? { pendingCommand: cur.commandQueue[0] ?? null, commandQueue: cur.commandQueue.slice(1) }
          : { commandQueue: cur.commandQueue.filter(c => !has(c)) }),
        ...(has(cur.pendingQuestion)
          ? { pendingQuestion: cur.questionQueue[0] ?? null, questionQueue: cur.questionQueue.slice(1) }
          : { questionQueue: cur.questionQueue.filter(q => !has(q)) }),
      }));
    }
    return held;
  }), [patchConv]);
  useEffect(() => () => {
    for (const f of followsRef.current.values()) {
      if (f.retry) clearTimeout(f.retry);
    }
  }, []);
  const userId = user?.id;
  const sessionToken = user?.sessionToken;
  useEffect(() => {
    if (!API || userId == null || !sessionToken) return;
    const ac = new AbortController();
    let iptal = false;
    const pause = (ms: number) => new Promise<void>(resolve => {
      const timer = setTimeout(resolve, ms);
      ac.signal.addEventListener('abort', () => { clearTimeout(timer); resolve(); }, { once: true });
    });
    let connected = false;
    const startWake = async (convId: number, text: string) => {
      // The page's current choices, else the last real send's; with neither,
      // dropping the wake beats starting a turn in a mode nobody chose. A
      // dropped note stays queued on the server and is offered again.
      const args = wakeDefaultsRef.current ?? lastSendArgsRef.current;
      // A queued user message owns the chat's next turn, paused or not. The
      // backend drops pending wake notices on a user message anyway, and
      // queued mail is offered again once this frame's ticket expires.
      if (!args || rt(convId).loading || unsentOf(rt(convId).queue).length > 0) return;
      // A chat never opened here has no history in its runtime; the wake
      // turn's live copy would otherwise be all the user sees on opening it.
      if (rt(convId).messages.length === 0) await fetchMessagesRef.current(convId);
      if (iptal) return;
      void sendMessageRef.current(
        text, '', args.lang, args.genMode, args.thinkingLevel,
        args.setPendingGenFiles, args.setPendingDelete,
        undefined, false, undefined, 'wake', convId,
      );
    };
    (async () => {
      while (!iptal) {
        let retryMs = 2000;
        try {
          const res = await fetch(`${API}/wake-stream-all`, {
            headers: { 'X-Session-Token': sessionToken, 'X-UI-Lang': aktifDil() },
            signal: ac.signal,
          });
          // An older backend without this route: do not hammer it.
          if (res && res.ok === false) retryMs = 30000;
          const reader = res?.body?.getReader();
          if (reader) {
            // The backend re-sends the chats that still run tasks on connect;
            // ones that ended while the stream was down must not linger.
            clearAllBgTasks();
            for (const id of Object.keys(runtimesRef.current)) void replayQueue(Number(id));
            // Even a whole turn (including its start) can be missed offline.
            if (connected) {
              for (const id of Object.keys(runtimesRef.current).map(Number)) {
                if (id > 0 && (rt(id).loaded || followsRef.current.has(id))) void turnLiveRef.current.pull(id, true);
              }
            }
            connected = true;
            const decoder = new TextDecoder('utf-8');
            let buffer = '';
            while (!iptal) {
              const { done, value } = await reader.read();
              if (done) break;
              buffer += decoder.decode(value, { stream: true });
              const parcalar = buffer.split('\n\n');
              buffer = parcalar.pop() || '';
              for (const parca of parcalar) {
                const satir = parca.split('\n').find(l => l.startsWith('data: '));
                if (!satir) continue;
                let data: any;
                const payload = satir.slice(6);
                try { data = JSON.parse(payload); } catch (err) {
                  console.warn('[AUTO-WAKE] malformed wake frame:', payload.slice(0, 500), err);
                  continue;
                }
                if (data?.type === 'title' && !iptal) {
                  applyServerTitle(Number(data.conversation_id), data.title);
                  continue;
                }
                if (!iptal && handleRemoteIpcFrame(data, API, sessionToken)) continue;
                if (data?.type === 'remote_message') {
                  const remoteMsg = parseRemoteMessage(data);
                  if (remoteMsg && !iptal) void deliverRemoteRef.current(remoteMsg);
                  continue;
                }
                if (data?.type === 'bg_tasks') {
                  const bgId = Number(data.conversation_id);
                  if (Number.isSafeInteger(bgId) && bgId > 0 && !iptal) setBgTasks(bgId, data.tasks);
                  continue;
                }
                if (data?.type === 'queued_consumed' || data?.type === 'queued_returned' || data?.type === 'user_injected_dropped') {
                  const injId = Number(data.conversation_id);
                  if (Number.isSafeInteger(injId) && injId > 0 && !iptal) applyReceipt(injId, data);
                  continue;
                }
                if (data?.type === 'turn_live') {
                  const liveId = Number(data.conversation_id);
                  if (Number.isSafeInteger(liveId) && liveId > 0 && !iptal) turnLiveRef.current.frame(liveId, data.turn_id);
                  continue;
                }
                if (data?.type === 'chat_file') {
                  // An image the agent showed (its show_image tool): the backend has stored the
                  // message row; add it to a chat whose list is loaded here. A chat not loaded
                  // reads it from the server when it is opened. Loading and the queue stay as
                  // they are.
                  const fileConv = Number(data.conversation_id);
                  const shown = data.message;
                  if (!iptal && Number.isSafeInteger(fileConv) && fileConv > 0
                    && Number.isSafeInteger(shown?.id) && typeof shown?.content === 'string') {
                    patchConv(fileConv, r => {
                      if (!(r.loaded || r.messages.length > 0) || r.messages.some(m => m.id === shown.id)) return {};
                      const row: Message = {
                        id: shown.id, role: 'assistant', content: shown.content, smells: [],
                        timestamp: String(shown.created_at ?? ''),
                      };
                      // A delayed picture still precedes a newer stored answer.
                      const last = r.messages.at(-1);
                      const newer = r.messages.findIndex(m => m.id < LIVE_ID_MIN && m.id > row.id);
                      const at = newer >= 0 ? newer : r.loading && last && last.id >= LIVE_ID_MIN
                        ? r.messages.length - 1 : r.messages.length;
                      return { messages: [...r.messages.slice(0, at), row, ...r.messages.slice(at)] };
                    });
                  }
                  continue;
                }
                if (data?.type === 'card_closed') {
                  if (!iptal) applyCardClosed(data, showToastRef.current);
                  continue;
                }
                if (data?.type === 'approval_mode_changed') {
                  const change = parseModeChanged(data);
                  if (change && !iptal) applyModeChangedRef.current(change);
                  continue;
                }
                if (data?.type === 'remote_effort') {
                  const request = parseEffortRequest(data);
                  if (request && !iptal) deliverEffortRequest(request);
                  continue;
                }
                if (data?.type === 'chat_model_changed') {
                  // Nothing is cached per chat: the page reads a chat's model
                  // fresh whenever the chat comes on screen, so only what is on
                  // screen needs the news. A pick also moves the default a new
                  // chat opens on, so the new-chat screen and a chat with no
                  // model of its own follow too: re-reading the screen's own
                  // chat covers all of them (one with its own model reads back
                  // the same one).
                  const change = parseChatModelChanged(data);
                  if (change && !iptal) onActiveChatModelChangedRef.current?.(activeConvIdRef.current);
                  continue;
                }
                if (data?.type === 'conversation_created') {
                  // An agent opened a chat: only the list needs the news; the
                  // chat on screen stays.
                  const createdId = Number(data.conversation_id);
                  if (Number.isSafeInteger(createdId) && createdId > 0 && !iptal) void fetchConversationsRef.current(userId);
                  continue;
                }
                if (data?.type !== 'wake' || iptal) continue;
                const convId = Number(data.conversation_id);
                if (!Number.isSafeInteger(convId) || convId <= 0) continue;
                void startWake(convId, String(data.text || ''));
              }
            }
          }
        } catch {
          // Abort or a dropped connection: a wake is best-effort, not a failure
          // to show the user. The loop reconnects; the server re-offers notes.
        }
        if (!iptal) await pause(retryMs);
      }
    })();
    return () => { iptal = true; ac.abort(); };
  }, [API, userId, sessionToken, rt, patchConv, applyServerTitle, applyReceipt, replayQueue]);

  // `convId` is a phone's `/compact` naming its chat; the desktop button and
  // composer pass nothing and mean the chat on screen.
  const compactConversation = useCallback(async (convId?: number) => {
    const target = convId ?? activeConvId;
    if (!target || !API || !user) return;
    // The spinner belongs to the button of the chat on screen only.
    const marksButton = convId === undefined || convId === activeConvIdRef.current;
    if (marksButton) setIsCompacting(true);
    showToast(cevir('compact.running'), 'info');
    try {
      // Timeout ŞART: backend'de AI özetleme takılırsa buton sonsuza dek kilitli
      // kalıyordu ("basınca bir şey olmuyor" bug'ı). Backend 120s'de fallback'e düşer.
      const res = await axios.post(`${API}/conversations/${target}/compact`, {}, {
        headers: { 'X-Session-Token': user.sessionToken }, timeout: 150000,
      });
      if (res.data.status === 'success') {
        await replayQueue(target);
        // First: the context shrank whatever happens to the message reload below, and an in-place
        // compact of a short chat answers without a summary but shrank it too.
        await refreshContextUsage(target);
        if (res.data.summary) {
          const msgRes = await axios.get(`${API}/conversations/${target}/messages`);
          patchConv(target, r => ({ messages: keepLiveFacts(r.messages, msgRes.data), loaded: true, unsynced: false, clientOnly: false }));
          // Eskiden buraya sabit `percent: 5` yazılıyordu — sıkıştırmadan sonra
          // doluluğun ne olduğu ölçülmeden, makul görünen bir sayıyla. Gösterge
          // artık tek kaynaktan tazeleniyor.
          showToast(cevir('compact.done'), 'success');
        } else {
          // Backend'in `message`'ı sabit TÜRKÇE — İngilizce arayüzde Türkçe toast
          // çıkıyordu. Metin sözlükten geliyor; backend yalnız hangi dal olduğunu söylüyor.
          showToast(cevir('compact.tooShort'), 'info');
        }
      }
    } catch { showToast(cevir('compact.error'), 'error'); } finally { if (marksButton) setIsCompacting(false); }
  }, [API, activeConvId, patchConv, showToast, user, refreshContextUsage, replayQueue]);
  compactRef.current = compactConversation;

  // Stop acts on the chat on screen and nothing else: its own stream, its own
  // backend turn, its own cards. Bridge cards (`globalCommand`, the tray) are
  // not cleared here: the backend denies the ones this Stop covers and they
  // leave with the next `/mcp-pending` poll; the rest stay decidable.
  // Resolves once the backend has answered the stop request (it cancels the
  // turn before answering), so a caller can start the next turn after it.
  const stopTurn = useCallback((drainAfter: boolean): Promise<void> => {
    const convId = activeConvIdRef.current;
    const key = keyOf(convId);
    turnRef.current.delete(key);
    controllersRef.current.get(key)?.abort();
    controllersRef.current.delete(key);
    // A followed turn (another client's) stops through the same /chat-stop.
    const followed = followsRef.current.get(key);
    if (followed) followed.start = null;
    // Claude SDK turunu gerçekten iptal et (bekleyen onay/soru gate'lerini çöz + interrupt)
    let stopped: Promise<void> = Promise.resolve();
    if (convId && user) {
      stopped = fetch(`${API}/chat-stop/${convId}`, {
        method: 'POST',
        headers: { 'X-Session-Token': user.sessionToken },
      }).then(() => undefined, () => undefined);
    }
    // Bekleyen onay/soru kartlarını ve kuyrukları temizle (backend gate'leri reddetti)
    patchConv(key, r => ({
      pendingCommand: null, commandQueue: [], pendingQuestion: null, questionQueue: [],
      activity: null, loading: false,
      ...(r.loading && r.messages[r.messages.length - 1]?.role === 'assistant'
        ? { messages: r.messages.map((m, i) => (i === r.messages.length - 1 ? { ...m, stopped: true } : m)) } : {}),
      // "Send now" without inject keeps its old rule: the queue waits paused
      // unless that message is still there to go out.
      ...(drainAfter ? {} : { queuePaused: r.queue.length > 0 }),
    }), false, 'stop');
    endSentTurn(key);
    // Claude Code's Stop: "If you have messages queued, Claude Code sends them
    // next" - once the backend has cancelled the turn. 'sent' ones wait for
    // their provider receipt (the CLI may run them after the interrupt).
    if (drainAfter) stopped = stopped.then(() => { drainQueueRef.current(key); });
    return stopped;
  }, [API, endSentTurn, patchConv, user]);
  // No arguments: it is also a click handler, and the event is not a flag.
  const stopMessage = useCallback((): Promise<void> => stopTurn(true), [stopTurn]);

  // ── Message queue actions (the chat on screen) ──────────────────────────
  const removeQueued = useCallback((key: number, itemId: number, takeSent = false) => {
    const item = rt(key).queue.find(q => q.id === itemId) ?? null;
    // A 'sent' message is the agent's already: it can be neither edited nor
    // taken back, only deleted once its turn ended without taking it in.
    if (item?.state === 'sent' && !(takeSent && item.turnEnded)) return null;
    if (item) {
      patchConv(key, r => {
        const queue = r.queue.filter(q => q.id !== itemId);
        return { queue, queuePaused: r.queuePaused && queue.length > 0 };
      });
    }
    return item;
  }, [patchConv, rt]);

  const deleteQueued = useCallback((itemId: number) => {
    const key = keyOf(activeConvIdRef.current);
    const item = removeQueued(key, itemId, true);
    // A message that will never be sent takes its notes' pins with it.
    if (item?.chips?.length && key) clearBrowserPins(key, item.chips);
  }, [removeQueued]);

  // Takes the message out of the queue and hands it back for the composer (its notes go back into the composer's chips).
  const editQueued = useCallback((itemId: number) => {
    const key = keyOf(activeConvIdRef.current);
    const item = removeQueued(key, itemId);
    if (item?.chips?.length) addBrowserChips(key, item.chips);
    return item;
  }, [removeQueued]);

  // "Send next" on a paused queue. While the chat is busy the message stays
  // at the head and goes out at the next clean turn end.
  const resumeQueue = useCallback(() => {
    const key = keyOf(activeConvIdRef.current);
    patchConv(key, () => ({ queuePaused: false }));
    return drainQueue(key);
  }, [drainQueue, patchConv]);

  // "Send now": the message moves to the head, the running turn is stopped
  // through the ordinary Stop, and the message goes out once the backend has
  // cancelled that turn.
  const sendingNowRef = useRef<Set<number>>(new Set());
  const sendQueuedNow = useCallback(async (itemId: number) => {
    const key = keyOf(activeConvIdRef.current);
    const item = rt(key).queue.find(q => q.id === itemId);
    if (!item || item.state === 'sent' || sendingNowRef.current.has(itemId)) return false;
    // A Claude or Codex turn reads it in the same turn; nothing is stopped.
    if (rt(key).loading && canInject(item)) return injectQueued(key, itemId);
    sendingNowRef.current.add(itemId);
    try {
      patchConv(key, r => ({ queue: [item, ...r.queue.filter(q => q.id !== itemId)] }));
      if (rt(key).loading) await stopTurn(false);
      // The user may have deleted or edited this message while Stop was
      // pending; draining then sent a different one they never asked for, so
      // the queue stays as Stop left it (Codex queueaudit, 28 Sep 2026).
      const still = rt(key).queue.find(q => q.id === itemId);
      if (!still) return false;
      patchConv(key, r => ({
        queue: [still, ...r.queue.filter(q => q.id !== itemId)], queuePaused: false,
      }));
      return drainQueue(key);
    } finally {
      sendingNowRef.current.delete(itemId);
    }
  }, [canInject, drainQueue, injectQueued, patchConv, rt, stopTurn]);

  // The chat holding a gate; the screen's chat when none does (a card set
  // directly through `setPendingQuestion`).
  const ownerOf = (match: (r: ConvRuntime) => boolean) => {
    const hit = Object.entries(runtimesRef.current).find(([, r]) => match(r));
    return hit ? Number(hit[0]) : keyOf(activeConvIdRef.current);
  };

  const convStatus = useMemo(() => {
    const out: Record<number, ConvStatus> = {};
    for (const [key, r] of Object.entries(runtimes)) {
      const id = Number(key);
      if (id === NO_CONV) continue;
      if (isAwaiting(r)) {
        out[id] = 'awaiting';
      }
      else if (r.loading) out[id] = 'running';
      else if (r.unread && id !== activeConvId) out[id] = 'unread';
    }
    return out;
  }, [runtimes, activeConvId]);

  // What each working chat does now, for the chat list. The same object until a step begins or ends or the
  // status line changes, so a stream of words does not redraw the row.
  const nowRef = useRef<Record<number, ChatNow>>({});
  const chatNow = useMemo(() => {
    const out: Record<number, ChatNow> = {};
    let same = true;
    for (const [key, r] of Object.entries(runtimes)) {
      const id = Number(key);
      if (id === NO_CONV || !r.loading) continue;
      const last = r.messages[r.messages.length - 1];
      const answer = last?.role === 'assistant' ? last : null;
      const step = answer?.tool_calls?.[answer.tool_calls.length - 1] ?? null;
      const next: ChatNow = { detail: r.activity?.detail ?? '', step, over: step?.success !== undefined, plays: !!step?.progress?.frames, wrote: !!answer?.content };
      const was = nowRef.current[id];
      const kept = was && (Object.keys(next) as (keyof ChatNow)[]).every(k => was[k] === next[k]);
      if (!kept) same = false;
      out[id] = kept ? was : next;
    }
    if (same && Object.keys(out).length === Object.keys(nowRef.current).length) return nowRef.current;
    return (nowRef.current = out);
  }, [runtimes]);

  const attention = useMemo(() => {
    const out: Record<number, ChatAttention> = {};
    for (const [key, r] of Object.entries(runtimes)) {
      const id = Number(key);
      if (id === NO_CONV) continue;
      const approvals = [
        ...[r.pendingCommand, ...r.commandQueue].filter(Boolean).map(c => `cmd:${c!.gateId}`),
        ...[r.pendingQuestion, ...r.questionQueue].filter(Boolean).map(q => `q:${q!.gateId}`),
      ];
      if (r.lastCard) approvals.push(`card:${r.lastCard}`);
      out[id] = { approvals, bridgeGates: r.bridgeGates, awaiting: isAwaiting(r), turnEnd: r.turnEnd };
    }
    return out;
  }, [runtimes]);

  return {
    conversations, setConversations,
    activeConvId, setActiveConvId,
    messages, setMessages,
    loading, setLoading, startedAt: screen.startedAt, turnProject: screen.workScope?.project ?? null, turnSteps: screen.workSteps,
    chatInput, setChatInput,
    contextUsage, setContextUsage, applyContextReport,
    isCompacting, setIsCompacting,
    pendingFix, setPendingFix,
    pendingCommand, setPendingCommand, setBridgeGates,
    pendingQuestion, setPendingQuestion,
    activity,
    generationMode, setGenerationMode,
    editingId, setEditingId,
    tempTitle, setTempTitle,
    fetchConversations, fetchMessages, createNewConversation,
    selectConversation, deleteConversation, saveRename,
    branchConversation, setBranchHidden, closeBranch, deleteBranch, renameConversation,
    convStatus, attention, chatNow,
    sendMessage, stopMessage, setWakeDefaults,
    queue: screen.queue, queuePaused: screen.queuePaused,
    bgTasks,
    deleteQueued, editQueued, resumeQueue, sendQueuedNow,
    compactConversation,
    // Kararı backend'e iletir ve İLETİLDİĞİNİ DOĞRULAR. Yanıt gövdesi eskiden
    // hiç okunmuyordu: gate düşmüşse backend {"status":"gate_not_found"} dönüyor,
    // kart yine de kapanıyor ve kullanıcı onayladığını sanıyordu (sessiz veri
    // kaybı, ölçüldü 2026-07-28). Kart yine kapanır — asılı kalması daha kötü —
    // ama kullanıcı ne olduğunu görür.
    approveCommand: async (gateId: string, approved: boolean) => {
      let failure = null as ReturnType<typeof gateFailure>;
      try {
        const res = await fetch(`${API}/command-approval/${gateId}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Session-Token': user?.sessionToken ?? '' },
          body: JSON.stringify({ approved }),
        });
        failure = gateFailure('command', await deliveryFromFetch(res));
      } catch (err) {
        console.warn('approveCommand fetch failed', err);
        failure = gateFailure('command', { httpOk: false, error: err });
      }
      if (failure) showToast(failure.message, failure.type);
      // Çözüldü → kuyrukta sıradaki onayı göster (yoksa kapat)
      // Only while the card is still the one shown: a phone may have closed
      // it during the request (`card_closed`), and promoting then would drop
      // the card that replaced it.
      if (globalCommandRef.current?.gateId === gateId) {
        setPendingCommand(null);
      } else {
        patchConv(ownerOf(r => r.pendingCommand?.gateId === gateId), r => r.pendingCommand?.gateId === gateId ? {
          pendingCommand: r.commandQueue[0] ?? null, commandQueue: r.commandQueue.slice(1),
        } : {});
      }
      // Sonucu ÇAĞIRANA da ver: kart, "Komut onaylandı — çalışıyor..." yeşil
      // toast'ını koşulsuz basıyordu; kullanıcı sarı "iletilemedi" ile yeşili
      // aynı anda görüyordu (Toast.tsx:32 toast'ları diziye ekliyor).
      // Mesajı burada basmaya devam ediyoruz — bu fonksiyonun kart olmadan da
      // (kuyruk yolu) çağrıldığı yerler var.
      return failure;
    },
    // AskUserQuestion (A/B/C) cevabı: { "<soru metni>": "<seçilen label>" }
    answerQuestion: async (gateId: string, answers: Record<string, string>) => {
      let failure = null as ReturnType<typeof gateFailure>;
      try {
        const res = await fetch(`${API}/question-answer/${gateId}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Session-Token': user?.sessionToken ?? '' },
          body: JSON.stringify({ answers }),
        });
        failure = gateFailure('question', await deliveryFromFetch(res));
      } catch (err) {
        console.warn('answerQuestion fetch failed', err);
        failure = gateFailure('question', { httpOk: false, error: err });
      }
      if (failure) showToast(failure.message, failure.type);
      // Çözüldü → kuyrukta sıradaki soruyu göster (yoksa kapat)
      // Same guard as approveCommand: the card may already be gone.
      patchConv(ownerOf(r => r.pendingQuestion?.gateId === gateId), r => r.pendingQuestion?.gateId === gateId ? {
        pendingQuestion: r.questionQueue[0] ?? null, questionQueue: r.questionQueue.slice(1),
      } : {});
      return failure;
    },
  };
};
