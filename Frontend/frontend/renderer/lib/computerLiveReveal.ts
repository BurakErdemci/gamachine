/** `isOpenChat`, when given, limits the reveal to the chat open in the UI; other chats' events are ignored. */
export function createLiveRevealTracker(reveal: () => void, isOpenChat?: (conversationId: number) => boolean): (raw: unknown) => void {
  let activeConversationId: number | null = null;

  return (raw: unknown) => {
    if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
      activeConversationId = null;
      return;
    }
    const payload = raw as { active?: unknown; conversationId?: unknown };
    const conversationId = payload.conversationId;
    // Only the tracked chat going idle re-arms the reveal; another chat's idle event changes nothing.
    if (payload.active !== true && isOpenChat && typeof conversationId === 'number' && conversationId !== activeConversationId) return;
    if (payload.active !== true) {
      activeConversationId = null;
      return;
    }
    if (typeof conversationId !== 'number' || !Number.isInteger(conversationId)) return;
    if (isOpenChat && !isOpenChat(conversationId)) return;
    if (activeConversationId === conversationId) return;
    activeConversationId = conversationId;
    reveal();
  };
}

/**
 * Whether a computer-use run may pull the panel to the Canlı tab's computer side. Never while the
 * user is looking at the browser side of that tab: the run still lights its lamp, the view stays.
 */
export function mayRevealComputer(view: { open: boolean; tab: string; side: string }): boolean {
  return !(view.open && view.tab === 'canli' && view.side === 'tarayici');
}
