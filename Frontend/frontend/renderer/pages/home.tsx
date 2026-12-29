import React, { useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo } from 'react';
import Head from 'next/head';
import dynamic from 'next/dynamic';
import axios from 'axios';
import { ArrowDown, ChevronDown, ChevronUp } from 'lucide-react';
import { LangContext, aktifDilAyarla, ceviriUygula, useLang, type Lang, type TValues } from '../lib/i18n';
import { sohbetKilitliMi } from '../lib/providerGate';
import { getUnsavedEditorContext } from '../lib/editor-context';
import { contentPane } from '../lib/contentPane';
import { displayName } from '../lib/displayName';
import { routeForFile } from '../components/model-viewer/extensions';

import { Sidebar } from '../components/home/Sidebar';
import { EditorPanel, hostOpenTarget } from '../components/home/EditorPanel';
import { CsharpProjectHint } from '../components/home/CsharpProjectHint';
import { TerminalPanel, type DrawerTab } from '../components/home/TerminalPanel';
import { CliLoginPanel } from '../components/home/CliLoginPanel';
import { ChatPanel } from '../components/home/ChatPanel';
import type { ProviderReady } from '../components/home/types';
import { SettingsScreen } from '../components/home/settings/SettingsScreen';
import { APP_VERSION, HelperRetentionContext, UnitySettingsAPI } from '../components/home/settings/SettingsPages';
import type { SettingsPage } from '../components/home/settings/pages';
import { ExportModal } from '../components/home/ExportModal';
import { ModelSelector } from '../components/home/ModelSelector';
import { WorkspaceScreen } from '../components/home/WorkspaceScreen';
import { Workspace, KodPane, PreviewPane, ChangedFiles, toggleTerminalDrawer, type WsDiff, type ChangedFile } from '../components/home/Workspace';
import { ComputerLivePanel } from '../components/home/ComputerLivePanel';
import { BrowserPanel } from '../components/home/BrowserPanel';
import { hasBrowserChips } from '../lib/browserNotes';
import { HierarchyPanel } from '../components/home/HierarchyPanel';
import { InspectorPane } from '../components/home/InspectorPane';
import { useSceneEditorSetting } from '../lib/sceneEditor';
import { useSceneEditor } from '../hooks/home/useSceneEditor';
import { ProjectFiles } from '../components/home/FileTree';
import { DeskEmpty, DeskFiles, DeskNews, DeskShot, DeskShots } from '../components/home/Desk';
import { useDesk } from '../hooks/home/useDesk';
import { chatWork, fileKey } from '../lib/chatWork';
import { useUnityVersion } from '../components/home/ChatRowParts';
import { useReview } from '../hooks/home/useReview';
import { ControlPanel, ThinkingLevel, EffortCaps } from '../components/home/ControlPanel';
import { SessionReportPanel } from '../components/home/SessionReportPanel';
import { UnityMcpToggle } from '../components/home/UnityMcpToggle';
import { hubFailureText, launchProject, launchWithToast, installFromLaunchToast } from '../lib/hub';
import type { JourneyAction } from '../lib/unityJourney';
import { confirmDialog } from '../components/ui/ConfirmDialog';
import { isRemotePage } from '../lib/remote/transport';
import { remoteSession } from '../lib/remote/bootstrap';
import type { PhoneChatSizeError } from '../lib/chatRequest';
import { AnimatedChatInput, type ComposerPickers, type ComposerDraft } from '../components/ui/animated-ai-chat';
import { ToastContainer } from '../components/ui/Toast';

import { useAppInitialization } from '../hooks/home/useAppInitialization';
import { useAuth } from '../hooks/home/useAuth';
import { useDisplayName } from '../hooks/home/useDisplayName';
import { useFileSystem } from '../hooks/home/useFileSystem';
import { useChat, type UserFileAttachment } from '../hooks/home/useChat';
import { useAutoChatTitles } from '../hooks/home/useAutoChatTitles';
import { useDictationSettings } from '../hooks/home/useDictationSettings';
import { useUsageLimits } from '../hooks/home/useUsageLimits';
import { CliDoctorContext, useCliDoctor } from '../hooks/home/useCliDoctor';
import { GROUP_USAGE_FAMILY } from '../lib/usageLimits';
import { CLI_GROUPS, activeProviderKey } from '../components/home/providerGroups';
import { useSideChat, sideQuote } from '../hooks/home/useSideChat';
import { useAIConfig, connectUnityMcp, type UnityLauncher } from '../hooks/home/useAIConfig';
import { useMCPApproval } from '../hooks/home/useMCPApproval';
import { readingPlace, toReadingPlace, type ReadingPlace } from '../lib/readingPlace';
import { useHelpers, helperNudge, type Helper } from '../hooks/home/useHelpers';
import { useCrewTree } from '../hooks/home/useCrewTree';
import { HelperRoom } from '../components/home/HelperRoom';
import { withCrew } from '../lib/crewTree';
import { addDecision } from '../lib/decisions';
import { HelperStrip } from '../components/home/HelperStrip';
import { CrewPill, type RobotsAre } from '../components/crew/CrewPill';
import { LEAD } from '../components/crew/places';
import { helperRef } from '../lib/helperRef';
import { HelperPane, HelperTabLabel } from '../components/home/HelperPane';
import { useChatNotifications } from '../hooks/home/useChatNotifications';
import { useAutoScroll } from '../hooks/home/useAutoScroll';
import { ModelLamp } from '../components/home/ModelLamp';
import { chatNavShortcutDirection, stepChatMessage, type ChatNavDirection } from '../lib/chatNav';
import { useLiveDiagnostics } from '../hooks/home/useLiveDiagnostics';
import { McpApprovalCards } from '../components/home/McpApprovalCards';
import { McpUnknownTray } from '../components/home/McpUnknownTray';
import { ChatTabs, BranchButton, hasBranches } from '../components/home/ChatTabs';
import { SideChatPanel, SideQuestionButton } from '../components/home/SideChatPanel';
import { SidebarToggle } from '../components/home/AwaitingBadge';
import { useRemoteStatus } from '../components/home/RemoteBadge';
import { ModeChip } from '../components/home/ModeChip';
import { modelFamily } from '../lib/modelFamily';
import { useRemoteEffort, useRemoteUi } from '../lib/remoteControl';
import { useAppearance } from '../lib/appearance';
import { awaitingElsewhere } from '../lib/convFamily';
import { useNewChatShortcut } from '../lib/newChatShortcut';
import { useTurnDone, cardOnScreen } from '../lib/turnDone';
import { useWorkspacePanel, useNarrowWindow, useOneSideColumnWhenNarrow, useSidebarFoldedByFocusWidth, tabForPath } from '../lib/workspacePanel';
import { createLiveRevealTracker, mayRevealComputer } from '../lib/computerLiveReveal';
import { usePendingChange } from '../lib/pendingChange';
import { clearSeen, isUnseen, loadSeen, saveSeen, type Seen } from '../lib/changesSeen';
import { ThreadHeader } from '../components/home/ThreadHeader';
import { EmptyChat, questDraft } from '../components/home/EmptyChat';
import { ImportSessionDialog, type ImportedSession } from '../components/home/ImportSessionDialog';
import { AchievementToast } from '../components/home/AchievementToast';
import { ProfileView } from '../components/home/ProfileView';
import { useProfileStats } from '../hooks/home/useProfileStats';
import { latestUnlocked } from '../lib/profileStats';
import { useAchievementQueue } from '../lib/achievementQueue';
import { isChatEmpty } from '../components/home/ChatPanel';
import { GuideScreen } from '../components/home/GuideScreen';
import { GuideTour } from '../components/home/GuideTour';
import { useGuide, type GuideHost } from '../hooks/home/useGuide';
import { capabilities } from '../lib/guide/capabilities';
import { parseGuideCommand } from '../lib/guide/command';
import type { GuideContext, GuideScreenId } from '../lib/guide/registry';
import { guideWorkspaceTab, wants, type PrepareHandlers } from '../lib/guide/prepare';
import type { WsTab, WsWidth } from '../lib/workspacePanel';
import { useLiveSide, shownSides, viewSide } from '../lib/liveSide';
import { useLiveFeatures } from '../lib/liveFeatures';
import { browserRunningIn, useBrowserActiveChats, useComputerRunning } from '../lib/liveRunning';
import { LivePane } from '../components/home/LivePane';
import { LiveWorkContext, useLiveWork, WorkPane } from '../components/home/LiveWork';
import { useBrowserFull } from '../lib/browserFull';
import { stripBidi } from '../lib/modelText';
import { usePhoneLayout, usePhoneRoute } from '../lib/mobile';
import { PhoneShell, useNotificationChat, useRemoteConversationRefresh } from '../components/phone/PhoneShell';

// The guide's prepare-action arguments (REHBER-KAYITLARI.md section 4) in this app's own ids.
const GUIDE_SETTINGS: Record<Parameters<PrepareHandlers['settings']>[0], SettingsPage> = {
  general: 'genel', models: 'modeller', appearance: 'gorunum', unity: 'unity', approval: 'onay', remote: 'uzak', account: 'hesap',
};
const GUIDE_TABS: Record<Parameters<PrepareHandlers['workspace.tab']>[0], WsTab> = { scene: 'dosyalar', files: 'dosyalar', code: 'kod', preview: 'onizleme' };
const GUIDE_WIDTHS: Record<Parameters<PrepareHandlers['workspace.width']>[0], WsWidth> = { narrow: 'dar', half: 'yarim', focus: 'odak' };
const GUIDE_DRAWER: Record<Parameters<PrepareHandlers['drawer']>[0], DrawerTab> = { terminal: 'terminal', console: 'konsol', problems: 'sorunlar', connections: 'baglantilar' };
/** What a guide topic changed and gives back when it ends. */
type GuideSnapshot = { open: boolean; width: WsWidth; tab: WsTab; terminal: boolean; drawerTab: DrawerTab; convId: number | null };

// Lazy island: keeps three.js out of the eager bundle, which nothing else in
// this app needs, and off the server render (it touches WebGL on mount).
const ModelPreviewPanel = dynamic(() => import('../components/model-viewer/ModelPreviewPanel'), { ssr: false });
// Second lazy island: the image panel shares the preview slot but needs none
// of three.js, so keeping them apart keeps a texture click off that bundle.
const ImagePreviewPanel = dynamic(() => import('../components/image-viewer/ImagePreviewPanel'), { ssr: false });

const ipc = typeof window !== 'undefined' ? (window as any).ipc : null;
const NO_STEPS: never[] = [];
const globalStyles = `
  .custom-scrollbar::-webkit-scrollbar { width: 6px; height: 6px; }
  .custom-scrollbar::-webkit-scrollbar-track { background: transparent; }
  .custom-scrollbar::-webkit-scrollbar-thumb { background: #334155; border-radius: 10px; }
  .custom-scrollbar::-webkit-scrollbar-thumb:hover { background: #475569; }
  .no-scrollbar::-webkit-scrollbar { display: none; }
`;

export function ProviderLoginGate({ ready, busyCli, onLogin }: {
  ready: ProviderReady | null; busyCli: string | null; onLogin: (family: string) => void;
}) {
  const { t } = useLang();
  if (ready?.needs !== 'login') return null;
  const group = CLI_GROUPS.find(g => g.availKey === ready.provider);
  if (!group) return null;
  return (
    <div className="msg-actions">
      <span>{t('gate.needs.login')}</span>
      <button type="button" className="btn btn-primary btn-sm" disabled={busyCli === group.key}
        onClick={() => onLogin(group.availKey)}>{t('set.cli.login')}</button>
    </div>
  );
}

export default function Home() {
  // `toasts` ve `dismissToast` bilerek alınıyor: hook ikisini de döndürüyordu,
  // burada yalnız `showToast` alınıp diğerleri atılıyordu ve `ToastContainer`
  // hiçbir yerde mount edilmemişti. Sonuç: `showToast` bir state'e yazıyor,
  // çizen kimse yok — onay kapısı işinin bütün kullanıcı bildirimi görünmezdi
  // ve bunu 10/10 mutasyon bile göremedi (hepsi hook state'ine bakıyordu).
  const { API, backendReady, backendError, showToast, toasts, dismissToast } = useAppInitialization();
  const auth = useAuth(API, backendReady);
  const me = useDisplayName(API, !auth.isLoading);
  const fs = useFileSystem(API, auth.user, showToast as any);
  const unityLauncher = useRef<UnityLauncher | null>(null);
  const ai = useAIConfig(API, auth.user, showToast as any, fs.workspacePath, unityLauncher, fs.savedWorkspacePath);
  const hasAutoLoadedRef = useRef(false);
  
  const chat = useChat(
    API, 
    auth.user, 
    ai.aiConfig, 
    fs.workspacePath, 
    showToast as any, 
    fs.refreshFileTree, 
    fs.suggestFilePath,
    convId => { if (auth.user) ai.showChatModel(auth.user.id, convId); },
    handleWindowCommand,
  );
  const autoTitles = useAutoChatTitles(API, auth.user?.id, showToast as any);
  const dictation = useDictationSettings(API, auth.user?.id, showToast as any);
  const remote = useRemoteStatus(backendReady && !!auth.user);
  // A phone is paired and can decide registry cards (gates, commands, questions).
  const phonePaired = !!remote.status?.enabled && (remote.status?.devices ?? 0) > 0;

  // Read-only side question over the chat on screen; its own state, never
  // useChat's runtimes (see useSideChat).
  const side = useSideChat(API, auth.user);
  // The panel belongs to the chat it was opened on: switching away from it,
  // or that chat being deleted, discards the side chat.
  useEffect(() => {
    if (side.mainId == null) return;
    if (chat.activeConvId !== side.mainId || !chat.conversations.some(c => c.id === side.mainId)) side.close();
  }, [chat.activeConvId, chat.conversations, side.mainId, side.close]);

  // Onay kartı teslimi SAĞLAYICIDAN BAĞIMSIZ. Eskiden `effectiveProvider ===
  // 'subscription' && chat.loading` koşuluna bağlıydı; ikisi de yanlıştı, çünkü
  // kartı üreten köprü sağlayıcıyı hiç bilmiyor ve CLI sağlayıcıları sohbet
  // "idle" görünürken de araç çağırabiliyor. Kalan tek koşul token'ın kurulmuş
  // olması — o da izin değil, erişilebilirlik: yoklama `X-Session-Token`
  // istiyor ve `useAuth` onu IPC'den aldıktan sonra axios'a yazıyor.
  // Helpers whose approval card is pending: their strip chip says "Needs you".
  const [helperAskingIds, setHelperAskingIds] = useState<number[]>([]);
  const mcp = useMCPApproval({
    API,
    onHelperAsking: setHelperAskingIds,
    // `!tokenError` de şart: token alınamadıysa elimizdeki `'local'` YANLIŞ ve
    // her yoklama 401 alacak. Bilinen bozuk bir kimlikle saniyede bir istek
    // atmak teşhisi zorlaştırmaktan başka bir şey yapmıyor; kullanıcı zaten
    // ayrı bir hata toast'ı görüyor (dış denetim: `invalid-auth-readiness`).
    enabled: !auth.isLoading && !auth.tokenError,
    // Kartı GİZLEMEK için değil, hangi projeden geldiğini yazmak için.
    // Karar 2026-07-29: eşleşmeyen istek gizlenirse unityMCP'yi doğrudan başka
    // bir istemciye bağlamış kullanıcı 180 sn'lik sessiz bir redde kilitlenir.
    workspacePath: fs.workspacePath,
    setPendingGenFiles: fs.setPendingGenFiles,
    setPendingDelete: fs.setPendingDelete,
    setPendingCommand: chat.setPendingCommand,
    setPendingFix: chat.setPendingFix,
    showToast: showToast as any,
    // A request owned by a chat is drawn only in that chat; the rest of the
    // time its sidebar row says it is waiting.
    screenConvId: chat.activeConvId,
    onOwnersChange: chat.setBridgeGates,
  });

  // The helpers of all chats, for the branches in the chat list.
  const { store: crew, working: crewWorking } = useCrewTree({
    API, token: auth.user?.sessionToken, chat: chat.activeConvId, status: chat.convStatus, chats: chat.conversations.length,
    refreshChat: () => helpers.refresh(),
    onDismissed: undo => { showToast(t('tree.cleared'), 'info', 6000, { action: { label: t('tree.undoClear'), onClick: undo } }); },
    onDismissError: () => { showToast(t('tree.clearFailed'), 'error'); },
  });
  const chatStatus = useMemo(() => withCrew(chat.convStatus, crewWorking), [chat.convStatus, crewWorking]);
  // Re-read helpers at turn boundaries and when messages land, and signal when the parent can resume one.
  const helpers = useHelpers({
    onList: (id, list) => { crew.own(id); crew.put(id, list); },
    API, conversationId: chat.activeConvId, token: auth.user?.sessionToken,
    nudge: helperNudge(chat),
  });
  const helperAsking = useMemo(() => new Set(helperAskingIds), [helperAskingIds]);
  // A card that came or was decided changes what its helper does: read at once, or its hand stays up until the next poll.
  const cardNow = mcp.activeGate?.gateId;
  const { refresh: readHelpers } = helpers;
  useEffect(() => { void readHelpers(); }, [cardNow, readHelpers]);
  // Shown once the fuse holds results back; Continue is the backend's to release them.
  // Results held back (the fuse, or a Stop): the notice and Continue show whenever any wait.
  const fuseShown = (helpers.fuse?.held ?? 0) > 0;
  // The crew, full screen, opened from outside the chat; and whether the chat's robots can be seen.
  const [crewOpen, setCrewOpen] = useState<{ first: string; fromTalk?: boolean } | null>(null);
  const closeCrew = useCallback(() => setCrewOpen(null), []);
  const [robots, setRobots] = useState<RobotsAre>('none');
  useEffect(() => { setCrewOpen(null); }, [chat.activeConvId]);
  // One helper conversation at a time in the workspace (D2): a new one takes the tab's place.
  const [openHelperId, setOpenHelperId] = useState<string | null>(null);
  useEffect(() => { setOpenHelperId(null); }, [chat.activeConvId]);
  const openHelper = helpers.helpers.find(h => h.agent_id === openHelperId) ?? null;
  // A branch of the chat list opens its helper's conversation in the middle, in place of the main chat's.
  const [room, setRoom] = useState<{ chat: number; agent: string; helper?: Helper; /** It was opened from the crew's screen: the way back leads there. */ fromCrew?: boolean } | null>(null);
  useEffect(() => { setRoom(r => (r && r.chat === chat.activeConvId ? r : null)); }, [chat.activeConvId]);
  const selectedRoomHelper = room && room.chat === chat.activeConvId
    ? helpers.helpers.find(h => h.agent_id === room.agent) ?? crew.get(room.chat).find(h => h.agent_id === room.agent) ?? room.helper ?? null : null;
  const roomHelper = selectedRoomHelper && helpers.stale ? { ...selectedRoomHelper, stale: true } : selectedRoomHelper;
  const openBranch = (h: Helper) => {
    const parent = chat.conversations.find(c => c.id === h.parent_conv);
    if (!parent || chat.editingId) return;
    setProfileOpen(false); closeGuide();
    if (!roomHelper) readAt.current = parent.id === chat.activeConvId && !chatScroll.isPinned ? readingPlace(threadRef.current) : null;
    setRoom({ chat: parent.id, agent: h.agent_id, helper: h });
    if (chat.activeConvId !== parent.id) void chat.selectConversation(parent);
  };

  // API URL'yi window'a set et — ChatPanel ve diğer bileşenler erişebilsin
  useEffect(() => { if (API) (window as any).__API__ = API; }, [API]);

  // Oturum token'ı alınamadıysa kullanıcıya SÖYLE. Konsola yazmak yetmiyor:
  // bu durumda backend'e giden her istek 401/503 alıyor ve ürün "çalışıyor ama
  // hiçbir şey olmuyor" haline geliyor — onay kartı yolu dahil.
  useEffect(() => {
    if (auth.tokenError) showToast(`${auth.tokenError} ${t('home.tokenErrorSuffix')}`, 'error' as any);
  }, [auth.tokenError]);

  // --- Initialization ---
  useEffect(() => {
    if (auth.isLoading) return;
    if (auth.user && API) {
      ai.fetchAvailableModels();
      ai.fetchProvidersWithKeys(auth.user.id);
      fs.fetchLastWorkspace(auth.user.id);
      chat.fetchConversations(auth.user.id); // Eksik parça buydu!
    }
  }, [auth.isLoading, auth.user, API]);

  // Ayarlar açılınca model listesini tazele: oradaki öneri çipleri artık CANLI
  // listeden geliyor, ve liste kullanıcının anahtarına bağlı. Açılışta bir kez
  // çekmek yetmiyor — kullanıcı anahtar ekleyip aynı ekranda öneri bekliyor.
  useEffect(() => {
    if (!ai.showSettings) return;
    ai.fetchAvailableModels();
    // The "Varsayılan model" row shows the default for a new chat, which can differ from
    // the chat on screen; read it fresh on every opening.
    ai.fetchDefaultConfig();
  }, [ai.showSettings]); // eslint-disable-line react-hooks/exhaustive-deps

  // The settings screen (round 11) replaces the modal: one page at a time. Every entry point
  // names its page: Ayarlar -> Genel, the top-bar shield -> Onay modu, the phone icon ->
  // Uzaktan kontrol, the model menu's "Kullanım ve hesaplar" -> Modeller.
  const [settingsPage, setSettingsPage] = useState<SettingsPage>('genel');
  const { setShowSettings, setIsModelDropdownOpen } = ai;
  const openSettings = useCallback((page: SettingsPage) => {
    setSettingsPage(page);
    setIsModelDropdownOpen(false);
    setShowSettings(true);
  }, [setShowSettings, setIsModelDropdownOpen]);
  const closeSettings = useCallback(() => setShowSettings(false), [setShowSettings]);

  // Maker profile (mockup screen 2): replaces the chat stage, opened from the sidebar card and
  // from Settings > Hesap. One stats hook feeds both the profile and the sidebar card's level,
  // so the backend's one-time "new achievement" mark is not consumed by the wrong reader.
  const profileStats = useProfileStats({
    api: API, token: auth.user?.sessionToken,
    enabled: backendReady && !!auth.user && !auth.tokenError,
  });
  const [profileOpen, setProfileOpen] = useState(false);
  const { refresh: refreshProfile } = profileStats;
  const openProfile = useCallback(() => {
    setShowSettings(false);
    setIsModelDropdownOpen(false);
    setProfileOpen(true);
    void refreshProfile();
  }, [setShowSettings, setIsModelDropdownOpen, refreshProfile]);
  const closeProfile = useCallback(() => setProfileOpen(false), []);

  // 5-hour and weekly subscription usage for the model chip, the menu and the Modeller page.
  const usage = useUsageLimits({
    api: API, token: auth.user?.sessionToken, menuOpen: ai.isModelDropdownOpen,
    enabled: backendReady && !!auth.user && !auth.tokenError,
  });

  // The strip's "Kota" group follows the chat's own model, as the model chip does.
  const stripUsageKey = activeProviderKey(ai.aiConfig.provider_type, ai.aiConfig.model_name || '');
  const stripUsageFamily = stripUsageKey && CLI_GROUPS.some(g => g.key === stripUsageKey)
    ? GROUP_USAGE_FAMILY[stripUsageKey] ?? null : null;

  // Per-chat model: the selector, and everything derived from `ai.aiConfig`
  // (effort caps, slash catalog, Codex/ultracode checks, the gate below), shows
  // the chat on screen's own model; with no chat, the default for a new one.
  useEffect(() => {
    if (auth.isLoading || !auth.user || !API) return;
    ai.showChatModel(auth.user.id, chat.activeConvId);
  }, [auth.isLoading, auth.user, API, chat.activeConvId]); // eslint-disable-line react-hooks/exhaustive-deps

  // --- Sohbet kapısı: seçili sağlayıcı gerçekten kullanılabilir mi? ---
  // Model/sağlayıcı DEĞİŞTİĞİNDE de yeniden ölçülüyor: kullanıcı anahtarı olmayan
  // bir modele geçtiği anda kapı kapanmalı, bir sonraki mesajı beklemeden.
  useEffect(() => {
    if (auth.user && API) ai.fetchProviderReady(auth.user.id);
  }, [auth.user, API, ai.aiConfig.provider_type, ai.aiConfig.model_name]); // eslint-disable-line react-hooks/exhaustive-deps

  // --- Auto-Load Last Workspace ---
  useEffect(() => {
    if (fs.lastWorkspacePath && !fs.workspacePath && backendReady && !hasAutoLoadedRef.current) {
      fs.selectWorkspace(fs.lastWorkspacePath);
      hasAutoLoadedRef.current = true;
    }
  }, [fs.lastWorkspacePath, fs.workspacePath, backendReady]);

  // The workspace is persisted by `useFileSystem.selectWorkspace` and by
  // nothing else. This page used to run a second writer here, on a
  // `fs.workspacePath` effect: every ordinary selection produced TWO mappings
  // and TWO posts of the same value, and because each one awaited the bridge
  // before posting, selections A then B could land in the order B, A - the
  // database on A while the UI showed B. `setWorkspacePath` has exactly one
  // caller (`selectWorkspace`; `closeWorkspace` only clears it), so the effect
  // covered no case that writer does not.

  // --- UI State ---
  // Hydration requires a deterministic 'en' render in both SSR and the client.
  // Reading storage during render could make their translated text disagree,
  // so the stored language is loaded only after mounting.
  const [lang, setLangState] = useState<Lang>('en');
  useEffect(() => {
    try {
      const stored = localStorage.getItem('app-lang');
      setLangState(stored === 'tr' || stored === 'en' ? stored : 'en');
    } catch {
      setLangState('en');
    }
  }, []);
  useEffect(() => { document.documentElement.lang = lang; }, [lang]);
  const setLang = useCallback((l: Lang) => {
    setLangState(l);
    // A denied storage must not break the language switch itself.
    try { localStorage.setItem('app-lang', l); } catch { /* keep the in-memory choice */ }
  }, []);
  const t = useCallback((key: string, degerler?: TValues) => ceviriUygula(lang, key, degerler), [lang]);
  const userId = auth.user?.id;
  const onCliDoctorSettled = useCallback(() => {
    if (userId != null) void ai.fetchProviderReady(userId);
  }, [userId, ai.fetchProviderReady]);
  const cli = useCliDoctor({ API, http: axios, token: auth.user?.sessionToken, showToast, t,
    onDoctorSettled: onCliDoctorSettled });
  const { closeLogin, loginFamily } = cli;
  useEffect(() => closeLogin(), [API, auth.user?.sessionToken, backendError, fs.workspacePath, closeLogin]);
  const wasLoginOpen = useRef(false);
  useEffect(() => {
    if (wasLoginOpen.current && !loginFamily && userId != null) void ai.fetchProviderReady(userId, true);
    wasLoginOpen.current = !!loginFamily;
  }, [loginFamily, userId, ai.fetchProviderReady]);
  // Same toasts as the project card's launch (useHub.launch); a remote browser cannot spawn Unity on the host.
  // A missing editor's toast offers its install: the mini Hub's install flow, which lives on the project screen,
  // so the toast's own workspace closes (after the same unsaved-file check as the sidebar's switch) and the Hub opens
  // it there. The toast outlives this render: the buffer and the open workspace are read when it is clicked.
  const fsNow = useRef(fs);
  fsNow.current = fs;
  const installFromTopBar = (toastPath: string) => (version: string) => installFromLaunchToast(version, {
    toastPath,
    workspacePath: () => fsNow.current.workspacePath || null,
    isDirty: () => fsNow.current.isDirty,
    confirmDiscard: () => confirmDialog(t('sidebar.switchProjectDirty'), t('sidebar.switchProjectConfirm'), t('confirm.cancel')),
    closeWorkspace: () => fsNow.current.closeWorkspace(),
  });
  const launchWorkspaceUnity = fs.workspacePath && typeof window !== 'undefined' && (window as any).ipc && !isRemotePage()
    ? async () => {
        return launchWithToast(fs.workspacePath, undefined, showToast, t, installFromTopBar(fs.workspacePath));
      }
    : undefined;
  // The switch's own launch tells its story on the card, so it brings no toasts.
  unityLauncher.current = launchWorkspaceUnity ? async () => {
    const res = await launchProject(fs.workspacePath);
    return res.opened ? { opened: true } : { opened: false, message: hubFailureText(res, t),
      installVersion: res.code === 'editorMissing' && res.params?.version ? String(res.params.version) : undefined };
  } : null;
  const onUnityAction = async (action: JourneyAction) => {
    const problem = ai.unityAttempt?.problem;
    if (action === 'focus' && !isRemotePage()) void ai.focusUnity();
    else if (action === 'launch') ai.openUnityForAttempt();
    else if (action === 'install' && problem?.kind === 'launch' && problem.installVersion) installFromTopBar(fs.workspacePath)(problem.installVersion);
    else if (action === 'project') {
      if (!fs.isDirty || await confirmDialog(t('sidebar.switchProjectDirty'), t('sidebar.switchProjectConfirm'), t('confirm.cancel'))) fs.closeWorkspace();
    } else if (action === 'beside' || action === 'retry') void ai.toggleUnityMcp({ beside: action === 'beside', retry: action === 'retry' });
  };
  // Announce state to non-React consumers before they render translated text.
  // Storage alone cannot represent the initial English hydration state.
  // boyamadan önce bir toast üretilirse o da doğru dilde olmalı.
  aktifDilAyarla(lang);
  useEffect(() => {
    window.ipc?.invoke('ui-language-set', lang)?.catch(() => {});
  }, [lang]);

  // Sohbet kapısı — karar `providerGate`'te, burada DEĞİL: aynı koşul composer'ın
  // `disabled`'ı ve gönderme kapısı tarafından tüketiliyor ve iki kopya ayrışır.
  const sohbetKilitli = sohbetKilitliMi(ai.aiConfig.provider_type, ai.providerReady);
  // Tek kavramsal effort skalası — GÖSTERİLEN seviyeler backend kayıtçısından gelir
  // (/effort-capabilities): provider+model neyi destekliyorsa o. 'auto' = model
  // varsayılanı, hiçbir parametre gönderilmez.
  const [thinkingLevel, setThinkingLevel] = useState<ThinkingLevel>('auto');
  // A chat woken by a note from another chat runs with what this page shows
  // now, even before the user has sent anything this session.
  const { setWakeDefaults } = chat;
  useEffect(() => {
    setWakeDefaults({
      lang, genMode: chat.generationMode, thinkingLevel,
      setPendingGenFiles: fs.setPendingGenFiles, setPendingDelete: fs.setPendingDelete,
    });
  }, [setWakeDefaults, lang, chat.generationMode, thinkingLevel, fs.setPendingGenFiles, fs.setPendingDelete]);
  const [effortCaps, setEffortCaps] = useState<EffortCaps | null>(null);
  // Claude-only kontrol (ultracode). Sadece subscription + claude-* modelde.
  const [ultracode, setUltracode] = useState(false);
  const isClaudeSub = ai.effectiveProvider === 'subscription' && (ai.aiConfig?.model_name || '').startsWith('claude-');
  useEffect(() => {
    if (!isClaudeSub) setUltracode(false);
  }, [isClaudeSub]);
  // Provider/model değişince yetenekleri çek; mevcut seçim yeni listede yoksa auto'ya kıstır.
  useEffect(() => {
    if (!API || !auth.user) return;
    const provider = ai.effectiveProvider || '';
    const model = ai.aiConfig?.model_name || '';
    axios.get(`${API}/effort-capabilities`, {
      params: { provider, model },
      headers: { 'X-Session-Token': auth.user?.sessionToken },
    }).then(r => {
      const caps = r.data as EffortCaps;
      setEffortCaps(caps);
      setThinkingLevel(prev => (caps?.levels || []).includes(prev) ? prev : 'auto');
    }).catch(() => setEffortCaps(null));
  }, [API, auth.user, ai.effectiveProvider, ai.aiConfig?.model_name]);
  // The one way to choose an effort level: a click in the effort panel and a
  // level asked for from a phone both come here, so they cannot drift apart.
  // Ultracode overrides the level, so choosing one switches it off.
  const chooseEffort = useCallback((level: ThinkingLevel) => {
    setThinkingLevel(level);
    if (isClaudeSub && ultracode) setUltracode(false);
  }, [isClaudeSub, ultracode]);
  // The phone page shows and sets this page's effort; see lib/remoteControl.ts.
  useRemoteEffort({
    api: API, token: auth.user?.sessionToken, level: thinkingLevel,
    levels: effortCaps?.levels ?? null, ultracode: isClaudeSub && ultracode,
    setLevel: chooseEffort, showToast,
  });
  useRemoteUi({ api: API, token: auth.user?.sessionToken, lang, theme: useAppearance().appearance.theme });
  const [isSidebarOpen, setIsSidebarOpen] = useState(true);
  // The web remote at phone width draws PhoneShell instead of the sidebar / top bar / workspace frame
  // (lib/mobile.ts); the desktop app is never a remote page, so for it `phone` stays false.
  const phone = usePhoneLayout();
  const phoneRoute = usePhoneRoute();
  const initialConversations = useRef(chat.conversations);
  // The first successful list read replaces the initial array, including when the list is empty.
  const conversationsReady = chat.conversations !== initialConversations.current;
  const browserSession = remoteSession();
  const refreshRemoteConversations = userId == null ? undefined : () => chat.fetchConversations(userId);
  useRemoteConversationRefresh(browserSession?.transport, chat.conversations, refreshRemoteConversations);
  // Phone drafts live above the phone branch: rotating to a wide layout unmounts the phone shell, not the page.
  const phoneDrafts = useRef(new Map<string, ComposerDraft>()).current;
  // The right column is the workspace (Sahne / Dosyalar / Kod / Önizleme + the terminal drawer)
  // since the v4 column swap; the chat is the main stage and is never hidden. Width modes
  // dar / yarim / odak replace P2's drag handle (lib/workspacePanel.ts).
  const ws = useWorkspacePanel();
  const { reveal: wsReveal, setOpen: setWsOpen, setTab: setWsTab, leaveHelper: wsLeaveHelper, setWidth: setWsWidth } = ws;
  // Below 1100 px the sidebar and the panel take turns beside the chat (lib/workspacePanel.ts).
  const narrowWindow = useNarrowWindow();
  useOneSideColumnWhenNarrow(narrowWindow,
    { open: isSidebarOpen, setOpen: setIsSidebarOpen }, { open: ws.open, setOpen: setWsOpen });
  useSidebarFoldedByFocusWidth(ws.width, { open: isSidebarOpen, setOpen: setIsSidebarOpen }, narrowWindow);
  const [sceneEditorSetting] = useSceneEditorSetting();
  const editorOn = sceneEditorSetting && ai.unityMcpStatus !== 'off';
  // The Canlı tab: which sides are on (or running), which one it shows, and the running lights.
  const live = useLiveSide();
  const { setRunning: setLiveRunning, autoReveal: liveAutoReveal, pick: pickLive } = live;
  const liveFeatures = useLiveFeatures();
  const liveShown = shownSides(liveFeatures, live.running);
  const liveAny = liveShown.bilgisayar || liveShown.tarayici;
  const liveView = viewSide(live.side, liveShown);
  // The Inspector and Canlı tabs exist only while their feature is on; the panel leaves them when they go.
  // So does the helper tab once its helper is no longer this chat's.
  useEffect(() => {
    if ((ws.tab === 'sahne' && !editorOn) || (ws.tab === 'canli' && !liveAny) || (ws.tab === 'yardimci' && !openHelper)) setWsTab('dosyalar');
  }, [ws.tab, editorOn, liveAny, openHelper, setWsTab]);
  const showHelper = useCallback((ref: { agentId?: string; chatId?: number | null }) => {
    const h = helpers.helpers.find(x => (ref.agentId != null ? x.agent_id === ref.agentId : x.chat_id === ref.chatId));
    if (!h) return;
    if (phone && chat.activeConvId != null) {
      readAt.current = readingPlace(threadRef.current);
      setRoom({ chat: chat.activeConvId, agent: h.agent_id, helper: h });
      return;
    }
    setOpenHelperId(h.agent_id);
    wsReveal('yardimci');
  }, [helpers.helpers, wsReveal, phone, chat.activeConvId]);
  // The helper tab's own X: forget the open helper and go back to the tab shown before it; the panel stays open.
  const closeHelperTab = useCallback(() => { setOpenHelperId(null); wsLeaveHelper(); }, [wsLeaveHelper]);
  const [hierarchyVisible, setHierarchyVisible] = useState(false);
  // The file change a card is waiting on, with that card's own Accept / Reject handlers.
  const pendingChange = usePendingChange();
  const [reportsOpen, setReportsOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  // A terminal Claude Code session was imported: switch to its folder when it differs from the open
  // project, then show the new chat. A failed switch still opens the chat (its history is readable).
  const onSessionImported = async (result: ImportedSession) => {
    // Exact string: the backend's resume only finds the session when the turn's workspace equals the stored cwd.
    if (result.workspace !== fs.workspacePath) {
      // The desktop only opens folders the user picked (trusted roots), and selectWorkspace
      // clears the open project for an untrusted one. A session's folder may never have
      // been opened here, so the user grants it in the folder picker, opened on that folder.
      const norm = (p: unknown) => (typeof p === 'string' ? p.replace(/[\\/]+$/, '').toLowerCase() : '');
      let trusted = true;
      if (ipc) {
        const info = await ipc.invoke('workspace-info', [result.workspace]).catch(() => null);
        if (!Array.isArray(info) || info[0]?.status === 'untrusted') {
          showToast(t('importSession.pickFolder', { cwd: result.workspace }), 'info' as any);
          const picked = await ipc.invoke('open-folder-dialog', result.workspace).catch(() => null);
          trusted = !!picked && norm(picked) === norm(result.workspace);
        }
      }
      const opened = trusted && await fs.selectWorkspace(result.workspace);
      if (!opened) showToast(t('importSession.workspaceFail'), 'error' as any);
    }
    if (auth.user) await chat.fetchConversations(auth.user.id);
    setImportOpen(false);
    await chat.selectConversation({ id: result.chat_id, title: result.title ?? '', created_at: '', updated_at: '' });
  };
  // The composer's attach/video pickers, opened from the strip's "Add & chat" menu.
  const composerPickers = useRef<ComposerPickers>(null);
  const [isEditorFocused, setIsEditorFocused] = useState(false);
  const [isTerminalOpen, setIsTerminalOpen] = useState(false);

  useEffect(() => {
    if (!ipc) return;
    const off1 = ipc.on('menu-toggle-terminal', () => {
      toggleTerminalDrawer(ws.open, isTerminalOpen, setWsOpen, setIsTerminalOpen);
    });
    const off2 = ipc.on('menu-open-terminal', () => {
      setWsOpen(true);
      setIsTerminalOpen(true);
    });
    return () => {
      if (typeof off1 === 'function') off1();
      if (typeof off2 === 'function') off2();
    };
  }, [ipc, ws.open, isTerminalOpen, setWsOpen]);
  // The floating computer-use indicator's body opens the live tab here (main/helpers/computer-use-live.ts).
  useEffect(() => {
    if (!ipc) return;
    const off = ipc.on('computer-use-live-open', () => { pickLive('bilgisayar'); wsReveal('canli'); });
    return () => { if (typeof off === 'function') off(); };
  }, [ipc, wsReveal, pickLive]);
  // A run never opens the panel or changes its tab: the work shows as a card in the chat (LiveWork) and a click opens it here.
  // Only an open Canlı tab follows, once per run, to the side the agent is working on.
  const wsViewRef = useRef({ open: ws.open, tab: ws.tab, side: liveView as string });
  wsViewRef.current = { open: ws.open, tab: ws.tab, side: liveView };
  const computerTracker = useMemo(() => createLiveRevealTracker(() => {
    if (!mayRevealComputer(wsViewRef.current)) return;
    if (liveAutoReveal('bilgisayar')) setLiveRunning('bilgisayar', true);
  }), [liveAutoReveal, setLiveRunning]);
  const computerRunning = useComputerRunning(ipc, computerTracker);
  useEffect(() => { setLiveRunning('bilgisayar', computerRunning); }, [computerRunning, setLiveRunning]);
  // The browser side is chosen the same way: once per run, when main reports it active for the open chat's running turn.
  const openChatRef = useRef({ id: chat.activeConvId, loading: chat.loading });
  openChatRef.current = { id: chat.activeConvId, loading: chat.loading };
  const browserTracker = useMemo(() => createLiveRevealTracker(
    () => { if (liveAutoReveal('tarayici')) setLiveRunning('tarayici', true); },
    id => id === openChatRef.current.id && openChatRef.current.loading,
  ), [liveAutoReveal, setLiveRunning]);
  const browserChats = useBrowserActiveChats(ipc, chat.activeConvId, browserTracker);
  const browserRunning = browserRunningIn(browserChats, chat.activeConvId, chat.loading);
  // The retained tab outlives the turn: its end re-arms the choice so the next turn makes it again.
  useEffect(() => {
    if (!chat.loading && chat.activeConvId !== null) browserTracker({ active: false, conversationId: chat.activeConvId });
  }, [chat.loading, chat.activeConvId, browserTracker]);
  useEffect(() => { setLiveRunning('tarayici', browserRunning); }, [browserRunning, setLiveRunning]);
  // The agent's browser and computer work as live cards in the chat; a click opens the Canlı tab on it.
  const revealLive = useCallback((side: 'bilgisayar' | 'tarayici', wide?: boolean) => {
    pickLive(side);
    wsReveal('canli');
    if (wide && !narrowWindow) setWsWidth(w => (w === 'dar' ? 'yarim' : w));
  }, [pickLive, wsReveal, setWsWidth, narrowWindow]);
  const liveWork = useLiveWork({
    chat: chat.activeConvId, user: auth.user?.id, answer: chat.messages.findLast(m => m.role === 'assistant'), helpers: helpers.helpers,
    side: ws.open && ws.tab === 'canli' && liveAny ? liveView : null, reveal: revealLive,
    onStop: chat.stopMessage, onStopHelper: useCallback(async id => { await helpers.stop(id); }, [helpers.stop]),
    onOpenHelper: useCallback(h => showHelper({ agentId: h.agent_id }), [showHelper]),
  });
  const [projectProblems, setProjectProblems] = useState<Record<string, any[]>>({});
  // Chat'te '/' autocomplete için Claude Code slash komutları + skill'ler (backend'den)
  const [slashCommands, setSlashCommands] = useState<string[]>([]);
  const [skills, setSkills] = useState<string[]>([]);
  const [commandMeta, setCommandMeta] = useState<{ name: string; description?: string; argumentHint?: string; insert?: string; displayName?: string }[]>([]);
  // Hangi provider'ın komut/skill kataloğu çekilecek? (backend buna göre kaynak seçer)
  //   gpt-* → codex (app-server skills/list), gemini/agy-* → agy (boş, headless),
  //   diğer subscription → claude (Claude Code slash + skill). subscription değilse katalog yok.
  const slashProvider = (() => {
    if (ai.effectiveProvider !== 'subscription') return 'other';
    const m = (ai.aiConfig?.model_name || '').toLowerCase();
    if (m.startsWith('gpt-')) return 'codex';
    if (m.startsWith('gemini') || m.startsWith('agy-')) return 'agy';
    return 'claude';
  })();
  useEffect(() => {
    if (!API || slashProvider === 'other') { setSlashCommands([]); setSkills([]); setCommandMeta([]); return; }
    axios.get(`${API}/slash-commands`, { params: { provider: slashProvider }, headers: { 'X-Session-Token': auth.user?.sessionToken } })
      .then(r => { setSlashCommands(r.data?.commands || []); setSkills(r.data?.skills || []); setCommandMeta(r.data?.meta || []); })
      .catch(() => {});
  }, [API, chat.loading, slashProvider]);  // mesaj bitince session dolar + provider değişince yeniden çek
  const chatScroll = useAutoScroll({ glide: true });
  const chatEndRef = chatScroll.endRef;
  const threadRef = useRef<HTMLDivElement>(null);
  // "There is something new below" badge. Separate from `isPinned`: the button
  // is only worth showing when content actually arrived while the user was up
  // there — scrolling up in an idle chat should not pop a call to action.
  const [hasUnreadBelow, setHasUnreadBelow] = useState(false);
  const openedFileRef = useRef<string | null>(null);

  useEffect(() => {
    openedFileRef.current = fs.openedFilePath;
  }, [fs.openedFilePath]);

  // --- Canlı diagnostics (OmniSharp sidecar) ---
  // OmniSharp sidecar durumu (starting → üst barda "C# analizi hazırlanıyor…" rozeti)
  const { lspStatus, inProject: csInProject } = useLiveDiagnostics({
    API, sessionToken: auth.user?.sessionToken, openedFilePath: fs.openedFilePath,
    workspacePath: fs.workspacePath, code: fs.code, setProjectProblems,
  });

  const flattenedProblems = useMemo(() => {
    return Object.values(projectProblems)
      .flat()
      .filter((p: any) => !p.file || !p.file.includes('Assets/Plugins/'));
  }, [projectProblems]);

  const [diffFile, setDiffFile] = useState<any>(null);

  // New chat content follows the user's reading position: it scrolls only while
  // the user is at the bottom. This used to be unconditional and yanked the view
  // down mid-read on every streamed chunk.
  //
  // Approval/question cards are deliberately NOT in this effect — see the forced
  // scroll below.
  useEffect(() => {
    if (!chatScroll.followIfPinned()) setHasUnreadBelow(true);
  }, [chat.messages, chat.loading, chatScroll.followIfPinned]);

  // Decision cards are FORCED into view, whatever the user was reading.
  //
  // `mcp.activeGate` was added to this dependency list because the card lives
  // outside the message list: when it arrived `messages`/`loading` did not change
  // and nothing scrolled to it. In a long chat the card stayed below the fold and
  // the request was rejected after 180 s without the user ever seeing it (external
  // audit: `approval-card-hidden-by-view-state`, one of its three legs).
  //
  // The other three gates are here for the same reason, one level down: they are
  // rendered inside the message list, but an unanswered card the user cannot see
  // is the same failure — a request nobody can answer. Being scrolled up is not
  // consent to miss it, so this branch ignores the pin and re-arms following.
  useEffect(() => {
    if (!mcp.activeGate && !chat.pendingCommand && !chat.pendingQuestion && !fs.pendingDelete) return;
    chatScroll.scrollToBottom();
    setHasUnreadBelow(false);
  }, [mcp.activeGate, chat.pendingCommand, chat.pendingQuestion, fs.pendingDelete, chatScroll.scrollToBottom]);

  // Back from a helper's conversation: the main chat stands where it was read, unless a card waits at its end.
  const readAt = useRef<ReadingPlace | null>(null);
  const inRoom = !!roomHelper;
  const wasInRoom = useRef(false);
  useLayoutEffect(() => {
    const back = wasInRoom.current && !inRoom;
    wasInRoom.current = inRoom;
    if (!back) return;
    const at = readAt.current;
    if (at && !mcp.activeGate && threadRef.current) toReadingPlace(threadRef.current, at);
    else chatScroll.scrollToBottom('auto');
  }, [inRoom]); // eslint-disable-line react-hooks/exhaustive-deps

  // Reaching the bottom by hand clears the badge and re-arms following on its
  // own — the user does not have to press the button to get auto-scroll back.
  useEffect(() => {
    if (chatScroll.isPinned) setHasUnreadBelow(false);
  }, [chatScroll.isPinned]);

  // Switching conversations starts a fresh read: a pin left `false` by the
  // previous chat would open the new one scrolled to the top with a stale
  // "new messages" badge.
  useEffect(() => {
    chatScroll.repin();
    setHasUnreadBelow(false);
  }, [chat.activeConvId, chatScroll.repin]);

  // Approval cards used to live in a closable right-hand chat panel, so an effect re-opened the
  // panel whenever any of the four gates (or the unknown-source tray) arrived: a card drawn at
  // 0 px width is a request nobody can answer (30 Aug 2026 audit). Since the v4 column swap the
  // chat is the main stage and has no closed state, so every card and the tray are always on
  // screen and that effect has nothing left to open.

  // Every open request names its tab and opens the panel (wsReveal): asking again for the file
  // already open must still bring a closed panel back, which an effect on the opened path cannot
  // do because the path did not change (P2 audit). Text goes to Kod, images and models to
  // Önizleme; from the narrow width both open at half (mockup HOOKS round 7).
  // The Kod tab shows a file's change when it was reached as one, and its text otherwise (useReview).
  const [reviewOn, setReviewOn] = useState(false);
  const [goTo, setGoTo] = useState<{ path: string; line: number } | null>(null);
  const openInPanel = useCallback((path: string) => {
    setReviewOn(false);
    wsReveal(tabForPath(path));
    void fs.openFile(path);
  }, [wsReveal, fs.openFile]);
  const previewInPanel = useCallback((path: string) => {
    wsReveal('onizleme');
    fs.openPreview(path);
  }, [wsReveal, fs.openPreview]);

  // Things that arrive without a click still have to be visible: a file opened by the sidebar's
  // "Open file" picker or a definition jump, a preview, a change a card waits on, the terminal
  // opened from the app menu. They show their tab without widening a panel the user sized.
  // Which tab is decided by contentPane's precedence: a change a card is asking about outranks an
  // open preview, so the card never asks about something off screen.
  const arrived = contentPane(fs.previewFile, pendingChange, fs.openedFilePath);
  useEffect(() => {
    if (arrived === 'hero') return;
    setWsOpen(true);
    setWsTab(arrived === 'preview' ? 'onizleme' : 'kod');
  }, [arrived, fs.previewFile, fs.openedFilePath, pendingChange?.id, setWsOpen, setWsTab]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (isTerminalOpen) setWsOpen(true); }, [isTerminalOpen, setWsOpen]);

  const [seen, setSeen] = useState<Seen | null>(null);
  useEffect(() => {
    setSeen(fs.workspacePath ? loadSeen(fs.workspacePath) : null);
  }, [fs.workspacePath]);
  const onAckChanges = useCallback(() => {
    if (!fs.workspacePath) return;
    setSeen(saveSeen(fs.workspacePath, fs.gitStatus.files, Date.now()));
  }, [fs.workspacePath, fs.gitStatus.files]);
  const onShowAllChanges = useCallback(() => {
    if (!fs.workspacePath) return;
    clearSeen(fs.workspacePath);
    setSeen(null);
  }, [fs.workspacePath]);

  // What the chat on screen did: the right panel starts from it (components/home/Desk.tsx).
  const desk = useDesk({ chat: chat.activeConvId, messages: chat.messages, loading: chat.loading, helpers: helpers.helpers, project: fs.workspacePath, turnProject: chat.turnProject, turnSteps: chat.turnSteps });
  const lastSteps = chat.turnSteps;
  const finishedUnitySteps = useMemo(() => lastSteps.filter(s => s.success !== undefined && /unity|script|play/i.test(s.tool)).length, [lastSteps]);
  const drawerPulse = `${chat.activeConvId} ${chat.loading} ${finishedUnitySteps}`;
  const unityVersion = useUnityVersion(fs.workspacePath);
  const openForReview = useCallback((path: string, quiet?: boolean) => { if (!quiet) wsReveal(tabForPath(path)); void fs.openFile(path, quiet); }, [wsReveal, fs.openFile]);
  const review = useReview({
    chat: chat.activeConvId, desk, path: fs.openedFilePath, code: fs.code, project: fs.workspacePath, git: !!fs.gitStatus?.isRepo,
    on: reviewOn, setOn: setReviewOn, open: openForReview, steps: chat.turnProject && fs.workspacePath && fileKey(chat.turnProject) === fileKey(fs.workspacePath) ? lastSteps : NO_STEPS,
  });
  // A file named in the chat was most often just changed there: then the change is what is asked for.
  const deskFiles = useRef(desk.files);
  deskFiles.current = desk.files;
  const { look: lookAtFile } = review;
  const openFromChat = useCallback((path: string) => (deskFiles.current.some(f => fileKey(f.path) === fileKey(path)) ? lookAtFile(path) : openInPanel(path)), [lookAtFile, openInPanel]);
  useEffect(() => { if (conversationsReady) chatWork.keep(chat.conversations.map(c => c.id)); }, [conversationsReady, chat.conversations]);

  // Sahne's "Changed files" uses the file tree's git status. Lowercase keys
  // match the workspace and seen record. Original paths supply the row and its open action.
  const changedFiles = useMemo(() => {
    const root = fs.workspacePath;
    if (!root || !fs.gitStatus?.isRepo) return { shown: [] as ChangedFile[], total: 0, seenHidden: 0 };
    const slash = (p: string) => p.replace(/\\/g, '/');
    const known = new Map<string, string>();
    for (const e of fs.fileTree || []) known.set(slash(e.path).toLowerCase(), e.path);
    for (const list of Object.values(fs.dirContents || {})) for (const e of list) known.set(slash(e.path).toLowerCase(), e.path);
    const rootN = slash(root).replace(/\/+$/, '');
    const rootL = `${rootN.toLowerCase()}/`;
    const rootSegments = rootN.split('/').length;
    const out: ChangedFile[] = [];
    let seenHidden = 0;
    for (const [key, status] of Object.entries(fs.gitStatus.files)) {
      const k = slash(key);
      if (!k.startsWith(rootL)) continue;
      if (!isUnseen(key, status, fs.gitStatus.mtimes?.[key], seen)) {
        seenHidden++;
        continue;
      }
      const original = fs.gitStatus.originalPaths?.[key] ?? known.get(k);
      const rel = original ? slash(original).split('/').slice(rootSegments).join('/') : k.slice(rootL.length);
      out.push({ path: original ?? `${root.replace(/[\\/]+$/, '')}/${rel}`, rel, status });
    }
    out.sort((a, b) => a.rel.localeCompare(b.rel));
    // All of them: the list folds by folder (lib/changeGroups.ts) and draws only what is open.
    return { shown: out, total: out.length, seenHidden };
  }, [fs.gitStatus, fs.workspacePath, fs.fileTree, fs.dirContents, seen]);

  // --- Desktop notifications (background chats) ---
  const screenCardOpen = !!fs.pendingDelete || !!fs.pendingGenFiles;
  useChatNotifications({
    conversations: chat.conversations,
    activeConvId: chat.activeConvId,
    attention: chat.attention,
    trayGates: mcp.unknownGates,
    bridgeSynced: mcp.synced,
    screenCardOpen,
    onOpenConversation: (conv) => { setRoom(null); chat.selectConversation(conv); },
  });
  // Finished on-screen turns refresh the profile to detect unlocks and level-ups.
  const turnDone = useTurnDone(chat.attention, chat.activeConvId, cardOnScreen({
    pendingDelete: fs.pendingDelete, pendingGenFiles: fs.pendingGenFiles,
    pendingFix: chat.pendingFix, activeGate: mcp.activeGate,
  }));
  const achievementBand = useAchievementQueue(
    profileStats.unlocked, profileStats.levelUp,
  );
  // A finished task moves the sidebar card's XP: re-read the profile numbers.
  useEffect(() => {
    if (turnDone) void refreshProfile();
  }, [turnDone?.seq]); // eslint-disable-line react-hooks/exhaustive-deps
  // Switching chats by any route (shortcut, notification click) leaves the profile.
  useEffect(() => { setProfileOpen(false); }, [chat.activeConvId]);

  // --- Save Shortcut (Ctrl+S / Cmd+S) ---
  useEffect(() => {
    const handleKeyDown = async (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 's') {
        e.preventDefault();
        // The tour overlay (or any modal dialog) owns the keyboard: Ctrl+S in its name field must
        // not save the file behind it (guide audit, 2 Oct 2026).
        if (document.querySelector('[data-testid="guide-tour"], [aria-modal="true"]')) return;
        await fs.saveFile();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [fs.saveFile, fs.workspacePath, auth.user]);

  // --- New chat shortcut (Ctrl+N / Cmd+N), the one the sidebar's "New chat" row names.
  // Guarded (terminal, inputs, repeat, open modal): see lib/newChatShortcut.ts. ---
  useNewChatShortcut(chat.createNewConversation);

  const handleLogout = () => { fs.closeWorkspace(); };

  const handleProblemClick = async (problem: any) => {
    if (!problem.file || !fs.workspacePath) return;
    // `problem.file` is the BACKEND's spelling. Usually relative (the manager
    // sends `os.path.relpath` output) and then mode-independent, but when the
    // backend has no workspace root it reports the absolute container path,
    // which names nothing on this side of the mount. Same rule as a definition
    // result, in one shared place, so the two return legs cannot drift.
    const hedef = await hostOpenTarget(problem.file);
    if (!hedef) return;
    if (problem.line > 0) setGoTo({ path: hedef, line: problem.line });
    openInPanel(hedef);
  };

  function handleWindowCommand(cmd: string) {
    const guideQuery = parseGuideCommand(cmd);
    if (guideQuery != null) { guide.openGuide(guideQuery); return true; }
    const [action, arg] = cmd.split(/\s+/, 2);
    if (action === '/status') showToast(chat.activity?.detail || t(chat.loading ? 'activity.working' : 'helper.st.idle'), 'info');
    else if (action === '/model') {
      if (phone) showToast(ai.aiConfig.model_name, 'info');
      else ai.setIsModelDropdownOpen(true);
    } else if (action === '/effort' && !arg) showToast(thinkingLevel, 'info');
    else if (action === '/effort' && effortCaps?.levels.includes(arg as ThinkingLevel)) chooseEffort(arg as ThinkingLevel);
    else if (action === '/effort') showToast(t('queue.unsupported'), 'warning');
    else return false;
    return true;
  }

  const handleSendMessage = async (msg?: string, images?: string[], videos?: any[], files?: UserFileAttachment[], source?: 'crew' | 'now') => {
    // `??`, not `||`: an image-only send passes '' and must not pick up the parent's copy, which
    // typing never updates (a card's deleted prompt went out with the image).
    const draft = msg ?? (source === 'crew' ? '' : chat.chatInput);
    let input = /^[!/]/.test(draft.trimStart()) ? draft : draft.trim();
    if (!input && (!images || images.length === 0) && (!videos || videos.length === 0) && (!files || files.length === 0) && (source === 'crew' || !hasBrowserChips(chat.activeConvId))) return false;

    // Send-gate: aktif bulut sağlayıcının API key'i yoksa göndermeyi engelle (net uyarı +
    // Ayarlar). Optimistic model seçimiyle beraber → keyless modele geçilse bile sessizce
    // yanlış sağlayıcıya düşmek yerine kullanıcı net yönlendirilir.
    // Send-gate: bir sağlayıcı BAĞLANMADAN sohbet kullanılmıyor (ürün kararı,
    // 8 Ağu 2026 — kullanıcıya habersiz hiçbir şey kurmuyoruz, dolayısıyla
    // sağlayıcısı olmayan kullanıcı bozuk bir sohbete de düşmemeli).
    // Eski hâli yalnız BULUT anahtarını kontrol ediyordu ve `subscription`ı muaf
    // tutuyordu; sonuç ölçüldü: CLI'ı kurulu olmayan kullanıcı hiçbir uyarı
    // görmeden mesaj gönderiyor ve ilk cevap olarak ham bir Python istisnası
    // alıyordu. Kontrol artık sağlayıcı tipine göre backend'de yapılıyor.
    const _hazir = ai.providerReady;
    if (sohbetKilitliMi(ai.aiConfig.provider_type, _hazir)) {
      const _sebep = _hazir?.needs ? t(`gate.needs.${_hazir.needs}`) : t('gate.hint');
      showToast(`${_sebep} (${_hazir?.provider ?? ''})`.trim(), 'warning');
      openSettings('modeller');
      return false;
    }

    const fileMatches = input.match(/\[File Attached: (.*?)\]/g);
    if (fileMatches && ipc) {
      for (const match of fileMatches) {
        const path = match.match(/\[File Attached: (.*?)\]/)?.[1];
        if (path) {
          try {
            const result = await ipc.invoke('read-file', path, fs.workspacePath);
            if (result && result.content) {
              const fileContent = `\n\n--- FILE: ${path} ---\n${result.content}\n--- END FILE ---`;
              input = input.replace(match, fileContent);
            }
          } catch (err) { input = input.replace(match, t('home.fileReadFailed', { yol: path })); }
        }
      }
    }
    // Diskteki açık dosyayı her mesajda yeniden modele basma. Ajan gerektiğinde
    // dosyayı kendisi okuyabilir; yalnız kaydedilmemiş buffer ayrıca gönderilir.
    const unsavedEditorContext = getUnsavedEditorContext(fs.code, fs.isDirty);
    const dispatch = (onDispatch?: (sizeError?: PhoneChatSizeError) => void) =>
      chat.sendMessage(input, unsavedEditorContext, lang, chat.generationMode, thinkingLevel,
        fs.setPendingGenFiles, fs.setPendingDelete, images, ultracode, videos, 'user',
        chat.loading ? chat.activeConvId ?? undefined : undefined, draft, undefined, undefined, files,
        onDispatch, source === 'now' ? 'now' : 'next', source === 'crew' ? source : undefined);
    if (chat.loading || source === 'crew' || isRemotePage()) {
      return new Promise<void | false | PhoneChatSizeError>(resolve => {
        void dispatch(error => resolve(source === 'crew' && error ? false : error))
          .then(() => resolve(false), () => resolve(false));
      });
    }
    void dispatch();
  };

  const toggleSideChat = async (convId: number) => {
    if (side.mainId === convId) { side.close(); return; }
    if (!(await side.open(convId))) showToast(t('side.openFailed'), 'error');
  };

  const askSideQuestion = (question: string) => {
    // The main chat's answer as it stands on screen, only while it streams:
    // a finished answer is already in the transcript the backend sends.
    const lastAnswer = [...chat.messages].reverse().find(m => m.role === 'assistant');
    void side.ask(question, {
      liveContext: chat.loading ? (lastAnswer?.content || '') : '',
      lang,
      thinkingLevel,
    });
  };

  const addSideAnswerToMain = (question: string, answer: string) => {
    const quote = sideQuote(question, answer, {
      question: t('side.quoteQuestion'), answer: t('side.quoteAnswer'),
    });
    const add = (prev: string) => (prev.trim() ? `${prev}\n\n${quote}` : quote);
    if (composerPickers.current) composerPickers.current.editDraft(add); else chat.setChatInput(add);
    showToast(t('side.added'), 'success');
  };

  // --- Guide (Rehber) and the first-launch tour (round 12b) ---
  // The prepare actions run the app's own controls; leaving a topic gives back the panel, the
  // drawer and (for a topic) the chat it started on. See hooks/home/useGuide.ts.
  const [drawerTabRequest, setDrawerTabRequest] = useState<{ tab: DrawerTab } | null>(null);
  // The drawer's own active tab (reported by TerminalPanel), for the guide snapshot.
  const drawerTabRef = useRef<DrawerTab>('terminal');
  const guideSnapRef = useRef<GuideSnapshot | null>(null);
  const guidePeekRef = useRef(false);
  // A chat switch the guide makes itself must not close the guide it is about to show again.
  const guideNavRef = useRef<number | null | undefined>(undefined);
  const guideGoTo = (convId: number | null) => {
    if (chat.activeConvId === convId) return;
    guideNavRef.current = convId;
    if (convId == null) { chat.setActiveConvId(null); return; }
    const conv = chat.conversations.find(c => c.id === convId);
    if (conv) void chat.selectConversation(conv);
  };
  const guideHost: GuideHost = {
    screen: (a) => {
      // Welcome topics are listed only while the welcome screen shows (registry `topicScreen`):
      // there is nothing to open, and the guide never closes a project to get there.
      if (a === 'welcome') return;
      if (a === 'profile') { openProfile(); return; }
      closeSettings();
      setProfileOpen(false);
      if (a === 'new_chat' && !isChatEmpty(chat.activeConvId, chat.messages.length, chat.loading, !!mcp.activeGate)) guideGoTo(null);
    },
    settings: (page) => openSettings(GUIDE_SETTINGS[page]),
    'workspace.tab': (tab) => { setWsOpen(true); setWsTab(GUIDE_TABS[guideWorkspaceTab(tab)]); },
    'workspace.width': (w) => { setWsOpen(true); ws.setWidth(GUIDE_WIDTHS[w]); },
    'workspace.peek': () => { if (!ws.open) { guidePeekRef.current = true; setWsOpen(true); } },
    // No "most recent asset" list exists: the Preview tab shows what is open, or its empty state.
    'preview.open': () => { setWsOpen(true); setWsTab('onizleme'); },
    drawer: (tab) => { setWsOpen(true); setIsTerminalOpen(true); setDrawerTabRequest({ tab: GUIDE_DRAWER[tab] }); },
    menu: () => { ai.fetchAvailableModels(); setIsModelDropdownOpen(true); },
    showGuideScreen: () => { closeSettings(); setProfileOpen(false); setIsModelDropdownOpen(false); },
    snapshot: () => {
      const snap: GuideSnapshot = { open: ws.open, width: ws.width, tab: ws.tab, terminal: isTerminalOpen, drawerTab: drawerTabRef.current, convId: chat.activeConvId };
      guideSnapRef.current = snap;
      return snap;
    },
    unprepare: (prep) => {
      const snap = guideSnapRef.current;
      if (!wants(prep, 'menu')) setIsModelDropdownOpen(false);
      if (!wants(prep, 'drawer') && snap) setIsTerminalOpen(snap.terminal);
      if (!wants(prep, 'workspace.peek') && guidePeekRef.current) { guidePeekRef.current = false; setWsOpen(snap?.open ?? false); }
    },
    restore: (s, mode) => {
      const snap = s as GuideSnapshot | null;
      guideSnapRef.current = null;
      guidePeekRef.current = false;
      setIsModelDropdownOpen(false);
      if (!snap) return;
      setIsTerminalOpen(snap.terminal);
      // A step may have left the drawer on another tab (Problems); put the original back
      // (guide audit, 2 Oct 2026).
      setDrawerTabRequest({ tab: snap.drawerTab });
      setWsOpen(snap.open);
      ws.setWidth(snap.width);
      setWsTab(snap.tab);
      // The core tour ends on the new chat; a topic goes back to the chat it started on.
      if (mode === 'topic') guideGoTo(snap.convId);
    },
    focusComposer: () => {
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('.composer textarea')?.focus({ preventScroll: true }));
    },
  };
  const isGitRepo = !!fs.gitStatus?.isRepo;
  const guideScreenId: GuideScreenId = fs.workspacePath ? 'project' : 'welcome';
  const guideCtx = useMemo<GuideContext>(() => ({ caps: capabilities({ isGitRepo }), screen: guideScreenId }), [isGitRepo, guideScreenId]);
  const guide = useGuide({
    ctx: guideCtx, host: guideHost, userName: me.name, saveName: me.saveName, appVersion: APP_VERSION,
    frameReady: !!fs.workspacePath && backendReady && !auth.isLoading,
  });
  // The tour points at the main chat's own controls.
  useEffect(() => { if (guide.tour) setRoom(null); }, [guide.tour]);
  const { closeGuide, dismiss: dismissGuide } = guide;
  const revealNotificationChat = () => {
    setRoom(null);
    closeSettings();
    closeProfile();
    closeGuide();
  };
  useNotificationChat(phone ? null : browserSession, chat.conversations, conversationsReady, (conv) => {
    revealNotificationChat();
    return chat.selectConversation(conv);
  }, refreshRemoteConversations);
  // Opening or closing a project swaps the screen under the guide and its topic list.
  useEffect(() => { dismissGuide(); }, [guideScreenId, dismissGuide]);
  // A request waits in this chat (the title block's approval cell).
  const cardWaiting = !!(chat.pendingCommand || chat.pendingQuestion || fs.pendingDelete || fs.pendingGenFiles || chat.pendingFix || mcp.activeGate);
  // A waiting card (or the unknown-source tray, also inside the chat) keeps the floating chat open in full screen.
  const browserFull = useBrowserFull(!phone && ws.open && ws.tab === 'canli' && liveView === 'tarayici' && !ai.showSettings && !profileOpen && !guide.guideOpen, chat.activeConvId,
    cardWaiting || mcp.unknownGates.length > 0);
  const sceneFrameVisible = !!fs.workspacePath && !backendError && !ai.showSettings;
  const sceneEditor = useSceneEditor({ api: API, token: auth.user?.sessionToken, editorOn,
    projectPath: fs.workspacePath ?? null,
    unityStatus: ai.unityMcpStatus, hierarchyVisible: sceneFrameVisible && hierarchyVisible,
    inspectorVisible: sceneFrameVisible && !profileOpen && !guide.guideOpen && ws.open && ws.tab === 'sahne' });
  const selectSceneObject = useCallback((id: number) => {
    sceneEditor.select(id); closeProfile(); closeGuide(); wsReveal('sahne');
  }, [sceneEditor.select, closeProfile, closeGuide, wsReveal]);
  // Another screen (settings, profile) or another chat replaces the guide.
  useEffect(() => { if (ai.showSettings || profileOpen) closeGuide(); }, [ai.showSettings, profileOpen, closeGuide]);

  // --- Alt+Up / Alt+Down: previous / next message (see lib/chatNav.ts for where it stays out) ---
  useEffect(() => {
    if (ai.showSettings || profileOpen || guide.guideOpen) return;
    const onKey = (e: KeyboardEvent) => {
      const direction = chatNavShortcutDirection(e);
      if (!direction) return;
      if (stepChatMessage(threadRef.current, direction, () => { chatScroll.scrollToBottom(); setHasUnreadBelow(false); })) {
        e.preventDefault();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [ai.showSettings, profileOpen, guide.guideOpen, chatScroll.scrollToBottom]);
  useEffect(() => {
    if (guideNavRef.current !== undefined && guideNavRef.current === chat.activeConvId) { guideNavRef.current = undefined; return; }
    guideNavRef.current = undefined;
    closeGuide();
  }, [chat.activeConvId]); // eslint-disable-line react-hooks/exhaustive-deps

  // One object per language: a new one on every render redrew every component that reads a text,
  // memoised ones included, on each piece of a streamed answer (22 Dec 2026).
  const langCtxValue = useMemo(() => ({ lang, setLang, t }), [lang, setLang, t]);


  if (backendError) {
    return (
      <div className="h-screen bg-black flex flex-col items-center justify-center text-center p-6">
        <div className="text-red-500 text-5xl mb-4">⚠</div>
        <h2 className="text-white text-xl font-bold mb-2">{t('home.backendFailed')}</h2>
        <p className="text-slate-400 max-w-md">{t('home.backendFailedHint')}</p>
      </div>
    );
  }

  // The window opens before the backend is up (main/background.ts). Until then the empty frame
  // stands under the intro: the project picker here would flash "which game?" before the last
  // project opens by itself.
  if (!backendReady) return <div className="app" aria-busy="true"><Head><title>Gamachine</title></Head></div>;

  if (!fs.workspacePath) {
    return (
      <LangContext.Provider value={langCtxValue}>
      <CliDoctorContext.Provider value={cli}>
        {/* `auth.user` NULL OLABİLİR ve bu dosyanın geri kalanı bunu zaten
            biliyor: 20 satır aşağıda `auth.user?.sessionToken ?? ''`, başlıkta
            `auth.user?.name || 'Giriş'`. Korumasız kalan tek okuma buydu ve
            `home.tsx`'te oturum için bir erken dönüş YOK — yani kullanıcı henüz
            yüklenmemişken bu dal çizilirse TypeError fırlar ve (hata sınırı
            olmadan) pencere komple boşalırdı. Ad yerine boş metin: yanlış bir
            ad göstermektense selamlamayı adsız bırakmak dürüst olan. */}
        <WorkspaceScreen
          api={API} user={auth.user} userName={me.name}
          onOpenFolder={fs.openFolder} onSelectWorkspace={fs.selectWorkspace}
          onLogout={handleLogout} showToast={showToast as any}
          guideOpen={guide.guideOpen} onOpenGuide={() => guide.openGuide()}
          guideScreen={
            <GuideScreen
              open={guide.guideOpen}
              topics={guide.topics} query={guide.query} onQuery={guide.setQuery}
              isSeen={guide.isSeen} isNew={guide.isNew} coreSteps={guide.coreSteps}
              onPlay={id => guide.playTopic(id)} onTour={() => guide.openTour(1)} onClose={closeGuide}
              focusTopic={guide.focusTopic} onFocused={guide.clearFocusTopic}
            />
          }
          guideTour={guide.tour && (
            <GuideTour
              tour={guide.tour} approvalMode={chat.generationMode}
              onNext={guide.next} onBack={guide.back} onSkip={guide.skip} onNameDraft={guide.setNameDraft}
            />
          )}
        />
        {/* The welcome screen's own messages (drop errors, Unity Hub fallback, a missing folder)
            need the toast host too; it was only mounted in the workspace branch. */}
        <ToastContainer toasts={toasts} onDismiss={dismissToast} />
        {/* Workspace seçilmemişken de onay kartı gelebilir: unityMCP köprüsü
            ürünün penceresinden bağımsız çalışıyor (kullanıcı unityMCP'yi
            doğrudan başka bir istemciye bağlamış olabilir). Bu dal olmadan kart
            state'e giriyor ama ekrana HİÇ çıkmıyordu ve köprü 180 sn sonra
            reddediyordu — ürün "güvenli" görünüp kullanılamaz hale geliyordu
            (dış denetim: `approval-card-hidden-by-view-state`).
            Editör yok, o yüzden setDiffFile/onOpenFile/setCode verilmiyor. */}
        {(mcp.activeGate || mcp.unknownGates.length > 0) && (
          <div className="tray-dock fixed inset-x-0 bottom-0 z-[250] max-h-[70vh] overflow-y-auto py-3">
            <div className="mx-auto max-w-3xl">
              <McpUnknownTray
                gates={mcp.unknownGates}
                apiBase={API}
                sessionToken={auth.user?.sessionToken ?? ''}
                showToast={showToast as any}
                phonePaired={phonePaired}
              />
              <McpApprovalCards
                gate={mcp.activeGate}
                workspaceMismatch={mcp.gateWorkspaceMismatch}
                workspaceCheckPending={mcp.gateWorkspaceCheckPending}
                openWorkspacePath={mcp.openWorkspacePath}
                onResolved={mcp.resolveActiveGate}
                onApproveCommand={chat.approveCommand}
                onAnswerQuestion={chat.answerQuestion}
                onOpenHelper={showHelper}
                apiBase={API}
                sessionToken={auth.user?.sessionToken ?? ''}
                showToast={showToast as any}
                refreshFileTree={fs.refreshFileTree}
                pendingGenFiles={fs.pendingGenFiles}
                setPendingGenFiles={fs.setPendingGenFiles}
                pendingDelete={fs.pendingDelete}
                setPendingDelete={fs.setPendingDelete}
                pendingCommand={chat.pendingCommand}
                setPendingCommand={chat.setPendingCommand}
                pendingFix={chat.pendingFix}
                setPendingFix={chat.setPendingFix}
                phonePaired={phonePaired}
              />
            </div>
          </div>
        )}
      </CliDoctorContext.Provider>
      </LangContext.Provider>
    );
  }

  // Content and decisions belong to the same published card, including when cards coexist.
  const kodDiff: WsDiff | null = pendingChange;
  // Branching copies the chat as it stands; mid-turn or with a card open there
  // is no settled "now" to copy (the backend answers 409 for the same case).
  const branchBlocked = chat.loading
    || (chat.activeConvId != null && chat.convStatus[chat.activeConvId] === 'awaiting')
    || !!chat.pendingCommand || !!chat.pendingQuestion || !!fs.pendingDelete || !!fs.pendingGenFiles;
  const familyHasBranches = hasBranches(chat.conversations, chat.activeConvId);
  // Which preview panel the open file belongs to; the two share one slot.
  const previewRoute = fs.previewFile ? routeForFile(fs.previewFile.path) : null;
  const activeConversation = chat.conversations.find(c => c.id === chat.activeConvId) ?? null;
  const projectName = fs.workspacePath?.split(/[\\/]/).filter(Boolean).pop() ?? null;
  const unityProjectName = ai.unityMcpProjects.find(project => project === projectName) ?? ai.unityMcpProjects[0] ?? null;
  const projectMismatch = ai.unityMcpStatus === 'connected' && projectName !== null && unityProjectName !== null
    && !ai.unityMcpProjects.includes(projectName);
  // Same predicate ChatPanel uses for "nothing to draw": the empty new chat takes its place.
  const chatEmpty = isChatEmpty(chat.activeConvId, chat.messages.length, chat.loading, !!mcp.activeGate);
  // A mission-board card fills the composer; nothing is sent until the user presses Enter. A draft
  // already in the box is kept (questDraft).
  // The composer applies it to the text it really holds: the parent's copy is not updated while
  // typing, so a card deleted by hand still looked present and a second pick did nothing.
  const pickQuest = (prompt: string) => {
    if (composerPickers.current) { composerPickers.current.editDraft(current => questDraft(current, prompt)); return; }
    chat.setChatInput(prev => questDraft(prev, prompt));
  };

  // Pieces the desktop frame and the phone shell (components/phone/PhoneShell.tsx) both draw.
  const settingsScreen = (
    <HelperRetentionContext.Provider value={API ? { api: API, token: auth.user?.sessionToken, readOnly: isRemotePage() } : null}>
    <UnitySettingsAPI.Provider value={backendReady && ipc && !isRemotePage() ? API : ''}>
      <SettingsScreen
        open={ai.showSettings} page={settingsPage} onPageChange={setSettingsPage}
        aiConfig={ai.aiConfig} availableModels={ai.availableModels} providersWithKeys={ai.providersWithKeys}
        providersWithKeysLoaded={ai.providersWithKeysLoaded}
        onClose={closeSettings} onLogout={handleLogout} onDeleteKey={ai.deleteApiKey}
        defaultModel={ai.defaultConfig} onSaveDefaultModel={ai.saveDefaultModel}
        onSaveApiKey={ai.saveApiKey} onUseCustomModel={ai.applyCustomModel}
        unityMcpStatus={ai.unityMcpStatus} unityMcpToggling={ai.unityMcpToggling} onToggleUnityMcp={ai.toggleUnityMcp}
        unityProjectName={unityProjectName}
        lang={lang} onLangChange={setLang}
        approvalMode={chat.generationMode} onApprovalModeChange={(m) => chat.setGenerationMode(m, 'settings')}
        autoTitles={autoTitles.autoTitles} autoTitlesSaving={autoTitles.autoTitlesSaving}
        onToggleAutoTitles={autoTitles.toggleAutoTitles}
        dictationAutoLang={dictation.autoLanguageCpu} dictationAutoLangSaving={dictation.autoLanguageCpuSaving}
        onToggleDictationAutoLang={dictation.toggleAutoLanguageCpu}
        onRemoteStatus={remote.setStatus}
        usage={usage.data} user={auth.user} API={API} http={axios} showToast={showToast as any}
        userName={me.name} onSaveName={me.saveName}
        onOpenProfile={openProfile} onProfileReset={() => { void profileStats.afterReset(); }}
        onOpenGuide={() => guide.openGuide()} onReplayTour={() => guide.openTour(1)} tourSteps={guide.coreSteps}
      />
    </UnitySettingsAPI.Provider>
    </HelperRetentionContext.Provider>
  );
  // The chat's props as one object, and the panel itself passed in: the desktop stage keeps its
  // <ChatPanel> and <McpUnknownTray> inline, and each <ChatPanel> names the workspace-check prop
  // as its own attribute (approval-delivery.test.ts reads both from this file).
  const unknownTrayProps: React.ComponentProps<typeof McpUnknownTray> = {
    gates: mcp.unknownGates,
    apiBase: API,
    sessionToken: auth.user?.sessionToken ?? '',
    showToast: showToast as any,
    phonePaired,
  };
  const modelCatalog = { ...ai.availableModels, dynamic: cli.dynamicModels };
  const chatPanelProps: Omit<React.ComponentProps<typeof ChatPanel>, 'mcpWorkspaceCheckPending'> = {
    modelCatalog,
    messages: chat.messages, activeConvId: chat.activeConvId, conversations: chat.conversations, user: auth.user, loading: chat.loading, turnStartedAt: chat.startedAt, lang,
    thinkingLevel, workspacePath: fs.workspacePath, handleExportToUnity: fs.handleExportToUnity,
    pendingGenFiles: fs.pendingGenFiles, setPendingGenFiles: fs.setPendingGenFiles, pendingFix: chat.pendingFix, setPendingFix: chat.setPendingFix, openedFilePath: fs.openedFilePath,
    setCode: fs.setCode, setOriginalCode: fs.setOriginalCode, refreshFileTree: fs.refreshFileTree, openFile: openInPanel, sendMessage: handleSendMessage,
    onCliLogin: cli.loginCli,
    messagesEndRef: chatEndRef, ipc, showToast: showToast as any, diffFile, setDiffFile,
    pendingDelete: fs.pendingDelete, setPendingDelete: fs.setPendingDelete, pendingCommand: chat.pendingCommand, setPendingCommand: chat.setPendingCommand, onApproveCommand: chat.approveCommand, pendingQuestion: chat.pendingQuestion, setPendingQuestion: chat.setPendingQuestion, onAnswerQuestion: chat.answerQuestion, deleteFile: fs.deleteFile, setIsTerminalOpen,
    activity: chat.activity,
    apiBase: API,
    mcpGate: mcp.activeGate, mcpWorkspaceMismatch: mcp.gateWorkspaceMismatch,
    mcpOpenWorkspacePath: mcp.openWorkspacePath, onMcpResolved: mcp.resolveActiveGate,
    phonePaired,
    queued: chat.queue, onRemoveQueued: chat.deleteQueued,
    helpers: helpers.helpers, askingHelpers: helperAsking, pick: { provider: ai.aiConfig.provider_type, model: ai.aiConfig.model_name }, onOpenHelper: showHelper,
    crew: phone ? null : {
      fetchedAt: helpers.fetchedAt, opened: crewOpen, onClosed: closeCrew, onRobots: setRobots,
      onStop: helpers.stop, onStopAll: helpers.stopAll, onClear: () => { void helpers.dismissFinished(); },
      onSay: helpers.say, stale: helpers.stale,
      onBringCard: id => { void mcp.poll(id); },
      onTalk: agent => { if (chat.activeConvId != null) { readAt.current = chatScroll.isPinned ? null : readingPlace(threadRef.current); setRoom({ chat: chat.activeConvId, agent, fromCrew: true }); } },
    },
    fuse: fuseShown ? { onContinue: helpers.continueTurns, tripped: !!helpers.fuse?.tripped, held: helpers.fuse?.held ?? 0 } : null,
  };
  // A helper's card in its own conversation (HelperRoom): the same card, and the main chat keeps the decision.
  const roomAnswer = chat.messages.findLast(m => m.role === 'assistant');
  const roomCardProps: React.ComponentProps<typeof McpApprovalCards> = {
    gate: mcp.activeGate, workspaceMismatch: mcp.gateWorkspaceMismatch, openWorkspacePath: mcp.openWorkspacePath, onResolved: mcp.resolveActiveGate,
    onApproveCommand: chat.approveCommand, onAnswerQuestion: chat.answerQuestion,
    apiBase: API, sessionToken: auth.user?.sessionToken ?? '', showToast: showToast as any, refreshFileTree: fs.refreshFileTree,
    pendingGenFiles: fs.pendingGenFiles, setPendingGenFiles: fs.setPendingGenFiles, pendingDelete: fs.pendingDelete, setPendingDelete: fs.setPendingDelete,
    pendingCommand: chat.pendingCommand, setPendingCommand: chat.setPendingCommand, pendingFix: chat.pendingFix, setPendingFix: chat.setPendingFix,
    setDiffFile, onOpenFile: openFromChat, setCode: fs.setCode, phonePaired,
    target: roomAnswer && { id: roomAnswer.id },
    onDecided: (key, verdict, what, more) => {
      if (!roomAnswer) return false;
      addDecision(roomAnswer.id, { key, verdict, what, ...more, at: roomAnswer.content.length, steps: roomAnswer.tool_calls?.filter(s => s.success !== undefined).length ?? 0 });
      return true;
    },
  };
  // Past the last message "next" is the jump-to-latest (re-arms auto-follow too).
  const stepMessage = (direction: ChatNavDirection) => stepChatMessage(threadRef.current, direction, () => {
    chatScroll.scrollToBottom(); setHasUnreadBelow(false);
  });
  // Above the scroller, in the thread wrap. On the desktop only the way to the robots, when they are out of sight;
  // the phone has no crew screen and keeps the strip with its list.
  const helperStrip = !phone ? (
    <CrewPill helpers={helpers.helpers} asking={helperAsking} robots={robots} onOpen={() => {
        // A chat without a message has no main agent to stand among them: the first helper's conversation, then.
        const first = helpers.helpers.find(h => !h.dismissed);
        if (chatEmpty && first && chat.activeConvId != null) setRoom({ chat: chat.activeConvId, agent: first.agent_id });
        else setCrewOpen({ first: LEAD });
      }}
      onFind={() => { chatScroll.scrollToBottom(); setHasUnreadBelow(false); }} />
  ) : (
    <HelperStrip
      helpers={helpers.helpers}
      fetchedAt={helpers.fetchedAt}
      fuse={helpers.fuse}
      asking={helperAsking}
      openAgentId={ws.open && ws.tab === 'yardimci' ? openHelperId : null}
      onOpen={h => showHelper({ agentId: h.agent_id })}
      onStop={id => { void helpers.stop(id); }}
      onStopAll={() => { void helpers.stopAll(); }}
      onClear={() => { void helpers.dismissFinished(); }}
    />
  );
  const threadWrap = (panel: React.ReactNode, showNav = true) => (
    <div className="thread-wrap">
      {helperStrip}
      {chatEmpty ? (
        <EmptyChat userName={me.name} projectName={projectName} onPick={pickQuest} approvalMode={chat.generationMode} onImportSession={isClaudeSub ? () => setImportOpen(true) : undefined}
          api={API} sessionToken={auth.user?.sessionToken} workspacePath={fs.savedWorkspacePath} />
      ) : (
        <div className="thread custom-scrollbar" ref={threadRef} onScroll={chatScroll.onScroll}>
          {panel}
        </div>
      )}
      {hasUnreadBelow && !chatEmpty && (
        <button
          type="button"
          onClick={() => { chatScroll.scrollToBottom(); setHasUnreadBelow(false); }}
          className="new-below"
        >
          <ArrowDown size={13} aria-hidden="true" />
          {t('chat.newBelow')}
        </button>
      )}
      {showNav && !chatEmpty && (
        <div className="chat-nav">
          <button type="button" className="chat-nav-btn" onClick={() => stepMessage('prev')}
            aria-label={t('chat.prevMessage')} title={t('chat.prevMessage')}>
            <ChevronUp size={16} aria-hidden="true" />
          </button>
          <button type="button" className="chat-nav-btn" onClick={() => stepMessage('next')}
            aria-label={t('chat.nextMessage')} title={t('chat.nextMessage')}>
            <ChevronDown size={16} aria-hidden="true" />
          </button>
        </div>
      )}
      {/* Over the chat, outside ChatPanel: nothing it shows is part of
          the main chat until the user adds it to the message box. */}
      {side.isOpen && (
        <SideChatPanel
          messages={side.messages}
          loading={side.loading}
          onAsk={askSideQuestion}
          onStop={side.stop}
          onClose={side.close}
          onAddToMain={addSideAnswerToMain}
        />
      )}
    </div>
  );
  const composer = (
    <>
      {sohbetKilitli && <ProviderLoginGate ready={ai.providerReady} busyCli={cli.busyCli} onLogin={cli.loginCli} />}
      <AnimatedChatInput
        value={chat.chatInput} setValue={chat.setChatInput} onSendMessage={handleSendMessage} isLoading={chat.loading}
        api={API}
        placeholder={t('chat.placeholder')}
        shortPlaceholder={t('chat.placeholderShort')}
        disabled={sohbetKilitli}
        disabledPlaceholder={t('gate.placeholder')}
        slashCommands={slashCommands}
        skills={skills}
        commandMeta={commandMeta}
        galleryProvider={slashProvider}
        chats={chat.conversations}
        currentChatId={chat.activeConvId}
        pickersRef={composerPickers}
        onStop={chat.stopMessage}
        onTakeBack={chat.takeBackQueued}
        onCommand={(cmd) => {
          if (!chat.loading && cmd === '/compact') { chat.compactConversation(); return true; }
          return handleWindowCommand(cmd);
        }}
      />
    </>
  );

  const helperRoomPanel = roomHelper ? (
    <HelperRoom
      key={roomHelper.chat_id} API={API} helper={roomHelper} parentId={chat.activeConvId} parentTitle={activeConversation?.title ?? ''}
      parentWaits={chat.activeConvId != null && chat.convStatus[chat.activeConvId] === 'awaiting' && !helperAsking.has(roomHelper.chat_id)}
      asking={helperAsking} fetchedAt={helpers.fetchedAt} workspacePath={fs.savedWorkspacePath}
      approval={mcp.activeGate?.helper?.chatId === roomHelper.chat_id ? (
        <McpApprovalCards {...roomCardProps} workspaceCheckPending={mcp.gateWorkspaceCheckPending} />
      ) : undefined}
      onAskApproval={() => { void mcp.poll(roomHelper.chat_id); }}
      onBack={() => setRoom(null)}
      onCrew={room?.fromCrew ? () => { setCrewOpen({ first: roomHelper.agent_id, fromTalk: true }); setRoom(null); } : undefined}
      onWrite={() => {
        setRoom(null);
        const start = t('tree.draft', { ref: helperRef(roomHelper, t) });
        requestAnimationFrame(() => composerPickers.current?.editDraft(now => (now.trim() ? now : start)));
      }}
      onSay={helpers.say}
      onStop={id => { void helpers.stop(id); }}
    />
  ) : null;

  if (phone) {
    return (
      <LangContext.Provider value={langCtxValue}>
      <CliDoctorContext.Provider value={cli}>
      <div className="app" data-phone="" data-model={modelFamily(ai.aiConfig?.model_name, ai.effectiveProvider)}
        // Settings, the profile and the guide stay reachable (the list's gear, Settings) and take the
        // whole screen, as on the desktop.
        data-screen={ai.showSettings ? 'ayarlar' : profileOpen ? 'profil' : guide.guideOpen ? 'rehber' : undefined}>
        <Head>
          <title>{displayName(me.name) ? `Gamachine | ${displayName(me.name)}` : 'Gamachine'}</title>
          <style>{globalStyles}</style>
        </Head>
        {settingsScreen}
        <ProfileView
          open={profileOpen} onClose={closeProfile}
          data={profileStats.data} range={profileStats.range} onRangeChange={profileStats.setRange} modelCatalog={modelCatalog}
          loading={profileStats.loading} failed={profileStats.failed} onRetry={() => { void profileStats.refresh(); }}
          userName={me.name}
        />
        <GuideScreen
          open={guide.guideOpen && !ai.showSettings && !profileOpen}
          topics={guide.topics} query={guide.query} onQuery={guide.setQuery}
          isSeen={guide.isSeen} isNew={guide.isNew} coreSteps={guide.coreSteps}
          onPlay={id => guide.playTopic(id)} onTour={() => guide.openTour(1)} onClose={closeGuide}
          focusTopic={guide.focusTopic} onFocused={guide.clearFocusTopic}
        />
        <ExportModal
          exportModal={fs.exportModal} exportFileName={fs.exportFileName} workspacePath={fs.workspacePath}
          onFileNameChange={fs.setExportFileName} onClose={() => fs.setExportModal(null)}
          onChangeExportDir={fs.changeExportDir} onExportSingleFile={fs.exportSingleFile} onExportMultipleFiles={fs.exportMultipleFiles}
        />
        <PhoneShell
          route={phoneRoute}
          conversationsReady={conversationsReady}
          refreshConversations={refreshRemoteConversations}
          onRevealChat={revealNotificationChat}
          drafts={phoneDrafts}
          covered={ai.showSettings || profileOpen || guide.guideOpen}
          conversations={chat.conversations} activeConvId={chat.activeConvId} convStatus={chatStatus}
          unknownGates={mcp.unknownGates.length}
          projectName={projectName}
          onSwitchProject={fs.closeWorkspace}
          onOpenSettings={() => openSettings('genel')}
          selectConversation={chat.selectConversation}
          createNewConversation={() => chat.createNewConversation()}
          chat={{
            thread: helperRoomPanel ?? threadWrap(<ChatPanel {...chatPanelProps} mcpWorkspaceCheckPending={mcp.gateWorkspaceCheckPending} />, false), tray: <McpUnknownTray {...unknownTrayProps} />,
            composer, contextUsage: chat.contextUsage,
            // Back from the Ekran tab: follow the stream if the user was at the bottom, else offer the jump.
            onThreadShown: () => { if (chatScroll.isPinned) chatScroll.scrollToBottom('auto'); else setHasUnreadBelow(true); },
            // A freshly opened chat screen starts at its end, where a waiting card is drawn.
            onThreadOpened: () => { chatScroll.scrollToBottom('auto'); setHasUnreadBelow(false); },
            menu: {
              models: ai.availableModels,
              currentModel: { provider_type: ai.aiConfig.provider_type, model_name: ai.aiConfig.model_name },
              onOpenModels: () => { void ai.fetchAvailableModels(); },
              onModelChanged: () => { if (auth.user) void ai.showChatModel(auth.user.id, chat.activeConvId); },
              effortLevels: effortCaps?.levels ?? null, thinkingLevel,
              onEffortChanged: (level) => chooseEffort(level as ThinkingLevel),
              mode: chat.generationMode, loading: chat.loading, isCompacting: chat.isCompacting,
              onCompact: () => { void chat.compactConversation(); },
              onStop: () => { void chat.stopMessage(); },
              showToast: showToast as any,
            },
          }}
        />
        <ImportSessionDialog
          open={importOpen} onClose={() => setImportOpen(false)} onImported={onSessionImported}
          API={API || ''} token={auth.user?.sessionToken ?? ''} currentPath={fs.workspacePath}
        />
        {guide.tour && (
          <GuideTour
            tour={guide.tour} approvalMode={chat.generationMode}
            onNext={guide.next} onBack={guide.back} onSkip={guide.skip} onNameDraft={guide.setNameDraft}
          />
        )}
        <ToastContainer toasts={toasts} onDismiss={dismissToast} />
      </div>
      </CliDoctorContext.Provider>
      </LangContext.Provider>
    );
  }

  return (
    <LangContext.Provider value={langCtxValue}>
      <CliDoctorContext.Provider value={cli}>
    {/* The v4 frame (shell.css `.app`): sidebar | main | right panel under one top bar.
        data-model drives the model colour (--model) the picker's dot reads. */}
    <div
      className="app"
      data-model={modelFamily(ai.aiConfig?.model_name, ai.effectiveProvider)}
      // Panel width mode (workspace.css): none = dar; the sidebar's state feeds the half / focus math.
      data-ws={ws.open && ws.width !== 'dar' ? ws.width : undefined}
      data-side={isSidebarOpen ? undefined : 'closed'}
      // The agent browser fills the window, the chat floats over it on the right; collapsed, only the page shows (shell.css).
      data-browser-full={browserFull.full ? 'true' : undefined}
      data-bf-chat={browserFull.full && !browserFull.chatOpen ? 'closed' : undefined}
      // While the settings screen shows, the rest of the frame is hidden (settings.css), not
      // unmounted: running chats, the terminal and the editor keep their state.
      data-screen={ai.showSettings ? 'ayarlar' : profileOpen ? 'profil' : guide.guideOpen ? 'rehber' : undefined}
    >
      <Head>
        <title>{displayName(me.name) ? `Gamachine | ${displayName(me.name)}` : 'Gamachine'}</title>
        <style>{globalStyles}</style>
      </Head>

      {settingsScreen}
      {cli.loginFamily && (
        <CliLoginPanel
          key={cli.loginFamily} family={cli.loginFamily} onClose={closeLogin}
          refreshLogin={cli.refreshLogin} openExternalLogin={cli.openExternalLogin}
        />
      )}

      {/* Kept mounted with the rest of the frame: the chat column is only hidden (profile.css). */}
      <ProfileView
        open={profileOpen} onClose={closeProfile}
        data={profileStats.data} range={profileStats.range} onRangeChange={profileStats.setRange} modelCatalog={modelCatalog}
        loading={profileStats.loading} failed={profileStats.failed} onRetry={() => { void profileStats.refresh(); }}
        userName={me.name}
      />

      {/* The guide takes the same place as the profile: the chat column and the panel are hidden. */}
      <GuideScreen
        open={guide.guideOpen && !ai.showSettings && !profileOpen}
        topics={guide.topics} query={guide.query} onQuery={guide.setQuery}
        isSeen={guide.isSeen} isNew={guide.isNew} coreSteps={guide.coreSteps}
        onPlay={id => guide.playTopic(id)} onTour={() => guide.openTour(1)} onClose={closeGuide}
        focusTopic={guide.focusTopic} onFocused={guide.clearFocusTopic}
      />

      <ExportModal
        exportModal={fs.exportModal} exportFileName={fs.exportFileName} workspacePath={fs.workspacePath}
        onFileNameChange={fs.setExportFileName} onClose={() => fs.setExportModal(null)}
        onChangeExportDir={fs.changeExportDir} onExportSingleFile={fs.exportSingleFile} onExportMultipleFiles={fs.exportMultipleFiles}
      />

      <Sidebar
        isSidebarOpen={isSidebarOpen}
        conversations={chat.conversations} activeConvId={chat.activeConvId} convStatus={chat.convStatus}
        crew={crew} crewWorking={crewWorking} crewAsking={helperAsking} openHelperId={roomHelper?.agent_id ?? null} onOpenBranch={openBranch}
        pausedChat={fuseShown ? chat.activeConvId : null} chatNow={chat.chatNow} unityVersion={unityVersion}
        // Picking a chat (even the one already open) or starting one leaves the profile.
        selectConversation={(...a: Parameters<typeof chat.selectConversation>) => { setProfileOpen(false); closeGuide(); setRoom(null); return chat.selectConversation(...a); }}
        createNewConversation={(...a: Parameters<typeof chat.createNewConversation>) => { setProfileOpen(false); closeGuide(); return chat.createNewConversation(...a); }}
        deleteConversation={chat.deleteConversation}
        editingId={chat.editingId} setEditingId={chat.setEditingId} tempTitle={chat.tempTitle} setTempTitle={chat.setTempTitle} saveRename={chat.saveRename}
        workspacePath={fs.workspacePath} closeWorkspace={fs.closeWorkspace} isDirty={fs.isDirty}
        user={auth.user} userName={me.name} setShowSettings={(open: boolean) => (open ? openSettings('genel') : closeSettings())} handleLogout={handleLogout}
        onOpenRemote={() => openSettings('uzak')}
        remoteStatus={remote.status}
        unityStatus={ai.unityMcpStatus}
        onHierarchyVisible={setHierarchyVisible}
        hierarchy={<HierarchyPanel unityStatus={ai.unityMcpStatus} tree={sceneEditor.tree} loading={sceneEditor.loading}
          error={sceneEditor.error} stale={sceneEditor.stale} selectedId={sceneEditor.selectedId}
          onSelect={selectSceneObject} onConnect={() => connectUnityMcp(ai.unityMcpStatus, ai.toggleUnityMcp)} actions={sceneEditor} />}
        profileLevel={profileStats.latest ? {
          level: profileStats.latest.level, xp: profileStats.latest.xp,
          levelXp: profileStats.latest.level_xp, levelNeed: profileStats.latest.level_need,
          xp_partial: profileStats.latest.xp_partial,
          lastAch: latestUnlocked(profileStats.latest.achievements)?.id,
        } : null}
        profileOpen={profileOpen && !ai.showSettings}
        onOpenProfile={openProfile}
        guideOpen={guide.guideOpen && !ai.showSettings && !profileOpen}
        onOpenGuide={() => guide.openGuide()}
      />

      <header className="topbar shell">
        <div className="tex tex-shell" aria-hidden="true" />
        <div className="topbar-left">
          {/* Unity connection: the app's signature control, its own bay at the far left.
              A component (not inline JSX) so every state is testable in the DOM. */}
          <UnityMcpToggle
            status={ai.unityMcpStatus}
            toggling={ai.unityMcpToggling}
            autoResuming={ai.unityAutoResuming}
            reason={ai.unityMcpReason}
            reasonCode={ai.unityMcpReasonCode}
            reasonLines={ai.unityMcpReasonLines}
            error={ai.unityMcpError}
            onToggle={ai.toggleUnityMcp}
            onRetry={() => void ai.toggleUnityMcp({ retry: true })}
            workspaceConnected={ai.unityWorkspaceConnected}
            canFocus={!isRemotePage()}
            projectName={unityProjectName}
            targetProject={projectName}
            projectMismatch={projectMismatch}
            slowConnect={ai.unityMcpSlow}
            dialog={ai.unityMcpDialog}
            editorOpen={ai.unityEditorOpen}
            onLaunchUnity={launchWorkspaceUnity}
            projectKey={fs.workspacePath ?? ''}
            editorLoadingSince={ai.unityEditorLoadingSince}
            attempt={ai.unityAttempt}
            onCancel={ai.cancelUnityAttempt}
            onAction={onUnityAction}
          />
          {/* Not in the mockup: the sidebar toggle. The editor's controls that shared this spot (the
              terminal button, the open file's name / save / close) moved into the workspace: the
              drawer's own toggle, the Kod tab's file tab and crumb, the Önizleme close button. */}
          <div className="topbar-mid">
            <SidebarToggle
              open={isSidebarOpen}
              onToggle={() => setIsSidebarOpen(!isSidebarOpen)}
              awaiting={awaitingElsewhere(chat.convStatus, chat.activeConvId, chat.conversations)}
            />
          </div>
        </div>
        <div className="topbar-right">
          {/* C# analysis (OmniSharp) is starting */}
          {lspStatus?.state === 'starting' && (
            <span className="bar-chip">
              <span className="status status-running" aria-hidden="true" />
              <span className="bar-chip-label">{t('home.csharpAnalyzing')}</span>
            </span>
          )}
          <ModelSelector
            aiConfig={ai.aiConfig} setAiConfig={ai.setAiConfig} availableModels={ai.availableModels} providersWithKeys={ai.providersWithKeys}
            effectiveProvider={ai.effectiveProvider} displayModelName={ai.displayModelName} isModelDropdownOpen={ai.isModelDropdownOpen} setIsModelDropdownOpen={ai.setIsModelDropdownOpen}
            modelOrToggles={ai.modelOrToggles} setModelOrToggles={ai.setModelOrToggles} user={auth.user} fetchAvailableModels={ai.fetchAvailableModels} setShowSettings={ai.setShowSettings}
            API={API} axios={axios} showToast={showToast as any} conversationId={chat.activeConvId}
            usage={usage.data} openSettings={openSettings}
            thinkingLevel={thinkingLevel} effortLevels={effortCaps?.levels ?? null} onThinkingChange={chooseEffort}
          />
          <ModeChip value={chat.generationMode} onOpen={() => openSettings('onay')} />
          {/* The workspace toggle (mockup `[data-panel-toggle]`). */}
          <button
            type="button"
            className={`icon-btn${ws.open ? ' is-on' : ''}`}
            data-testid="right-panel-toggle"
            aria-pressed={ws.open}
            aria-label={ws.open ? t('home.panelHide') : t('home.panelShow')}
            title={ws.open ? t('home.panelHide') : t('home.panelShow')}
            onClick={() => setWsOpen(!ws.open)}
          >
            <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><rect x="3" y="4" width="14" height="12" rx="1.2" /><path d="M12.5 4v12" /></svg>
          </button>
        </div>
      </header>

      {/* ===== Chat stage (mockup `main.stage.paper`): the main column since the v4 swap. ===== */}
      <div className="app-body">
      <main
        className={`app-main stage paper${chat.loading ? ' is-working' : ''}`}
        aria-label={t('sidebar.chats')}
        data-empty={chatEmpty || undefined}
      >
        {/* #9 model light: a pool of the current model's colour at the top of the stage. */}
        <ModelLamp chat={chat.activeConvId} model={ai.aiConfig?.model_name} />

        {/* Browser full screen: the floating chat's own title bar, in place of the title block and tabs. */}
        {browserFull.full && (
          <div className="bf-chat-bar">
            <span className="bf-chat-mark" aria-hidden="true" />
            <span className="bf-chat-t">{stripBidi(activeConversation?.title || '') || t('bf.chat')}</span>
            {chat.loading && <span className="status status-running" aria-hidden="true" />}
            <button type="button" className="bf-chat-min" onClick={browserFull.toggleChat}
              aria-label={t('bf.chatHide')} title={t('bf.chatHide')}>
              <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 13.5h10" /></svg>
            </button>
          </div>
        )}

        {!chatEmpty && !roomHelper && (
          <ThreadHeader
            conversation={activeConversation}
            projectName={projectName}
            awaiting={cardWaiting}
            api={API}
            sessionToken={auth.user?.sessionToken}
            workspacePath={fs.savedWorkspacePath}
            actions={(
              <>
                <SideQuestionButton convId={chat.activeConvId} active={side.isOpen} onOpen={toggleSideChat} labelled />
                {!familyHasBranches && (
                  <BranchButton sourceId={chat.activeConvId} blocked={branchBlocked} onBranch={chat.branchConversation} labelled />
                )}
              </>
            )}
          />
        )}

        {/* Branch tabs keep their own (shell-toned) bar until they are ported. */}
        <div className="thread-tabs" hidden={!!roomHelper}>
          <ChatTabs
            conversations={chat.conversations}
            activeConvId={chat.activeConvId}
            convStatus={chatStatus}
            branchBlocked={branchBlocked}
            onSelect={chat.selectConversation}
            onBranch={chat.branchConversation}
            onClose={chat.closeBranch}
            onRename={chat.renameConversation}
            onDelete={chat.deleteBranch}
          />
        </div>

        {/* Outside ChatPanel on purpose: these requests belong to no chat,
            so they stay here whichever chat is open. */}
        <McpUnknownTray {...unknownTrayProps} />

        {/* The scroll listener sits on `.thread`, the element that actually scrolls (measured
            before the swap: ChatPanel's own root never overflows, so a handler there would
            never fire). The empty new chat takes the thread's place. */}
        {helperRoomPanel ?? (
          <LiveWorkContext.Provider value={liveWork}>{threadWrap(<ChatPanel {...chatPanelProps} mcpWorkspaceCheckPending={mcp.gateWorkspaceCheckPending} />)}</LiveWorkContext.Provider>
        )}

        <div className="composer-wrap" data-guide="composer" hidden={!!roomHelper}>
          <SessionReportPanel
            open={reportsOpen}
            onClose={() => setReportsOpen(false)}
            API={API || ''}
            sessionToken={auth.user?.sessionToken ?? ''}
            convId={chat.activeConvId}
            onContextText={chat.applyContextReport}
          />
          {composer}
          {/* The status strip under the box: thinking, memory, plan usage, the Add & chat menu. */}
          <ControlPanel
            thinkingLevel={thinkingLevel} setThinkingLevel={chooseEffort}
            activeConvId={chat.activeConvId}
            compactConversation={chat.compactConversation} isCompacting={chat.isCompacting} contextUsage={chat.contextUsage}
            reportsOpen={reportsOpen} onToggleReports={() => setReportsOpen(v => !v)}
            isClaudeSubscription={isClaudeSub} ultracode={ultracode} setUltracode={setUltracode} effortCaps={effortCaps}
            usage={usage.data} usageFamily={stripUsageFamily} modelId={ai.aiConfig.model_name}
            onAttachFile={() => composerPickers.current?.pickImage()} onAddVideo={() => composerPickers.current?.pickVideo()}
            apiBase={API} sessionToken={auth.user?.sessionToken ?? ''} loading={chat.loading} showToast={showToast as any}
          />
          <ImportSessionDialog
            open={importOpen} onClose={() => setImportOpen(false)} onImported={onSessionImported}
            API={API || ''} token={auth.user?.sessionToken ?? ''} currentPath={fs.workspacePath}
          />
        </div>
      </main>

      {/* ===== Workspace (mockup `aside.workspace`): the editor, the previews and the terminal,
          one panel for now. TODO(P3): the Sahne / Dosyalar / Kod / Onizleme tabs. ===== */}
      <div className="app-right">
        {/* Hidden, never unmounted: closing the panel must not kill the terminal session or
            drop the editor buffer (the old closable chat panel stayed mounted the same way). */}
        <Workspace
          editorOn={editorOn}
          open={ws.open}
          tab={ws.tab}
          onTab={setWsTab}
          width={ws.width}
          onWidth={ws.setWidth}
          onClose={() => setWsOpen(false)}
          tabLabels={{
            ...(desk.files.length ? { dosyalar: <>{t('ws.tabFiles')}<span className="ws-tab-n" aria-label={t('done.files', { n: desk.files.length })}>{desk.files.length}</span></> } : {}),
            ...(live.running.bilgisayar || live.running.tarayici ? { canli: <>{t('ws.tabLive')}<span className="status status-running" role="img" aria-label={t('ws.liveRunning')} /></> } : {}),
            ...(openHelper ? { yardimci: <HelperTabLabel helper={openHelper} /> } : {}),
          }}
          tabClose={openHelper ? { yardimci: { label: t('ws.closeHelper'), onClose: closeHelperTab } } : undefined}
          panes={{
            ...(editorOn ? { sahne: <InspectorPane inspection={sceneEditor.inspection} loading={sceneEditor.inspectLoading}
              error={sceneEditor.inspectError} stale={sceneEditor.stale} actions={sceneEditor} /> } : {}),
            dosyalar: (
              <>
              <DeskNews key={`shot-${chat.activeConvId ?? 0}`}>
                <DeskShot shots={desk.shots} visible={ws.open && ws.tab === 'dosyalar'} workspacePath={fs.workspacePath} onAll={() => { fs.closePreview(); setWsTab('onizleme'); }} />
              </DeskNews>
              <ChangedFiles
                desk={desk} chat={chat.activeConvId} review={review} openPath={ws.width === 'dar' || ws.tab === 'dosyalar' ? fs.openedFilePath : null}
                change={pendingChange} changed={changedFiles.shown} changedTotal={changedFiles.total}
                seenHidden={changedFiles.seenHidden} onAck={onAckChanges} onShowAll={onShowAllChanges}
                isRepo={!!fs.gitStatus?.isRepo} workspacePath={fs.workspacePath}
                onShowChange={() => setWsTab('kod')} onOpen={openInPanel} />
              <ProjectFiles
                {...fs}
                openFile={openInPanel}
                openPreview={previewInPanel}
                // The workspace Files tab is the only host for the right-click menu.
                showMenu
              />
              </>
            ),
            kod: (
              <KodPane
                workspacePath={fs.workspacePath}
                openedFilePath={fs.openedFilePath}
                isDirty={fs.isDirty}
                onSave={() => { void fs.saveFile(); }}
                onCloseFile={fs.closeFile}
                diskChange={fs.diskChanged ? { load: fs.loadDiskText, keep: fs.keepMine } : undefined}
                diff={kodDiff}
                change={pendingChange}
                hint={<CsharpProjectHint inProject={csInProject} />}
                empty={(
                  <DeskEmpty text={t('desk.codeEmpty')} label={t('desk.codeHere')} action={t('desk.toFiles')} onAction={() => setWsTab('dosyalar')}>
                    {desk.files.length > 0 && ws.tab === 'kod' && <DeskNews key={chat.activeConvId ?? 0}><DeskFiles desk={desk} root={fs.workspacePath} onOpen={review.look} unseen={review.unseen} /></DeskNews>}
                  </DeskEmpty>
                )}
                review={review}
                onBack={() => setWsTab('dosyalar')}
                reviewEditor={review.change && (
                  <EditorPanel
                    // A new editor for each text: Monaco 0.55 throws when both texts are swapped under folded regions
                    // ("startLineNumber 273 cannot be after endLineNumberExclusive 44", 23 Dec 2026).
                    key={`${fs.openedFilePath} ${review.change.before.length} ${review.change.after.length}`}
                    code={fs.code} setCode={fs.setCode} openedFilePath={fs.openedFilePath} isEditorFocused={isEditorFocused} setIsEditorFocused={setIsEditorFocused}
                    workspacePath={fs.workspacePath} problems={[]} reading
                    diffFile={{ name: fs.openedFilePath ?? '', code: review.change.after, originalCode: review.change.before, suggestedPath: fs.openedFilePath ?? '' }}
                  />
                )}
                fileEditor={(
                  <EditorPanel
                    code={fs.code} setCode={fs.setCode} openedFilePath={fs.openedFilePath} isEditorFocused={isEditorFocused} setIsEditorFocused={setIsEditorFocused}
                    workspacePath={fs.workspacePath} problems={flattenedProblems} diffFile={null} goTo={goTo}
                    apiUrl={API} sessionToken={auth.user?.sessionToken} openFile={openInPanel}
                  />
                )}
                diffEditor={kodDiff && (
                  <EditorPanel
                    code={fs.code} setCode={fs.setCode} openedFilePath={fs.openedFilePath} isEditorFocused={isEditorFocused} setIsEditorFocused={setIsEditorFocused}
                    workspacePath={fs.workspacePath} problems={[]}
                    diffFile={{ name: kodDiff.name, code: kodDiff.modified, originalCode: kodDiff.original, suggestedPath: kodDiff.path ?? kodDiff.name }}
                  />
                )}
              />
            ),
            onizleme: (
              <PreviewPane
                workspacePath={fs.workspacePath} onBack={() => setWsTab('dosyalar')}
                file={fs.previewFile}
                kind={previewRoute == null ? null : previewRoute === 'image' || previewRoute === 'blocked-image' ? 'image' : 'model'}
                onClose={fs.closePreview}
                empty={desk.shots.length > 0
                  ? <DeskShots shots={desk.shots} visible={ws.open && ws.tab === 'onizleme'} workspacePath={fs.workspacePath} />
                  : <DeskEmpty text={t('desk.previewEmpty')} action={t('desk.toFiles')} onAction={() => setWsTab('dosyalar')} />}
                viewer={fs.previewFile && (previewRoute === 'image' || previewRoute === 'blocked-image'
                  ? <ImagePreviewPanel file={fs.previewFile} workspacePath={fs.workspacePath} />
                  : (
                    <ModelPreviewPanel
                      file={fs.previewFile}
                      workspacePath={fs.workspacePath}
                      overlay={(
                        <span className="pv-orbit-hint">
                          <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 10.5c0-2.4 2.9-4.3 6.5-4.3s6.5 1.9 6.5 4.3-2.9 4.3-6.5 4.3" /><path d="M8.6 12.9l1.6 1.9-1.9 1.6" /></svg>
                          {t('ws.orbitHint')}
                        </span>
                      )}
                    />
                  ))}
              />
            ),
            ...(liveAny ? { canli: (
              <LivePane
                side={liveView}
                onPick={pickLive}
                running={live.running}
                shown={liveShown}
                computer={<ComputerLivePanel visible={ws.open && ws.tab === 'canli' && liveView === 'bilgisayar'} />}
                browser={<><WorkPane api={liveWork} /><BrowserPanel visible={ws.open && ws.tab === 'canli' && liveView === 'tarayici' && !liveWork.watching} conversationId={chat.activeConvId} running={chat.loading} onStop={chat.stopMessage} onNeedChat={() => chat.createNewConversation()} full={browserFull.full} onToggleFull={browserFull.toggle} chatOpen={browserFull.chatOpen} onToggleChat={browserFull.toggleChat} unityVersion={unityVersion} /></>}
              />
            ) } : {}),
            ...(openHelper ? { yardimci: (
              <HelperPane API={API} helper={openHelper} workspacePath={fs.savedWorkspacePath} parentId={chat.activeConvId} asking={helperAsking}
                fetchedAt={helpers.fetchedAt} onStop={id => { void helpers.stop(id); }}
                onShowApproval={() => {
                  void mcp.poll(openHelper.chat_id);
                  chatScroll.scrollToBottom();
                  setHasUnreadBelow(false);
                }} />
            ) } : {}),
          }}
          drawer={(
            <TerminalPanel
              id="main-terminal"
              isOpen={isTerminalOpen}
              onClose={() => setIsTerminalOpen(false)}
              onOpen={() => setIsTerminalOpen(true)}
              workspacePath={fs.workspacePath}
              problems={flattenedProblems}
              // The strip's "0 errors · 1 warning" only once C# diagnostics reported at least once.
              problemsKnown={Object.keys(projectProblems).length > 0}
              onProblemClick={handleProblemClick}
              apiUrl={API}
              sessionToken={auth.user?.sessionToken}
              unityConnected={ai.unityMcpStatus === 'connected'}
              tabRequest={drawerTabRequest}
              pulse={drawerPulse}
              onTabChange={tab => { drawerTabRef.current = tab; }}
            />
          )}
        />
      </div>

      </div>

      {/* The tour overlay (core tour or one guide topic) over the whole frame. */}
      {guide.tour && (
        <GuideTour
          tour={guide.tour} approvalMode={chat.generationMode}
          onNext={guide.next} onBack={guide.back} onSkip={guide.skip} onNameDraft={guide.setNameDraft}
        />
      )}

      {/* Earned achievement and level-up announcements. */}
      <AchievementToast event={achievementBand} achievement={achievementBand?.achievement}
        levelUp={achievementBand?.levelUp} />

      {/* Bildirim kanalının çizen ucu. Bu satır olmadan `showToast` sessiz bir
          state güncellemesinden ibaret: mesaj üretiliyor, kimse görmüyor. */}
      <ToastContainer toasts={toasts} onDismiss={dismissToast} />
    </div>
    </CliDoctorContext.Provider>
      </LangContext.Provider>
  );
}
