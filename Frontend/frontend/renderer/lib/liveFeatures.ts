import { useCallback, useEffect, useRef, useState } from 'react';
import { computerUseStatus, isComputerUseError } from './computerUse';

export interface LiveFeatures { computer: boolean; browser: boolean }

/** Fired by the settings pages after a switch changed, so the Canlı tab re-reads both. */
export const LIVE_FEATURES_EVENT = 'app-live-features-changed';

/** The window opens before the local server answers: an unread switch is asked again, this often and this many times. */
const RETRY_MS = 1500;
const RETRIES = 40;

/** null: not readable right now. */
async function readBrowser(): Promise<boolean | null> {
  const ipc = typeof window !== 'undefined' ? (window as any).ipc : null;
  if (!ipc?.invoke) return false;
  try {
    const r = await ipc.invoke('browser-live', { op: 'settings' });
    return typeof r?.enabled === 'boolean' ? r.enabled : null;
  } catch {
    return null;
  }
}

/** null: not readable right now. Without the desktop app there is nothing to wait for. */
async function readComputer(): Promise<boolean | null> {
  const status = await computerUseStatus().catch(() => null);
  if (!status) return null;
  if (isComputerUseError(status)) return status.error === 'no_desktop' ? false : null;
  return status.settings.enabled === true && status.available === true;
}

/** Which live sides are switched on (and, for computer use, available on this OS). Off until it could be read. */
export function useLiveFeatures(): LiveFeatures {
  const [features, setFeatures] = useState<LiveFeatures>({ computer: false, browser: false });
  const alive = useRef(true);
  const latest = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const read = useCallback(async (left: number) => {
    const seq = ++latest.current;
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    const [computer, browser] = await Promise.all([readComputer(), readBrowser()]);
    if (!alive.current || seq !== latest.current) return;
    // A failed read keeps what was known: it must not take an open tab away.
    setFeatures(prev => {
      const next = { computer: computer ?? prev.computer, browser: browser ?? prev.browser };
      return prev.computer === next.computer && prev.browser === next.browser ? prev : next;
    });
    if ((computer === null || browser === null) && left > 0) timer.current = setTimeout(() => { void read(left - 1); }, RETRY_MS);
  }, []);

  useEffect(() => {
    const refresh = () => { void read(RETRIES); };
    alive.current = true;
    refresh();
    window.addEventListener(LIVE_FEATURES_EVENT, refresh);
    return () => { alive.current = false; if (timer.current) clearTimeout(timer.current); window.removeEventListener(LIVE_FEATURES_EVENT, refresh); };
  }, [read]);

  return features;
}
