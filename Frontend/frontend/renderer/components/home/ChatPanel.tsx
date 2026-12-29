import React, { useCallback, useState, useEffect, useLayoutEffect, useRef, useMemo } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { ZoomableImage } from './ZoomableImage';
import {
  User,
  Cpu,
  History,
  Trash2,
  AlertTriangle,
  Bot,
  Sparkles,
  RefreshCw,
  Mail
} from 'lucide-react';
import { Message, UserData, FileEntry, GenerationMode, ChatActivity, Conversation } from './types';
import { ModelAvatar } from './ModelAvatar';
import { messageAgent, type MessageModelCatalog } from './messageAgent';
import { MarkdownRenderer } from './MarkdownRenderer';
import { AnswerBody } from './AnswerBody';
import { CardSlot, markCardDecision, showChat } from './CardSlot';
import { nowPhase, nowText } from './NowLine';
import { LeadLine, useLeadStand, type LeadEnd } from './LeadLine';
import { CLI_NAME, HelperWatch } from './HelperWatch';
import { CrewScreen } from '../crew/CrewScreen';
import type { RobotsAre } from '../crew/CrewPill';
import { LEAD } from '../crew/places';
import { followCrew } from '../../lib/crewLog';
import { NameSeat } from '../robot/Robot';
import { castOf, numbersOf, type Cast } from '../../lib/robotPhase';
import { useSendMotion } from '../../lib/sendMotion';
import { foldClick } from '../../lib/foldMotion';
import { addDecision, decisionsOf, deliveryVerdict, onDecisions, verdictKey, type Verdict } from '../../lib/decisions';
import { stripBidi } from '../../lib/modelText';
import { playCall, playFacts, playGoing, playsByHand, type PlayCall } from '../../lib/playtest';
import { parseBrowserContext } from '../../lib/browserNotes';
import { SlashCommandCard } from './SlashCommandCard';
import { ThinkingBlock } from './ThinkingBlock';
import { ToolGroup } from './ToolGroup';
import { FileCreationApproval, PendingFile } from './FileCreationApproval';
import { FileDeleteApproval } from './FileDeleteApproval';
import { CommandApproval } from './CommandApproval';
import { QuestionApproval } from './QuestionApproval';
import { DiffViewer, DiffData } from './DiffViewer';
import type { GateFailure } from '../../hooks/home/gateResponse';
import { fileCard, removeFileCard, type FileCard, type FileSetter } from '../../lib/fileCards';
import { MCP_MSG_ID, McpActiveGate } from '../../hooks/home/useMCPApproval';
import { McpApprovalCards } from './McpApprovalCards';
import { MessageNotices } from './MessageNotices';
import { modelFamily } from '../../lib/modelFamily';
import { invokeVia } from '../../hooks/home/useFileSystem';
import { useBgTasks, type BgTask, type ChatMessage } from '../../hooks/home/useChat';
import type { QueuedView } from '../../hooks/home/useTurnQueue';
import type { Helper, SayHelper } from '../../hooks/home/useHelpers';
import { QueuedMessages } from './QueuedMessages';
import { HelperResultCard, isHelperFuse, isHelperResult, parseHelperResult } from './HelperResultCard';
import { FuseNotice, type ContinueAnswer } from './MessageNotices';

/**
 * hh:mm for a message's author line. The backend stores naive local "YYYY-MM-DD HH:MM:SS" (no
 * zone), which `new Date` would read as local anyway but parses differently across engines, so
 * that form is read literally; ISO stamps from the live stream go through Date. An unparsable
 * stamp shows no time rather than a wrong one.
 */
/** The browser notes a sent message carried, as compact chips instead of the raw block. */
function UserBrowserChips({ content }: { content: string }) {
  const { t } = useLang();
  const { blocks } = parseBrowserContext(content);
  if (blocks.length === 0) return null;
  return (
    <div className="msg-browser-chips" data-testid="msg-browser-chips">
      {blocks.map((block, i) => (
        <span key={i} className="msg-browser-chip">
          {block.kind === 'note' ? t(block.count === 1 ? 'chat.noteSummaryOne' : 'chat.noteSummary', { n: String(block.count) }) : t('chat.pageSummary')}
          {block.site ? ` · ${stripBidi(block.site)}` : ''}
        </span>
      ))}
    </div>
  );
}

export const clockOf = (stamp?: string | null): string => {
  if (!stamp) return '';
  const naive = /^\d{4}-\d{2}-\d{2}[ T](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?$/.exec(stamp);
  if (naive) return `${naive[1]}:${naive[2]}`;
  const d = new Date(stamp);
  if (Number.isNaN(d.getTime())) return '';
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};

const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() || p;
/** The answers a question card sent, as one readable line per answer; every question skipped leaves a dash. */
export const answerText = (answers: Record<string, string>): string => Object.values(answers).join('\n') || '–';

/** The newest messages are drawn with the chat itself: it opens at its end. */
const DRAWN_AT_ONCE = 8;

/** At most this many task names in the background row, then "+k". */
const BG_TASK_NAMES = 3;

/**
 * The quiet line for background tasks that run while no turn does: no spinner,
 * no stop, the composer stays free. The elapsed time is the oldest task's.
 */
const BgTasksRow: React.FC<{ tasks: BgTask[] }> = ({ tasks }) => {
  const { t } = useLang();
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(id);
  }, []);
  const names = tasks.slice(0, BG_TASK_NAMES).map(task => stripBidi(task.desc)).join(', ')
    + (tasks.length > BG_TASK_NAMES ? ` ${t('chat.bgTasks.more', { k: String(tasks.length - BG_TASK_NAMES) })}` : '');
  const starts = tasks.map(task => task.started_at).filter((v): v is number => typeof v === 'number');
  const secs = starts.length ? Math.max(0, Math.floor(now - Math.min(...starts))) : null;
  return (
    <div className="bg-tasks-row" data-testid="bg-tasks-row" aria-live="polite">
      <span className="bg-tasks-text">{t('chat.bgTasks.running', { n: String(tasks.length), names })}</span>
      {secs !== null && (
        <span className="working-meta num">· {Math.floor(secs / 60)}:{String(secs % 60).padStart(2, '0')}</span>
      )}
    </div>
  );
};

/** Fixed start of a stored note between chats (backend `mailbox.MAIL_MARKER`). */
export const MAIL_MARKER = '📨';
export const isMailNote = (msg: Pick<Message, 'role' | 'content'>) =>
  msg.role === 'system' && typeof msg.content === 'string' && msg.content.startsWith(MAIL_MARKER);

type TeamSender = { remote_from_name?: string | null; remote_from_title?: string | null };
const TEAM_NOTE_PREFIX = /^Takım arkadaşı(?:[ \t]*:[ \t]*|[ \t]+|$)/u;

function teamNoteParts(msg: Message & TeamSender & { metadata?: TeamSender | null }) {
  if (msg.role !== 'system' || typeof msg.content !== 'string') return null;
  const name = msg.metadata?.remote_from_name ?? msg.remote_from_name;
  const title = msg.metadata?.remote_from_title ?? msg.remote_from_title;
  const text = msg.content.startsWith(MAIL_MARKER) ? msg.content.slice(MAIL_MARKER.length).trimStart() : msg.content;
  const hasSender = typeof name === 'string' || typeof title === 'string';
  if (!TEAM_NOTE_PREFIX.test(text)) {
    if (!hasSender) return null;
    return { sender: [name, title].filter(Boolean).join(' · '), body: text.replace(/^#\d+ ".*?":\s*/u, '') };
  }

  const note = text.replace(TEAM_NOTE_PREFIX, '');
  const knownSender = [name, title].filter(Boolean).join(' · ');
  if (name && title && note.startsWith(knownSender)) {
    return { sender: knownSender, body: note.slice(knownSender.length).replace(/^:?\s*/u, '') };
  }
  const header = /^[^\r\n]+?(?=:[ \t]|:\r?\n|\r?\n|$)/u.exec(note)?.[0] ?? '';
  const separator = header.indexOf(' · ');
  const fallbackName = separator < 0 ? header : header.slice(0, separator);
  const fallbackTitle = separator < 0 ? '' : header.slice(separator + 3);
  return {
    sender: [name || fallbackName, title || fallbackTitle].filter(Boolean).join(' · '),
    body: note.slice(header.length).replace(/^:?\s*/u, ''),
  };
}
/** A note the startup sweep could not deliver because the app restarted
 *  (backend `mailbox.UNDELIVERED_MARKER`, owner decision, 28 Sep 2026). A
 *  distinct marker from MAIL_MARKER on both sides of this line, on purpose:
 *  it renders grey here instead of the amber mail-note style, and it stays
 *  off `is_mail_message` on the backend so a CLI handoff never replays it as
 *  a note the model could act on. */
export const UNDELIVERED_MARKER = '📭';
export const isUndeliveredNote = (msg: Pick<Message, 'role' | 'content'>) =>
  msg.role === 'system' && typeof msg.content === 'string' && msg.content.startsWith(UNDELIVERED_MARKER);
/** Start of the row that ends history imported from a terminal Claude Code session (backend
 *  claude_sessions import). Matched on the base character: the emoji selector may be dropped. */
export const IMPORT_MARKER = '⌨️';
const SYSTEM_NOTES: [RegExp, TKey][] = [
  [/^\[Sistem\] Durdurma şu arka plan işlerini kesti: ([\s\S]*)\. Gerekirse yeniden başlat\.$/, 'chat.systemNote.stopped'],
  [/^\[Sistem\] Oturum kapatıldı \(.*?\); şu arka plan işleri sonlandırıldı: ([\s\S]*)\. Gerekirse yeniden başlat\.$/, 'chat.systemNote.closed'],
  [/^Arka planda başlayan tur bir hatayla bitti\.()/, 'chat.systemNote.failed'],
];
/** Label and names of a note the backend wrote about ended work; null for a wake row.
    The stored text is the one the agent got, always in Turkish. */
export const systemNote = (content: string): { key: TKey; detail: string } | null => {
  for (const [pattern, key] of SYSTEM_NOTES) {
    const found = pattern.exec(content);
    if (found) return { key, detail: found[1] };
  }
  return content.startsWith('[Sistem] ') && !content.startsWith('[Sistem] Sen yokken')
    ? { key: 'chat.systemNote', detail: content.slice(9) } : null;
};

export const isImportDivider = (msg: Pick<Message, 'role' | 'content'>) =>
  msg.role === 'system' && typeof msg.content === 'string' && msg.content.startsWith('⌨');
/** A forwarded reply's header tag (backend `mailbox.AUTO_FORWARD_TAG`): the
 *  other chat ended its turn without sending, so its last message came here. */
export const MAIL_AUTO_TAG = '[otomatik iletildi]';
const MAIL_AUTO_HEADER = /^(📨 #\d+) \[otomatik iletildi\] /gmu;
/** The note text without the tag, and whether any note in it carried one. */
export const mailNoteParts = (content: string) => {
  const text = content.replace(MAIL_AUTO_HEADER, '$1 ');
  return { text, autoForwarded: text !== content };
};

/**
 * Nothing to draw in the thread: no chat yet, or a chat with no messages and no turn running,
 * and no Unity request waiting. home.tsx shows the empty new chat (mission board) in that case;
 * ChatPanel draws nothing. One predicate for both, so they cannot disagree.
 *
 * The MCP card is the exception on purpose (see `hasMcpCard` below): the bridge works without a
 * chat, and a card hidden behind an empty-state screen is rejected after 180 s unseen.
 */
export const isChatEmpty = (
  activeConvId: number | null,
  messageCount: number,
  loading: boolean,
  hasMcpCard: boolean,
): boolean => !hasMcpCard && (!activeConvId || (messageCount === 0 && !loading));

interface ChatPanelProps {
  messages: ChatMessage[];
  modelCatalog?: MessageModelCatalog;
  activeConvId: number | null;
  user: UserData | null;
  loading: boolean;
  turnStartedAt?: number | null;
  lang: string;
  thinkingLevel: 'auto' | 'off' | 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';
  workspacePath: string | null;
  handleExportToUnity: (code: string) => void;
  pendingGenFiles: { files: PendingFile[]; messageId: number } | null;
  setPendingGenFiles: (val: any) => void;
  pendingFix: { data: DiffData; messageId?: number; applied?: boolean; gateId?: string } | null;
  setPendingFix: (val: any) => void;
  openedFilePath: string | null;
  setCode: (code: string) => void;
  setOriginalCode?: (code: string) => void;
  refreshFileTree: () => void;
  openFile: (path: string) => void;
  sendMessage: (msg: string, images?: undefined, videos?: undefined, files?: undefined, source?: 'crew') => unknown;
  onCliLogin?: (family: string) => void;
  messagesEndRef: React.RefObject<HTMLDivElement>;
  ipc: any;
  showToast: (msg: string, type: 'success' | 'error' | 'warning' | 'info') => void;
  diffFile: any | null;
  setDiffFile: (val: any | null) => void;
  pendingDelete: { path: string; messageId: number } | null;
  setPendingDelete: (val: any | null) => void;
  pendingCommand: { command: string; gateId: string; messageId: number; kind?: 'shell' | 'unity' | 'mail'; riskReason?: string; riskDetail?: string } | null;
  setPendingCommand: (val: any | null) => void;
  /** Kararın backend'e ULAŞMADIĞINI döner (`null` = ulaştı). Kart, başarı
   *  iddiasını buna bakarak basar; hata metnini çağrılan taraf kendi basıyor. */
  onApproveCommand: (gateId: string, approved: boolean) => Promise<GateFailure | null>;
  pendingQuestion: { questions: any[]; gateId: string; messageId: number } | null;
  setPendingQuestion: (val: any | null) => void;
  onAnswerQuestion: (gateId: string, answers: Record<string, string>) => Promise<GateFailure | null | void>;
  deleteFile: (path: string) => Promise<boolean>;
  setIsTerminalOpen: (val: boolean) => void;
  /** Backend kök adresi. Kart kararları buraya POST'lanır. Eskiden
   *  `window.__API__` global'inden okunuyordu — test edilemez ve sessizce boş
   *  kalabilir bir bağımlılıktı. */
  apiBase: string;
  /** Karar bekleyen MCP isteği; `null` ise MCP kartı yok. `useMCPApproval`'dan. */
  mcpGate: McpActiveGate | null;
  mcpWorkspaceMismatch: boolean;
  /** Karsilastirma henuz yapilamiyor; banner "dogrulaniyor" der. */
  mcpWorkspaceCheckPending?: boolean;
  mcpOpenWorkspacePath: string | null;
  onMcpResolved: () => void;
  // Canlı aktivite (status event'leri): "🤖 Subagent çalışıyor · 45.2k token" gibi.
  activity?: ChatActivity | null;
  /** Titles for the `@<id>` chips in the user's bubbles. */
  conversations?: Conversation[];
  /** A phone is paired: pending cards say it can approve there too. */
  phonePaired?: boolean;
  /** Messages waiting for the running turn, drawn in the flow (INFO_DESIGN.md C1). */
  queued?: QueuedView[];
  onRemoveQueued?: (item: QueuedView) => void;
  /** The chat's helpers, for the result cards' model and time. */
  helpers?: Helper[];
  /** The chat's current model, for the moment before a new turn says which one runs it. */
  pick?: { provider?: string | null; model?: string | null };
  /** Chats of helpers whose card is on the screen: known before their own record says so. */
  askingHelpers?: ReadonlySet<number>;
  /** Opens a helper's read-only conversation in the workspace (by its id or its chat). Pressing a robot ends here too. */
  onOpenHelper?: (ref: { agentId?: string; chatId?: number | null }) => void;
  /** What the full-screen crew view needs beyond the chat (components/crew). Without it a pressed robot opens the helper's conversation. */
  crew?: {
    fetchedAt: number;
    onStop: React.ComponentProps<typeof CrewScreen>['onStop'];
    onStopAll: () => void | Promise<boolean>;
    onSay?: SayHelper;
    stale?: boolean;
    onClear: () => void;
    /** Brings the waiting card of this helper's chat to the front of the queue. */
    onBringCard: (chatId: number) => void;
    /** Opened from outside the chat, on somebody (`LEAD` or a helper's id): the pill, or a helper's conversation. */
    opened: { first: string; fromTalk?: boolean } | null;
    onClosed: () => void;
    onTalk: (agentId: string) => void;
    onRobots: (are: RobotsAre) => void;
  } | null;
  /** The fuse held this chat after too many automatic turns in a row. */
  fuse?: { onContinue: () => Promise<ContinueAnswer | boolean>; tripped?: boolean; held?: number } | null;
}

/** How an answer ended, from what it carries itself. Null: nothing says so. */
const endOf = (msg: Message | null | undefined): LeadEnd => !msg ? null
  : msg.stopped ? 'stop'
  : msg.took_ms != null ? 'done'
  : msg.notices?.some(n => n.kind === 'stopped') || /(?:^|\n)❌ /.test(msg.content ?? '') ? 'fail' : null;
const MOOD = { done: 'calm', fail: 'hurt', stop: 'shut' } as const;

/** Pictures of the game the main agent made in this answer, oldest first. */
const leadPictures = (msg: Message | undefined): string[] => {
  const calls = (msg?.tool_calls ?? []).map(playCall).filter((c): c is PlayCall => !!c);
  return calls.length ? playFacts(calls).reel.map(s => s.path).slice(-6) : [];
};

export const ChatPanel: React.FC<ChatPanelProps> = ({
  messages,
  modelCatalog,
  activeConvId,
  user,
  loading,
  turnStartedAt,
  thinkingLevel,
  workspacePath,
  handleExportToUnity,
  pendingGenFiles: createRequest,
  setPendingGenFiles,
  pendingFix,
  setPendingFix,
  openedFilePath,
  setCode,
  setOriginalCode,
  refreshFileTree,
  openFile,
  sendMessage,
  onCliLogin,
  messagesEndRef,
  ipc,
  showToast,
  diffFile,
  setDiffFile,
  pendingDelete: deleteRequest,
  setPendingDelete,
  pendingCommand,
  setPendingCommand,
  onApproveCommand,
  pendingQuestion,
  setPendingQuestion,
  onAnswerQuestion,
  deleteFile,
  activity,
  apiBase,
  mcpGate,
  mcpWorkspaceMismatch,
  mcpWorkspaceCheckPending,
  mcpOpenWorkspacePath,
  onMcpResolved,
  conversations,
  phonePaired,
  queued,
  onRemoveQueued,
  helpers,
  pick,
  askingHelpers,
  onOpenHelper,
  crew,
  fuse,
}) => {
  const { t } = useLang();
  // The drawn older messages. A stream redraws this panel many times a second; React skips an
  // element it gets back unchanged, so only the newest messages cost anything (22 Dec 2026).
  const rowsRef = useRef(new Map<number, { deps: readonly unknown[]; row: React.ReactNode }>());
  const bgTasks = useBgTasks(activeConvId);
  const columnRef = useRef<HTMLDivElement>(null);
  const pendingGenFiles = createRequest && fileCard(createRequest, createRequest.messageId === MCP_MSG_ID ? mcpGate?.gateId : undefined);
  const pendingDelete = deleteRequest && fileCard(deleteRequest, deleteRequest.messageId === MCP_MSG_ID ? mcpGate?.gateId : undefined);
  const close = (card: FileCard, set: FileSetter) => {
    if (card.close) return card.close();
    removeFileCard(set, card.id);
    return true;
  };
  showChat(activeConvId);
  const shownConv = useRef(activeConvId);
  shownConv.current = activeConvId;
  const [announcement, setAnnouncement] = useState<{ key: string; text: string } | null>(null);
  useLayoutEffect(() => { setAnnouncement(null); }, [activeConvId]);
  // A plain state update, so the line is drawn in the same pass that takes its card away. A store
  // subscription draws at once: the line came first and pushed the card down.
  const [, redraw] = useState(0);
  useEffect(() => onDecisions(() => redraw(n => n + 1)), []);
  useSendMotion(columnRef, activeConvId, messages, queued);
  // A card keeps the file/workspace it was created for across editor navigation.
  const fixTarget = useRef<{ data: DiffData; path: string | null; workspace: string | null } | null>(null);
  if (!pendingFix) fixTarget.current = null;
  else if (fixTarget.current?.data !== pendingFix.data) {
    fixTarget.current = { data: pendingFix.data, path: openedFilePath, workspace: workspacePath };
  }
  const currentEditor = useRef({ path: openedFilePath, workspace: workspacePath });
  currentEditor.current = { path: openedFilePath, workspace: workspacePath };
  // Stable across stream tokens, so the memoised bubbles do not re-parse.
  const mentionTitles = useMemo(
    () => new Map((conversations || []).map(c => [c.id, c.title] as [number, string])),
    [conversations]);

  /**
   * The text shown to the user when a write is refused.
   *
   * A refusal arrives as `{success:false, error}` (main/background.ts:397-418);
   * invokeVia maps a rejected call (remote mode) to the same shape. The
   * refusal is real, for example a `.cs` outside `Assets/Scripts` is rejected by
   * `isAllowedWorkspaceWriteFile`. The raw `error` is carried VERBATIM:
   * "something went wrong" tells the user nothing, "code/text files inside the
   * workspace can be written" does.
   */
  const writeErrorText = (name: string, res: any) =>
    t('chat.writeFailed', { ad: name, hata: res?.error || t('common.unknownError') });

  // 12400 → "12.4k" (aktivite satırı + usage özeti için)
  const fmtTok = (n?: number | null) =>
    typeof n === 'number' && n > 0 ? (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${n}`) : null;

  // Backend'den BAĞIMSIZ, saniyede tikleyen sayaç: token/aktivite metni uzunca
  // değişmese bile (örn. büyük bir dosya okunurken) kullanıcı "hala çalışıyor mu
  // yoksa dondu mu" diye soruyordu — bu sayaç ilerliyorsa süreç KESİN canlı,
  // donarsa (donmuş sayı) gerçekten bir renderer/bağlantı sorunu var demektir.
  const [elapsedSec, setElapsedSec] = useState(0);
  const fallbackChat = turnStartedAt == null ? activeConvId : null;

  useLayoutEffect(() => {
    if (!loading) return;
    const start = turnStartedAt ?? Date.now();
    const tick = () => setElapsedSec(Math.max(0, Math.floor((Date.now() - start) / 1000)));
    tick();
    const iv = setInterval(tick, 1000);
    return () => clearInterval(iv);
  }, [loading, turnStartedAt, fallbackChat]);
  // The turn can end while its last words are still being written; until they stand the work is not over for the reader.
  const [writing, setWriting] = useState<number | null>(null);
  const onWriting = useCallback((id: number, on: boolean) => setWriting(was => (on ? id : was === id ? null : was)), []);
  const working = loading || (writing !== null && writing === messages[messages.length - 1]?.id);
  useEffect(() => { if (!working) setElapsedSec(0); }, [working]);
  // Its turn is over but the results of its helpers will wake it: it waits for them, and says so.
  // It stays until the last one has handed over what it brought.
  const [crewHere, setCrewHere] = useState(false);
  const crewWaits = !loading && !(fuse?.held) && (crewHere || !!helpers?.some(h => h.status === 'running' && !h.dismissed));
  const { stand: leadStand, came: leadCame, home: leadIsHome } = useLeadStand(activeConvId, working && messages.length > 0, crewWaits && messages.length > 0);
  const fmtElapsed = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;

  /**
   * MCP köprüsünden gelen, gerçek bir sohbet mesajına bağlı OLMAYAN bir onay
   * kartı bekliyor mu?
   *
   * Aşağıdaki iki erken `return` bu kontrol olmadan kartı YUTUYORDU: köprü
   * (`approval_bridge.py`) ürünün sohbet durumundan bağımsız çalışıyor, yani
   * "henüz konuşma açılmamış" ya da "mesaj listesi boş" olduğu anda gelen bir
   * istek ekrana hiç çıkmıyor, 180 sn sonra reddediliyordu. Kartın kendisi
   * zaten mesaj listesinin DIŞINDA (`McpApprovalCards`) çiziliyor; onu boş
   * listeye takılan bir kapının arkasında bırakmak gizli bir bağımlılıktı.
   *
   * Koşul artık dört ayrı `messageId` karşılaştırması değil tek bir kayda
   * bakıyor: kartı kuran hook zaten "şu an karar bekleyen istek bu" diyor.
   * Dördünü burada tekrar saymak, hook ile ayrışabilecek ikinci bir doğruluk
   * kaynağıydı — bu depodaki arızaların ortak biçimi tam olarak o.
   */
  const hasMcpCard = mcpGate !== null;

  /**
   * The card is about to leave: keep what was decided as a line in the answer it interrupted. True when it
   * is written there; the chat then says it, and a toast would be the same news in a second place.
   */
  const decided = (messageId: number, key: string, verdict: Verdict, what: string, more: { code?: boolean; who?: string } = {}): boolean => {
    const answer = messages.find(m => m.id === messageId && m.role === 'assistant')
      ?? (mcpTarget?.id === messageId ? targetAnswer : null);
    if (!answer) return false;
    const added = addDecision(messageId, { key, verdict, what, at: answer.content.length, steps: answer.tool_calls?.filter(s => s.success !== undefined).length ?? 0, ...more });
    if (added && shownConv.current === activeConvId) {
      setAnnouncement({ key, text: [t(verdictKey(verdict)), more.who, what].filter(Boolean).map(stripBidi).join(' · ') });
    }
    return true;
  };
  const lastAnswer = messages[messages.length - 1]?.role === 'assistant' ? messages[messages.length - 1] : null;

  // A retry after another answer still replaces its original line.
  const prior = mcpGate && messages.find(m => decisionsOf(m.id).some(d => d.key === mcpGate.gateId));
  const targetAnswer = prior ?? lastAnswer;
  const mcpTarget = targetAnswer && { id: targetAnswer.id };

  // Who was pressed; the chat it was pressed in: another chat takes its own crew's screen away with it.
  const [crewAt, setCrewAt] = useState<{ chat: number | null; first: string; opener: HTMLElement | null } | null>(null);
  const openCrew = useCallback((first: string, opener: HTMLElement | null) => setCrewAt({ chat: activeConvId, first, opener }), [activeConvId]);
  const crewShown = crew && (crewAt?.chat === activeConvId ? crewAt : crew.opened ? { chat: activeConvId, opener: null, ...crew.opened } : null);
  const closeCrew = useCallback(() => { setCrewAt(null); crew?.onClosed(); }, [crew?.onClosed]); // eslint-disable-line react-hooks/exhaustive-deps
  if (crewAt && crewAt.chat !== activeConvId) setCrewAt(null);
  // Written down also while the screen is closed: the backend keeps only the newest few steps.
  followCrew(helpers ?? []);

  // The empty new chat is drawn by home.tsx in the thread's place (mission board).
  if (isChatEmpty(activeConvId, messages.length, loading, hasMcpCard)) return null;

  /**
   * Mesaja bağlı (API akışı) düzeltme kartı — `messageId === msg.id`.
   *
   * MCP akışının kartı BURADA DEĞİL, `McpApprovalCards` içinde. 2026-07-29'da
   * ikisi tek elemanda birleştirilmişti; gerekçesi "MCP dalı hiç yazılmamıştı,
   * kopyalar sessizce ayrışıyor" idi. Akışlar ayrı bileşenlere alınınca o
   * gerekçe düştü ve birleşik eleman iki farklı davranışı (köprüye POST vs.
   * IPC ile diske yazma) tek `if` ile taşıyan bir yük haline geldi.
   *
   * `pendingFix.gateId` bu daldan kaldırıldı çünkü o alanı YALNIZ
   * `useMCPApproval` yazıyor ve o kayıt `messageId: MCP_MSG_ID` taşıyor —
   * gerçek bir `msg.id` ile asla eşleşmez, yani buradaki gate dalı ulaşılamaz
   * koddu. (API akışının kendi tipinde `gateId` alanı hiç yok:
   * `useChat.ts:29`.)
   */
  // The card of a helper: that helper's robot raises its hand, not the one of the chat's own agent.
  const cardWaits = (hasMcpCard && !mcpGate?.helper) || [pendingGenFiles, pendingDelete, pendingCommand, pendingQuestion].some(card => !!card && card.messageId === lastAnswer?.id);
  const game = loading ? playGoing(lastAnswer?.tool_calls, lastAnswer?.content ?? '') : null;
  // The robot of the chat is the one that wrote the newest answer; its body is on the last line while it is at work.
  const newestAnswer = messages.findLast(m => m.role === 'assistant');
  const leadCast: Cast = loading && !newestAnswer?.provider ? castOf(pick?.provider, pick?.model) : castOf(newestAnswer?.provider, newestAnswer?.model);
  const decidedLast = !!lastAnswer && decisionsOf(lastAnswer.id).some(d => d.at === lastAnswer.content.length && d.verdict !== 'undelivered' && d.verdict !== 'unsure');
  const nowFacts = { waiting: cardWaits, playing: !!game && !playsByHand(lastAnswer?.tool_calls), decided: decidedLast, activity, steps: lastAnswer?.tool_calls, text: lastAnswer?.content };
  const leadNow = leadStand === 'crew' || (crewWaits && !working) ? { phase: cardWaits ? 'ask' as const : 'wait' as const, text: t(cardWaits ? 'now.yours' : 'now.crew') }
    : { phase: nowPhase(t, nowFacts), text: nowText(t, nowFacts) };
  const end = endOf(newestAnswer);
  const leadRest = { phase: end ?? 'idle' as const, text: end ? t(({ done: 'crew.done', fail: 'crew.failed', stop: 'crew.stopped' } as const)[end]) : t('helper.st.idle') };
  const leadAgent = loading && !newestAnswer?.provider ? null : messageAgent(newestAnswer?.provider, newestAnswer?.model, modelCatalog);
  const target = fixTarget.current;
  const prevRows = rowsRef.current;
  const rows: typeof prevRows = new Map();
  rowsRef.current = rows;
  const pendingFixCard = pendingFix && target ? (
    <DiffViewer
      diffData={pendingFix.data}
      filename={target.path?.split(/[\\/]/).pop() || pendingFix.data?.editor_hint?.split('/').pop()}
      filePath={target.path}
      applied={pendingFix.applied}
      onAccept={async (fixedCode) => {
        const isOpenTarget = () => currentEditor.current.path === target.path
          && currentEditor.current.workspace === target.workspace;
        if (!ipc || !target.path || !target.workspace) {
          showToast(t('chat.fixNoTarget'), 'warning');
          return;
        }
        // Shown at once so edits typed during the write are kept; put back if the write fails.
        if (isOpenTarget()) setCode(fixedCode);
        const res = await invokeVia(ipc, 'write-file', target.path, fixedCode, target.workspace);
        if (!res?.success) {
          if (isOpenTarget() && typeof pendingFix.data?.original_code === 'string') setCode(pendingFix.data.original_code);
          showToast(writeErrorText(target.path.split(/[\\/]/).pop() || target.path, res), 'error');
          return;
        }
        if (isOpenTarget()) {
          setOriginalCode?.(fixedCode);
        }
        setPendingFix((prev: any) => prev ? { ...prev, applied: true } : null);
        refreshFileTree();
        showToast(t('chat.fileUpdated'), 'success');
      }}
      onReject={() => { markCardDecision(`fix-${pendingFix.messageId}`); setPendingFix(null); }}
    />
  ) : null;

  // One request, drawn in the chat and, while the crew view covers it, there too; whichever is pressed decides for both.
  const gateCard = (
    <McpApprovalCards
      gate={mcpGate}
      workspaceMismatch={mcpWorkspaceMismatch}
      workspaceCheckPending={mcpWorkspaceCheckPending}
      openWorkspacePath={mcpOpenWorkspacePath}
      onResolved={onMcpResolved}
      apiBase={apiBase}
      sessionToken={user?.sessionToken ?? ''}
      showToast={showToast}
      refreshFileTree={refreshFileTree}
      pendingGenFiles={pendingGenFiles}
      setPendingGenFiles={setPendingGenFiles}
      pendingDelete={pendingDelete}
      setPendingDelete={setPendingDelete}
      pendingCommand={pendingCommand}
      setPendingCommand={setPendingCommand}
      pendingFix={pendingFix}
      setPendingFix={setPendingFix}
      setDiffFile={setDiffFile}
      onOpenFile={openFile}
      setCode={setCode}
      phonePaired={phonePaired}
      onOpenHelper={onOpenHelper}
      onApproveCommand={onApproveCommand}
      onAnswerQuestion={onAnswerQuestion}
      target={mcpTarget}
      onDecided={(gateId, verdict, what, more) => mcpTarget?.id != null && decided(mcpTarget.id, gateId, verdict, what, more)}
    />
  );

  return (
    <div ref={columnRef} className="thread-col" data-testid="thread-col" onClick={foldClick}>
        <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
          {announcement && <span key={announcement.key}>{announcement.text}</span>}
        </div>
        {messages.map((msg, msgIdx) => {
          const now = msgIdx >= messages.length - DRAWN_AT_ONCE;
          // Everything a settled message is drawn from. The newest one, and one that carries a card
          // or a sign-in button, also reads live state and is always drawn fresh.
          const settled = msgIdx < messages.length - 1 && !msg.authProvider
            && [pendingGenFiles, pendingDelete, pendingCommand, pendingQuestion, pendingFix].every(card => card?.messageId !== msg.id);
          const deps = [msg, messages[msgIdx - 1], messages[msgIdx + 1]?.role, now, t, workspacePath, handleExportToUnity,
            openFile, mentionTitles, isHelperResult(msg) ? helpers : null, onOpenHelper, decisionsOf(msg.id), leadStand !== null && msg === newestAnswer];
          const kept = settled ? prevRows.get(msg.id) : undefined;
          if (kept && kept.deps.every((d, i) => d === deps[i])) {
            rows.set(msg.id, kept);
            return kept.row;
          }
          // /usage, /context → özel kart. Canlı turda mesaj etiketli gelir (slashCommand);
          // geçmişten yüklenende etiket yok → bir önceki kullanıcı mesajından tespit et.
          let slashCmd: string | undefined = msg.slashCommand;
          if (!slashCmd && msg.role === 'assistant' && msgIdx > 0) {
            const prevC = (messages[msgIdx - 1]?.role === 'user' ? messages[msgIdx - 1].content : '').trim().toLowerCase();
            if (prevC === '/usage') slashCmd = 'usage';
            else if (prevC === '/context') slashCmd = 'context';
          }
          let wakeText = msg.content;
          // The backend's notes to the agent about ended background work are not wakes.
          const note = msg.role === 'system' ? systemNote(msg.content ?? '') : null;
          if (msg.role === 'system') {
            wakeText = msg.content.split(' · ').map((part) => {
              const separator = part.indexOf('|');
              if (separator < 0) return part;
              const reason = part.slice(0, separator);
              const detail = part.slice(separator + 1);
              const wakeKey = reason === 'tasks_done_saved'
                ? 'chat.wakeRow.tasks_done_saved'
                : reason === 'tasks_done'
                  ? 'chat.wakeRow.tasks_done'
                  : null;
              // A mail notice's detail is only a chat number; the note itself
              // replaces this row once the turn starts (`wake_message`).
              if (reason === 'mail') return t('chat.wakeRow.mail');
              return wakeKey ? `${t(wakeKey)} — ${detail}` : part;
            }).join(' · ');
          }
          // The message's own agent, never the current selection (Burak,
          // 27 Sep 2026): an answer from before a switch keeps its writer.
          const agent = msg.role === 'assistant' ? messageAgent(msg.provider, msg.model, modelCatalog) : null;
          const teamNote = teamNoteParts(msg);
          const bodyText = msg.role === 'assistant' ? (msg.content ?? '').replace('<!-- SCOPE_WARNING_ACTIVE -->', '') : '';
          const row = (
          <React.Fragment key={msg.id}>
            {isHelperResult(msg) ? (
              // A helper's result (backend subagents.format_result): its own card, then the
              // "Started on its own" line when the parent went on because of it.
              <HelperResultCard
                content={msg.content}
                no={numbersOf((helpers ?? []).filter(h => !h.dismissed)).get(parseHelperResult(msg.content)?.agentId ?? '')}
                helper={helpers?.find(h => h.agent_id === parseHelperResult(msg.content)?.agentId) ?? null}
                latest={!messages.slice(msgIdx + 1).some(m => isHelperResult(m) && parseHelperResult(m.content)?.agentId === parseHelperResult(msg.content)?.agentId)}
                workspacePath={workspacePath}
                onOpenFile={openFile}
                startedTurn={messages[msgIdx + 1]?.role === 'assistant'}
                onOpen={onOpenHelper ? agentId => onOpenHelper({ agentId }) : undefined}
              />
            ) : isHelperFuse(msg) ? (
              <div className="msg-event is-wake" data-role="system" data-testid="helper-fuse-event">
                <RefreshCw size={13} className="shrink-0" aria-hidden="true" />
                <span className="msg-event-v">{t('helper.fuseEvent')}</span>
              </div>
            ) : teamNote ? (
              <div data-testid="team-note" className="msg-note" data-role="system">
                <div className="msg-note-head">
                  <Mail size={13} className="shrink-0" aria-hidden="true" />
                  <span className="msg-note-tag">{t('team.title')}</span>
                  <span>{stripBidi(teamNote.sender) || t('team.teammate')}</span>
                </div>
                <p className="msg-note-body">{stripBidi(teamNote.body)}</p>
              </div>
            ) : isMailNote(msg) ? (() => {
              /* A note another chat's AI left here (backend agentic/mailbox.py).
                 Its own bubble: not the user's words (no blue bubble), and not
                 the muted wake row either, since the note is content the user
                 should read. */
              const note = mailNoteParts(msg.content);
              return (
              <div data-testid="mail-note" className="msg-note">
                <div className="msg-note-head">
                  <Mail size={13} className="shrink-0" aria-hidden="true" />
                  {t('chat.mailNote')}
                  {note.autoForwarded && (
                    <span data-testid="mail-note-auto" className="msg-note-tag">
                      {t('chat.mailNoteAuto')}
                    </span>
                  )}
                </div>
                <p className="msg-note-body">
                  {stripBidi(note.text.slice(MAIL_MARKER.length).trimStart())}
                </p>
              </div>
              );
            })() : isUndeliveredNote(msg) ? (
              /* A note the startup sweep could not deliver (backend
                 agentic/mailbox.py, owner decision, 28 Sep 2026): its own
                 grey bubble, visually distinct from the amber mail-note above
                 so it reads as inactive rather than something this chat can
                 still act on. */
              <div data-testid="mail-note-undelivered" className="msg-note is-undelivered">
                <div className="msg-note-head">
                  <Mail size={13} className="shrink-0" aria-hidden="true" />
                  {t('chat.mailUndelivered')}
                </div>
                <p className="msg-note-body">
                  {stripBidi(msg.content.slice(UNDELIVERED_MARKER.length).trimStart())}
                </p>
              </div>
            ) : isImportDivider(msg) ? (
              /* Where the terminal history ends and this chat continues: a divider line, no bubble. */
              <div data-testid="import-divider" className="msg-event justify-center" data-role="system">
                <span className="h-px flex-1 bg-current opacity-20" aria-hidden="true" />
                <span className="msg-event-k">{stripBidi(msg.content)}</span>
                <span className="h-px flex-1 bg-current opacity-20" aria-hidden="true" />
              </div>
            ) : msg.role === 'system' ? (
              /* AUTO-WAKE row. This branch is MANDATORY: the ternary below only
                 distinguished assistant/other, so a `system` role would render
                 as a BLUE USER BUBBLE — a sentence the user never wrote would
                 look like theirs. The event row is deliberately muted: not a
                 message, but a system marker saying the chat continued on its
                 own. */
              <div className="msg-event" data-role="system">
                <RefreshCw size={13} className="shrink-0" aria-hidden="true" />
                <span className="msg-event-k">{t(note ? note.key : 'chat.wakeRow')}</span>
                {(!note || note.detail) && <span className="msg-event-v">· {note ? note.detail : wakeText}</span>}
              </div>
            ) : msg.role === 'assistant' ? (
              // The author line is the model's nameplate (mockup `.msg-who`): the dot keeps the
              // colour of the model that WROTE the answer (m4), not the current pick.
              <article
                className="msg msg-ai"
                data-role="assistant"
                data-m={agent ? modelFamily(msg.model, agent.brand) : 'other'}
              >
                <div className="msg-who">
                  {/* The dot keeps its place in the line; the robot hangs over it into the margin, and is away while it works below. */}
                  <NameSeat home={msg === newestAnswer} away={leadStand !== null && msg === newestAnswer} cast={castOf(msg.provider, msg.model)} mood={MOOD[endOf(msg) ?? 'done']} />
                  <span className="who-name" data-testid="message-agent" lang="en">
                    {agent ? (agent.model ? `${agent.name} · ${agent.model}` : agent.name) : 'AI'}
                  </span>
                  {clockOf(msg.timestamp) && <time>{clockOf(msg.timestamp)}</time>}
                  {msg.usage && (msg.usage.duration_ms || msg.usage.output_tokens) ? (
                    <span className="msg-meta num">
                      {msg.usage.duration_ms ? `· ${Math.max(1, Math.round(msg.usage.duration_ms / 1000))}sn` : null}
                      {fmtTok(msg.usage.output_tokens) ? ` · ↓${fmtTok(msg.usage.output_tokens)}` : null}
                    </span>
                  ) : null}
                </div>
                <div className="msg-stack">
                  {/* Statik Bulgular */}
                  {msg.smells && msg.smells.length > 0 && (
                    <div className="smells">
                      <div className="smells-head">
                        <AlertTriangle size={13} aria-hidden="true" />
                        <span>Static Analysis</span>
                      </div>
                      <div className="smells-list">
                        {msg.smells.map((s: any, i: number) => (
                          <div key={i} className="smells-row">
                            <span className="smells-line num">
                              L{s.line || "?"}
                            </span>
                            <span>{s.msg}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {msg.thinking && slashCmd && (
                    <ThinkingBlock thinking={msg.thinking} durationMs={msg.thinking_duration_ms} />
                  )}

                  {/* Words, steps and decisions in the order they happened. "Thinking" is said by the line at the end of the thread. */}
                  {slashCmd ? (
                    <>
                      <ToolGroup tools={msg.tool_calls} onOpenFile={openFile} live={loading && msgIdx === messages.length - 1} />
                      {(msg.content || !loading || msgIdx !== messages.length - 1) && (
                        <SlashCommandCard command={slashCmd} text={msg.content} workspacePath={workspacePath} onOpenFile={openFile} />
                      )}
                    </>
                  ) : (
                    <AnswerBody
                      msg={msg}
                      text={bodyText}
                      live={loading && msgIdx === messages.length - 1}
                      card={(cardWaits || hasMcpCard) && msgIdx === messages.length - 1}
                      now={now}
                      decisions={decisionsOf(msg.id)}
                      workspacePath={workspacePath}
                      onExportToUnity={handleExportToUnity}
                      onOpenFile={openFile}
                      onWriting={settled ? undefined : onWriting}
                    />
                  )}

                  <MessageNotices notices={msg.notices} />

                  {/* Tur istatistiği artık mesajın ÜSTÜNDEKİ meta satırında */}

                  {msg.authProvider && onCliLogin && (
                    <div className="msg-actions">
                      <button type="button" className="btn btn-ghost btn-sm"
                        onClick={() => onCliLogin(msg.authProvider!)}>{t('set.cli.loginAgain')}</button>
                    </div>
                  )}

                  {/* Scope Warning Buttons */}
                  {msg.content.includes('SCOPE_WARNING_ACTIVE') && msgIdx === messages.length - 1 && !loading && (
                    <div className="msg-actions">
                      <button type="button" onClick={() => sendMessage(t('chat.generateFull'))} className="btn btn-primary"> ✅ {t('chat.generateFull')} </button>
                      <button type="button" onClick={() => sendMessage(t('chat.simpleVersion'))} className="btn btn-ghost"> ⚡ {t('chat.simpleVersion')} </button>
                    </div>
                  )}

                  {/* File Creation Approval */}
                  {pendingGenFiles && pendingGenFiles.messageId === msg.id && (
                    // No phone hint: this flow writes through IPC on this machine; the card is
                    // not in the backend's card registry, so no phone can decide it.
                    <CardSlot key={pendingGenFiles.id} id={pendingGenFiles.id}><FileCreationApproval
                      progress={pendingGenFiles.progress}
                      files={pendingGenFiles.files}
                      autoAccept={false}
                      onAllWritten={(names) => {
                        if (!close(pendingGenFiles, setPendingGenFiles)) return;
                        decided(msg.id, pendingGenFiles.id, 'approved', names.length === 1 ? t('card.nameCreateOne', { ad: names[0] }) : names.join(', '));
                      }}
                      onAcceptOne={async (file) => {
                        markCardDecision(pendingGenFiles.id);
                        if (!ipc || !workspacePath) return false;
                        const res = await invokeVia(ipc, 'write-file', file.suggestedPath, file.code, workspacePath);
                        if (!res?.success) { showToast(writeErrorText(file.name, res), 'error'); return false; }
                        if (file.suggestedPath === openedFilePath) setCode(file.code);
                        refreshFileTree();
                        return true;
                      }}
                      onSkipOne={() => { }}
                      onAcceptAll={async (files) => {
                        markCardDecision(pendingGenFiles.id);
                        if (!ipc || !workspacePath) return false;
                        const results: boolean[] = [];
                        for (const file of files) {
                          const res = await invokeVia(ipc, 'write-file', file.suggestedPath, file.code, workspacePath);
                          results.push(!!res?.success);
                          if (!res?.success) {
                            // Kalanları yazmaya devam et: bir dosyanın reddedilmesi
                            // (ör. `Assets/Scripts` dışındaki bir `.cs`) diğerlerini
                            // engellemesin. Hata dosya BAŞINA bildirilir, çünkü
                            // sebep dosyaya özgü.
                            showToast(writeErrorText(file.name, res), 'error');
                            continue;
                          }
                          if (file.suggestedPath === openedFilePath) setCode(file.code);
                        }
                        refreshFileTree();
                        return results;
                      }}
                      onDone={() => { close(pendingGenFiles, setPendingGenFiles); }}
                      setDiffFile={setDiffFile}
                      onOpenFile={(path) => openFile(path)}
                    /></CardSlot>
                  )}

                  {/* File Deletion Approval */}
                  {pendingDelete && pendingDelete.messageId === msg.id && (
                    // No phone hint: a local delete, not a registry card (see the create card above).
                    <CardSlot key={pendingDelete.id} id={pendingDelete.id}><FileDeleteApproval
                      progress={pendingDelete.progress}
                      path={pendingDelete.path}
                      lockWhileConfirming
                      onConfirm={async () => {
                        markCardDecision(pendingDelete.id);
                        if (await deleteFile(pendingDelete.path) !== true) return;
                        if (!close(pendingDelete, setPendingDelete)) return;
                        decided(msg.id, pendingDelete.id, 'approved', t('card.nameDelete', { ad: baseName(pendingDelete.path) }));
                      }}
                      onCancel={() => {
                        if (!close(pendingDelete, setPendingDelete)) return;
                        decided(msg.id, pendingDelete.id, 'rejected', t('card.nameDelete', { ad: baseName(pendingDelete.path) }));
                      }}
                    /></CardSlot>
                  )}

                  {/* Komut ya da Unity işlemi onayı — metni `kind` seçiyor */}
                  {pendingCommand && pendingCommand.messageId === msg.id && (
                    <CardSlot id={pendingCommand.gateId} key={pendingCommand.gateId}><CommandApproval
                      command={pendingCommand.command}
                      kind={pendingCommand.kind}
                      riskReason={pendingCommand.riskReason}
                      riskDetail={pendingCommand.riskDetail}
                      phonePaired={phonePaired}
                      onConfirm={async () => {
                        const { gateId, command } = pendingCommand;
                        markCardDecision(gateId);
                        const failure = await onApproveCommand(gateId, true);
                        const verdict = deliveryVerdict('approved', failure);
                        if (verdict && !decided(msg.id, gateId, verdict, command, { code: true }) && !failure) showToast(t('mcp.sentCommand'), 'info');
                      }}
                      onCancel={async () => {
                        const { gateId, command } = pendingCommand;
                        markCardDecision(gateId);
                        const failure = await onApproveCommand(gateId, false);
                        const verdict = deliveryVerdict('rejected', failure);
                        if (verdict && !decided(msg.id, gateId, verdict, command, { code: true }) && !failure) showToast(t('mcp.commandCancelled'), 'info');
                      }}
                    /></CardSlot>
                  )}

                  {/* AskUserQuestion (A/B/C seçim kartı) */}
                  {pendingQuestion && pendingQuestion.messageId === msg.id && (
                    <CardSlot id={pendingQuestion.gateId} key={pendingQuestion.gateId}><QuestionApproval
                      questions={pendingQuestion.questions}
                      phonePaired={phonePaired}
                      onSubmit={async (answers) => {
                        const { gateId } = pendingQuestion;
                        markCardDecision(gateId);
                        const verdict = deliveryVerdict('answered', await onAnswerQuestion(gateId, answers));
                        if (verdict) decided(msg.id, gateId, verdict, answerText(answers));
                      }}
                    /></CardSlot>
                  )}

                  {/* Diff Viewer */}
                  {pendingFix?.messageId === msg.id && <CardSlot id={`fix-${msg.id}`}>{pendingFixCard}</CardSlot>}
                </div>
              </article>
            ) : (
              // The user's message: "YOU · time" over a raised bubble (mockup `.msg-user`).
              <article className="msg msg-user" data-role="user">
                <div className="msg-who">
                  {t('msg.you')}
                  {clockOf(msg.timestamp) && <time>{clockOf(msg.timestamp)}</time>}
                </div>
                {msg.source === 'phone' && (
                  <div data-testid="phone-marker"
                    title={t('chat.fromPhoneTitle', { cihaz: stripBidi(msg.sourceDevice || '') || t('chat.phoneUnnamed') })}
                    className="msg-phone">
                    📱 {stripBidi(msg.sourceDevice || '') || t('chat.phoneUnnamed')}
                  </div>
                )}
                {msg.source === 'agent' && (() => {
                  const name = stripBidi(msg.sourceDevice || '') || t('chat.agentUnnamed');
                  return (
                    <div data-testid="agent-marker" title={t('chat.fromAgentTitle', { name })} className="msg-phone">
                      ⌨️ {t('chat.fromAgent', { name })}
                    </div>
                  );
                })()}
                <div className="msg-body">
                  {msg.images && msg.images.length > 0 && (
                    <div className="msg-images">
                      {msg.images.map((img, i) => (
                        <ZoomableImage key={i} src={img} name={t('chat.image.attachment', { n: i + 1 })} />
                      ))}
                    </div>
                  )}
                  <div className="msg-user-text">
                    {/* Kullanıcının KENDİ mesajı da markdown'dan geçiyor, yani
                        oraya yazdığı bir yol da link olabiliyor. `onOpenFile`
                        burada da geçiliyor: aksi halde link ölü kalırdı ve
                        "bazı linkler açılıyor, bazıları hiçbir şey yapmıyor"
                        diye açıklaması olmayan bir davranış doğardı. */}
                    <MarkdownRenderer content={parseBrowserContext(msg.content).text} onOpenFile={openFile} mentionTitles={mentionTitles} />
                  </div>
                  {msg.files && msg.files.length > 0 && (
                    <div className="msg-browser-chips">
                      {msg.files.map((file, i) => <span className="msg-browser-chip" key={i}>{stripBidi(file.name)}</span>)}
                    </div>
                  )}
                  <UserBrowserChips content={msg.content} />
                </div>
              </article>
            )}
          </React.Fragment>
          );
          if (settled) rows.set(msg.id, { deps, row });
          return row;
        })}

        {/* Background tasks with no turn running: data, not a turn. */}
        {!loading && bgTasks.length > 0 && <BgTasksRow tasks={bgTasks} />}

        {/* The queue's only place is the flow: dimmed bubbles, withdraw only (INFO_DESIGN.md C1). */}
        {queued && queued.length > 0 && <QueuedMessages items={queued} onRemove={item => onRemoveQueued?.(item)} />}

        {fuse && <FuseNotice onContinue={fuse.onContinue} tripped={fuse.tripped} held={fuse.held} />}

        {/* MCP onay kartları — mesaj listesinin DIŞINDA, tek bileşende.
            Kartların markup'ı `McpApprovalCards`'ta duruyor çünkü aynı kartlar
            workspace seçilmemişken de (ChatPanel hiç mount olmadan) çizilmek
            zorunda: köprü ürünün görünüm durumundan bağımsız çalışıyor ve o
            durumda istek 180 sn sonra sessizce reddediliyordu. */}
        {gateCard}

        {/* The helpers at work. Pressing one opens the whole crew, full screen, out of that very robot. */}
        <HelperWatch key={`crew${activeConvId}`} helpers={helpers} asking={askingHelpers} workspacePath={workspacePath} onHere={setCrewHere} onRobots={crew?.onRobots}
          onOpen={(h, from) => (crew ? openCrew(h.agent_id, from) : onOpenHelper?.({ agentId: h.agent_id }))} />

        {/* One line for the whole turn, always at the end: a counter that moves proves the turn is alive ("is it stuck?"). */}
        {leadStand && (
          <LeadLine
            key={`lead${activeConvId}`}
            cast={leadCast}
            stand={leadStand}
            came={leadCame}
            phase={leadNow.phase}
            text={leadNow.text}
            end={end}
            onHome={leadIsHome}
            onOpen={crew ? from => openCrew(LEAD, from) : undefined}
            waiting={cardWaits}
            still={!!game && game.asked > 1}
            tokens={fmtTok(activity?.tokens) ? `${fmtTok(activity?.tokens)} token` : null}
            elapsed={fmtElapsed(elapsedSec)}
          />
        )}

        {crewShown && (
          <CrewScreen
            key={`stage${activeConvId}`}
            API={apiBase} chat={activeConvId} helpers={helpers ?? []} asking={askingHelpers} fetchedAt={crew.fetchedAt}
            modelCatalog={modelCatalog} workspacePath={workspacePath}
            lead={{
              cast: leadCast, name: leadAgent?.name || CLI_NAME[leadCast] || t('crewView.lead'), model: leadAgent?.model ?? null,
              ...(working || crewWaits ? leadNow : leadRest),
              asked: messages.findLast(m => m.role === 'user')?.content ?? null,
              steps: newestAnswer?.tool_calls ?? [], pictures: leadPictures(newestAnswer), since: loading ? turnStartedAt ?? null : null,
            }}
            first={crewShown.first} opener={crewShown.opener}
            card={mcpGate && { of: mcpGate.helper ? mcpGate.helper.chatId ?? LEAD : LEAD, node: React.cloneElement(gateCard, { onOpenHelper: undefined }) }} cardInChat={cardWaits && !mcpGate}
            onBringCard={crew.onBringCard} onStop={crew.onStop} onStopAll={crew.onStopAll} onClear={crew.onClear}
            onSend={text => sendMessage(text, undefined, undefined, undefined, 'crew')} onSay={crew.onSay} stale={crew.stale} onOpenFile={openFile} onTalk={crew.onTalk} fromTalk={'fromTalk' in crewShown && !!crewShown.fromTalk} onClose={closeCrew}
          />
        )}

        <div ref={messagesEndRef} className="thread-end" aria-hidden="true" />

    </div>
  );
};
