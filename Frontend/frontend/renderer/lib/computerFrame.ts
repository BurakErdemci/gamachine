import { useCallback, useEffect, useState } from 'react';
import { ipcOf } from './ipc';

const ask = (req: Record<string, unknown>): Promise<any> => {
  try { return Promise.resolve(ipcOf()?.invoke?.('computer-use-live', req)).catch(() => null); } catch { return Promise.resolve(null); }
};

/**
 * The light frame around what an agent uses (main/helpers/computer-frame.ts): on unless turned off. Main keeps
 * the choice, because it draws the frame while no page of the app is open. The setter says whether main took it.
 */
export function useComputerFrame(): readonly [boolean, (on: boolean) => Promise<boolean>] {
  const [on, setOn] = useState(true);
  useEffect(() => {
    let gone = false;
    void ask({ op: 'status' }).then(raw => { if (!gone && typeof raw?.frameOn === 'boolean') setOn(raw.frameOn); });
    return () => { gone = true; };
  }, []);
  return [on, useCallback(async (value: boolean) => {
    const raw = await ask({ op: 'frame-on', visible: value });
    if (raw?.frameOn !== value) return false;
    setOn(value);
    return true;
  }, [])];
}
