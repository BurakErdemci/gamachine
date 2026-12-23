import { useCallback, useSyncExternalStore } from 'react';
import type { SayHelper } from '../hooks/home/useHelpers';

export interface HelperEcho { id: number; content: string }

interface Draft {
  text: string;
  sending: boolean;
  error: string | null;
  outgoing: readonly HelperEcho[];
}

const empty: Draft = { text: '', sending: false, error: null, outgoing: [] };
const drafts = new Map<string, Draft>();
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const read = (key: string) => drafts.get(key) ?? empty;

function write(key: string, draft: Draft) {
  if (draft.text || draft.sending || draft.error !== null || draft.outgoing.length) drafts.set(key, draft);
  else drafts.delete(key);
  listeners.forEach(listener => listener());
}

export function useHelperDraft(chat: number | null, child: number | 'lead') {
  const key = `${chat}:${child}`;
  const draft = useSyncExternalStore(subscribe, () => read(key), () => empty);
  const setText = (text: string) => write(key, { ...read(key), text, error: null });
  const restoreText = (text: string) => { if (!read(key).text) setText(text); };
  const confirm = useCallback((ids: ReadonlySet<number>) => {
    const current = read(key);
    const outgoing = current.outgoing.filter(row => !ids.has(row.id));
    if (outgoing.length !== current.outgoing.length) write(key, { ...current, outgoing });
  }, [key]);
  const send = async (say: SayHelper, agentId: string) => {
    const before = read(key);
    const words = before.text.trim();
    if (!words || before.sending) return;
    write(key, { ...before, sending: true, error: null });
    try {
      const response = await say(agentId, words);
      const current = read(key);
      write(key, {
        ...current, sending: false,
        text: current.text === before.text ? '' : current.text,
        outgoing: [...current.outgoing, { id: response.message_id, content: words }],
      });
    } catch (error) {
      write(key, { ...read(key), sending: false, error: error instanceof Error ? error.message : '' });
    }
  };
  return { ...draft, setText, restoreText, confirm, send };
}
