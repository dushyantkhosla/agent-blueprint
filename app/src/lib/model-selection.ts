export const MODEL_SELECTION_KEY = 'agent.chat.modelSelection';

export type ChatModelSelection = {
  model: string;
  thinkingLevel: string;
};

/** Last model/thinking pick, kept in the browser so a page refresh keeps it. */
export function readStoredModelSelection(): ChatModelSelection | null {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(MODEL_SELECTION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ChatModelSelection> | null;
    if (
      !parsed ||
      typeof parsed.model !== 'string' ||
      !parsed.model ||
      typeof parsed.thinkingLevel !== 'string' ||
      !parsed.thinkingLevel
    ) {
      return null;
    }
    return { model: parsed.model, thinkingLevel: parsed.thinkingLevel };
  } catch {
    return null;
  }
}

export function storeModelSelection(selection: ChatModelSelection): void {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(MODEL_SELECTION_KEY, JSON.stringify(selection));
  } catch {
    // Storage may be unavailable (private mode); selection still works in memory.
  }
}
