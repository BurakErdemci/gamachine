import React, { useEffect, useRef, useState } from 'react';

/** The light of the current model at the top of the stage. Picking another model for the open chat makes it breathe once (#9); opening a chat does not. */
export const ModelLamp: React.FC<{ chat: number | null; model?: string | null }> = ({ chat, model }) => {
  const was = useRef({ chat, model });
  const [breathing, setBreathing] = useState(false);
  useEffect(() => {
    const before = was.current;
    was.current = { chat, model };
    if (before.chat !== chat || !before.model || !model || before.model === model) return;
    setBreathing(true);
    const id = setTimeout(() => setBreathing(false), 640);
    return () => { clearTimeout(id); setBreathing(false); };
  }, [chat, model]);
  return <div className={`lamp${breathing ? ' is-breathing' : ''}`} aria-hidden="true" />;
};
