import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';

import { isRemotePage } from '../../lib/remote/transport';
import { apiHataMesaji } from '../../lib/apiError';
import type { TKey, TValues } from '../../lib/i18n';
import { CLI_GROUPS, type CliDoctor, type CliGroupDef } from '../../components/home/providerGroups';

type Toast = (msg: string, type: 'success' | 'error' | 'warning' | 'info') => void;

const LOGIN_FOCUS_MS = 10 * 60_000;

interface Options {
  API: string;
  /** The axios instance to call through (the model menu receives one as a prop). */
  http: { get: (...a: any[]) => Promise<any>; post: (...a: any[]) => Promise<any> };
  token?: string | null;
  showToast: Toast;
  t: (key: TKey, values?: TValues) => string;
  onSignedIn?: (family: string) => void;
}

/**
 * The subscription CLIs' install and sign-in state (`/cli-doctor`) and the two actions that fix
 * it (`/cli-install/{cli}`, `/cli-login/{cli}`). The model menu and the settings screen's
 * "Modeller ve hesaplar" page both read it, so they cannot disagree about a CLI.
 */
function useLocalCliDoctor({ API, http, token, showToast, t, onSignedIn }: Options) {
  const [doctor, setDoctor] = useState<CliDoctor | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [busyCli, setBusyCli] = useState<string | null>(null);
  const [loginFamily, setLoginFamily] = useState<string | null>(null);
  const closeLogin = useCallback(() => setLoginFamily(null), []);
  const headers = { 'X-Session-Token': token ?? '' };
  const pending = useRef(new Map<string, number>());
  const starting = useRef(new Set<string>());
  const focusRefresh = useRef(false);
  const requestSeq = useRef(0);

  useEffect(() => () => {
    pending.current.clear();
    ++requestSeq.current;
  }, [API, token]);

  const fetchDoctor = useCallback(async (refresh = false, notify = true) => {
    if (!API) return;
    const seq = ++requestSeq.current;
    if (refresh && notify) setRefreshing(true);
    try {
      const res = await http.get(`${API}/cli-doctor${refresh ? '?refresh=true' : ''}`, { headers });
      if (seq !== requestSeq.current) return;
      const measured: CliDoctor = res?.data || {};
      setDoctor(measured);
      if (refresh && notify) showToast(t('models.doctorRefreshed'), 'success');
      return measured;
    } catch {
      if (seq === requestSeq.current && refresh && notify) showToast(t('models.doctorFailed'), 'error');
    } finally {
      if (refresh && notify) setRefreshing(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API, http, token, showToast, t]);

  useEffect(() => {
    if (!API) return;
    const onFocus = async () => {
      for (const [family, deadline] of pending.current) {
        if (deadline <= Date.now()) pending.current.delete(family);
      }
      if (focusRefresh.current || pending.current.size === 0) return;
      const checks = [...pending.current];
      focusRefresh.current = true;
      try {
        const measured = await fetchDoctor(true, false);
        for (const [family, deadline] of checks) {
          if (pending.current.get(family) !== deadline || measured?.[family]?.loggedIn !== true) continue;
          pending.current.delete(family);
          onSignedIn?.(family);
        }
      } finally {
        focusRefresh.current = false;
      }
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [API, fetchDoctor, onSignedIn]);

  const installCli = async (g: CliGroupDef) => {
    setBusyCli(g.key);
    try {
      await http.post(`${API}/cli-install/${g.availKey}`, null, { headers });
      showToast(t('models.installStarted'), 'info');
    } catch (e: any) {
      showToast(apiHataMesaji(e, t('models.installFailed')), 'error');
    } finally { setBusyCli(null); }
  };

  const openExternalLogin = async (family: string): Promise<boolean> => {
    const g = CLI_GROUPS.find(group => group.availKey === family);
    if (!API || !g || starting.current.has(family)) return false;
    const deadline = Date.now() + LOGIN_FOCUS_MS;
    starting.current.add(family);
    setBusyCli(g.key);
    try {
      await http.post(`${API}/cli-login/${g.availKey}`, null, { headers });
      pending.current.set(family, deadline);
      showToast(t('models.loginStarted'), 'info');
      return true;
    } catch (e: any) {
      showToast(apiHataMesaji(e, t('models.loginFailed')), 'error');
      return false;
    } finally {
      starting.current.delete(family);
      setBusyCli(null);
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
    if (loggedIn === true) {
      pending.current.delete(family);
      onSignedIn?.(family);
    }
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
    loginFamily, closeLogin, openExternalLogin, refreshLogin,
  };
}

export const CliDoctorContext = createContext<ReturnType<typeof useLocalCliDoctor> | null>(null);

export function useCliDoctor(options: Options) {
  const shared = useContext(CliDoctorContext);
  const local = useLocalCliDoctor(shared ? { ...options, API: '' } : options);
  return shared ?? local;
}
