/*
 * Reactive Svelte shell around the plain ChatSession core.
 *
 * The $state fields are passed by reference into the core: core mutations
 * assign to the same reactive properties, so the page can bind directly to
 * `chat.draft`, `chat.selectedId`, etc., and read derived selectors as getters.
 */

import {
  ChatSession,
  activeMentionIndex,
  activeSlashIndex,
  chosenModel,
  composerPopup,
  createChatSessionState,
  SLASH_COMMANDS,
  hiddenConversationList,
  isBusy,
  mentionOpen,
  mentionSuggestions,
  modelProviders,
  selectedSummary,
  sidebarConversations,
  slashOpen,
  slashQuery,
  slashSuggestions,
  type ChatModel,
  type ChatSessionOptions,
  type MentionQuery,
  type SlashCommand
} from './chat-session.ts';
import type { ConversationSummary, ConversationView, SkillInfo } from '../types.ts';

export class ReactiveChatSession extends ChatSession {
  conversations = $state<ConversationSummary[]>([]);
  selectedId = $state<number | null>(null);
  view = $state<ConversationView | null>(null);
  loading = $state<boolean>(true);
  errorMessage = $state<string>('');
  streamError = $state<string>('');
  sending = $state<boolean>(false);
  forking = $state<boolean>(false);
  hiddenIds = $state<Set<number>>(new Set());
  chatModels = $state<ChatModel[]>([]);
  selectedModel = $state<string>('');
  thinkingLevel = $state<string>('');
  skills = $state<SkillInfo[]>([]);
  draft = $state<string>('');
  mention = $state<MentionQuery | null>(null);
  mentionIndex = $state<number>(0);
  mentionDismissed = $state<boolean>(false);
  slashIndex = $state<number>(0);
  slashDismissed = $state<boolean>(false);

  constructor(options: ChatSessionOptions = {}) {
    super(options);
    this.attach(this);
  }

  get selectedSummary(): ConversationSummary | null {
    return selectedSummary(this);
  }
  get sidebarConversations(): ConversationSummary[] {
    return sidebarConversations(this);
  }
  get hiddenList(): ConversationSummary[] {
    return hiddenConversationList(this);
  }
  get chosenModel(): ChatModel | undefined {
    return chosenModel(this);
  }
  get modelProviders(): Array<[string, string]> {
    return modelProviders(this);
  }
  get busy(): boolean {
    return isBusy(this);
  }
  get mentionSuggestions(): SkillInfo[] {
    return mentionSuggestions(this);
  }
  get mentionOpen(): boolean {
    return mentionOpen(this);
  }
  get activeMentionIndex(): number {
    return activeMentionIndex(this);
  }
  get slashQuery(): { query: string } | null {
    return slashQuery(this);
  }
  get slashSuggestions(): SlashCommand[] {
    return slashSuggestions(this);
  }
  get slashOpen(): boolean {
    return slashOpen(this);
  }
  get activeSlashIndex(): number {
    return activeSlashIndex(this);
  }
  get composerPopup(): { id: string; option: string } | null {
    return composerPopup(this);
  }
}

export { createChatSessionState, SLASH_COMMANDS };
export type {
  ChatModel,
  ChatSessionOptions,
  ChatSessionState,
  MentionQuery,
  SlashCommand,
  SlashCommandResult,
  SlashUiAction,
  StorageLike
} from './chat-session.ts';
