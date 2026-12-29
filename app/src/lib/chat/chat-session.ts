/*
 * Plain TypeScript core for the Chat screen's client state and transitions.
 *
 * No Svelte imports or runes: chat-session.svelte.ts supplies a reactive $state
 * object by reference, and tests instantiate ChatSession directly with fake
 * fetch / EventSource / storage / clock dependencies.
 */

import {
  readStoredConversationId,
  resolveStorage,
  storeConversationId,
  type StorageLike
} from '../conversation-selection.ts';
import type { ConversationSummary, ConversationView, SkillInfo } from '../types.ts';

export type { StorageLike };

export type ChatModel = {
  provider: string;
  providerName: string;
  id: string;
  name: string;
  thinkingLevels: string[];
};

export type ChatModelSelection = { model: string; thinkingLevel: string };

export type MentionQuery = { start: number; end: number; query: string };

export type SlashCommand = { name: string; description: string };

export type SlashUiAction = { type: 'none' | 'model-menu' | 'help' };
export type SlashCommandResult = { action: SlashUiAction; focusComposer: boolean };
export type SendOutcome = { sent: boolean; slash?: SlashCommandResult };

export type StreamEvent = { data?: unknown };
export type EventSourceLike = {
  addEventListener(type: string, listener: (event: StreamEvent) => void): void;
  close(): void;
  onerror: ((event: any) => void) | null;
};

export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>;
export type CreateEventSource = (url: string) => EventSourceLike;

export type ChatSessionOptions = {
  state?: ChatSessionState;
  fetcher?: Fetcher;
  createEventSource?: CreateEventSource;
  storage?: StorageLike | null;
  /** Clock/scheduler injection so tests can control the post-send list refresh. */
  setTimeoutFn?: (fn: () => void, ms: number) => unknown;
  clearTimeoutFn?: (handle: unknown) => void;
  newRequestId?: () => string;
  onSelect?: (id: number) => void;
  onCompactSuccess?: () => void;
};

export type ChatSessionState = {
  conversations: ConversationSummary[];
  selectedId: number | null;
  view: ConversationView | null;
  loading: boolean;
  errorMessage: string;
  streamError: string;
  sending: boolean;
  forking: boolean;
  hiddenIds: Set<number>;
  chatModels: ChatModel[];
  selectedModel: string;
  thinkingLevel: string;
  skills: SkillInfo[];
  draft: string;
  mention: MentionQuery | null;
  mentionIndex: number;
  mentionDismissed: boolean;
  slashIndex: number;
  slashDismissed: boolean;
};

export function createChatSessionState(): ChatSessionState {
  return {
    conversations: [],
    selectedId: null,
    view: null,
    loading: true,
    errorMessage: '',
    streamError: '',
    sending: false,
    forking: false,
    hiddenIds: new Set(),
    chatModels: [],
    selectedModel: '',
    thinkingLevel: '',
    skills: [],
    draft: '',
    mention: null,
    mentionIndex: 0,
    mentionDismissed: false,
    slashIndex: 0,
    slashDismissed: false
  };
}

/* --------------------------- pure helper modules --------------------------- */

export const HIDDEN_CONVERSATIONS_KEY = 'agent.chat.hiddenConversations';
export const MODEL_SELECTION_KEY = 'agent.chat.modelSelection';

export function readHiddenConversationIds(storage?: StorageLike | null): Set<number> {
  const store = resolveStorage(storage);
  if (!store) return new Set();
  try {
    const raw = store.getItem(HIDDEN_CONVERSATIONS_KEY);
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

export function storeHiddenConversationIds(
  ids: ReadonlySet<number>,
  storage?: StorageLike | null
): void {
  const store = resolveStorage(storage);
  if (!store) return;
  try {
    store.setItem(HIDDEN_CONVERSATIONS_KEY, JSON.stringify([...ids]));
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

export function readStoredModelSelection(storage?: StorageLike | null): ChatModelSelection | null {
  const store = resolveStorage(storage);
  if (!store) return null;
  try {
    const raw = store.getItem(MODEL_SELECTION_KEY);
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

export function storeModelSelection(
  selection: ChatModelSelection,
  storage?: StorageLike | null
): void {
  const store = resolveStorage(storage);
  if (!store) return;
  try {
    store.setItem(MODEL_SELECTION_KEY, JSON.stringify(selection));
  } catch {
    // Storage may be unavailable (private mode); selection still works in memory.
  }
}

export type ModelChoiceRef = { provider: string; id: string };
export type MessageModelRef = { role?: string; provider?: string; model?: string };

/**
 * Latest assistant message's model as a stored selection value, for seeding
 * the picker when nothing is stored yet (e.g. picks made before persistence
 * existed). Messages whose model is no longer offered are skipped, as are
 * provider-less messages whose model id is ambiguous across providers.
 */
export function selectionFromLatestAssistantMessage(
  messages: readonly (MessageModelRef | undefined)[],
  choices: readonly ModelChoiceRef[]
): string | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const message = messages[i];
    if (!message || message.role !== 'assistant' || !message.model) continue;
    const matches = choices.filter(
      (choice) => choice.id === message.model && (!message.provider || choice.provider === message.provider)
    );
    if (matches.length === 1) return `${matches[0].provider}:${matches[0].id}`;
  }
  return null;
}

const MENTION_CHAR = /[A-Za-z0-9_.-]/;
const MENTION_NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/;

/**
 * Find an `@skill` token at the caret. Emails and mid-word `@` are ignored;
 * the range covers the whole token so selecting replaces any trailing text.
 */
export function findMention(text: string, caret: number): MentionQuery | null {
  const pos = Math.max(0, Math.min(caret, text.length));
  let start = pos;
  while (start > 0 && MENTION_CHAR.test(text[start - 1]!)) start--;
  if (start === 0 || text[start - 1] !== '@') return null;
  const at = start - 1;
  if (at > 0 && !/\s/.test(text[at - 1]!)) return null;
  let end = pos;
  while (end < text.length && MENTION_CHAR.test(text[end]!)) end++;
  return { start: at, end, query: text.slice(start, pos) };
}

/** Rank name-prefix matches first, then name/description substring matches. */
export function filterSkillMentions<T extends { name: string; description?: string }>(
  skills: readonly T[],
  query: string,
  limit = 8
): T[] {
  const q = query.trim().toLowerCase();
  const candidates = skills.filter((skill) => MENTION_NAME.test(skill.name));
  if (!q) return candidates.slice(0, limit);

  const ranked: Array<{ skill: T; rank: number; index: number }> = [];
  for (const [index, skill] of candidates.entries()) {
    const name = skill.name.toLowerCase();
    let rank: number;
    if (name.startsWith(q)) rank = 0;
    else if (name.includes(q)) rank = 1;
    else if ((skill.description ?? '').toLowerCase().includes(q)) rank = 2;
    else continue;
    ranked.push({ skill, rank, index });
  }
  ranked.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return ranked.slice(0, limit).map(({ skill }) => skill);
}

export function applySkillMention(
  text: string,
  mention: Pick<MentionQuery, 'start' | 'end'>,
  name: string
): { value: string; caret: number } {
  const before = text.slice(0, mention.start);
  const after = text.slice(mention.end);
  const token = `@${name}`;
  // Completing at the end of the draft leaves a space ready for the request.
  const insert = after.length === 0 ? `${token} ` : token;
  return { value: `${before}${insert}${after}`, caret: before.length + insert.length };
}

export const SLASH_COMMANDS: readonly SlashCommand[] = [
  { name: 'new', description: 'Start a new conversation' },
  { name: 'compact', description: "Compact this conversation's live context now" },
  { name: 'stop', description: 'Stop the running turn' },
  { name: 'model', description: 'Open the model picker' },
  { name: 'help', description: 'Show this command list' }
];

/** Popup query while the whole draft is a slash-command token. */
export function findSlashQuery(text: string): { query: string } | null {
  if (!text.startsWith('/') || /\s/.test(text)) return null;
  const query = text.slice(1);
  return /^[A-Za-z0-9_-]*$/.test(query) ? { query } : null;
}

export function filterSlashCommands(
  query: string,
  commands: readonly SlashCommand[] = SLASH_COMMANDS
): SlashCommand[] {
  const q = query.trim().toLowerCase();
  if (!q) return [...commands];
  const ranked: Array<{ command: SlashCommand; rank: number; index: number }> = [];
  for (const [index, command] of commands.entries()) {
    const name = command.name.toLowerCase();
    let rank: number;
    if (name.startsWith(q)) rank = 0;
    else if (name.includes(q)) rank = 1;
    else continue;
    ranked.push({ command, rank, index });
  }
  ranked.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return ranked.map(({ command }) => command);
}

/** Parse an exact command; leading whitespace prevents a match and lets a literal slash through. */
export function parseSlashCommand(text: string): { name: string; args: string } | null {
  if (!text.startsWith('/')) return null;
  const trimmed = text.trimEnd();
  const firstSpace = trimmed.search(/\s/);
  const head = firstSpace === -1 ? trimmed : trimmed.slice(0, firstSpace);
  if (!/^\/[A-Za-z0-9_-]+$/.test(head)) return null;
  const args = firstSpace === -1 ? '' : trimmed.slice(firstSpace).trim();
  return { name: head.slice(1), args };
}

/* ------------------------------ derived selectors ------------------------- */

export function selectedSummary(state: ChatSessionState): ConversationSummary | null {
  return state.conversations.find((conversation) => conversation.id === state.selectedId) ?? null;
}

export function sidebarConversations(state: ChatSessionState): ConversationSummary[] {
  return visibleConversations(state.conversations, state.hiddenIds);
}

export function hiddenConversationList(state: ChatSessionState): ConversationSummary[] {
  return hiddenConversations(state.conversations, state.hiddenIds);
}

export function chosenModel(state: ChatSessionState): ChatModel | undefined {
  return state.chatModels.find((model) => `${model.provider}:${model.id}` === state.selectedModel);
}

export function modelProviders(state: ChatSessionState): Array<[string, string]> {
  return Array.from(
    new Map(state.chatModels.map((model) => [model.provider, model.providerName])).entries()
  );
}

export function isBusy(state: ChatSessionState): boolean {
  return Boolean((state.view?.docs?.['pi.live'] as { run?: unknown } | undefined)?.run);
}

export function mentionSuggestions(state: ChatSessionState): SkillInfo[] {
  return state.mention && !state.mentionDismissed
    ? filterSkillMentions(state.skills, state.mention.query)
    : [];
}

export function mentionOpen(state: ChatSessionState): boolean {
  return state.mention !== null && !state.mentionDismissed && mentionSuggestions(state).length > 0;
}

export function activeMentionIndex(state: ChatSessionState): number {
  const count = mentionSuggestions(state).length;
  return count ? Math.min(state.mentionIndex, count - 1) : 0;
}

export function slashQuery(state: ChatSessionState): { query: string } | null {
  return findSlashQuery(state.draft);
}

export function slashSuggestions(state: ChatSessionState): SlashCommand[] {
  const query = slashQuery(state);
  return query && !state.slashDismissed ? filterSlashCommands(query.query) : [];
}

export function slashOpen(state: ChatSessionState): boolean {
  return slashQuery(state) !== null && !state.slashDismissed && slashSuggestions(state).length > 0;
}

export function activeSlashIndex(state: ChatSessionState): number {
  const count = slashSuggestions(state).length;
  return count ? Math.min(state.slashIndex, count - 1) : 0;
}

export function composerPopup(state: ChatSessionState): { id: string; option: string } | null {
  if (slashOpen(state)) return { id: 'slash-command-listbox', option: `slash-command-${activeSlashIndex(state)}` };
  if (mentionOpen(state)) return { id: 'skill-mention-listbox', option: `skill-mention-${activeMentionIndex(state)}` };
  return null;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function parseEvent(event: StreamEvent): Record<string, any> | null {
  const data = event.data;
  if (!data || typeof data !== 'string') return null;
  try {
    const parsed: unknown = JSON.parse(data);
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, any>) : null;
  } catch {
    return null;
  }
}

function defaultCreateEventSource(url: string): EventSourceLike {
  if (typeof EventSource === 'undefined') throw new Error('EventSource is unavailable');
  return new EventSource(url);
}

/* -------------------------------- ChatSession ------------------------------ */

export class ChatSession {
  state: ChatSessionState;

  private readonly fetcher: Fetcher;
  private readonly createEventSourceImpl: CreateEventSource;
  private readonly storage: StorageLike | null;
  private readonly setTimeoutFn: (fn: () => void, ms: number) => unknown;
  private readonly clearTimeoutFn: (handle: unknown) => void;
  private readonly newRequestId: () => string;
  private readonly onSelect?: (id: number) => void;
  private readonly onCompactSuccess?: () => void;

  // True once a stored pick was applied or the picker was seeded from the
  // conversation (see seedModelSelectionFromView); seeding runs at most once.
  private modelSelectionSeeded = false;
  private eventSource: EventSourceLike | null = null;
  private streamSeq = 0;
  private refreshTimer: unknown = null;

  constructor(options: ChatSessionOptions = {}) {
    this.state = options.state ?? createChatSessionState();
    this.fetcher = options.fetcher ?? ((url, init) => fetch(url, init));
    this.createEventSourceImpl = options.createEventSource ?? defaultCreateEventSource;
    this.storage = options.storage === undefined
      ? typeof localStorage === 'undefined' ? null : localStorage
      : options.storage;
    this.setTimeoutFn = options.setTimeoutFn ?? ((fn, ms) => setTimeout(fn, ms));
    this.clearTimeoutFn = options.clearTimeoutFn ?? ((handle) => clearTimeout(handle as any));
    this.newRequestId = options.newRequestId ?? (() => crypto.randomUUID());
    this.onSelect = options.onSelect;
    this.onCompactSuccess = options.onCompactSuccess;
  }

  /** Attach a reactive state object (used by chat-session.svelte.ts). */
  attach(state: ChatSessionState): void {
    this.state = state;
  }

  destroy(): void {
    this.closeStream();
    if (this.refreshTimer !== null) {
      this.clearTimeoutFn(this.refreshTimer);
      this.refreshTimer = null;
    }
  }

  /* ------------------------------ network helpers -------------------------- */

  private async api<T>(url: string, init?: RequestInit): Promise<T> {
    const response = await this.fetcher(url, init);
    const data = (await response.json().catch(() => ({}))) as T & { error?: string };
    if (!response.ok) throw new Error(data.error ?? `Request failed (${response.status})`);
    return data;
  }

  private readStoredModelSelection(): ChatModelSelection | null {
    return readStoredModelSelection(this.storage);
  }

  private persistModelSelection(): void {
    if (!this.state.selectedModel || !this.state.thinkingLevel) return;
    storeModelSelection(
      { model: this.state.selectedModel, thinkingLevel: this.state.thinkingLevel },
      this.storage
    );
  }

  /* ------------------------------ bootstrap ------------------------------- */

  async bootstrap(): Promise<void> {
    await Promise.all([this.loadChatModels(), this.loadSkills(), this.refreshConversations()]);
    this.state.loading = false;
    const stored = readStoredConversationId(this.storage);
    const target =
      (stored !== null ? this.state.conversations.find((conversation) => conversation.id === stored) : undefined) ??
      this.state.conversations[0];
    if (!target) {
      await this.newConversation();
      return;
    }
    // Opening a hidden chat brings it back to Recent chats.
    if (this.state.hiddenIds.has(target.id)) this.unhideConversation(target.id);
    this.selectConversation(target.id);
  }

  async refreshConversations(): Promise<void> {
    try {
      const data = await this.api<{ conversations: ConversationSummary[] }>('/api/conversations');
      this.state.conversations = data.conversations;
    } catch (error) {
      this.state.errorMessage = errorText(error);
    }
  }

  async loadSkills(): Promise<void> {
    try {
      const data = await this.api<{ skills: SkillInfo[] }>('/api/skills');
      this.state.skills = data.skills;
    } catch (error) {
      this.state.errorMessage = errorText(error);
    }
  }

  async loadChatModels(): Promise<void> {
    try {
      const data = await this.api<{
        models: ChatModel[];
        defaultModel: { provider: string; modelId: string };
      }>('/api/chat-models');
      this.state.chatModels = data.models;
      const stored = this.readStoredModelSelection();
      const storedModel = stored
        ? data.models.find((model) => `${model.provider}:${model.id}` === stored.model)
        : undefined;
      const initial = storedModel ?? data.models.find(
        (model) => model.provider === data.defaultModel.provider && model.id === data.defaultModel.modelId
      );
      if (initial) {
        this.state.selectedModel = `${initial.provider}:${initial.id}`;
        this.state.thinkingLevel = stored && storedModel && initial.thinkingLevels.includes(stored.thinkingLevel)
          ? stored.thinkingLevel
          : initial.thinkingLevels.includes('high')
            ? 'high'
            : initial.thinkingLevels[0] ?? '';
        this.modelSelectionSeeded = Boolean(storedModel);
      }
    } catch (error) {
      this.state.errorMessage = errorText(error);
    }
  }

  // No stored pick yet (e.g. the last reply was sent before persistence
  // existed): seed from that reply's model so returning to the page keeps
  // the model the conversation last used, and store it for next time.
  seedModelSelectionFromView(nextView: ConversationView): void {
    if (this.modelSelectionSeeded) return;
    this.modelSelectionSeeded = true;
    if (this.readStoredModelSelection() || !this.state.selectedModel) return;
    const seeded = selectionFromLatestAssistantMessage(
      nextView.entries.map((entry) => entry.model?.[0]),
      this.state.chatModels
    );
    if (!seeded) return;
    this.state.selectedModel = seeded;
    const choice = this.state.chatModels.find((model) => `${model.provider}:${model.id}` === seeded);
    if (choice && !choice.thinkingLevels.includes(this.state.thinkingLevel)) {
      this.state.thinkingLevel = choice.thinkingLevels.includes('high')
        ? 'high'
        : choice.thinkingLevels[0] ?? '';
    }
    this.persistModelSelection();
  }

  changeModel(value: string): void {
    this.state.selectedModel = value;
    const model = this.state.chatModels.find((item) => `${item.provider}:${item.id}` === value);
    if (model && !model.thinkingLevels.includes(this.state.thinkingLevel)) {
      this.state.thinkingLevel = model.thinkingLevels.includes('high')
        ? 'high'
        : model.thinkingLevels[0] ?? '';
    }
    this.persistModelSelection();
  }

  changeThinkingLevel(value: string): void {
    this.state.thinkingLevel = value;
    this.persistModelSelection();
  }

  /* --------------------------- stream lifecycle --------------------------- */

  closeStream(): void {
    this.streamSeq += 1;
    if (this.eventSource) {
      this.eventSource.close();
      this.eventSource = null;
    }
    this.state.streamError = '';
  }

  connectStream(id: number): void {
    this.closeStream();
    const seq = this.streamSeq;
    let source: EventSourceLike;
    try {
      source = this.createEventSourceImpl(`/api/conversations/${id}/stream`);
    } catch {
      this.state.streamError = 'Connection interrupted — reconnecting…';
      return;
    }
    this.eventSource = source;

    source.addEventListener('snapshot', (event) => {
      if (seq !== this.streamSeq || this.state.selectedId !== id) return;
      const payload = parseEvent(event);
      if (payload?.value) {
        this.state.view = payload.value as ConversationView;
        this.seedModelSelectionFromView(this.state.view);
        this.state.streamError = '';
      }
    });
    source.addEventListener('update', (event) => {
      if (seq !== this.streamSeq || this.state.selectedId !== id) return;
      const payload = parseEvent(event);
      if (payload?.value) {
        this.state.view = payload.value as ConversationView;
        this.state.streamError = '';
      }
    });
    source.addEventListener('stream_error', (event) => {
      if (seq !== this.streamSeq) return;
      const payload = parseEvent(event);
      this.state.streamError = typeof payload?.error === 'string' ? payload.error : 'Stream error';
    });
    source.onerror = () => {
      if (seq === this.streamSeq && this.state.selectedId === id) {
        this.state.streamError = 'Connection interrupted — reconnecting…';
      }
    };
  }

  /* ------------------------- conversation transitions --------------------- */

  selectConversation(id: number): void {
    this.closeStream();
    this.state.selectedId = id;
    this.state.view = null;
    this.state.streamError = '';
    storeConversationId(id, this.storage);
    this.connectStream(id);
    this.onSelect?.(id);
  }

  async newConversation(): Promise<void> {
    this.state.errorMessage = '';
    try {
      const data = await this.api<{ id: number }>('/api/conversations', { method: 'POST' });
      await this.refreshConversations();
      this.selectConversation(data.id);
    } catch (error) {
      this.state.errorMessage = errorText(error);
    }
  }

  async forkConversation(at: number): Promise<void> {
    const id = this.state.selectedId;
    if (!id || this.state.forking) return;
    this.state.forking = true;
    this.state.errorMessage = '';
    try {
      const data = await this.api<{ id: number }>(`/api/conversations/${id}/fork`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ at })
      });
      await this.refreshConversations();
      this.selectConversation(data.id);
    } catch (error) {
      this.state.errorMessage = errorText(error);
    } finally {
      this.state.forking = false;
    }
  }

  /* ---------------------- hidden conversation transitions ----------------- */

  loadHiddenConversationIds(): void {
    this.state.hiddenIds = readHiddenConversationIds(this.storage);
  }

  hideConversation(id: number): void {
    this.state.hiddenIds = withHiddenId(this.state.hiddenIds, id);
    storeHiddenConversationIds(this.state.hiddenIds, this.storage);
  }

  unhideConversation(id: number): void {
    this.state.hiddenIds = withoutHiddenId(this.state.hiddenIds, id);
    storeHiddenConversationIds(this.state.hiddenIds, this.storage);
  }

  unhideAllConversations(): void {
    this.state.hiddenIds = new Set();
    storeHiddenConversationIds(this.state.hiddenIds, this.storage);
  }

  /* ------------------------------ turn actions ---------------------------- */

  async sendMessage(): Promise<SendOutcome> {
    const command = parseSlashCommand(this.state.draft);
    if (command) {
      const known = SLASH_COMMANDS.find((item) => item.name === command.name);
      if (known) {
        const slash = await this.runSlashCommand(known, command.args);
        return { sent: false, slash };
      }
    }
    const content = this.state.draft.trim();
    const model = chosenModel(this.state);
    if (
      !content ||
      this.state.selectedId === null ||
      this.state.sending ||
      isBusy(this.state) ||
      !model ||
      !this.state.thinkingLevel
    ) {
      return { sent: false };
    }
    const id = this.state.selectedId;
    this.state.errorMessage = '';
    this.state.sending = true;
    try {
      await this.api(`/api/conversations/${id}/messages`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          content,
          model: { provider: model.provider, id: model.id },
          thinkingLevel: this.state.thinkingLevel,
          requestId: this.newRequestId()
        })
      });
      this.resetComposer();
      if (this.refreshTimer !== null) this.clearTimeoutFn(this.refreshTimer);
      this.refreshTimer = this.setTimeoutFn(() => {
        this.refreshTimer = null;
        void this.refreshConversations();
      }, 800);
      return { sent: true };
    } catch (error) {
      this.state.errorMessage = errorText(error);
      return { sent: false };
    } finally {
      this.state.sending = false;
    }
  }

  async abortRun(): Promise<void> {
    if (this.state.selectedId === null) return;
    try {
      await this.api(`/api/conversations/${this.state.selectedId}/abort`, { method: 'POST' });
    } catch (error) {
      this.state.errorMessage = errorText(error);
    }
  }

  async compactNow(): Promise<boolean> {
    if (this.state.selectedId === null) return false;
    this.state.errorMessage = '';
    try {
      await this.api(`/api/conversations/${this.state.selectedId}/compact`, { method: 'POST' });
      this.onCompactSuccess?.();
      return true;
    } catch (error) {
      this.state.errorMessage = errorText(error);
      return false;
    }
  }

  async runSlashCommand(command: SlashCommand, args = ''): Promise<SlashCommandResult> {
    this.state.slashDismissed = true;
    this.state.slashIndex = 0;
    if (args.trim()) {
      this.state.errorMessage = `/${command.name} does not take arguments.`;
      return { action: { type: 'none' }, focusComposer: false };
    }
    this.clearComposer();
    this.state.errorMessage = '';
    switch (command.name) {
      case 'new':
        await this.newConversation();
        return { action: { type: 'none' }, focusComposer: true };
      case 'compact':
        await this.compactNow();
        return { action: { type: 'none' }, focusComposer: true };
      case 'stop':
        if (isBusy(this.state)) await this.abortRun();
        return { action: { type: 'none' }, focusComposer: true };
      case 'model':
        if (!this.state.selectedModel) {
          this.state.errorMessage = 'No models available.';
          return { action: { type: 'none' }, focusComposer: false };
        }
        return { action: { type: 'model-menu' }, focusComposer: false };
      case 'help':
        return { action: { type: 'help' }, focusComposer: false };
      default:
        return { action: { type: 'none' }, focusComposer: false };
    }
  }

  /* --------------------------- composer transitions ----------------------- */

  clearComposer(): void {
    this.state.draft = '';
    this.state.mention = null;
    this.state.mentionIndex = 0;
    this.state.mentionDismissed = false;
  }

  resetComposer(): void {
    this.clearComposer();
    this.state.slashIndex = 0;
    this.state.slashDismissed = false;
  }

  useSuggestion(text: string): void {
    this.resetComposer();
    this.state.draft = text;
  }

  /** Update the @mention query from the textarea's current value/caret. */
  refreshMention(text: string, caret: number, resetDismissed = false): void {
    if (resetDismissed) this.state.mentionDismissed = false;
    const next = findMention(text, caret);
    if (this.state.mentionDismissed || !next) {
      this.state.mention = null;
      this.state.mentionIndex = 0;
      return;
    }
    const previous = this.state.mention;
    if (
      !previous ||
      previous.start !== next.start ||
      previous.end !== next.end ||
      previous.query !== next.query
    ) {
      this.state.mentionIndex = 0;
    }
    this.state.mention = next;
  }

  onComposerInput(text: string, caret: number): void {
    this.state.draft = text;
    this.state.slashDismissed = false;
    this.state.slashIndex = 0;
    this.refreshMention(text, caret, true);
  }

  onComposerKeyup(key: string, text: string, caret: number): void {
    this.state.draft = text;
    if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key)) this.refreshMention(text, caret);
  }

  onComposerClick(text: string, caret: number): void {
    this.state.draft = text;
    this.state.slashDismissed = false;
    this.state.slashIndex = 0;
    this.refreshMention(text, caret, true);
  }

  onComposerBlur(): void {
    this.state.mention = null;
    this.state.slashDismissed = true;
  }

  setMentionIndex(index: number): void {
    this.state.mentionIndex = index;
  }

  setSlashIndex(index: number): void {
    this.state.slashIndex = index;
  }

  cycleMention(delta: number): void {
    const count = mentionSuggestions(this.state).length;
    if (!count) return;
    this.state.mentionIndex = (activeMentionIndex(this.state) + delta + count) % count;
  }

  cycleSlash(delta: number): void {
    const count = slashSuggestions(this.state).length;
    if (!count) return;
    this.state.slashIndex = (activeSlashIndex(this.state) + delta + count) % count;
  }

  dismissMention(): void {
    this.state.mention = null;
    this.state.mentionDismissed = true;
  }

  dismissSlash(): void {
    this.state.slashDismissed = true;
  }

  /** Complete the highlighted slash command; page applies DOM caret/focus. */
  completeSlashCommand(command: SlashCommand): { value: string; caret: number } {
    this.state.draft = `/${command.name}`;
    this.state.slashDismissed = true;
    this.state.slashIndex = 0;
    this.state.mention = null;
    return { value: this.state.draft, caret: this.state.draft.length };
  }

  /** Apply a skill mention; `text` is the textarea's current value. */
  selectMention(text: string, skill?: SkillInfo): { value: string; caret: number } | null {
    const chosen = skill ?? mentionSuggestions(this.state)[activeMentionIndex(this.state)];
    if (!this.state.mention || !chosen) return null;
    const result = applySkillMention(text, this.state.mention, chosen.name);
    this.state.draft = result.value;
    this.state.mention = null;
    this.state.mentionIndex = 0;
    this.state.mentionDismissed = true;
    return result;
  }
}
