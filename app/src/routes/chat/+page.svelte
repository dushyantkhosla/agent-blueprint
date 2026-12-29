<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { goto } from '$app/navigation';
  import {
    Archive,
    ArrowDown,
    ArrowUp,
    AudioLines,
    Bot,
    Brain,
    BookOpen,
    Check,
    ChevronDown,
    ChevronRight,
    Copy,
    Download,
    Eye,
    EyeOff,
    FileText,
    GitFork,
    LoaderCircle,
    LogOut,
    Monitor,
    Moon,
    Plus,
    RefreshCw,
    RotateCcw,
    Settings,
    Sparkles,
    Square,
    Sun,
    Wrench
  } from '@lucide/svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { Badge } from '$lib/components/ui/badge';
  import { Button } from '$lib/components/ui/button';
  import Dialog from '$lib/components/AppDialog.svelte';
  import * as Collapsible from '$lib/components/ui/collapsible';
  import * as ContextMenu from '$lib/components/ui/context-menu';
  import * as DropdownMenu from '$lib/components/ui/dropdown-menu';
  import * as InputGroup from '$lib/components/ui/input-group';
  import * as MessageUI from '$lib/components/ui/message';
  import * as Bubble from '$lib/components/ui/bubble';
  import * as Trace from '$lib/components/ui/trace';
  import * as Select from '$lib/components/ui/select';
  import * as ToggleGroup from '$lib/components/ui/toggle-group';
  import ScrollArea from '$lib/components/AppScrollArea.svelte';
  import { Separator } from '$lib/components/ui/separator';
  import * as Sidebar from '$lib/components/ui/sidebar';
  import Sheet from '$lib/components/AppSheet.svelte';
  import { cn, formatBytes, formatTime } from '$lib/utils';
  import type { Palette } from '$lib/palette';
  import { assistantMessageStats, blocks, messageText, runFailureUserMessage, userMessageText } from '$lib/chat-messages';
  import { splitVoiceReply } from '$lib/voice-reply';
  import { applySkillMention, filterSkillMentions, findMention, type MentionQuery } from '$lib/skill-mention';
  import { SLASH_COMMANDS, filterSlashCommands, findSlashQuery, parseSlashCommand, type SlashCommand } from '$lib/slash-commands';
  import { readStoredModelSelection, storeModelSelection } from '$lib/model-selection';
  import {
    VOICE_CONTINUATION_KIND,
    voiceContinuationEntryText
  } from '$lib/voice/continuation-entry';
  import { theme, type ThemePreference } from '$lib/theme.svelte';
  import {
    hiddenConversations as hiddenConversationSummaries,
    readHiddenConversationIds,
    storeHiddenConversationIds,
    visibleConversations,
    withHiddenId,
    withoutHiddenId
  } from '$lib/hidden-conversations';
  import type {
    ArtifactInfo,
    ContentBlock,
    ConversationSummary,
    ConversationView,
    EntryRecord,
    MemoryItem,
    Message,
    SkillInfo
  } from '$lib/types';

  const sidebar = Sidebar.useSidebar();

  type LiveState = {
    run?: unknown;
    generation?: { attempt?: number; message?: Message; retry?: { error?: string; at?: number } };
    tools?: Array<{
      callId: string;
      name: string;
      status: string;
      output?: string;
      droppedBytes?: number;
      details?: unknown;
    }>;
    nestedTools?: Array<{ callId: string; name: string; status: string }>;
    compactions?: Array<{ trigger: string; attempt: number; blocking?: boolean }>;
    compactionFailure?: { trigger: string; error: string };
    runFailure?: { reason: string; detail?: string };
  };

  type InboxItem = {
    id: number;
    mode: 'steer' | 'followUp' | 'write';
    content?: unknown;
  };

  type ChatModel = { provider: string; providerName: string; id: string; name: string; thinkingLevels: string[] };

  let conversations = $state<ConversationSummary[]>([]);
  let selectedId = $state<number | null>(null);
  let view = $state<ConversationView | null>(null);
  let memory = $state<MemoryItem[]>([]);
  let health = $state<{ agent: string; provider?: string; model: string } | null>(null);
  let chatModels = $state<ChatModel[]>([]);
  let selectedModel = $state('');
  let thinkingLevel = $state('');
  let artifacts = $state<ArtifactInfo[]>([]);
  let loading = $state(true);
  let sending = $state(false);
  let forking = $state(false);
  let errorMessage = $state('');
  let streamError = $state('');
  let draft = $state('');
  let recentChatsOpen = $state(true);
  let settingsOpen = $state(false);
  let hiddenIds = $state<Set<number>>(new Set());
  let hiddenConversationsOpen = $state(false);
  let artifactsOpen = $state(false);
  let artifactsLoading = $state(false);
  let memoryOpen = $state(false);
  let skillsOpen = $state(false);
  let skills = $state<SkillInfo[]>([]);
  let skillsLoading = $state(false);
  let helpOpen = $state(false);
  let modelMenuOpen = $state(false);
  let composerInput = $state<HTMLTextAreaElement | null>(null);
  let mention = $state<MentionQuery | null>(null);
  let mentionIndex = $state(0);
  let mentionDismissed = $state(false);
  let slashIndex = $state(0);
  let slashDismissed = $state(false);
  // Tool calls, results, and reasoning are noise for most turns: hidden by
  // default, toggleable (and persisted) from the sidebar.
  const SHOW_TOOL_DETAILS_KEY = 'agent.chat.showToolDetails';
  let showToolDetails = $state(false);
  let copiedKey = $state<string | null>(null);
  let copyTimer: ReturnType<typeof setTimeout> | undefined;
  let atBottom = $state(true);
  let composerBox = $state<HTMLDivElement>();
  // Touch keyboards use Return for newlines; keep Enter-to-send for physical keyboards.
  let coarsePointer = $state(false);

  function toggleToolDetails() {
    showToolDetails = !showToolDetails;
    try {
      localStorage.setItem(SHOW_TOOL_DETAILS_KEY, showToolDetails ? '1' : '0');
    } catch {
      // Storage unavailable; choice still applies for this session.
    }
  }

  function hideConversation(id: number) {
    hiddenIds = withHiddenId(hiddenIds, id);
    storeHiddenConversationIds(hiddenIds);
  }

  function unhideConversation(id: number) {
    hiddenIds = withoutHiddenId(hiddenIds, id);
    storeHiddenConversationIds(hiddenIds);
  }

  function unhideAllConversations() {
    hiddenIds = new Set();
    storeHiddenConversationIds(hiddenIds);
  }

  async function openHiddenConversations() {
    sidebar.setOpenMobile(false);
    await tick();
    hiddenConversationsOpen = true;
  }

  // In icon-collapsed mode the settings panel can't render inline, so the
  // Settings button first expands the sidebar, then opens the panel.
  function toggleSettings() {
    if (!sidebar.isMobile && sidebar.state === 'collapsed') {
      sidebar.setOpen(true);
      settingsOpen = true;
      return;
    }
    settingsOpen = !settingsOpen;
  }

  let eventSource: EventSource | null = null;

  const themeOptions: Array<{ value: ThemePreference; label: string; icon: typeof Sun }> = [
    { value: 'light', label: 'Light', icon: Sun },
    { value: 'dark', label: 'Dark', icon: Moon },
    { value: 'system', label: 'System', icon: Monitor }
  ];
  const paletteOptions: Array<{ value: Palette; label: string }> = [
    { value: 'catppuccin', label: 'Catppuccin' },
    { value: 'claude', label: 'Claude' },
    { value: 'neo-brutalism', label: 'Neo Brutalism' },
    { value: 'starry-night', label: 'Starry Night' },
    { value: 'soft-pop', label: 'Soft Pop' }
  ];
  let messagesEl: HTMLDivElement | undefined = $state();
  let wasBusy = false;

  const selectedSummary = $derived(conversations.find((c) => c.id === selectedId) ?? null);
  const sidebarConversations = $derived(visibleConversations(conversations, hiddenIds));
  const hiddenList = $derived(hiddenConversationSummaries(conversations, hiddenIds));
  const chosenModel = $derived(chatModels.find((model) => `${model.provider}:${model.id}` === selectedModel));
  const modelProviders = $derived(
    Array.from(new Map(chatModels.map((model) => [model.provider, model.providerName])).entries())
  );
  const entries = $derived(view?.entries ?? []);
  const live = $derived((view?.docs?.['pi.live'] ?? {}) as LiveState);
  const busy = $derived(Boolean(live.run));
  const liveMessage = $derived((live.generation?.message ?? null) as Message | null);
  const liveTools = $derived(Array.isArray(live.tools) ? live.tools : []);
  const compactions = $derived(Array.isArray(live.compactions) ? live.compactions : []);
  const compactionFailure = $derived(live.compactionFailure ?? null);
  const runFailure = $derived(live.runFailure ?? null);
  const inboxItems = $derived(
    Array.isArray((view?.docs?.['pi.inbox'] as { items?: unknown } | undefined)?.items)
      ? ((view!.docs['pi.inbox'].items as InboxItem[]) ?? [])
      : []
  );
  const visibleEntries = $derived(entries.filter((entry) => entry.kind !== 'pi.system'));
  const mentionSuggestions = $derived(
    mention && !mentionDismissed ? filterSkillMentions(skills, mention.query) : []
  );
  const mentionOpen = $derived(mention !== null && !mentionDismissed && mentionSuggestions.length > 0);
  const activeMentionIndex = $derived(
    mentionSuggestions.length ? Math.min(mentionIndex, mentionSuggestions.length - 1) : 0
  );
  const slashQuery = $derived(findSlashQuery(draft));
  const slashSuggestions = $derived(
    slashQuery && !slashDismissed ? filterSlashCommands(slashQuery.query) : []
  );
  const slashOpen = $derived(slashQuery !== null && !slashDismissed && slashSuggestions.length > 0);
  const activeSlashIndex = $derived(
    slashSuggestions.length ? Math.min(slashIndex, slashSuggestions.length - 1) : 0
  );
  const composerPopup = $derived(
    slashOpen
      ? { id: 'slash-command-listbox', option: `slash-command-${activeSlashIndex}` }
      : mentionOpen
        ? { id: 'skill-mention-listbox', option: `skill-mention-${activeMentionIndex}` }
        : null
  );
  const showJumpToLatest = $derived(
    !atBottom && (Boolean(liveMessage) || busy || visibleEntries.length > 0)
  );

  $effect(() => {
    // Follow streaming updates only while the reader is at the live edge.
    view?.entries.length;
    liveMessage;
    liveTools.length;
    busy;
    tick().then(() => {
      if (atBottom && messagesEl) messagesEl.scrollTop = messagesEl.scrollHeight;
    });
  });

  $effect(() => {
    // Grow the composer with its content, like a chat prompt box.
    draft;
    const el = composerBox?.querySelector('textarea');
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 192)}px`;
  });

  $effect(() => {
    const isBusy = busy;
    if (isBusy !== wasBusy) {
      wasBusy = isBusy;
      if (!isBusy) {
        void refreshConversations();
        void refreshMemory();
      }
    }
  });

  onMount(() => {
    try {
      showToolDetails = localStorage.getItem(SHOW_TOOL_DETAILS_KEY) === '1';
    } catch {
      showToolDetails = false;
    }
    hiddenIds = readHiddenConversationIds();
    const pointerQuery = window.matchMedia('(pointer: coarse)');
    coarsePointer = pointerQuery.matches;
    const onPointerChange = (event: MediaQueryListEvent) => {
      coarsePointer = event.matches;
    };
    pointerQuery.addEventListener('change', onPointerChange);
    void bootstrap();
    return () => {
      pointerQuery.removeEventListener('change', onPointerChange);
      closeStream();
      clearTimeout(copyTimer);
    };
  });

  async function bootstrap() {
    await Promise.all([loadHealth(), loadChatModels(), refreshConversations(), refreshMemory(), refreshSkills()]);
    loading = false;
    if (conversations.length === 0) {
      await newConversation();
      return;
    }
    let saved = Number.NaN;
    try {
      saved = Number(localStorage.getItem('agent.selectedConversation'));
    } catch {
      saved = Number.NaN;
    }
    const target = conversations.find((c) => c.id === saved) ?? conversations[0];
    // Opening a hidden chat brings it back to Recent chats.
    if (hiddenIds.has(target.id)) unhideConversation(target.id);
    selectConversation(target.id);
  }

  async function api<T>(url: string, init?: RequestInit): Promise<T> {
    const response = await fetch(url, init);
    const data = (await response.json().catch(() => ({}))) as T & { error?: string };
    if (!response.ok) throw new Error(data.error ?? `Request failed (${response.status})`);
    return data;
  }

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }

  async function loadHealth() {
    try {
      health = await api<{ agent: string; provider?: string; model: string }>('/api/health');
    } catch {
      // Header falls back to defaults.
    }
  }

  async function loadChatModels() {
    try {
      const data = await api<{ models: ChatModel[]; defaultModel: { provider: string; modelId: string } }>('/api/chat-models');
      chatModels = data.models;
      const stored = readStoredModelSelection();
      const storedModel = stored
        ? chatModels.find((model) => `${model.provider}:${model.id}` === stored.model)
        : undefined;
      const initial = storedModel ?? chatModels.find(
        (model) => model.provider === data.defaultModel.provider && model.id === data.defaultModel.modelId
      );
      if (initial) {
        selectedModel = `${initial.provider}:${initial.id}`;
        thinkingLevel = stored && storedModel && initial.thinkingLevels.includes(stored.thinkingLevel)
          ? stored.thinkingLevel
          : initial.thinkingLevels.includes('high')
            ? 'high'
            : initial.thinkingLevels[0];
      }
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  function persistModelSelection() {
    if (!selectedModel || !thinkingLevel) return;
    storeModelSelection({ model: selectedModel, thinkingLevel });
  }

  function changeModel(value: string) {
    selectedModel = value;
    const model = chatModels.find((item) => `${item.provider}:${item.id}` === value);
    if (model && !model.thinkingLevels.includes(thinkingLevel)) {
      thinkingLevel = model.thinkingLevels.includes('high') ? 'high' : model.thinkingLevels[0];
    }
    persistModelSelection();
  }

  function changeThinkingLevel(value: string) {
    thinkingLevel = value;
    persistModelSelection();
  }

  async function refreshConversations() {
    try {
      const data = await api<{ conversations: ConversationSummary[] }>('/api/conversations');
      conversations = data.conversations;
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function refreshMemory() {
    try {
      const data = await api<{ items: MemoryItem[] }>('/api/memory');
      memory = data.items;
    } catch {
      // Non-fatal.
    }
  }

  function closeStream() {
    eventSource?.close();
    eventSource = null;
    streamError = '';
  }

  function connectStream(id: number) {
    closeStream();
    const source = new EventSource(`/api/conversations/${id}/stream`);
    eventSource = source;

    source.addEventListener('snapshot', (event) => {
      if (selectedId !== id) return;
      const payload = parseEvent(event);
      if (payload?.value) {
        view = payload.value as ConversationView;
        streamError = '';
      }
    });
    source.addEventListener('update', (event) => {
      if (selectedId !== id) return;
      const payload = parseEvent(event);
      if (payload?.value) {
        view = payload.value as ConversationView;
        streamError = '';
      }
    });
    source.addEventListener('stream_error', (event) => {
      const payload = parseEvent(event);
      streamError = payload?.error ?? 'Stream error';
    });
    source.onerror = () => {
      if (selectedId === id) streamError = 'Connection interrupted — reconnecting…';
    };
  }

  function parseEvent(event: Event): any | null {
    const data = (event as MessageEvent).data;
    if (!data) return null;
    try {
      return JSON.parse(data);
    } catch {
      return null;
    }
  }

  function selectConversation(id: number) {
    selectedId = id;
    view = null;
    streamError = '';
    atBottom = true;
    try {
      localStorage.setItem('agent.selectedConversation', String(id));
    } catch {
      // Storage unavailable; selection still applies for this session.
    }
    connectStream(id);
    sidebar.setOpenMobile(false);
    void refreshMemory();
  }

  async function newConversation() {
    errorMessage = '';
    try {
      const data = await api<{ id: number }>('/api/conversations', { method: 'POST' });
      await refreshConversations();
      selectConversation(data.id);
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function forkConversation(at: number) {
    const id = selectedId;
    if (!id || forking) return;
    forking = true;
    errorMessage = '';
    try {
      const data = await api<{ id: number }>(`/api/conversations/${id}/fork`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ at })
      });
      await refreshConversations();
      selectConversation(data.id);
    } catch (error) {
      errorMessage = errorText(error);
    } finally {
      forking = false;
    }
  }

  async function sendMessage() {
    const command = parseSlashCommand(draft);
    if (command) {
      const known = SLASH_COMMANDS.find((item) => item.name === command.name);
      if (known) {
        await runSlashCommand(known, command.args);
        return;
      }
    }
    const content = draft.trim();
    if (!content || !selectedId || sending || busy || !chosenModel || !thinkingLevel) return;
    errorMessage = '';
    sending = true;
    try {
      await api(`/api/conversations/${selectedId}/messages`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          content,
          model: { provider: chosenModel.provider, id: chosenModel.id },
          thinkingLevel,
          requestId: crypto.randomUUID()
        })
      });
      draft = '';
      mention = null;
      mentionIndex = 0;
      mentionDismissed = false;
      slashIndex = 0;
      slashDismissed = false;
      atBottom = true;
      tick().then(() => {
        scrollToBottom();
        composerBox?.querySelector('textarea')?.focus();
      });
      setTimeout(() => void refreshConversations(), 800);
    } catch (error) {
      errorMessage = errorText(error);
    } finally {
      sending = false;
    }
  }

  function refreshMention(resetDismissed = false) {
    const el = composerInput;
    if (!el) {
      mention = null;
      return;
    }
    if (resetDismissed) mentionDismissed = false;
    const next = findMention(el.value, el.selectionStart ?? el.value.length);
    if (mentionDismissed || !next) {
      mention = null;
      mentionIndex = 0;
      return;
    }
    if (!mention || mention.start !== next.start || mention.end !== next.end || mention.query !== next.query) {
      mentionIndex = 0;
    }
    mention = next;
  }

  function onComposerInput() {
    slashDismissed = false;
    slashIndex = 0;
    refreshMention(true);
  }

  function onComposerKeyup(event: KeyboardEvent) {
    if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) refreshMention();
  }

  function cycleMention(delta: number) {
    const count = mentionSuggestions.length;
    if (!count) return;
    mentionIndex = (activeMentionIndex + delta + count) % count;
  }

  function cycleSlash(delta: number) {
    const count = slashSuggestions.length;
    if (!count) return;
    slashIndex = (activeSlashIndex + delta + count) % count;
  }

  function completeSlashCommand(command: SlashCommand) {
    draft = `/${command.name}`;
    slashDismissed = true;
    slashIndex = 0;
    mention = null;
    void tick().then(() => {
      composerInput?.focus();
      const caret = draft.length;
      composerInput?.setSelectionRange(caret, caret);
    });
  }

  function focusComposer() {
    void tick().then(() => composerInput?.focus());
  }

  async function runSlashCommand(command: SlashCommand, args = '') {
    slashDismissed = true;
    slashIndex = 0;
    if (args.trim()) {
      errorMessage = `/${command.name} does not take arguments.`;
      return;
    }
    draft = '';
    mention = null;
    mentionIndex = 0;
    mentionDismissed = false;
    errorMessage = '';
    switch (command.name) {
      case 'new':
        await newConversation();
        focusComposer();
        break;
      case 'compact':
        await compactNow();
        focusComposer();
        break;
      case 'stop':
        if (busy) await abortRun();
        focusComposer();
        break;
      case 'model':
        if (!selectedModel) errorMessage = 'No models available.';
        else modelMenuOpen = true;
        break;
      case 'help':
        helpOpen = true;
        break;
    }
  }

  function selectMention(skill?: SkillInfo) {
    const chosen = skill ?? mentionSuggestions[activeMentionIndex];
    if (!mention || !chosen || !composerInput) return;
    const result = applySkillMention(composerInput.value, mention, chosen.name);
    draft = result.value;
    mention = null;
    mentionIndex = 0;
    mentionDismissed = true;
    void tick().then(() => {
      composerInput?.focus();
      composerInput?.setSelectionRange(result.caret, result.caret);
    });
  }

  function onComposerKeydown(event: KeyboardEvent) {
    if (event.isComposing) return;
    if (slashOpen) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        cycleSlash(1);
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        cycleSlash(-1);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        slashDismissed = true;
        return;
      }
      const command = slashSuggestions[activeSlashIndex];
      if (command && event.key === 'Tab') {
        event.preventDefault();
        completeSlashCommand(command);
        return;
      }
      if (command && event.key === 'Enter' && !event.shiftKey && !event.ctrlKey && !event.metaKey) {
        event.preventDefault();
        void runSlashCommand(command);
        return;
      }
    }
    if (mentionOpen) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        cycleMention(1);
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        cycleMention(-1);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        mention = null;
        mentionDismissed = true;
        return;
      }
      if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey && !event.ctrlKey && !event.metaKey)) {
        event.preventDefault();
        selectMention();
        return;
      }
    }
    if (event.key !== 'Enter' || event.shiftKey) return;
    // Touch devices: Return always inserts a newline; Ctrl/Cmd+Enter still sends.
    if (coarsePointer && !event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    void sendMessage();
  }

  async function abortRun() {
    if (!selectedId) return;
    try {
      await api(`/api/conversations/${selectedId}/abort`, { method: 'POST' });
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function compactNow() {
    if (!selectedId) return;
    errorMessage = '';
    try {
      await api(`/api/conversations/${selectedId}/compact`, { method: 'POST' });
      memoryOpen = false;
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function refreshArtifacts() {
    artifactsLoading = true;
    try {
      const data = await api<{ artifacts: ArtifactInfo[] }>('/api/artifacts');
      artifacts = data.artifacts;
    } catch (error) {
      errorMessage = errorText(error);
    } finally {
      artifactsLoading = false;
    }
  }

  async function openArtifacts() {
    sidebar.setOpenMobile(false);
    await tick();
    artifactsOpen = true;
    void refreshArtifacts();
  }

  async function openMemory() {
    sidebar.setOpenMobile(false);
    await tick();
    void refreshMemory();
    memoryOpen = true;
  }

  async function refreshSkills() {
    skillsLoading = true;
    try {
      const data = await api<{ skills: SkillInfo[] }>('/api/skills');
      skills = data.skills;
    } catch (error) {
      errorMessage = errorText(error);
    } finally {
      skillsLoading = false;
    }
  }

  async function openSkills() {
    sidebar.setOpenMobile(false);
    await tick();
    void refreshSkills();
    skillsOpen = true;
  }

  function artifactUrl(path: string, inline = false): string {
    const encoded = path.split('/').map(encodeURIComponent).join('/');
    return `/api/artifacts/${encoded}${inline ? '?inline=1' : ''}`;
  }

  async function logout() {
    try {
      await fetch('/api/auth/logout', { method: 'POST' });
    } finally {
      window.location.href = '/login';
    }
  }

  function useSuggestion(text: string) {
    draft = text;
    mention = null;
    mentionIndex = 0;
    mentionDismissed = false;
    slashIndex = 0;
    slashDismissed = false;
    composerBox?.querySelector('textarea')?.focus();
  }

  async function copyText(key: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      copiedKey = key;
      clearTimeout(copyTimer);
      copyTimer = setTimeout(() => (copiedKey = null), 2000);
    } catch {
      // Clipboard unavailable; ignore.
    }
  }

  /* ----------------------------- scroll helpers ----------------------------- */

  function handleTranscriptScroll(event: Event) {
    const el = event.currentTarget as HTMLDivElement;
    atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }

  function scrollToBottom(smooth = false) {
    atBottom = true;
    const el = messagesEl;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
  }

  /* ----------------------------- message helpers ---------------------------- */

  function messageThinking(message: Message | undefined): string {
    return blocks(message)
      .filter((block) => block.type === 'thinking')
      .map((block) => block.thinking ?? '')
      .join('\n')
      .trim();
  }

  function toolCalls(message: Message | undefined): ContentBlock[] {
    return blocks(message).filter((block) => block.type === 'toolCall');
  }

  function briefArgs(value: unknown): string {
    if (value === undefined) return '';
    try {
      const text = JSON.stringify(value);
      return text.length > 140 ? `${text.slice(0, 137)}…` : text;
    } catch {
      return '';
    }
  }

  function inboxText(item: InboxItem): string {
    const content = item.content;
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) {
      return content
        .map((part) => (part && typeof part === 'object' && 'text' in part ? String((part as { text: string }).text) : ''))
        .join(' ');
    }
    return typeof content === 'object' && content !== null ? JSON.stringify(content) : '';
  }

  function toolResultText(message: Message | undefined): string {
    return messageText(message) || (message ? JSON.stringify(message) : '');
  }
</script>

<svelte:head>
  <title>{health?.agent ?? 'Agent'} · Chat</title>
</svelte:head>

{#snippet conversationList()}
  <div class="px-2 pb-2">
    {#if sidebarConversations.length === 0}
      <p class="px-2 py-6 text-center text-xs text-muted-foreground">
        {conversations.length === 0 ? 'No conversations yet.' : 'All conversations are hidden.'}
      </p>
    {/if}
    <div class="flex flex-col gap-0.5">
      {#each sidebarConversations as conversation (conversation.id)}
        <ContextMenu.Root>
          <ContextMenu.Trigger
            class={cn(
              'group relative flex items-center rounded-lg transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              conversation.id === selectedId && 'bg-accent'
            )}
          >
            <button
              type="button"
              class="flex min-w-0 flex-1 items-center gap-2 px-2.5 py-2 text-left text-sm"
              onclick={() => selectConversation(conversation.id)}
              title={formatTime(conversation.updatedAt) || undefined}
            >
              {#if conversation.parentId}
                <GitFork class="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-label="Forked conversation" />
              {/if}
              <span class="truncate">{conversation.title === 'New conversation' ? 'Untitled chat' : conversation.title}</span>
            </button>
            <button
              type="button"
              class="mr-1.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground opacity-0 transition hover:bg-accent hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100 [@media(pointer:coarse)]:opacity-100"
              onclick={() => hideConversation(conversation.id)}
              aria-label={`Hide ${conversation.title} from recent chats`}
              title="Hide from recent chats"
            >
              <EyeOff class="h-4 w-4" />
            </button>
          </ContextMenu.Trigger>
          <ContextMenu.Content>
            <ContextMenu.Item onclick={() => hideConversation(conversation.id)}>
              <EyeOff class="h-4 w-4" /> Hide from recent chats
            </ContextMenu.Item>
          </ContextMenu.Content>
        </ContextMenu.Root>
      {/each}
    </div>
  </div>
{/snippet}

{#snippet sidebarContent()}
  <Sidebar.Header>
    <Sidebar.Menu>
      <Sidebar.MenuItem>
        <Sidebar.MenuButton
          size="lg"
          tooltipContent={health?.agent ?? 'Assistant'}
          onclick={() => {
            if (!sidebar.isMobile && sidebar.state === 'collapsed') sidebar.setOpen(true);
          }}
        >
          <Bot class="text-primary" aria-hidden="true" />
          <span class="truncate font-semibold tracking-tight">{health?.agent ?? 'Assistant'}</span>
        </Sidebar.MenuButton>
      </Sidebar.MenuItem>
    </Sidebar.Menu>
  </Sidebar.Header>

  <Sidebar.Content>
    <Sidebar.Group>
      <Sidebar.GroupContent>
        <Sidebar.Menu>
          <Sidebar.MenuItem>
            <Sidebar.MenuButton tooltipContent="New conversation" onclick={() => void newConversation()}>
              <Plus /> New conversation
            </Sidebar.MenuButton>
          </Sidebar.MenuItem>
          <Sidebar.MenuItem>
            <Sidebar.MenuButton tooltipContent="Voice" onclick={() => void goto('/voice')}>
              <AudioLines /> Voice
            </Sidebar.MenuButton>
          </Sidebar.MenuItem>
          <Sidebar.MenuItem>
            <Sidebar.MenuButton tooltipContent="Artifacts" onclick={() => void openArtifacts()}>
              <FileText /> Artifacts
            </Sidebar.MenuButton>
          </Sidebar.MenuItem>
          <Sidebar.MenuItem>
            <Sidebar.MenuButton tooltipContent="Memory" onclick={() => void openMemory()}>
              <Brain /> Memory
            </Sidebar.MenuButton>
            <Sidebar.MenuBadge>{memory.length}</Sidebar.MenuBadge>
          </Sidebar.MenuItem>
          <Sidebar.MenuItem>
            <Sidebar.MenuButton tooltipContent="Skills" onclick={() => void openSkills()}>
              <BookOpen /> Skills
            </Sidebar.MenuButton>
            <Sidebar.MenuBadge>{skills.length}</Sidebar.MenuBadge>
          </Sidebar.MenuItem>
        </Sidebar.Menu>
      </Sidebar.GroupContent>
    </Sidebar.Group>

    <!-- Chat titles have no icons, so the list hides in icon-collapsed mode. -->
    <Collapsible.Root bind:open={recentChatsOpen} class="group-data-[collapsible=icon]:hidden">
      <Collapsible.Trigger class="flex w-full items-center gap-2 px-4 py-2 text-left text-xs font-medium text-muted-foreground hover:text-foreground">
        <ChevronRight class={cn('h-3.5 w-3.5 transition-transform', recentChatsOpen && 'rotate-90')} />
        Recent chats
      </Collapsible.Trigger>
      <Collapsible.Content>
        {@render conversationList()}
      </Collapsible.Content>
    </Collapsible.Root>
  </Sidebar.Content>

  <Sidebar.Footer>
    <Collapsible.Root bind:open={settingsOpen} class="border-t border-sidebar-border">
      <Collapsible.Content class="scroll-thin max-h-[50dvh] overflow-y-auto group-data-[collapsible=icon]:hidden">
        <div class="flex flex-col gap-4 px-4 pb-3 pt-4">
          <div class="flex flex-col gap-1.5">
            <span class="text-xs font-medium text-muted-foreground">Color theme</span>
            <Select.Root type="single" items={paletteOptions} value={theme.palette} onValueChange={(value) => theme.setPalette(value)}>
              <Select.Trigger class="w-full" aria-label="Color theme">
                <Select.Value placeholder="Select a theme" />
              </Select.Trigger>
              <Select.Content>
                <Select.Group>
                  {#each paletteOptions as option (option.value)}
                    <Select.Item value={option.value} label={option.label}>{option.label}</Select.Item>
                  {/each}
                </Select.Group>
              </Select.Content>
            </Select.Root>
          </div>
          <fieldset>
            <legend class="mb-1.5 text-xs font-medium text-muted-foreground">Appearance</legend>
            <ToggleGroup.Root
              type="single"
              size="sm"
              class="w-full"
              bind:value={() => theme.preference, (value) => {
                if (value === 'light' || value === 'dark' || value === 'system') theme.setPreference(value);
              }}
            >
            {#each themeOptions as option (option.value)}
              <ToggleGroup.Item value={option.value} class="flex-1">
                <option.icon class="h-3.5 w-3.5" /> {option.label}
              </ToggleGroup.Item>
            {/each}
            </ToggleGroup.Root>
          </fieldset>
          <div class="flex flex-col gap-1">
            <Button variant="ghost" class="w-full justify-start" aria-pressed={showToolDetails} onclick={toggleToolDetails}>
              {#if showToolDetails}<EyeOff class="h-4 w-4" />{:else}<Eye class="h-4 w-4" />{/if}
              {showToolDetails ? 'Hide tool details' : 'Show tool details'}
            </Button>
            <Button variant="ghost" class="w-full justify-start" onclick={() => void openHiddenConversations()}>
              <Archive class="h-4 w-4" />
              <span class="flex-1 text-left">Hidden conversations</span>
              {#if hiddenList.length > 0}<Badge variant="secondary">{hiddenList.length}</Badge>{/if}
            </Button>
            <Button variant="ghost" class="w-full justify-start" onclick={() => void logout()}>
              <LogOut class="h-4 w-4" /> Sign out
            </Button>
          </div>
        </div>
      </Collapsible.Content>
      <Sidebar.Menu class="px-2 py-2">
        <Sidebar.MenuItem>
          <Sidebar.MenuButton tooltipContent="Settings" isActive={settingsOpen} onclick={toggleSettings}>
            <Settings />
            <span class="flex-1">Settings</span>
            <ChevronRight class={cn('h-4 w-4 transition-transform group-data-[collapsible=icon]:hidden', settingsOpen && '-rotate-90')} />
          </Sidebar.MenuButton>
        </Sidebar.MenuItem>
      </Sidebar.Menu>
    </Collapsible.Root>
  </Sidebar.Footer>
{/snippet}

{#snippet assistantMessage(message: Message, streaming: boolean)}
  {@const text = messageText(message)}
  {@const reply = splitVoiceReply(text)}
  {@const thinking = messageThinking(message)}
  {@const calls = toolCalls(message)}
  {@const stats = assistantMessageStats(message, chatModels)}
  <div class="min-w-0 space-y-3">
    {#if showToolDetails && thinking}
      <Trace.Root>
        <Trace.Collapsible>
          <Trace.CollapsibleTrigger>
            <Trace.Line>
              <Trace.Icon><Brain /></Trace.Icon>
              <Trace.Title>Reasoning</Trace.Title>
            </Trace.Line>
          </Trace.CollapsibleTrigger>
          <Trace.CollapsibleContent class="whitespace-pre-wrap font-mono text-xs">{thinking}</Trace.CollapsibleContent>
        </Trace.Collapsible>
      </Trace.Root>
    {/if}

    {#if reply.gist !== null}
      <div class="rounded-xl border border-primary/25 bg-primary/5 px-3.5 py-2.5">
        <div class="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-primary">
          <AudioLines class="h-3 w-3" /> Spoken
        </div>
        <div class={cn('claude-prose font-medium', streaming && 'opacity-95')}>
          <Markdown content={reply.gist} />
        </div>
      </div>
      {#if reply.detail}
        <div class={cn('claude-prose', streaming && 'opacity-95')}>
          <Markdown content={reply.detail} />
        </div>
      {/if}
    {:else if reply.detail}
      <div class={cn('claude-prose', streaming && 'opacity-95')}>
        <Markdown content={reply.detail} />
      </div>
    {/if}

    {#if showToolDetails && calls.length > 0}
      <div class="flex flex-col gap-1.5">
        {#each calls as call, index (index)}
          <div class="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
            <Wrench class="h-3.5 w-3.5 shrink-0" />
            <span class="shrink-0 font-mono font-medium text-foreground/80">{call.name}</span>
            {#if call.arguments !== undefined}
              <span class="truncate font-mono text-[11px]">{briefArgs(call.arguments)}</span>
            {/if}
          </div>
        {/each}
      </div>
    {/if}

    {#if showToolDetails && message.errorMessage}
      <p class="text-xs text-destructive">{message.errorMessage}</p>
    {/if}

    {#if streaming}
      <div class="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        <LoaderCircle class="h-3 w-3 animate-spin" /> Streaming…
      </div>
    {/if}

    {#if !text && !thinking && calls.length === 0 && !streaming && !message.errorMessage}
      <p class="text-xs italic text-muted-foreground">(empty response)</p>
    {/if}

    {#if stats}
      <div class="text-[11px] tracking-wide text-muted-foreground/80" aria-label="Response details">
        {stats}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet renderEntry(entry: EntryRecord)}
  {@const message = entry.model?.[0]}
  {#if entry.kind === 'pi.compaction'}
    <div class="flex items-center gap-3 py-1 text-[11px] text-muted-foreground">
      <Separator class="flex-1" />
      <span class="flex items-center gap-1.5">
        <Sparkles class="h-3.5 w-3.5" /> Context compacted · raw history kept searchable
      </span>
      <Separator class="flex-1" />
    </div>
  {:else if entry.kind === 'pi.reset'}
    <div class="flex items-center gap-3 text-[11px] uppercase tracking-wide text-muted-foreground">
      <Separator class="flex-1" /> New context <Separator class="flex-1" />
    </div>
  {:else if entry.kind === VOICE_CONTINUATION_KIND}
    <div class="flex justify-end">
      <div
        class="flex max-w-[85%] items-start gap-2 rounded-2xl bg-muted px-4 py-2.5 text-[15px] leading-relaxed"
      >
        <AudioLines class="mt-1 h-4 w-4 shrink-0 text-muted-foreground" />
        <div class="whitespace-pre-wrap break-words">{voiceContinuationEntryText(entry)}</div>
      </div>
    </div>
  {:else if message?.role === 'user'}
    <MessageUI.Root align="end" class="group">
      <MessageUI.Content>
        <Bubble.Root align="end" variant="muted" class="max-w-[85%]">
          <Bubble.Content class="rounded-2xl px-4 py-2.5 text-[15px] leading-relaxed">
          <div class="whitespace-pre-wrap break-words">{userMessageText(message)}</div>
          </Bubble.Content>
        </Bubble.Root>
        <MessageUI.Footer class="px-0 opacity-60 transition sm:opacity-0 sm:group-hover:opacity-100 sm:focus-within:opacity-100">
          <button
            type="button"
            class="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-foreground"
            aria-label="Copy message"
            title="Copy message"
            onclick={() => void copyText(`entry-${entry.id}`, userMessageText(message))}
          >
            {#if copiedKey === `entry-${entry.id}`}
              <Check class="h-3.5 w-3.5" />
            {:else}
              <Copy class="h-3.5 w-3.5" />
            {/if}
          </button>
          <Button
            variant="ghost"
            size="icon-sm"
            class="h-7 w-7 text-muted-foreground"
            aria-label="Fork conversation from this message"
            title="Fork from this message"
            disabled={forking}
            onclick={() => void forkConversation(entry.id)}
          >
            <GitFork class="h-3.5 w-3.5" />
          </Button>
        </MessageUI.Footer>
      </MessageUI.Content>
    </MessageUI.Root>
  {:else if message?.role === 'assistant'}
    {#if showToolDetails || messageText(message) || (!messageThinking(message) && toolCalls(message).length === 0 && !message.errorMessage && message.stopReason !== 'error')}
      <MessageUI.Root class="group">
        <MessageUI.Content>
        {@render assistantMessage(message, false)}
        {#if messageText(message)}
          {@const reply = splitVoiceReply(messageText(message))}
          {@const copyContent =
            reply.gist && reply.detail
              ? `${reply.gist}\n\n${reply.detail}`
              : (reply.gist ?? reply.detail)}
          <MessageUI.Footer class="px-0 opacity-60 transition sm:opacity-0 sm:group-hover:opacity-100 sm:focus-within:opacity-100">
            <button
              type="button"
              class="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition hover:bg-accent hover:text-foreground"
              aria-label="Copy response"
              title="Copy response"
              onclick={() => void copyText(`entry-${entry.id}`, copyContent)}
            >
              {#if copiedKey === `entry-${entry.id}`}
                <Check class="h-3.5 w-3.5" />
              {:else}
                <Copy class="h-3.5 w-3.5" />
              {/if}
            </button>
          </MessageUI.Footer>
        {/if}
        </MessageUI.Content>
      </MessageUI.Root>
    {/if}
  {:else if message?.role === 'toolResult'}
    {#if showToolDetails}
      <Trace.Root>
        <Trace.Collapsible>
          <Trace.CollapsibleTrigger>
            <Trace.Line status={message.isError ? 'error' : undefined}>
              <Trace.Icon><Wrench /></Trace.Icon>
              <Trace.Title>{message.toolName ?? 'tool'} · {message.isError ? 'error' : 'result'}</Trace.Title>
            </Trace.Line>
          </Trace.CollapsibleTrigger>
          <Trace.CollapsibleContent>
            <pre class="scroll-thin max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{toolResultText(message)}</pre>
          </Trace.CollapsibleContent>
        </Trace.Collapsible>
      </Trace.Root>
    {/if}
  {:else}
    <div class="rounded-lg border border-dashed px-3 py-2 text-xs text-muted-foreground">
      {entry.kind}
    </div>
  {/if}
{/snippet}

<!-- Artifacts drawer -->
<Sheet bind:open={artifactsOpen} side="right" title="Artifacts" class="claude-theme max-w-lg">
  <div class="flex h-full min-h-0 flex-col">
    <div class="flex items-center justify-between border-b px-4 py-2">
      <p class="text-xs text-muted-foreground">
        Files written to <code class="rounded bg-muted px-1">/workspace/artifacts</code>
      </p>
      <Button variant="ghost" size="sm" onclick={() => void refreshArtifacts()} disabled={artifactsLoading}>
        <RefreshCw class={cn('h-3.5 w-3.5', artifactsLoading && 'animate-spin')} /> Refresh
      </Button>
    </div>
    <ScrollArea class="min-h-0 flex-1 p-3">
      {#if artifactsLoading && artifacts.length === 0}
        <div class="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
          <LoaderCircle class="h-4 w-4 animate-spin" /> Loading artifacts…
        </div>
      {:else if artifacts.length === 0}
        <div class="py-10 text-center text-sm text-muted-foreground">
          <FileText class="mx-auto mb-2 h-7 w-7 opacity-50" />
          No artifacts yet. Ask the agent to generate a PDF or report.
        </div>
      {:else}
        <ul class="space-y-2">
          {#each artifacts as artifact (artifact.path)}
            <li class="flex items-center gap-3 rounded-xl border bg-card p-3">
              <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-muted">
                <FileText class="h-4 w-4 text-muted-foreground" />
              </div>
              <div class="min-w-0 flex-1">
                <div class="truncate text-sm font-medium">{artifact.name}</div>
                <div class="truncate text-[11px] text-muted-foreground">
                  {artifact.path} · {formatBytes(artifact.size)} · {formatTime(artifact.modifiedAt)}
                </div>
              </div>
              <a
                href={artifactUrl(artifact.path, true)}
                target="_blank"
                rel="noreferrer"
                class="rounded-md p-2 text-muted-foreground transition hover:bg-accent hover:text-foreground"
                title="Open in new tab"
                aria-label={`Open ${artifact.name}`}
              >
                <FileText class="h-4 w-4" />
              </a>
              <a
                href={artifactUrl(artifact.path)}
                download={artifact.name}
                class="rounded-md p-2 text-muted-foreground transition hover:bg-accent hover:text-foreground"
                title="Download"
                aria-label={`Download ${artifact.name}`}
              >
                <Download class="h-4 w-4" />
              </a>
            </li>
          {/each}
        </ul>
      {/if}
    </ScrollArea>
  </div>
</Sheet>

<!-- Hidden conversations drawer -->
<Sheet bind:open={hiddenConversationsOpen} side="right" title="Hidden conversations" class="claude-theme max-w-md">
  {#snippet titleIcon()}
    <Archive class="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
  {/snippet}
  <div class="flex h-full min-h-0 flex-col">
    <div class="flex items-center justify-between border-b px-4 py-2">
      <p class="text-xs text-muted-foreground">Hidden from Recent chats in the sidebar.</p>
      {#if hiddenList.length > 0}
        <Button variant="ghost" size="sm" onclick={unhideAllConversations}>
          <RotateCcw class="h-3.5 w-3.5" /> Show all
        </Button>
      {/if}
    </div>
    <ScrollArea class="min-h-0 flex-1 p-3">
      {#if hiddenList.length === 0}
        <div class="py-10 text-center text-sm text-muted-foreground">
          <Archive class="mx-auto mb-2 h-7 w-7 opacity-50" />
          No hidden conversations. Use the eye-off button on a chat in Recent chats to hide it.
        </div>
      {:else}
        <ul class="space-y-2">
          {#each hiddenList as conversation (conversation.id)}
            <li class="flex items-center gap-2 rounded-xl border bg-card p-2.5">
              <button
                type="button"
                class="flex min-w-0 flex-1 items-center gap-2 text-left text-sm hover:underline"
                onclick={() => {
                  unhideConversation(conversation.id);
                  selectConversation(conversation.id);
                  hiddenConversationsOpen = false;
                }}
                title={formatTime(conversation.updatedAt) || undefined}
              >
                {#if conversation.parentId}
                  <GitFork class="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-label="Forked conversation" />
                {/if}
                <span class="truncate">{conversation.title === 'New conversation' ? 'Untitled chat' : conversation.title}</span>
              </button>
              <Button
                variant="ghost"
                size="sm"
                aria-label={`Show ${conversation.title}`}
                title="Show in Recent chats"
                onclick={() => unhideConversation(conversation.id)}
              >
                <Eye class="h-3.5 w-3.5" /> Show
              </Button>
            </li>
          {/each}
        </ul>
      {/if}
    </ScrollArea>
  </div>
</Sheet>

<!-- Memory & context dialog -->
<Dialog
  bind:open={memoryOpen}
  title="Memory & context"
  description="Durable profile facts the agent saves automatically, injected into every turn, plus compaction status."
  class="claude-theme"
>
  <div class="space-y-4">
    <div>
      <div class="mb-2 flex items-center justify-between">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          Hot current state
        </h3>
        <Badge variant="secondary">{memory.length}/50</Badge>
      </div>
      {#if memory.length === 0}
        <p class="rounded-lg border border-dashed px-3 py-4 text-center text-xs text-muted-foreground">
          Nothing remembered yet. The agent automatically saves durable facts and preferences it learns
          (for example name, timezone, or communication style) with the
          <code class="rounded bg-muted px-1">remember</code> tool — ask it to forget anything you want removed.
        </p>
      {:else}
        <ul class="scroll-thin max-h-64 space-y-1.5 overflow-auto pr-1">
          {#each memory as item (item.id)}
            <li class="rounded-lg border bg-muted/20 px-3 py-2 text-sm">
              <div class="flex items-start gap-2">
                <Badge variant="outline" class="mt-0.5 shrink-0 font-mono text-[10px]">{item.id}</Badge>
                <span class="min-w-0 flex-1 break-words">{item.text}</span>
              </div>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
    <Separator />
    <div class="space-y-2">
      <h3 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Compaction</h3>
      {#if compactions.length > 0}
        <p class="text-xs text-muted-foreground">
          Compacting now ({compactions.map((c) => c.trigger).join(', ')}).
        </p>
      {:else if compactionFailure}
        <p class="rounded-md bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {compactionFailure.error}
        </p>
      {:else}
        <p class="text-xs text-muted-foreground">
          Automatic compaction keeps the live context small. The raw append-only transcript is never deleted and stays searchable with
          <code class="rounded bg-muted px-1">search_history</code>.
        </p>
      {/if}
      <Button variant="outline" size="sm" onclick={() => void compactNow()} disabled={!selectedId || busy}>
        <Sparkles class="h-3.5 w-3.5" /> Compact now
      </Button>
    </div>
  </div>
</Dialog>

<!-- Commands dialog -->
<Dialog
  bind:open={helpOpen}
  title="Chat commands"
  description="Type / in the composer for actions, or @ to complete a skill name."
  class="claude-theme"
>
  <div class="space-y-3">
    <ul class="space-y-2">
      {#each SLASH_COMMANDS as command (command.name)}
        <li class="flex items-start gap-3 rounded-lg border bg-card px-3 py-2">
          <code class="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-xs">/{command.name}</code>
          <span class="min-w-0 flex-1 text-sm text-muted-foreground">{command.description}</span>
        </li>
      {/each}
    </ul>
    <p class="text-xs text-muted-foreground">
      Start the message with a space before <code class="rounded bg-muted px-1">/</code> to send a literal slash command.
    </p>
  </div>
</Dialog>

<!-- Skills dialog -->
<Dialog
  bind:open={skillsOpen}
  title="Skills"
  description="SKILL.md files discovered under /workspace/skills before every model turn. Bodies are read on demand."
  class="claude-theme"
>
  <div class="space-y-3">
    {#if skillsLoading && skills.length === 0}
      <div class="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
        <LoaderCircle class="h-4 w-4 animate-spin" /> Loading skills…
      </div>
    {:else if skills.length === 0}
      <p class="rounded-lg border border-dashed px-3 py-4 text-center text-xs text-muted-foreground">
        No skills yet. The agent documents reusable scripts under
        <code class="rounded bg-muted px-1">/workspace/skills/&lt;name&gt;/SKILL.md</code>.
      </p>
    {:else}
      <ScrollArea class="max-h-[60dvh] pr-2">
        <ul class="space-y-2">
          {#each skills as skill (skill.path)}
            <li class="rounded-lg border bg-card">
              <details class="group">
                <summary class="flex cursor-pointer list-none items-start gap-2 px-3 py-2.5 text-sm marker:hidden">
                  <ChevronRight class="chat-chev mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform" />
                  <div class="min-w-0 flex-1">
                    <div class="font-medium">{skill.name}</div>
                    {#if skill.description}
                      <div class="mt-0.5 text-xs text-muted-foreground">{skill.description}</div>
                    {/if}
                    <div class="mt-1 truncate font-mono text-[10px] text-muted-foreground/80">{skill.path}</div>
                  </div>
                </summary>
                <pre class="scroll-thin max-h-72 overflow-auto whitespace-pre-wrap break-words border-t bg-muted/20 px-3 py-2.5 font-mono text-xs">{skill.body}</pre>
              </details>
            </li>
          {/each}
        </ul>
      </ScrollArea>
    {/if}
  </div>
</Dialog>

<!-- Sidebar.Provider is in +layout.svelte; Root collapses to icons on
     desktop and renders as an off-canvas Sheet on mobile. -->
<Sidebar.Root collapsible="icon" class="claude-theme">
  {@render sidebarContent()}
  <Sidebar.Rail />
</Sidebar.Root>

<Sidebar.Inset class="claude-theme h-dvh overflow-hidden">
  <header class="flex h-12 shrink-0 items-center gap-1 px-2 sm:px-3">
    <Sidebar.Trigger class="-ms-1" />

      <div class="flex min-w-0 flex-1 items-center gap-2 pl-1">
        <h1 class="truncate text-sm font-medium">
          {selectedSummary?.title ?? 'New conversation'}
        </h1>
        {#if busy}
          <span class="hidden items-center gap-1 text-[11px] text-muted-foreground sm:inline-flex">
            <LoaderCircle class="h-3 w-3 animate-spin" /> Working
          </span>
        {/if}
        {#if compactions.length > 0}
          <span class="hidden items-center gap-1 text-[11px] text-muted-foreground sm:inline-flex">
            <Sparkles class="h-3 w-3" /> Compacting
          </span>
        {/if}
      </div>


    </header>

    {#if errorMessage}
      <div class="flex items-center justify-between gap-3 border-b bg-destructive/10 px-4 py-2 text-xs text-destructive">
        <span class="min-w-0 break-words">{errorMessage}</span>
        <button type="button" class="shrink-0 font-medium underline" onclick={() => (errorMessage = '')}>
          dismiss
        </button>
      </div>
    {/if}
    {#if streamError}
      <div class="border-b bg-amber-500/10 px-4 py-1.5 text-[11px] text-amber-700 dark:text-amber-400">
        {streamError}
      </div>
    {/if}
    {#if compactionFailure}
      <div class="mx-auto w-full max-w-3xl px-4 pt-2 sm:px-6">
        <p class="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
          {#if showToolDetails}
            Compaction failed: {compactionFailure.error}
          {:else}
            Couldn't compact conversation context.
          {/if}
        </p>
      </div>
    {/if}

    <div class="relative min-h-0 flex-1">
      <div
        bind:this={messagesEl}
        onscroll={handleTranscriptScroll}
        class="scroll-thin h-full overflow-y-auto"
      >
        <div class="mx-auto w-full max-w-3xl space-y-3 px-4 py-6 sm:px-6">
          {#if loading}
            <div class="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
              <LoaderCircle class="h-4 w-4 animate-spin" /> Loading workspace…
            </div>
          {:else if !view}
            <div class="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
              <LoaderCircle class="h-4 w-4 animate-spin" /> Connecting to conversation…
            </div>
          {:else}
            {#if view.before}
              <p class="rounded-lg bg-muted/40 px-3 py-2 text-center text-[11px] text-muted-foreground">
                Earlier transcript entries are outside the UI window. The agent can still retrieve them with
                <code class="rounded bg-background px-1">search_history</code>.
              </p>
            {/if}

            {#if visibleEntries.length === 0 && !liveMessage && !busy}
              <div class="flex flex-col items-center py-14 text-center sm:py-20">
                <div class="mb-4 flex size-10 items-center justify-center rounded-full border border-primary/25 bg-primary/10">
                  <Bot class="h-5 w-5 text-primary" />
                </div>
                <h2 class="text-2xl font-semibold tracking-tight sm:text-[26px]">What should we do?</h2>
                <p class="mt-2 max-w-md text-sm text-muted-foreground">
                  A durable agent with tools in
                  <code class="rounded bg-muted px-1.5 py-0.5 text-[0.85em]">/workspace</code>, persistent
                  memory, and searchable history.
                </p>
                <div class="mt-7 grid w-full max-w-xl gap-2 text-left sm:grid-cols-2">
                  <button
                    type="button"
                    class="rounded-xl border border-border/70 bg-popover/60 px-3.5 py-3 text-left text-sm transition hover:bg-accent"
                    onclick={() => useSuggestion('List your available skills, scripts, and tools, then explain what you can help me with.')}
                  >
                    <span class="font-medium">Inspect capabilities</span>
                    <span class="mt-0.5 block text-xs text-muted-foreground">Skills, scripts, and live tools</span>
                  </button>
                  <button
                    type="button"
                    class="rounded-xl border border-border/70 bg-popover/60 px-3.5 py-3 text-left text-sm transition hover:bg-accent"
                    onclick={() => useSuggestion('Remember that I prefer concise answers with practical examples.')}
                  >
                    <span class="font-medium">Set a standing preference</span>
                    <span class="mt-0.5 block text-xs text-muted-foreground">Uses the hot current-state document</span>
                  </button>
                  <button
                    type="button"
                    class="rounded-xl border border-border/70 bg-popover/60 px-3.5 py-3 text-left text-sm transition hover:bg-accent"
                    onclick={() => useSuggestion('Create a reusable script in /workspace/bin that prints a markdown checklist, make it executable, and document it in /workspace/skills/checklist/SKILL.md.')}
                  >
                    <span class="font-medium">Extend yourself</span>
                    <span class="mt-0.5 block text-xs text-muted-foreground">Write a script + SKILL.md live</span>
                  </button>
                  <button
                    type="button"
                    class="rounded-xl border border-border/70 bg-popover/60 px-3.5 py-3 text-left text-sm transition hover:bg-accent"
                    onclick={() => useSuggestion('Create a summary report in /workspace/artifacts/report.md and list the artifacts.')}
                  >
                    <span class="font-medium">Produce an artifact</span>
                    <span class="mt-0.5 block text-xs text-muted-foreground">File appears in the Artifacts drawer</span>
                  </button>
                </div>
              </div>
            {/if}

            {#each visibleEntries as entry (entry.id)}
              {@render renderEntry(entry)}
            {/each}

            {#if showToolDetails && liveTools.length > 0}
              <Trace.Root>
                {#each liveTools as tool (tool.callId)}
                  {#if tool.output}
                    <Trace.Collapsible>
                      <Trace.CollapsibleTrigger>
                        <Trace.Line status={tool.status === 'done' ? undefined : 'running'}>
                          <Trace.Icon><Wrench /></Trace.Icon>
                          <Trace.Title>{tool.name} · {tool.status}</Trace.Title>
                        </Trace.Line>
                      </Trace.CollapsibleTrigger>
                      <Trace.CollapsibleContent>
                        <pre class="scroll-thin max-h-32 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{tool.output}</pre>
                      </Trace.CollapsibleContent>
                    </Trace.Collapsible>
                  {:else}
                    <Trace.Line status={tool.status === 'done' ? undefined : 'running'}>
                      <Trace.Icon><Wrench /></Trace.Icon>
                      <Trace.Title>{tool.name} · {tool.status}</Trace.Title>
                    </Trace.Line>
                  {/if}
                {/each}
              </Trace.Root>
            {/if}

            {#if liveMessage}
              {@const partialText = messageText(liveMessage)}
              {@const partialThinking = messageThinking(liveMessage)}
              {@const partialCalls = toolCalls(liveMessage)}
              {#if partialText || partialThinking || partialCalls.length > 0}
                <MessageUI.Root><MessageUI.Content>
                  {@render assistantMessage(liveMessage, true)}
                </MessageUI.Content></MessageUI.Root>
              {/if}
            {/if}

            {#if busy && !liveMessage && (liveTools.length === 0 || !showToolDetails)}
              <div class="flex items-center gap-2 text-sm text-muted-foreground">
                <LoaderCircle class="h-3.5 w-3.5 animate-spin" /> Thinking…
              </div>
            {/if}

            {#if live.generation?.retry}
              <p class="text-xs text-amber-700 dark:text-amber-400">
                {#if showToolDetails}
                  Model request failed, retrying: {live.generation.retry.error ?? 'temporary error'}
                {:else}
                  Temporary hiccup — trying again…
                {/if}
              </p>
            {/if}

            {#if runFailure}
              <div class="rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm">
                <div class="font-medium text-destructive">
                  {#if showToolDetails}
                    Run ended without an answer: {runFailure.reason}
                  {:else}
                    {runFailureUserMessage(runFailure.reason)}
                  {/if}
                </div>
                {#if showToolDetails && runFailure.detail}
                  <div class="mt-1 break-words text-xs text-muted-foreground">{runFailure.detail}</div>
                {/if}
              </div>
            {/if}
          {/if}
        </div>
      </div>

      {#if showJumpToLatest}
        <button
          type="button"
          class="absolute bottom-3 left-1/2 flex h-8 w-8 -translate-x-1/2 items-center justify-center rounded-full border bg-background text-muted-foreground shadow-md transition hover:bg-accent hover:text-foreground"
          onclick={() => scrollToBottom(true)}
          aria-label="Jump to latest"
          title="Jump to latest"
        >
          <ArrowDown class="h-4 w-4" />
        </button>
      {/if}
    </div>

    <div class="shrink-0 bg-background px-3 pb-3 sm:px-6 sm:pb-4">
      <div class="mx-auto w-full max-w-3xl">
        {#if inboxItems.length > 0}
          <div class="mb-2 flex flex-wrap items-center gap-1.5 px-1">
            <span class="text-[11px] font-medium text-muted-foreground">Queued</span>
            {#each inboxItems as item (item.id)}
              <Badge variant="outline" class="max-w-[16rem] truncate bg-background font-normal">
                {item.mode === 'write' ? 'display update' : `${item.mode}: ${inboxText(item)}`}
              </Badge>
            {/each}
          </div>
        {/if}

        <div bind:this={composerBox} class="relative">
          {#if slashOpen}
            <div
              id="slash-command-listbox"
              role="listbox"
              aria-label="Commands"
              class="scroll-thin absolute inset-x-0 bottom-full z-30 mb-2 max-h-64 overflow-y-auto rounded-xl border bg-popover p-1 shadow-lg"
            >
              {#each slashSuggestions as command, index (command.name)}
                <button
                  type="button"
                  id={`slash-command-${index}`}
                  role="option"
                  aria-selected={index === activeSlashIndex}
                  class={cn(
                    'flex w-full items-start gap-2 rounded-lg px-2.5 py-2 text-left transition-colors',
                    index === activeSlashIndex && 'bg-accent text-accent-foreground'
                  )}
                  onmousedown={(event) => event.preventDefault()}
                  onmouseenter={() => (slashIndex = index)}
                  onclick={() => void runSlashCommand(command)}
                >
                  <span class="shrink-0 font-mono text-sm">/{command.name}</span>
                  <span class="mt-0.5 min-w-0 flex-1 truncate text-xs text-muted-foreground">{command.description}</span>
                </button>
              {/each}
            </div>
          {:else if mentionOpen}
            <div
              id="skill-mention-listbox"
              role="listbox"
              aria-label="Skills"
              class="scroll-thin absolute inset-x-0 bottom-full z-30 mb-2 max-h-64 overflow-y-auto rounded-xl border bg-popover p-1 shadow-lg"
            >
              {#each mentionSuggestions as skill, index (skill.path)}
                <button
                  type="button"
                  id={`skill-mention-${index}`}
                  role="option"
                  aria-selected={index === activeMentionIndex}
                  class={cn(
                    'flex w-full items-start gap-2 rounded-lg px-2.5 py-2 text-left transition-colors',
                    index === activeMentionIndex && 'bg-accent text-accent-foreground'
                  )}
                  onmousedown={(event) => event.preventDefault()}
                  onmouseenter={() => (mentionIndex = index)}
                  onclick={() => selectMention(skill)}
                >
                  <span class="shrink-0 font-mono text-sm">@{skill.name}</span>
                  {#if skill.description}
                    <span class="mt-0.5 min-w-0 flex-1 truncate text-xs text-muted-foreground">{skill.description}</span>
                  {/if}
                </button>
              {/each}
            </div>
          {/if}
          <form onsubmit={(event) => { event.preventDefault(); void sendMessage(); }}>
            <InputGroup.Root class="rounded-[1.5rem] border-border/80 bg-popover shadow-sm">
              <InputGroup.Textarea
                bind:ref={composerInput}
                bind:value={draft}
                oninput={onComposerInput}
                onkeydown={onComposerKeydown}
                onkeyup={onComposerKeyup}
                onclick={() => {
                  slashDismissed = false;
                  slashIndex = 0;
                  refreshMention(true);
                }}
                onblur={() => {
                  mention = null;
                  slashDismissed = true;
                }}
                aria-expanded={composerPopup !== null}
                aria-controls={composerPopup?.id}
                aria-activedescendant={composerPopup?.option}
                enterkeyhint={coarsePointer ? 'enter' : 'send'}
                placeholder={selectedId ? 'Message your agent…' : 'Select a conversation…'}
                aria-label="Message your agent"
                rows={1}
                class="max-h-48 min-h-[52px] px-4 py-3.5 text-[15px] leading-relaxed"
                disabled={!selectedId}
              />
              <InputGroup.Addon align="block-end" class="flex-wrap justify-between gap-2">
                <div class="flex min-w-0 flex-wrap items-center gap-1">
                  <DropdownMenu.Root bind:open={modelMenuOpen}>
                    <DropdownMenu.Trigger>
                      {#snippet child({ props })}
                        <InputGroup.Button {...props} variant="outline" size="sm" class="rounded-full" aria-label="Model" disabled={chatModels.length === 0}>
                          <span class="max-w-48 truncate">{chosenModel?.name ?? 'No models available'}</span>
                          <ChevronDown />
                        </InputGroup.Button>
                      {/snippet}
                    </DropdownMenu.Trigger>
                    <DropdownMenu.Content align="start" class="max-h-[50vh] min-w-56 overflow-y-auto">
                      <DropdownMenu.RadioGroup bind:value={() => selectedModel, (value) => changeModel(value)}>
                        {#each modelProviders as [provider, providerName] (provider)}
                          <DropdownMenu.Group>
                            <DropdownMenu.Label>{providerName}</DropdownMenu.Label>
                            {#each chatModels.filter((model) => model.provider === provider) as model (`${model.provider}:${model.id}`)}
                              <DropdownMenu.RadioItem value={`${model.provider}:${model.id}`} closeOnSelect>{model.name}</DropdownMenu.RadioItem>
                            {/each}
                          </DropdownMenu.Group>
                        {/each}
                      </DropdownMenu.RadioGroup>
                    </DropdownMenu.Content>
                  </DropdownMenu.Root>
                  <DropdownMenu.Root>
                    <DropdownMenu.Trigger>
                      {#snippet child({ props })}
                        <InputGroup.Button {...props} variant="outline" size="sm" class="rounded-full" aria-label="Thinking level" disabled={!chosenModel}>
                          <span class="capitalize">{thinkingLevel || 'Thinking'}</span><ChevronDown />
                        </InputGroup.Button>
                      {/snippet}
                    </DropdownMenu.Trigger>
                    <DropdownMenu.Content align="start">
                      <DropdownMenu.Group>
                        <DropdownMenu.Label>Thinking level</DropdownMenu.Label>
                        <DropdownMenu.RadioGroup bind:value={() => thinkingLevel, (value) => changeThinkingLevel(value)}>
                          {#each chosenModel?.thinkingLevels ?? [] as level (level)}
                            <DropdownMenu.RadioItem value={level} closeOnSelect><span class="capitalize">{level}</span></DropdownMenu.RadioItem>
                          {/each}
                        </DropdownMenu.RadioGroup>
                      </DropdownMenu.Group>
                    </DropdownMenu.Content>
                  </DropdownMenu.Root>
                </div>
                <div class="ml-auto flex items-center gap-1.5">
                  {#if busy}
                    <InputGroup.Button variant="outline" size="icon-sm" class="rounded-full" onclick={() => void abortRun()} aria-label="Stop" title="Stop">
                      <Square />
                    </InputGroup.Button>
                  {/if}
                  <InputGroup.Button type="submit" variant="default" size="icon-sm" class="rounded-full" disabled={!selectedId || !draft.trim() || sending || busy || !chosenModel || !thinkingLevel} aria-label="Send message" title="Send">
                    {#if sending}<LoaderCircle class="animate-spin" />{:else}<ArrowUp />{/if}
                  </InputGroup.Button>
                </div>
              </InputGroup.Addon>
            </InputGroup.Root>
          </form>
        </div>
      </div>
    </div>
</Sidebar.Inset>

<style>
  :global(.claude-theme details[open] > summary .chat-chev) {
    transform: rotate(90deg);
  }
</style>
