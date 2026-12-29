/** Client-side conversations hidden from the sidebar's Recent chats list. */
export const HIDDEN_CONVERSATIONS_KEY = 'agent.chat.hiddenConversations';

export function readHiddenConversationIds(): Set<number> {
  if (typeof localStorage === 'undefined') return new Set();
  try {
    const raw = localStorage.getItem(HIDDEN_CONVERSATIONS_KEY);
    if (!raw) return new Set();
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(
      parsed.filter(
        (id): id is number => typeof id === 'number' && Number.isSafeInteger(id) && id > 0
      )
    );
  } catch {
    return new Set();
  }
}

export function storeHiddenConversationIds(ids: ReadonlySet<number>): void {
  try {
    localStorage.setItem(HIDDEN_CONVERSATIONS_KEY, JSON.stringify([...ids]));
  } catch {
    // Storage may be unavailable (private mode); hidden state still applies in memory.
  }
}

export function withHiddenId(ids: ReadonlySet<number>, id: number): Set<number> {
  const next = new Set(ids);
  next.add(id);
  return next;
}

export function withoutHiddenId(ids: ReadonlySet<number>, id: number): Set<number> {
  const next = new Set(ids);
  next.delete(id);
  return next;
}

export function visibleConversations<T extends { id: number }>(
  conversations: T[],
  hiddenIds: ReadonlySet<number>
): T[] {
  return conversations.filter((conversation) => !hiddenIds.has(conversation.id));
}

export function hiddenConversations<T extends { id: number }>(
  conversations: T[],
  hiddenIds: ReadonlySet<number>
): T[] {
  return conversations.filter((conversation) => hiddenIds.has(conversation.id));
}
