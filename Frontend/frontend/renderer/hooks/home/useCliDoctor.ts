import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';

import { isRemotePage } from '../../lib/remote/transport';
import { apiHataMesaji } from '../../lib/apiError';
import type { TKey, TValues } from '../../lib/i18n';
import { CLI_GROUPS, type CliDoctor, type CliGroupDef, type ModelItem } from '../../components/home/providerGroups';

type Toast = (msg: string, type: 'success' | 'error' | 'warning' | 'info') => void;

const LOGIN_FOCUS_MS = 10 * 60_000;

interface Options {
  API: string;
  /** The axios instance to call through (the model menu receives one as a prop). */
  http: { get: (...a: any[]) => Promise<any>; post: (...a: any[]) => Promise<any> };
  token?: string | null;
  showToast: Toast;
  t: (key: TKey, values?: TValues) => string;
  onDoctorSettled?: () => void;
}

/**
 * The subscription CLIs' install and sign-in state (`/cli-doctor`) and the two actions that fix
 * it (`/cli-install/{cli}`, `/cli-login/{cli}`). The model menu and the settings screen's
 * "Modeller ve hesaplar" page both read it, so they cannot disagree about a CLI.
 */
function useLocalCliDoctor({ API, http, token, showToast, t, onDoctorSettled }: Options) {
  const [doctor, setDoctor] = useState<CliDoctor | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [dynamicModels, setDynamicModels] = useState<Record<string, ModelItem[]>>({});
  const [loadingModels, setLoadingModels] = useState<Record<string, boolean>>({});
  const [busyCli, setBusyCli] = useState<string | null>(null);
  const [loginFamily, setLoginFamily] = useState<string | null>(null);
  const closeLogin = useCallback(() => setLoginFamily(null), []);
  const headers = { 'X-Session-Token': token ?? '' };
  const pending = useRef(new Map<string, number>());
  const starting = useRef(new Set<string>());
  const focusRefresh = useRef(false);
  const requestSeq = useRef(0);
  const successfulSeq = useRef(0);
  const modelRequests = useRef(new Map<string, object>());
  const manualSeq = useRef<number | null>(null);
  const scopeSeq = useRef(0);
  const lastDoctor = useRef<CliDoctor | null>(null);
  const forcedRead = useRef<Promise<CliDoctor | undefined> | null>(null);

  useEffect(() => {
    setDoctor(null);
    setDynamicModels({});
    setLoadingModels({});
    setRefreshing(false);
    setBusyCli(null);
    return () => {
      pending.current.clear();
      starting.current.clear();
      focusRefresh.current = false;
      forcedRead.current = null;
      manualSeq.current = null;
      lastDoctor.current = null;
      modelRequests.current.clear();
      ++scopeSeq.current;
    };
  }, [API, token]);

  const fetchModels = useCallback(async (group: CliGroupDef) => {
    const name = group.dynamic;
    const state = lastDoctor.current?.[group.availKey];
    if (!API || !name || state?.installed === false || state?.loggedIn === false) return;

    const request = {};
    modelRequests.current.set(name, request);
    setLoadingModels(prev => ({ ...prev, [name]: true }));
    try {
      const res = await http.get(`${API}/cli-models/${name}`, { headers: { 'X-Session-Token': token ?? '' } });
      if (modelRequests.current.get(name) === request && Array.isArray(res?.data?.models)) {
        setDynamicModels(prev => ({ ...prev, [name]: res.data.models }));
      }
    } catch {
      // Keep the last list available after a transient failure.
    } finally {
      if (modelRequests.current.get(name) === request) {
        modelRequests.current.delete(name);
        setLoadingModels(prev => ({ ...prev, [name]: false }));
      }
    }
  }, [API, http, token]);

  const fetchDoctor = useCallback(async (refresh = false, notify = true): Promise<CliDoctor | undefined> => {
    if (!API) return;
    if (!refresh && forcedRead.current) return forcedRead.current;
    const scope = scopeSeq.current;
    const seq = ++requestSeq.current;
    if (refresh && notify) {
      manualSeq.current = seq;
      setRefreshing(true);
    }
    const request = (async () => {
      try {
        const res = await http.get(`${API}/cli-doctor${refresh ? '?refresh=true' : ''}`, { headers });
        if (scope !== scopeSeq.current) return;
        const measured: CliDoctor | undefined = res?.data;
        if (!measured || typeof measured !== 'object' || Array.isArray(measured)) {
          throw new Error('Invalid CLI doctor response');
        }
        if (seq < successfulSeq.current) return lastDoctor.current ?? undefined;
        successfulSeq.current = seq;
        lastDoctor.current = measured;
        setDoctor(measured);
        if (manualSeq.current === seq) showToast(t('models.doctorRefreshed'), 'success');
        return measured;
      } catch {
        if (scope === scopeSeq.current && manualSeq.current === seq) {
          showToast(t('models.doctorFailed'), 'error');
        }
      } finally {
        if (scope === scopeSeq.current) {
          onDoctorSettled?.();
          for (const group of CLI_GROUPS) {
            if (group.dynamic) void fetchModels(group);
          }
        }
      }
    })();
    if (refresh) forcedRead.current = request;
    try {
      return await request;
    } finally {
      if (forcedRead.current === request) forcedRead.current = null;
      if (manualSeq.current === seq) {
        manualSeq.current = null;
        setRefreshing(false);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token, showToast, t, onDoctorSettled, fetchModels]);

  useEffect(() => {
    if (!API) return;
    const onFocus = async () => {
      for (const [family, deadline] of pending.current) {
        if (deadline <= Date.now()) pending.current.delete(family);
      }
      if (focusRefresh.current || (!loginFamily && pending.current.size === 0)) return;
      const checks = [...pending.current];
      const scope = scopeSeq.current;
      focusRefresh.current = true;
      try {
        const measured = await fetchDoctor(true, false);
        for (const [family, deadline] of checks) {
          if (pending.current.get(family) === deadline && measured?.[family]?.loggedIn === true) {
            pending.current.delete(family);
          }
        }
      } finally {
        if (scope === scopeSeq.current) focusRefresh.current = false;
      }
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [API, fetchDoctor, loginFamily]);

  const installCli = async (g: CliGroupDef) => {
    const scope = scopeSeq.current;
    setBusyCli(g.key);
    try {
      await http.post(`${API}/cli-install/${g.availKey}`, null, { headers });
      if (scope !== scopeSeq.current) return;
      showToast(t('models.installStarted'), 'info');
      void fetchDoctor(true, false);
    } catch (e: any) {
      if (scope === scopeSeq.current) showToast(apiHataMesaji(e, t('models.installFailed')), 'error');
    } finally {
      if (scope === scopeSeq.current) setBusyCli(null);
    }
  };

  const openExternalLogin = async (family: string): Promise<boolean> => {
    const g = CLI_GROUPS.find(group => group.availKey === family);
    if (!API || !g || starting.current.has(family)) return false;
    const scope = scopeSeq.current;
    const deadline = Date.now() + LOGIN_FOCUS_MS;
    pending.current.set(family, deadline);
    starting.current.add(family);
    setBusyCli(g.key);
    try {
      await http.post(`${API}/cli-login/${g.availKey}`, null, { headers });
      if (scope !== scopeSeq.current) return false;
      showToast(t('models.loginStarted'), 'info');
      return true;
    } catch (e: any) {
      if (scope === scopeSeq.current) {
        if (pending.current.get(family) === deadline) pending.current.delete(family);
        showToast(apiHataMesaji(e, t('models.loginFailed')), 'error');
      }
      return false;
    } finally {
      if (scope === scopeSeq.current) {
        starting.current.delete(family);
        setBusyCli(null);
      }
    }
  };

  const loginCli = async (family: string) => {
    if (!API || !CLI_GROUPS.some(group => group.availKey === family)) return;
    if (typeof window !== 'undefined' && !isRemotePage()
      && typeof window.ipc?.invoke === 'function' && typeof window.ipc?.on === 'function') {
      setLoginFamily(current => current ?? family);
      return;
    }
    await openExternalLogin(family);
  };

  const refreshLogin = async (family: string): Promise<boolean | null> => {
    const measured = await fetchDoctor(true, false);
    const loggedIn = measured?.[family]?.loggedIn ?? null;
    if (loggedIn === true) pending.current.delete(family);
    return loggedIn;
  };

  /** Unknown until the doctor answered: no warning is shown before that. */
  const isInstalled = (g: CliGroupDef): boolean => !doctor || doctor[g.availKey]?.installed !== false;
  const needsLogin = (g: CliGroupDef): boolean =>
    !!doctor && doctor[g.availKey]?.installed === true && doctor[g.availKey]?.loggedIn !== true;
  const isLoggedIn = (g: CliGroupDef): boolean | null => {
    const state = doctor?.[g.availKey];
    return state?.installed === false ? false : state?.loggedIn ?? null;
  };

  return {
    doctor, fetchDoctor, refreshing, busyCli, installCli, loginCli, isInstalled, needsLogin, isLoggedIn,
    loginFamily, closeLogin, openExternalLogin, refreshLogin, dynamicModels, loadingModels, fetchModels,
  };
}

export const CliDoctorContext = createContext<ReturnType<typeof useLocalCliDoctor> | null>(null);

export function useCliDoctor(options: Options) {
  const shared = useContext(CliDoctorContext);
  const local = useLocalCliDoctor(shared ? { ...options, API: '' } : options);
  return shared ?? local;
}
