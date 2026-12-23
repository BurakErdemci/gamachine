import React, { useState } from 'react';

export const PANEL_FOLDS_KEY = 'gm.panelFolds';
const folds = (): Record<string, boolean> => { try { return JSON.parse(localStorage.getItem(PANEL_FOLDS_KEY) || '{}') ?? {}; } catch { return {}; } };
/** Open or folded, as the user left it. */
export function useFold(id: string, open: boolean): readonly [boolean, () => void] {
  const [is, set] = useState(() => folds()[id] ?? open);
  return [is, () => set(was => {
    try { localStorage.setItem(PANEL_FOLDS_KEY, JSON.stringify({ ...folds(), [id]: !was })); } catch { /* It holds for this window. */ }
    return !was;
  })];
}

/** A section's heading that opens and folds it. */
export const FoldLabel: React.FC<{ open: boolean; onToggle: () => void; children: React.ReactNode; title?: string }> = ({ open, onToggle, children, title }) => (
  <button type="button" className="dk-fold" aria-expanded={open} onClick={onToggle} title={title}>
    <span>{children}</span><svg className="ic dk-chev" viewBox="0 0 20 20" aria-hidden="true"><path d="M8 6l4 4-4 4" /></svg>
  </button>
);
