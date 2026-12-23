import { useState, useCallback, useEffect, useMemo, useRef, type MutableRefObject, type SetStateAction } from 'react';
import axios from 'axios';
import { AIConfig, AvailableModels, ProviderReady, UserData } from '../../components/home/types';
import { apiHataDetayMetni, apiHataMesaji } from '../../lib/apiError';
import { aktifDil, cevir, kayitliDil } from '../../lib/i18n';
import { backendWorkspacePath } from '../../lib/backendWorkspacePath';
import { isRemotePage } from '../../lib/remote/transport';
import { shortModelId } from '../../lib/modelText';
import { EDITOR_GONE_MS, unityRefusalText, type UnityAttempt } from '../../lib/unityJourney';

/**
 * Backend'in `GET /mcp/unity/status` sözleşmesi (`unity_mcp_manager.get_status`).
 *
 * `blocked` = 8080'i dinleyen biri var ama BİZ DEĞİL — kimlik testi (kimliksiz
 * `POST /mcp` → 401 + kendi izlerimiz) yabancı olduğunu söyledi. `off`tan ayrı
 * bir durum olması şart: `off` bir "aç" davetidir, `blocked` ise kullanıcıdan
 * BAŞKA bir eylem ister (çakışan sunucuyu kapatmak) ve toggle'a basmak
 * sunucumuzu başlatmıyor.
 *
 * `unknown` = son yoklama BAŞARISIZ oldu, durum artık bilinmiyor (bulgu I-2,
 * 30 Tem 2026). Üçünden de ayrı bir durum olması şart:
 *
 *   • `connected` DEĞİL — çünkü ölçüm yok. Eski davranış son başarılı ölçümü
 *     korumaktı ve ölçüldü: backend çöktükten sonra bile gösterge SÜRESİZ
 *     yeşil kalıyordu. K1/c'nin bütün varlık sebebi yabancı sunucu tespiti;
 *     tespit sonucu kullanıcıya ulaşmıyorsa yapılan azaltma etkisiz.
 *   • `off` DEĞİL — o bir "aç" daveti ve geçici bir ağ hatasında kullanıcıyı
 *     sunucusu kapanmış sanmaya iter. Eski `catch` yorumu bu yüzden durumu
 *     `off` yapmıyordu ve o kısım HAKLIYDI; eksik olan üçüncü seçenekti.
 *   • `blocked` DEĞİL — o, kimlik testinin YABANCI dediği ölçülmüş bir sonuç.
 */
/**
 * Tek kaynak: tip bu DİZİDEN türüyor, tersi değil.
 *
 * Sebebi bulgu I-1: durum listesi yalnız bir TİP olarak yazılmıştı ve tipler
 * çalışma anında yok oluyor. Aşağıdaki `unityMcpStatusOku` çalışma anında
 * doğrulama yapabilsin diye listenin bir DEĞER olarak da var olması gerekiyor;
 * ikisini elle ayrı tutmak, aynı bilginin iki kopyası demekti ve bu depoda
 * "birbiriyle uyuşması gereken iki yer" ölçülmüş bir arıza sınıfı.
 */
export const UNITY_MCP_DURUMLARI = [
  'off', 'blocked', 'starting', 'running', 'connected', 'unknown',
] as const;

export type UnityMCPStatus = typeof UNITY_MCP_DURUMLARI[number];

/**
 * A "Connect" button only connects: `toggleUnityMcp` turns MCP OFF from every status but off/blocked, so a
 * click while the link is starting or running must not reach it (the Hierarchy panel's button did, 12 Nov 2026).
 */
export const unityConnectable = (status: UnityMCPStatus): boolean => status === 'off' || status === 'blocked';

/** The Hierarchy panel's Connect: turns the link on when it can be, and does nothing otherwise. */
export const connectUnityMcp = (status: UnityMCPStatus, toggle: () => unknown): void => {
  if (unityConnectable(status)) void toggle();
};

/** `GET /mcp/unity/status` `dialog`: a native Unity dialog of the active project holding the connection. */
export interface UnityMCPDialog {
  title: string;
  buttons: string[];
}

/** The status `dialog` field; absent, null or malformed reads as no dialog. */
export function unityMcpDialogOku(ham: unknown): UnityMCPDialog | null {
  if (!ham || typeof ham !== 'object') return null;
  const { title, buttons } = ham as { title?: unknown; buttons?: unknown };
  if (typeof title !== 'string' || title.length === 0) return null;
  return {
    title,
    buttons: Array.isArray(buttons) ? buttons.filter((b): b is string => typeof b === 'string') : [],
  };
}

/**
 * Backend'den gelen ham `status` alanını birliğin İÇİNE zorlar.
 *
 * ⚠️ Bu bir tip cast'inin yerini alıyor (bulgu I-1). Eski satır
 * `res.data.status as UnityMCPStatus` idi ve `as` çalışma anında HİÇBİR ŞEY
 * yapmıyor: birlik dışı bir değer (backend'in eklediği yeni bir durum, bozuk
 * bir yanıt, araya giren bir vekil) doğrudan state'e giriyordu. İki tüketici de
 * durumu `Record<UnityMCPStatus, …>` sözlüğünde arıyor (`TONE[status]`,
 * `UNITY_STATUS_CONFIG[status]`) → `undefined` → `.btn`/`.border` okuması →
 * render sırasında TypeError → ErrorBoundary yoksa tüm ağaç unmount, BEYAZ EKRAN.
 *
 * `Record<...>` koruması yeterli sanılmıştı ve bu ölçülerek yanlışlandı:
 * `Record` yalnız tip DOĞRUYSA koruyor, cast'in altından geçen değer için
 * hiçbir şey yapmıyor (aynı tespit `UnityMcpToggle.tsx` başlığında da yazılı).
 *
 * Bilinmeyen değer `unknown`'a düşüyor, `off`a DEĞİL: `off` bir "aç" davetidir
 * ve tanımadığımız bir yanıtı davete çevirmek, ölçmediğimiz bir şeyi iddia
 * etmek olurdu — I-2'nin dersi.
 */
export function unityMcpStatusOku(ham: unknown): UnityMCPStatus {
  if (typeof ham === 'string' && (UNITY_MCP_DURUMLARI as readonly string[]).includes(ham)) {
    return ham as UnityMCPStatus;
  }
  // Sessiz düşmek, backend'in sözleşmeyi bozduğunu gizlerdi. Kullanıcıya toast
  // atmıyoruz (yoklama 8 saniyede bir koşuyor, ekranı doldururdu); geliştirici
  // konsolu bu bilginin doğru yeri.
  console.warn('[unityMCP] tanınmayan durum değeri, `unknown` sayıldı:', ham);
  return 'unknown';
}

/**
 * Model kataloğu state'i + SON ÇEKİMİN BAŞARISI.
 *
 * Bayrak neden burada, `types.ts`'teki `AvailableModels`'ta değil: `AvailableModels`
 * backend'in `/available-models` GÖVDESİNİN şekli — sunucu böyle bir alan
 * göndermiyor. Bu, isteğin kendisi hakkında bir istemci ölçümü; sunucu
 * sözleşmesine karıştırmak, olmayan bir alanı varmış gibi gösterirdi.
 *
 * Ayrı bir prop yerine state'in İÇİNDE olmasının sebebi ölçülmüş: `availableModels`
 * zaten dropdown'a ve ayarlara akıyor. Yeni bir prop, her tüketicide ayrı ayrı
 * bağlanmayı gerektirirdi ve bu depoda kayıtlı arıza sınıfı tam olarak bu —
 * bir yolda bağlanan, öbür yolda unutulan sinyal.
 */
export type AvailableModelsState = AvailableModels & {
  /** Son `/available-models` çağrısı başarısız oldu; listeler BOŞ değil, BİLİNMİYOR. */
  catalog_error?: boolean;
};

/** Starts this project's editor; null where the page cannot (a remote browser). */
export type UnityLauncher = () => Promise<{ opened: true } | { opened: false; message: string; installVersion?: string }>;

interface UnityPress {
  id: string;
  workspace: string;
  backendPath: string | null;
  generation?: number;
}

/** How long the card says "connected" before it leaves. */
export const UNITY_DONE_MS = 2600;

export const useAIConfig = (API: string, user: UserData | null, showToast: (msg: string, type: any) => void, workspacePath?: string,
  unityLauncherRef?: MutableRefObject<UnityLauncher | null>, savedWorkspacePath?: string | null) => {
  const [aiConfig, setAiConfigState] = useState<AIConfig>({
    provider_type: 'subscription', api_key: '', model_name: 'claude-sonnet-4-6', thinking_level: 'medium'
  });
  const aiConfigRef = useRef(aiConfig);
  aiConfigRef.current = aiConfig;
  // Per-chat model: `aiConfig` shows the model of the chat on screen (`chatIdRef`;
  // null = no chat, i.e. the default for a new one). Every load and every local
  // edit takes a number, and a load answers only if it is still the newest, so
  // a slow read for the chat just left, or one that lands after a pick, cannot
  // put another model on screen.
  const chatIdRef = useRef<number | null>(null);
  const modelSeqRef = useRef(0);
  const setAiConfig = useCallback((cfg: SetStateAction<AIConfig>) => {
    modelSeqRef.current += 1;
    setAiConfigState(cfg);
  }, []);
  const [availableModels, setAvailableModels] = useState<AvailableModelsState>({ local: [], cloud: [], subscription: [] });
  const [providersWithKeys, setProvidersWithKeys] = useState<string[]>([]);
  const [providersWithKeysLoaded, setProvidersWithKeysLoaded] = useState(false);
  // Sohbet kapısı. Tek doğruluk kaynağı backend'de (`/provider-ready`): model →
  // CLI ailesi eşlemesi orada yaşıyor ve burada ikinci bir kopyasını tutmak
  // ikisini zamanla ayrıştırırdı.
  const [providerReady, setProviderReady] = useState<ProviderReady | null>(null);
  const [modelOrToggles, setModelOrToggles] = useState<Record<string, boolean>>({});
  const [showSettings, setShowSettings] = useState(false);
  const [isModelDropdownOpen, setIsModelDropdownOpen] = useState(false);

  // Unity MCP toggle
  const [unityMcpStatus, setUnityMcpStatus] = useState<UnityMCPStatus>('off');
  const [unityMcpProjects, setUnityMcpProjects] = useState<string[]>([]);
  const [connectedWorkspace, setConnectedWorkspace] = useState<string | null>(null);
  const workspaceConnected = !!workspacePath && connectedWorkspace === workspacePath;
  const workspaceStatusRef = useRef<{ workspace?: string; active: boolean; generation?: number; automatic?: boolean } | null>(null);
  const [autoResumingWorkspace, setAutoResumingWorkspace] = useState<string | null>(null);
  const manualActionRef = useRef(0);
  const [unityMcpSlow, setUnityMcpSlow] = useState(false);
  const connectingSinceRef = useRef<number | null>(null);
  const [unityMcpToggling, setUnityMcpToggling] = useState(false);
  const [unityMcpError, setUnityMcpError] = useState<string | null>(null);
  // `blocked` sebebi. `unityMcpError` GEÇİCİ (bir toggle denemesinin sonucu, 6 sn
  // sonra siliniyor); bu KALICI, çünkü durumun kendisiyle yaşıyor: port
  // başkasındayken sebep ekranda durmalı, yoksa kullanıcı 6 saniye sonra elinde
  // yalnız gri bir düğmeyle kalıyor.
  const [unityMcpReason, setUnityMcpReason] = useState<string | null>(null);
  const [unityMcpReasonCode, setUnityMcpReasonCode] = useState<string | null>(null);
  const [unityMcpReasonLines, setUnityMcpReasonLines] = useState<string[]>([]);
  const [unityMcpDialog, setUnityMcpDialog] = useState<UnityMCPDialog | null>(null);
  // null = unknown (no workspace, backend gave no answer, or the poll failed).
  const [unityEditorOpen, setUnityEditorOpen] = useState<boolean | null>(null);
  // When this project's editor started, while it runs but has not opened the project yet (the status poll's
  // editor_loading); NaN = started, time unknown; null = not opening.
  const [unityEditorLoadingSince, setUnityEditorLoadingSince] = useState<number | null>(null);
  const editorLoadingRef = useRef<number | null>(null);
  const setEditorLoading = useCallback((since: number | null) => {
    editorLoadingRef.current = since;
    setUnityEditorLoadingSince(since);
  }, []);
  // The poll's interval keeps the first render's callback, so the workspace is read through a ref.
  const workspacePathRef = useRef(workspacePath);
  workspacePathRef.current = workspacePath;
  // The previous project's answer must not stay on screen for the new one until the next poll.
  useEffect(() => { setUnityEditorOpen(null); setEditorLoading(null); }, [workspacePath, setEditorLoading]);
  const unityFactsRef = useRef<{ project: boolean | null; package: boolean | null; opened: boolean | null }>({ project: null, package: null, opened: null });
  const pressRef = useRef<UnityPress | null>(null);
  const pendingToggle = useRef<{ workspace?: string } | null>(null);
  // The press being carried out (lib/unityJourney.ts turns it into the card); null when there is none.
  const [unityAttempt, setUnityAttemptState] = useState<UnityAttempt | null>(null);
  const attemptRef = useRef<UnityAttempt | null>(null);
  const setUnityAttempt = useCallback((next: UnityAttempt | null) => { attemptRef.current = next; setUnityAttemptState(next); }, []);
  const patchAttempt = useCallback((id: number, change: Partial<UnityAttempt>) => {
    if (attemptRef.current?.id === id) setUnityAttempt({ ...attemptRef.current, ...change });
  }, [setUnityAttempt]);
  const stopPress = useCallback(async (press: UnityPress, preserveMemory = false) => {
    if (!API || !press.backendPath) return;
    await axios.post(`${API}/mcp/unity/toggle`, {
      enabled: false, workspace_path: press.backendPath, press_id: press.id, generation: press.generation,
      ...(preserveMemory && { preserve_memory: true }),
    }).catch(() => {});
  }, [API]);
  useEffect(() => {
    setUnityAttempt(null);
    unityFactsRef.current = { project: null, package: null, opened: null };
    if (pressRef.current && pressRef.current.workspace !== workspacePath) {
      void stopPress(pressRef.current, true);
      pressRef.current = null;
      pendingToggle.current = null;
      setUnityMcpToggling(false);
    }
  }, [workspacePath, setUnityAttempt, stopPress]);
  useEffect(() => {
    if (!workspaceConnected || !unityAttempt?.sent) return;
    const id = setTimeout(() => {
      pressRef.current = null;
      setUnityAttempt(null);
    }, UNITY_DONE_MS);
    return () => clearTimeout(id);
  }, [workspaceConnected, unityAttempt?.id, unityAttempt?.sent, setUnityAttempt]);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // Yoklama kuşağı sayacı + montaj bayrağı; ikisi de `fetchUnityMcpStatus`'ta
  // kullanılıyor, gerekçe orada.
  const fetchNesilRef = useRef(0);
  const mountedRef = useRef(true);
  const startingUntilRef = useRef<number>(0); // Toggle ON'dan itibaren 30s boyunca 'off' yanıtını yoksay
  const errorClearRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const attemptIdRef = useRef(0);
  const settingsOpenRef = useRef(showSettings);
  settingsOpenRef.current = showSettings;

  const stopPolling = useCallback(() => {
    if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null; }
  }, []);

  const updateConnectionWait = useCallback((status: UnityMCPStatus) => {
    if (status === 'starting' || status === 'running') {
      connectingSinceRef.current ??= Date.now();
      setUnityMcpSlow(Date.now() - connectingSinceRef.current >= 30000);
    } else {
      connectingSinceRef.current = null;
      setUnityMcpSlow(false);
    }
  }, []);

  const fetchUnityMcpStatus = useCallback(async () => {
    if (!API) return;
    // Yoklama kuşağı. İki ölçülmüş arızayı birden kapatıyor (doğrulama turu,
    // 30 Tem 2026):
    //
    //   1. ESKİ SONUÇ YENİYİ EZİYOR — iki yoklama uçuştayken önce başlayan
    //      sonra dönebiliyor ve bayat durumu geri yazıyor.
    //   2. TEMİZLİKTEN SONRA INTERVAL DİRİLİYOR — `useEffect` cleanup'ı
    //      `stopPolling()` çağırıyor ama uçuştaki istek iptal edilmiyor; o
    //      çözüldüğünde `catch`/`then` dalları YENİ bir `setInterval` kuruyor
    //      ve yoklama unmount'tan sonra sonsuza kadar sürüyordu.
    //
    // İkinci arızayı Faz 4 açtı: `catch` dalı eskiden yalnız interval
    // kuruyordu, şimdi `setState` de yapıyor — yani yaşayan bir sızıntıydı ve
    // düzeltme onu görünür hale getirdi.
    const nesil = ++fetchNesilRef.current;
    const guncelMi = () => nesil === fetchNesilRef.current && mountedRef.current;
    try {
      const hostWorkspace = workspacePathRef.current;
      const statusWorkspace = hostWorkspace ? await backendWorkspacePath(hostWorkspace) : null;
      const res = await axios.get(`${API}/mcp/unity/status`, statusWorkspace ? { params: { workspace: statusWorkspace } } : undefined);
      if (!guncelMi() || workspacePathRef.current !== hostWorkspace) return;
      const automatic = !!hostWorkspace && res.data?.workspace_active === true && res.data?.auto_resuming === true;
      const reported = unityMcpStatusOku(res.data?.status);
      // The automatic connection remains enabled while its server is starting or recovering.
      const status = automatic && reported === 'off' ? 'starting' : reported;
      // An answer sent for a project the user has since left says nothing about the current one.
      if (workspacePathRef.current === hostWorkspace) {
        const known = status !== 'unknown';
        setUnityEditorOpen(known && statusWorkspace && res.data?.editor_state_known !== false
          && typeof res.data?.editor_open === 'boolean' ? res.data.editor_open : null);
        setConnectedWorkspace(hostWorkspace && statusWorkspace && res.data?.status === 'connected' && res.data?.workspace_connected === true
          ? hostWorkspace : null);
        workspaceStatusRef.current = typeof res.data?.workspace_active === 'boolean'
          ? { workspace: hostWorkspace, active: res.data.workspace_active, automatic,
            generation: typeof res.data?.generation === 'number' ? res.data.generation : undefined }
          : null;
        setAutoResumingWorkspace(automatic ? hostWorkspace ?? null : null);
        const loadingS = res.data?.editor_loading_s;
        setEditorLoading(known && statusWorkspace && res.data?.editor_loading === true
          ? (typeof loadingS === 'number' && Number.isFinite(loadingS) ? Date.now() - loadingS * 1000 : NaN) : null);
        const flag = (value: unknown) => (statusWorkspace && typeof value === 'boolean' ? value : null);
        unityFactsRef.current = {
          project: flag(res.data?.unity_project), package: flag(res.data?.package_present), opened: flag(res.data?.opened_before),
        };
        const attempt = attemptRef.current;
        if (attempt?.sent && (res.data?.editor_open === true || res.data?.editor_loading === true)) {
          patchAttempt(attempt.id, { seenAt: Date.now(),
            openSince: res.data.editor_open === true ? attempt.openSince ?? Date.now() : null,
            problem: attempt.problem?.kind === 'launch' ? null : attempt.problem });
        }
      }
      const reason = typeof res.data?.reason === 'string' ? res.data.reason : null;

      // Toggle ON sonrası 30s içinde 'off' gelirse yoksay — sunucu henüz başlıyor olabilir.
      // `blocked` bu yutmanın DIŞINDA bırakıldı: o bir gecikme değil, kullanıcının
      // müdahalesini bekleyen bir çakışma; 30 sn susmak yalnız teşhisi geciktirir.
      if (status === 'off' && Date.now() < startingUntilRef.current) return;

      const running = attemptRef.current;
      if (status === 'off' && running?.sent) {
        patchAttempt(running.id, { sent: false, problem: { kind: 'stopped' } });
      } else if ((status === 'starting' || status === 'running' || status === 'connected') && running?.problem?.kind === 'stopped') {
        pressRef.current = null;
        setUnityAttempt(null);
      }
      setUnityMcpStatus(status);
      updateConnectionWait(status);
      const instances: unknown = res.data?.instances;
      setUnityMcpProjects(status === 'connected' && Array.isArray(instances)
        ? instances.flatMap(instance => instance && typeof instance === 'object' && typeof instance.project === 'string' ? [instance.project] : [])
        : []);
      setUnityMcpReason(status === 'blocked' ? reason : null);
      // `blocked` carries one too: the supervisor's give-up (supervisor_gave_up) gets its own title.
      setUnityMcpReasonCode((status === 'running' || status === 'blocked') && typeof res.data?.reason_code === 'string'
        ? res.data.reason_code : null);
      setUnityMcpReasonLines(status === 'running' && Array.isArray(res.data?.reason_lines)
        ? res.data.reason_lines.filter((line: unknown): line is string => typeof line === 'string') : []);
      setUnityMcpDialog(status === 'connected' ? null : unityMcpDialogOku(res.data?.dialog));
      if (status === 'connected') {
        stopPolling();
        pollRef.current = setInterval(fetchUnityMcpStatus, 15000);
      } else if (status === 'off' || status === 'blocked') {
        // Kapalı ama yine de 8s'de bir kontrol et — Unity kendi başlatmış olabilir.
        // `blocked` aynı ritimde: kullanıcı çakışan sunucuyu kapatınca durum
        // kendi kendine toparlanmalı, bir düğmeye basmaya gerek kalmadan.
        // ⚠️ Bu satırın `blocked` kısmı TEST EDİLMEDİ (ölçüldü 2026-07-30:
        // mutasyon kaçtı). Tek davranışsal farkı `connected` → `blocked`
        // geçişinde yoklamanın 15 sn yerine 8 sn olması, yani ~7 sn daha hızlı
        // toparlanma; sürmesi fake timer + interval sayacı ister ve kullanıcı
        // farkı görmez. Bilinçli boşluk, bulunmamış boşluk değil.
        stopPolling();
        pollRef.current = setInterval(fetchUnityMcpStatus, 8000);
      } else if (status === 'starting' || status === 'running') {
        stopPolling();
        pollRef.current = setInterval(fetchUnityMcpStatus, 3000);
      }
    } catch {
      if (!guncelMi()) return;
      // Durum artık BİLİNMİYOR. Eskiden burada yalnız yoklama aralığı
      // değişiyordu ve son başarılı ölçüm olduğu gibi kalıyordu — ölçüldü
      // (bulgu I-2): backend çöktükten sonra bile gösterge süresiz `connected`
      // gösteriyordu. Yalan söyleyen bir gösterge, göstergesizlikten kötü.
      //
      // `off` yapılmıyor: o bir "aç" daveti ve geçici bir ağ hatasında
      // kullanıcıyı sunucusu kapanmış sanmaya iter. Eski yorumun bu kısmı
      // haklıydı; eksik olan "bilinmiyor" seçeneğiydi.
      setConnectedWorkspace(null);
      workspaceStatusRef.current = null;
      setAutoResumingWorkspace(null);
      setUnityMcpStatus('unknown');
      setUnityMcpProjects([]);
      updateConnectionWait('unknown');
      setUnityMcpReason(null);
      setUnityMcpReasonCode(null);
      setUnityMcpReasonLines([]);
      setUnityMcpDialog(null);
      setUnityEditorOpen(null);
      setEditorLoading(null);
      stopPolling();
      pollRef.current = setInterval(fetchUnityMcpStatus, 5000);
    }
  }, [API, stopPolling, updateConnectionWait, setEditorLoading, patchAttempt, setUnityAttempt]);

  /** Opens the project in Unity for the press that is running; the outcome lands on its card. */
  const launchForAttempt = useCallback(async (id: number, manual = false) => {
    const launch = unityLauncherRef?.current;
    const attempt = attemptRef.current;
    if (!launch || attempt?.id !== id || !attempt.sent ||
        pressRef.current?.workspace !== workspacePathRef.current) return;
    if (attempt.launchedAt !== null && (!manual || Date.now() - attempt.seenAt < EDITOR_GONE_MS)) return;
    patchAttempt(id, { launchedAt: Date.now(), seenAt: Date.now(), problem: null });
    let answer: Awaited<ReturnType<UnityLauncher>>;
    try { answer = await launch(); } catch (e) { answer = { opened: false, message: e instanceof Error ? e.message : '' }; }
    if (!('message' in answer)) return;
    patchAttempt(id, { launchedAt: null, problem: { kind: 'launch', message: answer.message, installVersion: answer.installVersion } });
    // Settings covers the switch and its card.
    if (settingsOpenRef.current && answer.message) showToast(answer.message, 'error');
  }, [patchAttempt, showToast, unityLauncherRef]);

  const toggleUnityMcp = useCallback(async (arg?: unknown): Promise<boolean> => {
    if (!API || pendingToggle.current) return false;
    const options = arg as { beside?: boolean; retry?: boolean } | undefined;
    const existingAttempt = attemptRef.current;
    if (options?.beside && existingAttempt?.problem?.kind === 'otherProject') {
      await launchForAttempt(existingAttempt.id);
      return true;
    }
    const rescan = options?.retry === true && existingAttempt?.sent && unityEditorOpen === null;
    const measured = workspaceStatusRef.current;
    const unassigned = !!workspacePath && !!measured && (measured.workspace !== workspacePath || !measured.active);
    const stoppingAutoResume = measured?.automatic === true && !unassigned && !unityConnectable(unityMcpStatus);
    if (unityMcpStatus === 'starting' && !unassigned && !options?.retry && !stoppingAutoResume) return false;
    const turningOn = !stoppingAutoResume && (options?.retry === true || unityConnectable(unityMcpStatus) || unassigned);
    manualActionRef.current++;
    const facts = unityFactsRef.current;
    const canLaunch = !!unityLauncherRef?.current;
    const refusedStatus = existingAttempt?.problem?.kind === 'refused' ? existingAttempt.statusBefore : undefined;
    const attempt: UnityAttempt | null = turningOn && workspacePath ? {
      id: ++attemptIdRef.current, firstTime: facts.package === false, firstOpen: facts.opened === false,
      sent: false, wasOpen: unityEditorOpen === true, launchedAt: null, seenAt: Date.now(),
      openSince: null, focusedAt: null, canLaunch, problem: null,
      statusBefore: refusedStatus ?? (unassigned && !unityConnectable(unityMcpStatus) ? 'off' : unityMcpStatus),
    } : null;
    pressRef.current = null;
    setUnityAttempt(attempt);
    if (attempt && facts.project === false) {
      patchAttempt(attempt.id, { problem: { kind: 'notProject' } });
      if (settingsOpenRef.current) showToast(cevir('uj.notProjectBody'), 'warning');
      return false;
    }

    const request = { workspace: workspacePath };
    pendingToggle.current = request;
    setUnityMcpToggling(true);
    const nesil = ++fetchNesilRef.current;
    let press: UnityPress | null = null;
    const current = () => mountedRef.current && workspacePathRef.current === workspacePath
      && (attempt ? attemptRef.current?.id === attempt.id
        : stoppingAutoResume ? pendingToggle.current === request : nesil === fetchNesilRef.current);
    try {
      const mcpWorkspace = workspacePath ? await backendWorkspacePath(workspacePath) : null;
      if (!current()) return false;
      if (turningOn && workspacePath && mcpWorkspace === null) {
        showToast(cevir('workspace.outsideDockerMount'), 'warning');
      }
      if (attempt && workspacePath && mcpWorkspace) {
        const random = crypto.getRandomValues(new Uint32Array(4));
        press = { id: Array.from(random, n => n.toString(16).padStart(8, '0')).join(''),
          workspace: workspacePath, backendPath: mcpWorkspace };
        pressRef.current = press;
      }
      const { data } = await axios.post(`${API}/mcp/unity/toggle`, {
        enabled: turningOn, workspace_path: mcpWorkspace, language: kayitliDil() ?? aktifDil(),
        ...(press && { wait_for_editor: true, press_id: press.id }),
        ...(!turningOn && measured?.generation !== undefined && { generation: measured.generation }),
      });
      if (press && typeof data?.generation === 'number') press.generation = data.generation;
      if (!current()) {
        if (press && press.generation !== undefined && data?.server_started === true) void stopPress(press, true);
        return false;
      }
      if (data?.status === 'ignored' || data?.status === 'cancelled') {
        if (attempt) setUnityAttempt(null);
        await fetchUnityMcpStatus();
        return false;
      }
      if (turningOn) {
        fetchNesilRef.current++;
        const editor = data?.editor;
        if (attempt) {
          const other = Array.isArray(data?.other_projects)
            ? data.other_projects.find((name: unknown) => typeof name === 'string' && name) : undefined;
          const needsConsent = canLaunch && editor === 'closed' && !!other;
          const now = Date.now();
          setUnityEditorOpen(editor === 'open' ? true : editor === 'closed' || editor === 'opening' ? false : null);
          setEditorLoading(editor === 'opening' ? NaN : null);
          patchAttempt(attempt.id, { sent: true, seenAt: now, wasOpen: editor === 'open',
            openSince: editor === 'open' ? now : null, packageAdded: data?.package_added === true,
            problem: needsConsent ? { kind: 'otherProject', other } : null });
          if (editor === 'closed' && !needsConsent && !rescan) void launchForAttempt(attempt.id);
        }
        setUnityMcpReasonCode(null);
        setUnityMcpReasonLines([]);
        setUnityMcpStatus(data?.status === 'already_running' ? 'running' : 'starting');
        setUnityMcpProjects([]);
        setConnectedWorkspace(null);
        connectingSinceRef.current = Date.now();
        setUnityMcpSlow(false);
        startingUntilRef.current = Date.now() + 30000;
        stopPolling();
        pollRef.current = setInterval(fetchUnityMcpStatus, 3000);
        if (attempt) setTimeout(() => { if (attemptRef.current?.id === attempt.id) void fetchUnityMcpStatus(); }, 800);
      } else {
        fetchNesilRef.current++;
        stopPolling();
        startingUntilRef.current = 0;
        if (stoppingAutoResume) {
          workspaceStatusRef.current = null;
          setAutoResumingWorkspace(null);
        }
        setUnityMcpStatus('off');
        setUnityMcpProjects([]);
        setConnectedWorkspace(null);
        updateConnectionWait('off');
        pollRef.current = setInterval(fetchUnityMcpStatus, 8000);
      }
      return true;
    } catch (err: any) {
      if (!current()) return false;
      const reasonCode = err?.response?.data?.detail?.reason_code;
      const legacyRefusal = !unityLauncherRef && err?.response?.status === 409 && apiHataDetayMetni(err) !== undefined;
      startingUntilRef.current = 0;
      if (legacyRefusal && workspacePath) {
        await fetchUnityMcpStatus();
        if (!current()) return false;
        if (editorLoadingRef.current !== null) {
          const name = workspacePath.split(/[\\/]/).filter(Boolean).at(-1) ?? workspacePath;
          const msg = cevir('unity.loadingRefused', { name });
          showToast(msg, 'info');
          setUnityAttempt(null);
          setUnityMcpError(msg);
          if (errorClearRef.current) clearTimeout(errorClearRef.current);
          errorClearRef.current = setTimeout(() => setUnityMcpError(null), 6000);
          return false;
        }
      }
      const msg = attempt && !legacyRefusal ? cevir(unityRefusalText(reasonCode)) : apiHataMesaji(err, cevir('unity.toggleFailed'));
      if (attempt) patchAttempt(attempt.id, { problem: reasonCode === 'not_project'
        ? { kind: 'notProject' } : { kind: 'refused', reasonCode } });
      if (!attempt || settingsOpenRef.current || !unityLauncherRef) showToast(msg, 'error');
      setUnityMcpError(msg);
      if (errorClearRef.current) clearTimeout(errorClearRef.current);
      errorClearRef.current = setTimeout(() => setUnityMcpError(null), 6000);
      if (!legacyRefusal) await fetchUnityMcpStatus();
      return false;
    } finally {
      if (pendingToggle.current === request) {
        pendingToggle.current = null;
        setUnityMcpToggling(false);
      }
    }
  }, [API, unityMcpStatus, unityEditorOpen, fetchUnityMcpStatus, stopPolling, updateConnectionWait, showToast, workspacePath,
    launchForAttempt, patchAttempt, setUnityAttempt, unityLauncherRef, stopPress, setEditorLoading]);

  const cancelUnityAttempt = useCallback(async () => {
    if (!attemptRef.current) return;
    const press = pressRef.current;
    pressRef.current = null;
    pendingToggle.current = null;
    setUnityMcpToggling(false);
    setUnityAttempt(null);
    startingUntilRef.current = 0;
    if (press) await stopPress(press);
    if (mountedRef.current && (!press || workspacePathRef.current === press.workspace)) await fetchUnityMcpStatus();
  }, [fetchUnityMcpStatus, setUnityAttempt, stopPress]);

  const openUnityForAttempt = useCallback(() => {
    const attempt = attemptRef.current;
    if (attempt?.sent) void launchForAttempt(attempt.id, true);
  }, [launchForAttempt]);
  const focusUnity = useCallback(async () => {
    if (!API || !workspacePath) return;
    const id = attemptRef.current?.id;
    const workspace = await backendWorkspacePath(workspacePath);
    if (!workspace || workspacePathRef.current !== workspacePath) return;
    const answer = await axios.post(`${API}/mcp/unity/focus`, { workspace_path: workspace }).catch(() => null);
    if (id !== undefined && workspacePathRef.current === workspacePath && answer?.data?.focused === true) {
      patchAttempt(id, { focusedAt: Date.now() });
    }
  }, [API, patchAttempt, workspacePath]);

  // A newly opened project is asked about at once; the interval alone left its editor unknown for up to 8 s.
  const askedForRef = useRef(workspacePath);
  useEffect(() => {
    if (askedForRef.current === workspacePath) return;
    askedForRef.current = workspacePath;
    if (workspacePath) void fetchUnityMcpStatus();
  }, [workspacePath, fetchUnityMcpStatus]);

  // Başlangıçta sorgula ve sürekli kontrol et
  useEffect(() => {
    if (!API) return;
    mountedRef.current = true;
    fetchUnityMcpStatus();
    // 8s'de bir otomatik kontrol — Unity kendi başlatmış olabilir
    pollRef.current = setInterval(fetchUnityMcpStatus, 8000);
    return () => {
      // Kuşağı ilerletmek uçuştaki isteğin dönüşünü ETKİSİZ kılıyor: `stopPolling`
      // tek başına yetmiyordu, çünkü çözülen istek yeni bir interval kuruyordu.
      mountedRef.current = false;
      fetchNesilRef.current++;
      stopPolling();
    };
  }, [API]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!API || !user?.sessionToken || !workspacePath || !savedWorkspacePath
      || typeof window === 'undefined' || !(window as any).ipc || isRemotePage()
      || pendingToggle.current?.workspace === workspacePath) return;
    let current = true;
    const manualAction = manualActionRef.current;
    void (async () => {
      try {
        const { data } = await axios.post(`${API}/mcp/unity/auto-resume`, {
          workspace_path: savedWorkspacePath, language: kayitliDil() ?? aktifDil(),
        }, { headers: { 'X-Session-Token': user.sessionToken } });
        if (!current || workspacePathRef.current !== workspacePath || manualActionRef.current !== manualAction
          || data?.status !== 'started' || typeof data.generation !== 'number') return;

        startingUntilRef.current = 0;
        workspaceStatusRef.current = { workspace: workspacePath, active: true, generation: data.generation, automatic: true };
        setAutoResumingWorkspace(workspacePath);
        setUnityAttempt(null);
        setUnityMcpStatus('starting');
        setUnityMcpProjects([]);
        setConnectedWorkspace(null);
        updateConnectionWait('starting');
        void fetchUnityMcpStatus();
      } catch {
        // The regular status poll still describes the switch if quiet start was refused.
      }
    })();
    return () => { current = false; };
  }, [API, user?.sessionToken, workspacePath, savedWorkspacePath, fetchUnityMcpStatus, setUnityAttempt, updateConnectionWait]);

  // Puts on screen the model of chat `convId`, or with no chat the default for
  // a new one. Read fresh on every activation: another window or the phone may
  // have changed the chat's model since this window last showed it. Only a pick
  // writes; showing a chat never changes any chat's model.
  const showChatModel = useCallback(async (userId: number, convId: number | null) => {
    if (!API) return;
    chatIdRef.current = convId;
    const seq = ++modelSeqRef.current;
    try {
      const res = convId == null
        ? await axios.get(`${API}/get-ai-config/${userId}`)
        : await axios.get(`${API}/conversations/${convId}/model`);
      if (seq !== modelSeqRef.current || !res.data) return;
      setAiConfigState({ ...res.data, api_key: '' });
    } catch (err) { console.error("Config hatası:", err); }
  }, [API]);

  const fetchAIConfig = useCallback(
    (userId: number) => showChatModel(userId, chatIdRef.current), [showChatModel]);

  const readySeqRef = useRef(0);
  const fetchProviderReady = useCallback(async (userId: number, refresh = false) => {
    if (!API) return;
    const seq = ++readySeqRef.current;
    // The gate judges the pair on screen (the chat's model), not the default.
    const { provider_type, model_name } = aiConfigRef.current;
    try {
      const res = await axios.get(`${API}/provider-ready/${userId}`, {
        params: { provider_type, model_name: model_name ?? '', ...(refresh ? { refresh: true } : {}) },
      });
      if (seq !== readySeqRef.current) return;
      setProviderReady(res.data ?? null);
    } catch {
      if (seq !== readySeqRef.current) return;
      // ⚠️ Ölçüm BAŞARISIZ olduğunda kapı AÇIK bırakılıyor (fail-open), ve bu
      // bilinçli: backend'e ulaşamamak "sağlayıcı yok" demek değil. Burada
      // fail-closed davranmak, çalışan bir kurulumu olan kullanıcıyı geçici bir
      // ağ/başlatma hatası yüzünden kilitlerdi — yani kapı, çözmek için var
      // olduğu problemi kendisi üretirdi. Backend gerçekten çökmüşse zaten ayrı
      // bir kurtarma ekranı devrede (`home.tsx`, backendDown dalı).
      setProviderReady(null);
    }
  }, [API]);

  // ⚠️ `user?.sessionToken` bağımlılıkta OLMAK ZORUNDA. Eskiden yalnız `[API]`
  // vardı ve fonksiyon ilk render'ın `user`'ına kilitleniyordu; o anda token
  // henüz `useAuth`'un başlangıç değeri olan `'local'` (IPC `app-token-get`
  // sonradan çözülüyor). Sonuç ÖLÇÜLDÜ: istek daima `X-Session-Token: local`
  // ile gidiyor, `_check_token` 401 veriyor, `catch` sessizce yutuyor ve
  // `availableModels` sonsuza kadar boş kalıyor.
  //
  // Kullanıcıya yansıması: BÜTÜN bulut/API modelleri listeden kayboluyor
  // (bölüm `cloudGroups.length > 0` ile gizleniyor) ve `dynamic` alanı olmayan
  // CLI grupları — Claude Code, Antigravity, Kimi — boş açılıyor. Kendi
  // `/cli-models/{cli}` ucundan besleneni (codex/copilot/cursor/opencode)
  // etkilenmiyordu; arızayı bu kadar kafa karıştırıcı yapan da o asimetriydi.
  //
  // Açık başlık `axios.defaults.headers.common`daki DOĞRU değeri de eziyor,
  // yani genel varsayılan burada kurtarıcı olamıyor.
  // `force`: sağlayıcı listelerinin 10 dakikalık önbelleğini atla. Kullanıcı
  // "yenile" derken tam olarak bayat cevabı istemiyor.
  const fetchAvailableModels = useCallback(async (force = false) => {
    if (!API) return;
    try {
      const res = await axios.get(`${API}/available-models`, {
        params: force ? { refresh: true } : undefined,
        headers: { 'X-Session-Token': user?.sessionToken ?? '' },
      });
      if (res.data) setAvailableModels({ ...res.data, catalog_error: false });
    } catch (err) {
      console.error("Modeller alınamadı:", err);
      // Konsol KULLANICI ARAYÜZÜ DEĞİL. Eski hâlde tek iz buydu ve sonuç
      // ölçüldü: `/available-models` düşünce dropdown bulut bölümünü sessizce
      // gizliyordu (`cloudGroups.length > 0`), yani geçici bir katalog arızası
      // "bütün modeller kayboldu" gibi görünüyordu.
      //
      // Eldeki liste SİLİNMİYOR: bayat bir liste, hiç liste olmamasından iyi —
      // yeter ki bayat olduğu yazsın. Bayrak dropdown'daki uyarı+yeniden dene
      // satırını sürüyor; toast ise açılış anındaki arıza için tek kanal,
      // çünkü o sırada dropdown kapalı ve uyarı satırı görünmüyor.
      setAvailableModels(prev => ({ ...prev, catalog_error: true }));
      showToast(cevir('models.catalogFailed'), 'error');
    }
  }, [API, user?.sessionToken, showToast]);

  // The key list belongs to one user: a new id un-loads it BEFORE its fetch runs, so the keyless
  // gate never reads the previous user's list as loaded (guide audit, 2 Oct 2026).
  const keysUserRef = useRef<number | undefined>(user?.id);
  keysUserRef.current = user?.id;
  useEffect(() => { setProvidersWithKeysLoaded(false); }, [user?.id]);

  const fetchProvidersWithKeys = useCallback(async (userId: number) => {
    if (!API) return;
    try {
      const res = await axios.get(`${API}/api-keys/${userId}`);
      // A slow answer for the user just left must not mark the new user's list loaded.
      if (keysUserRef.current != null && keysUserRef.current !== userId) return;
      if (res.data?.providers_with_keys) setProvidersWithKeys(res.data.providers_with_keys);
      setProvidersWithKeysLoaded(true);
    } catch (err) { console.error("API keys hatası:", err); }
  }, [API]);

  const saveAIConfig = useCallback(async () => {
    if (!user || !API) return;
    try {
      // Saved from Settings is a pick like the dropdown's: the chat on screen
      // takes it as well as the default for new chats.
      const configToSave = {
        ...aiConfig, user_id: user.id,
        ...(chatIdRef.current != null ? { conversation_id: chatIdRef.current } : {}),
      };
      const isCloud = !['ollama', 'kb'].includes(configToSave.provider_type);

      if (!isCloud) configToSave.api_key = '';

      if (configToSave.api_key && isCloud) {
        await axios.post(`${API}/api-keys/save`, {
          user_id: user.id,
          provider_type: configToSave.provider_type,
          api_key: configToSave.api_key
        });
      }

      if (isCloud && !configToSave.api_key && !providersWithKeys.includes(configToSave.provider_type)) {
        showToast(cevir('settings.apiKeyMissingFor', { saglayici: configToSave.provider_type }), 'warning');
        return;
      }

      await axios.post(`${API}/save-ai-config`, configToSave);
      setAiConfig({ ...aiConfig, api_key: '' });
      await fetchProvidersWithKeys(user.id);
      showToast(cevir('settings.saved'), 'success');
      setShowSettings(false);
    } catch (err) { showToast(cevir('settings.saveFailed'), 'error'); }
  }, [API, aiConfig, fetchProvidersWithKeys, providersWithKeys, showToast, user]);

  const deleteApiKey = useCallback(async (provider: string): Promise<boolean> => {
    if (!user || !API) return false;
    try {
      await axios.delete(`${API}/api-keys/${user.id}/${provider}`);
      await fetchProvidersWithKeys(user.id);
      setAiConfig(prev => ({ ...prev, api_key: '' }));
      return true;
    } catch (err) {
      showToast(cevir('settings.keyDeleteError'), 'error');
      return false;
    }
  }, [API, fetchProvidersWithKeys, showToast, user]);

  // ── Live-apply writers for the settings screen (round 11) ─────────────────
  // The old modal collected a provider, a key and a model and wrote them with one
  // Save. The screen applies each of them the moment it is committed, so each has
  // its own writer; every one reports success so the screen can flash "Saved".

  // The default for a new chat (`/get-ai-config`), which the settings page shows
  // even while a chat with another model is on screen.
  const [defaultConfig, setDefaultConfig] = useState<{ provider_type: string; model_name: string } | null>(null);
  const fetchDefaultConfig = useCallback(async () => {
    if (!API || !user) return;
    try {
      const res = await axios.get(`${API}/get-ai-config/${user.id}`);
      if (res?.data) setDefaultConfig({ provider_type: res.data.provider_type, model_name: res.data.model_name });
    } catch (err) { console.error("Config hatası:", err); }
  }, [API, user]);

  /** One provider's API key, written on its own (no model change). */
  const saveApiKey = useCallback(async (provider: string, key: string): Promise<boolean> => {
    if (!user || !API || !key.trim()) return false;
    try {
      await axios.post(`${API}/api-keys/save`, { user_id: user.id, provider_type: provider, api_key: key.trim() });
      await fetchProvidersWithKeys(user.id);
      return true;
    } catch (err: any) {
      showToast(apiHataMesaji(err, cevir('settings.saveFailed')), 'error');
      return false;
    }
  }, [API, fetchProvidersWithKeys, showToast, user]);

  /**
   * "Varsayılan model": the default for new chats only. Written without a
   * conversation id, so the chat on screen keeps its own model; with no chat on
   * screen the screen shows that default, so it follows.
   */
  const saveDefaultModel = useCallback(async (provider_type: string, model_name: string): Promise<boolean> => {
    if (!user || !API) return false;
    // Same api_key rule as the menu's picks: never a stale key that could overwrite a stored one.
    const cfg = { provider_type, model_name, api_key: provider_type === 'subscription' ? 'CLI_SESSION' : '' };
    try {
      await axios.post(`${API}/save-ai-config`, { ...aiConfigRef.current, ...cfg, user_id: user.id });
      setDefaultConfig({ provider_type, model_name });
      if (chatIdRef.current == null) setAiConfig(prev => ({ ...prev, ...cfg, api_key: '' }));
      return true;
    } catch (err: any) {
      showToast(apiHataMesaji(err, cevir('settings.saveFailed')), 'error');
      return false;
    }
  }, [API, setAiConfig, showToast, user]);

  /**
   * "Özel model kimliği": a model id typed by hand, sent to the provider on screen.
   * It is the old modal's model-name field + Save: the chat on screen takes it as
   * well as the default, and a cloud provider without a stored key is refused.
   */
  const applyCustomModel = useCallback(async (modelName: string): Promise<boolean> => {
    const name = modelName.trim();
    if (!user || !API || !name) return false;
    const current = aiConfigRef.current;
    const isCloud = !['ollama', 'kb', 'subscription'].includes(current.provider_type);
    if (isCloud && !providersWithKeys.includes(current.provider_type)) {
      showToast(cevir('settings.apiKeyMissingFor', { saglayici: current.provider_type }), 'warning');
      return false;
    }
    const cfg = { ...current, model_name: name, api_key: current.provider_type === 'subscription' ? 'CLI_SESSION' : '' };
    try {
      await axios.post(`${API}/save-ai-config`, {
        ...cfg, user_id: user.id,
        ...(chatIdRef.current != null ? { conversation_id: chatIdRef.current } : {}),
      });
      setAiConfig({ ...cfg, api_key: '' });
      setDefaultConfig({ provider_type: cfg.provider_type, model_name: name });
      return true;
    } catch (err: any) {
      showToast(apiHataMesaji(err, cevir('settings.saveFailed')), 'error');
      return false;
    }
  }, [API, providersWithKeys, setAiConfig, showToast, user]);

  const effectiveProvider = useMemo(() => aiConfig.provider_type, [aiConfig.provider_type]);

  const displayModelName = useMemo(() => {
    if (!aiConfig.model_name) return cevir('models.select');
    const allModels = [...availableModels.cloud, ...(availableModels.subscription || [])];
    const matches = (m: any) => m.id === aiConfig.model_name || m.openrouter_id === aiConfig.model_name;
    // The same id can sit in both lists: `claude-sonnet-5-5` is a Claude Code
    // row and also an Anthropic API row named after OpenRouter ("Anthropic:
    // Claude Sonnet 5.5"). Take the row of the active provider first, or the
    // chip shows the API name for a CLI pick (owner report, 2 Oct 2026).
    const found = allModels.find(m => (m as any).provider === aiConfig.provider_type && matches(m))
      || allModels.find(matches);
    if (found) return found.name;
    // Dinamik CLI modelleri (cursor/opencode) statik listede yok → prefix'i soy.
    return shortModelId(aiConfig.model_name);
  }, [aiConfig, availableModels]);

  return {
    aiConfig,
    setAiConfig,
    availableModels,
    providersWithKeys,
    providersWithKeysLoaded,
    modelOrToggles,
    setModelOrToggles,
    showSettings,
    setShowSettings,
    isModelDropdownOpen,
    setIsModelDropdownOpen,
    fetchAIConfig,
    showChatModel,
    fetchAvailableModels,
    fetchProvidersWithKeys,
    providerReady,
    fetchProviderReady,
    saveAIConfig,
    deleteApiKey,
    defaultConfig,
    fetchDefaultConfig,
    saveApiKey,
    saveDefaultModel,
    applyCustomModel,
    effectiveProvider,
    displayModelName,
    unityMcpStatus,
    unityAutoResuming: !!workspacePath && autoResumingWorkspace === workspacePath,
    unityMcpProjects,
    unityWorkspaceConnected: workspaceConnected,
    unityMcpSlow,
    unityMcpToggling,
    unityMcpError,
    unityMcpReason,
    unityMcpReasonCode,
    unityMcpReasonLines,
    unityMcpDialog,
    unityEditorOpen,
    unityEditorLoadingSince,
    unityAttempt,
    cancelUnityAttempt,
    openUnityForAttempt,
    focusUnity,
    toggleUnityMcp,
    // Durumu dışarıdan tazelemek için. İki tüketicisi var ve ikisi de aynı
    // soruyu soruyor: "şu an gerçekten ne durumda" — hata sonrası ölçüm, ve
    // testlerin "kullanıcı çakışan sunucuyu kapattı" senaryosu.
    refreshUnityMcpStatus: fetchUnityMcpStatus,
  };
};
