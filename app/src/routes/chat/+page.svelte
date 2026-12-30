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
    LogOut,
    Plus,
    RefreshCw,
    RotateCcw,
    Settings,
    Sparkles,
    Square,
    Wrench
  } from '@lucide/svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { Alert, AlertAction, AlertDescription, AlertTitle } from '$lib/components/ui/alert';
  import { Badge } from '$lib/components/ui/badge';
  import { Button } from '$lib/components/ui/button';
  import * as Collapsible from '$lib/components/ui/collapsible';
  import * as Command from '$lib/components/ui/command';
  import * as ContextMenu from '$lib/components/ui/context-menu';
  import Dialog from '$lib/components/AppDialog.svelte';
  import * as DropdownMenu from '$lib/components/ui/dropdown-menu';
  import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from '$lib/components/ui/empty';
  import * as InputGroup from '$lib/components/ui/input-group';
  import { Marker, MarkerContent, MarkerIcon } from '$lib/components/ui/marker';
  import * as MessageUI from '$lib/components/ui/message';
  import * as Bubble from '$lib/components/ui/bubble';
  import * as ScrollArea from '$lib/components/ui/scroll-area';
  import * as Select from '$lib/components/ui/select';
  import { Separator } from '$lib/components/ui/separator';
  import * as Sidebar from '$lib/components/ui/sidebar';
  import Sheet from '$lib/components/AppSheet.svelte';
  import { Spinner } from '$lib/components/ui/spinner';
  import * as Toggle from '$lib/components/ui/toggle';
  import * as Tooltip from '$lib/components/ui/tooltip';
  import * as Trace from '$lib/components/ui/trace';
  import { cn, formatBytes, formatTime } from '$lib/utils';
  import { FONT_SIZE_OPTIONS, type FontPreset } from '$lib/font';
  import type { Palette } from '$lib/palette';
  import { assistantMessageStats, blocks, messageText, runFailureUserMessage, userMessageText } from '$lib/chat-messages';
  import { splitWrittenAnswer } from '$lib/voice/written-answer';
  import {
    VOICE_CONTINUATION_KIND,
    voiceContinuationEntryText
  } from '$lib/voice/continuation-entry';
  import { theme, type ThemePreference } from '$lib/theme.svelte';
  import { ReactiveChatSession, SLASH_COMMANDS } from '$lib/chat/chat-session.svelte.ts';
  import type { SlashCommand, SlashCommandResult } from '$lib/chat/chat-session.svelte.ts';
  import type {
    ArtifactInfo,
    ContentBlock,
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

  let atBottom = $state(true);

  const chat = new ReactiveChatSession({
    onSelect: () => {
      atBottom = true;
      sidebar.setOpenMobile(false);
      void refreshMemory();
    },
    onCompactSuccess: () => {
      memoryOpen = false;
    }
  });

  // Read-only aliases for template expressions; bindings to editable state
  // (such as draft, model, and thinking level) go through `chat` directly.
  const conversations = $derived(chat.conversations);
  const selectedId = $derived(chat.selectedId);
  const selectedSummary = $derived(chat.selectedSummary);
  const skills = $derived(chat.skills);
  const view = $derived(chat.view);
  const loading = $derived(chat.loading);
  const sending = $derived(chat.sending);
  const forking = $derived(chat.forking);
  const streamError = $derived(chat.streamError);
  const chatModels = $derived(chat.chatModels);
  const selectedModel = $derived(chat.selectedModel);
  const thinkingLevel = $derived(chat.thinkingLevel);
  const chosenModel = $derived(chat.chosenModel);
  const modelProviders = $derived(chat.modelProviders);
  const sidebarConversations = $derived(chat.sidebarConversations);
  const hiddenList = $derived(chat.hiddenList);
  const mentionSuggestions = $derived(chat.mentionSuggestions);
  const mentionOpen = $derived(chat.mentionOpen);
  const activeMentionIndex = $derived(chat.activeMentionIndex);
  const slashQuery = $derived(chat.slashQuery);
  const slashSuggestions = $derived(chat.slashSuggestions);
  const slashOpen = $derived(chat.slashOpen);
  const activeSlashIndex = $derived(chat.activeSlashIndex);
  const composerPopup = $derived(chat.composerPopup);

  let memory = $state<MemoryItem[]>([]);
  let health = $state<{ agent: string; provider?: string; model: string } | null>(null);
  let artifacts = $state<ArtifactInfo[]>([]);
  let recentChatsOpen = $state(true);
  let settingsOpen = $state(false);
  let hiddenConversationsOpen = $state(false);
  let artifactsOpen = $state(false);
  let artifactsLoading = $state(false);
  let memoryOpen = $state(false);
  let skillsOpen = $state(false);
  let skillsLoading = $state(false);
  let helpOpen = $state(false);
  let modelMenuOpen = $state(false);
  let composerInput = $state<HTMLTextAreaElement | null>(null);
  // Tool calls, results, and reasoning are noise for most turns: hidden by
  // default, toggleable (and persisted) from the sidebar.
  const SHOW_TOOL_DETAILS_KEY = 'agent.chat.showToolDetails';
  let showToolDetails = $state(false);
  let copiedKey = $state<string | null>(null);
  let copyTimer: ReturnType<typeof setTimeout> | undefined;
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

  const themeOptions: Array<{ value: ThemePreference; label: string }> = [
    { value: 'light', label: 'Light' },
    { value: 'dark', label: 'Dark' },
    { value: 'system', label: 'System' }
  ];
  const paletteOptions: Array<{ value: Palette; label: string }> = [
    { value: 'bubblegum', label: 'Bubblegum' },
    { value: 'candyland', label: 'Candyland' },
    { value: 'catppuccin', label: 'Catppuccin' },
    { value: 'claude', label: 'Claude' },
    { value: 'nature', label: 'Nature' },
    { value: 'neo-brutalism', label: 'Neo Brutalism' },
    { value: 'starry-night', label: 'Starry Night' },
    { value: 'soft-pop', label: 'Soft Pop' },
    { value: 'tangerine', label: 'Tangerine' }
  ];
  const fontOptions: Array<{ value: FontPreset; label: string }> = [
    { value: 'jetbrains-mono', label: 'JetBrains Mono (Default)' },
    { value: 'fira-code', label: 'Fira Code' },
    { value: 'google-sans-code', label: 'Google Sans Code' },
    { value: 'dm-mono', label: 'DM Mono' },
    { value: 'geist-mono', label: 'Geist Mono' }
  ];
  const fontSizeOptions = FONT_SIZE_OPTIONS;
  let messagesEl: HTMLDivElement | undefined = $state();
  let wasBusy = false;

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
    const isBusy = busy;
    if (isBusy !== wasBusy) {
      wasBusy = isBusy;
      if (!isBusy) {
        void chat.refreshConversations();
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
    chat.loadHiddenConversationIds();
    const pointerQuery = window.matchMedia('(pointer: coarse)');
    coarsePointer = pointerQuery.matches;
    const onPointerChange = (event: MediaQueryListEvent) => {
      coarsePointer = event.matches;
    };
    pointerQuery.addEventListener('change', onPointerChange);
    void Promise.all([chat.bootstrap(), loadHealth(), refreshMemory()]);
    return () => {
      pointerQuery.removeEventListener('change', onPointerChange);
      chat.destroy();
      clearTimeout(copyTimer);
    };
  });

  /* ------------------------ panel data + UI actions ----------------------- */

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }

  async function api<T>(url: string, init?: RequestInit): Promise<T> {
    const response = await fetch(url, init);
    const data = (await response.json().catch(() => ({}))) as T & { error?: string };
    if (!response.ok) throw new Error(data.error ?? `Request failed (${response.status})`);
    return data;
  }

  async function loadHealth() {
    try {
      health = await api<{ agent: string; provider?: string; model: string }>('/api/health');
    } catch {
      // Header falls back to defaults.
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

  async function refreshArtifacts() {
    artifactsLoading = true;
    try {
      const data = await api<{ artifacts: ArtifactInfo[] }>('/api/artifacts');
      artifacts = data.artifacts;
    } catch (error) {
      chat.errorMessage = errorText(error);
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
      await chat.loadSkills();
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

  /* ----------------------- session + composer wrappers -------------------- */

  const selectConversation = (id: number) => chat.selectConversation(id);
  const newConversation = () => chat.newConversation();
  const forkConversation = (at: number) => chat.forkConversation(at);
  const hideConversation = (id: number) => chat.hideConversation(id);
  const unhideConversation = (id: number) => chat.unhideConversation(id);
  const unhideAllConversations = () => chat.unhideAllConversations();
  const changeModel = (value: string) => chat.changeModel(value);
  const changeThinkingLevel = (value: string) => chat.changeThinkingLevel(value);
  const abortRun = () => chat.abortRun();
  const compactNow = () => chat.compactNow();

  function applySlashResult(result: SlashCommandResult) {
    if (result.action.type === 'model-menu') modelMenuOpen = true;
    else if (result.action.type === 'help') helpOpen = true;
    else if (result.focusComposer) focusComposer();
  }

  async function sendMessage() {
    const outcome = await chat.sendMessage();
    if (outcome.slash) applySlashResult(outcome.slash);
    if (outcome.sent) {
      atBottom = true;
      tick().then(() => {
        scrollToBottom();
        composerBox?.querySelector('textarea')?.focus();
      });
    }
  }

  function focusComposer() {
    void tick().then(() => composerInput?.focus());
  }

  function onComposerInput() {
    const el = composerInput;
    if (el) chat.onComposerInput(el.value, el.selectionStart ?? el.value.length);
  }

  function onComposerKeyup(event: KeyboardEvent) {
    const el = composerInput;
    if (el) chat.onComposerKeyup(event.key, el.value, el.selectionStart ?? el.value.length);
  }

  function onComposerClick() {
    const el = composerInput;
    if (el) chat.onComposerClick(el.value, el.selectionStart ?? el.value.length);
  }

  function onComposerBlur() {
    chat.onComposerBlur();
  }

  function setMentionIndex(index: number) {
    chat.setMentionIndex(index);
  }

  function setSlashIndex(index: number) {
    chat.setSlashIndex(index);
  }

  function cycleMention(delta: number) {
    chat.cycleMention(delta);
  }

  function cycleSlash(delta: number) {
    chat.cycleSlash(delta);
  }

  function completeSlashCommand(command: SlashCommand) {
    const result = chat.completeSlashCommand(command);
    void tick().then(() => {
      composerInput?.focus();
      composerInput?.setSelectionRange(result.caret, result.caret);
    });
  }

  async function runSlashCommand(command: SlashCommand, args = '') {
    applySlashResult(await chat.runSlashCommand(command, args));
  }

  function selectMention(skill?: SkillInfo) {
    const result = chat.selectMention(composerInput?.value ?? chat.draft, skill);
    if (!result) return;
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
        chat.dismissSlash();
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
        chat.dismissMention();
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

  function useSuggestion(text: string) {
    chat.useSuggestion(text);
    composerBox?.querySelector('textarea')?.focus();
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
          class="group-data-[collapsible=icon]:justify-center"
          tooltipContent={health?.agent ?? 'Assistant'}
          onclick={() => {
            if (!sidebar.isMobile && sidebar.state === 'collapsed') sidebar.setOpen(true);
          }}
        >
          <span class="shrink-0 text-base leading-none" aria-hidden="true">🪷</span>
          <span class="truncate font-semibold tracking-tight group-data-[collapsible=icon]:hidden">{health?.agent ?? 'Assistant'}</span>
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
          <div class="flex flex-col gap-1.5">
            <span class="text-xs font-medium text-muted-foreground">Font</span>
            <Select.Root type="single" items={fontOptions} value={theme.font} onValueChange={(value) => theme.setFont(value)}>
              <Select.Trigger class="w-full" aria-label="Font">
                <Select.Value placeholder="Select a font" />
              </Select.Trigger>
              <Select.Content>
                <Select.Group>
                  {#each fontOptions as option (option.value)}
                    <Select.Item value={option.value} label={option.label}>{option.label}</Select.Item>
                  {/each}
                </Select.Group>
              </Select.Content>
            </Select.Root>
          </div>
          <div class="flex flex-col gap-1.5">
            <span class="text-xs font-medium text-muted-foreground">Font size</span>
            <Select.Root type="single" items={fontSizeOptions} value={theme.fontSize} onValueChange={(value) => theme.setFontSize(value)}>
              <Select.Trigger class="w-full" aria-label="Font size">
                <Select.Value placeholder="Select a font size" />
              </Select.Trigger>
              <Select.Content>
                <Select.Group>
                  {#each fontSizeOptions as option (option.value)}
                    <Select.Item value={option.value} label={option.label}>{option.label}</Select.Item>
                  {/each}
                </Select.Group>
              </Select.Content>
            </Select.Root>
          </div>
          <div class="flex flex-col gap-1.5">
            <span class="text-xs font-medium text-muted-foreground">Appearance</span>
            <Select.Root type="single" items={themeOptions} value={theme.preference} onValueChange={(value) => theme.setPreference(value)}>
              <Select.Trigger class="w-full" aria-label="Appearance">
                <Select.Value placeholder="Select an appearance" />
              </Select.Trigger>
              <Select.Content>
                <Select.Group>
                  {#each themeOptions as option (option.value)}
                    <Select.Item value={option.value} label={option.label}>{option.label}</Select.Item>
                  {/each}
                </Select.Group>
              </Select.Content>
            </Select.Root>
          </div>
          <div class="flex flex-col gap-1">
            <Toggle.Root class="-mx-2 justify-start px-2" pressed={showToolDetails} onclick={toggleToolDetails}>
              {#if showToolDetails}<EyeOff class="h-4 w-4 shrink-0" />{:else}<Eye class="h-4 w-4 shrink-0" />{/if}
              <span class="flex-1 text-left">{showToolDetails ? 'Hide tool details' : 'Show tool details'}</span>
            </Toggle.Root>
            <Button variant="ghost" class="-mx-2 justify-start px-2" onclick={() => void openHiddenConversations()}>
              <Archive class="h-4 w-4 shrink-0" />
              <span class="flex-1 text-left">Hidden chats</span>
              {#if hiddenList.length > 0}<Badge variant="secondary">{hiddenList.length}</Badge>{/if}
            </Button>
            <Button variant="ghost" class="-mx-2 justify-start px-2" onclick={() => void logout()}>
              <LogOut class="h-4 w-4 shrink-0" />
              <span class="flex-1 text-left">Sign out</span>
            </Button>
          </div>
        </div>
      </Collapsible.Content>
      <Sidebar.Menu class="py-2">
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
  {@const reply = splitWrittenAnswer(text)}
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
        <div class="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-primary">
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
              <span class="truncate font-mono text-xs">{briefArgs(call.arguments)}</span>
            {/if}
          </div>
        {/each}
      </div>
    {/if}

    {#if showToolDetails && message.errorMessage}
      <p class="text-xs text-destructive">{message.errorMessage}</p>
    {/if}

    {#if streaming}
      <Marker role="status" class="text-xs">
        <MarkerIcon><Spinner class="size-3" /></MarkerIcon>
        <MarkerContent>Streaming…</MarkerContent>
      </Marker>
    {/if}

    {#if !text && !thinking && calls.length === 0 && !streaming && !message.errorMessage}
      <p class="text-xs italic text-muted-foreground">(empty response)</p>
    {/if}

    {#if stats}
      <div class="text-xs tracking-wide text-muted-foreground/80" aria-label="Response details">
        {stats}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet renderEntry(entry: EntryRecord)}
  {@const message = entry.model?.[0]}
  {#if entry.kind === 'pi.compaction'}
    <div class="flex items-center gap-3 py-1 text-xs text-muted-foreground">
      <Separator class="flex-1" />
      <span class="flex items-center gap-1.5">
        <Sparkles class="h-3.5 w-3.5" /> Context compacted · raw history kept searchable
      </span>
      <Separator class="flex-1" />
    </div>
  {:else if entry.kind === 'pi.reset'}
    <div class="flex items-center gap-3 text-xs uppercase tracking-wide text-muted-foreground">
      <Separator class="flex-1" /> New context <Separator class="flex-1" />
    </div>
  {:else if entry.kind === VOICE_CONTINUATION_KIND}
    <div class="flex justify-end">
      <div
        class="flex max-w-[85%] items-start gap-2 rounded-2xl bg-muted px-4 py-2.5 text-base leading-relaxed"
      >
        <AudioLines class="mt-1 h-4 w-4 shrink-0 text-muted-foreground" />
        <div class="whitespace-pre-wrap break-words">{voiceContinuationEntryText(entry)}</div>
      </div>
    </div>
  {:else if message?.role === 'user'}
    <MessageUI.Root align="end" class="group">
      <MessageUI.Content>
        <Bubble.Root align="end" variant="muted" class="max-w-[85%]">
          <Bubble.Content class="rounded-2xl px-4 py-2.5 text-base leading-relaxed">
          <div class="whitespace-pre-wrap break-words">{userMessageText(message)}</div>
          </Bubble.Content>
        </Bubble.Root>
        <MessageUI.Footer class="px-0 opacity-60 transition sm:opacity-0 sm:group-hover:opacity-100 sm:focus-within:opacity-100">
          <Tooltip.Root>
            <Tooltip.Trigger>
              {#snippet child({ props })}
                <Button
                  {...props}
                  variant="ghost"
                  size="icon-sm"
                  class="h-7 w-7 text-muted-foreground"
                  aria-label="Copy message"
                  onclick={() => void copyText(`entry-${entry.id}`, userMessageText(message))}
                >
                  {#if copiedKey === `entry-${entry.id}`}
                    <Check class="h-3.5 w-3.5" />
                  {:else}
                    <Copy class="h-3.5 w-3.5" />
                  {/if}
                </Button>
              {/snippet}
            </Tooltip.Trigger>
            <Tooltip.Content>Copy message</Tooltip.Content>
          </Tooltip.Root>
          <Tooltip.Root>
            <Tooltip.Trigger>
              {#snippet child({ props })}
                <Button
                  {...props}
                  variant="ghost"
                  size="icon-sm"
                  class="h-7 w-7 text-muted-foreground"
                  aria-label="Fork conversation from this message"
                  disabled={forking}
                  onclick={() => void forkConversation(entry.id)}
                >
                  <GitFork class="h-3.5 w-3.5" />
                </Button>
              {/snippet}
            </Tooltip.Trigger>
            <Tooltip.Content>Fork from this message</Tooltip.Content>
          </Tooltip.Root>
        </MessageUI.Footer>
      </MessageUI.Content>
    </MessageUI.Root>
  {:else if message?.role === 'assistant'}
    {#if showToolDetails || messageText(message) || (!messageThinking(message) && toolCalls(message).length === 0 && !message.errorMessage && message.stopReason !== 'error')}
      <MessageUI.Root class="group">
        <MessageUI.Content>
        {@render assistantMessage(message, false)}
        {#if messageText(message)}
          {@const reply = splitWrittenAnswer(messageText(message))}
          {@const copyContent =
            reply.gist && reply.detail
              ? `${reply.gist}\n\n${reply.detail}`
              : (reply.gist ?? reply.detail)}
          <MessageUI.Footer class="px-0 opacity-60 transition sm:opacity-0 sm:group-hover:opacity-100 sm:focus-within:opacity-100">
            <Tooltip.Root>
              <Tooltip.Trigger>
                {#snippet child({ props })}
                  <Button
                    {...props}
                    variant="ghost"
                    size="icon-sm"
                    class="h-7 w-7 text-muted-foreground"
                    aria-label="Copy response"
                    onclick={() => void copyText(`entry-${entry.id}`, copyContent)}
                  >
                    {#if copiedKey === `entry-${entry.id}`}
                      <Check class="h-3.5 w-3.5" />
                    {:else}
                      <Copy class="h-3.5 w-3.5" />
                    {/if}
                  </Button>
                {/snippet}
              </Tooltip.Trigger>
              <Tooltip.Content>Copy response</Tooltip.Content>
            </Tooltip.Root>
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
    <ScrollArea.Root class="min-h-0 flex-1 p-3">
      {#if artifactsLoading && artifacts.length === 0}
        <div class="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
          <Spinner /> Loading artifacts…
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
                <div class="truncate text-xs text-muted-foreground">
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
    </ScrollArea.Root>
  </div>
</Sheet>

<!-- Hidden conversations drawer -->
<Sheet bind:open={hiddenConversationsOpen} side="right" title="Hidden chats" class="claude-theme max-w-md">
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
    <ScrollArea.Root class="min-h-0 flex-1 p-3">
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
    </ScrollArea.Root>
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
                <Badge variant="outline" class="mt-0.5 shrink-0 font-mono text-xs">{item.id}</Badge>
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
        <Spinner /> Loading skills…
      </div>
    {:else if skills.length === 0}
      <p class="rounded-lg border border-dashed px-3 py-4 text-center text-xs text-muted-foreground">
        No skills yet. The agent documents reusable scripts under
        <code class="rounded bg-muted px-1">/workspace/skills/&lt;name&gt;/SKILL.md</code>.
      </p>
    {:else}
      <ScrollArea.Root class="max-h-[60dvh] pr-2">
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
                    <div class="mt-1 truncate font-mono text-xs text-muted-foreground/80">{skill.path}</div>
                  </div>
                </summary>
                <pre class="scroll-thin max-h-72 overflow-auto whitespace-pre-wrap break-words border-t bg-muted/20 px-3 py-2.5 font-mono text-xs">{skill.body}</pre>
              </details>
            </li>
          {/each}
        </ul>
      </ScrollArea.Root>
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
          <span class="hidden items-center gap-1 text-xs text-muted-foreground sm:inline-flex">
            <Spinner class="size-3" /> Working
          </span>
        {/if}
        {#if compactions.length > 0}
          <span class="hidden items-center gap-1 text-xs text-muted-foreground sm:inline-flex">
            <Sparkles class="h-3 w-3" /> Compacting
          </span>
        {/if}
      </div>


    </header>

    {#if chat.errorMessage}
      <Alert variant="destructive" class="rounded-none border-x-0 border-t-0 py-2 text-xs">
        <AlertDescription class="min-w-0 break-words text-destructive">{chat.errorMessage}</AlertDescription>
        <AlertAction>
          <Button variant="link" size="sm" class="h-auto p-0 text-xs font-medium underline" onclick={() => (chat.errorMessage = '')}>
            dismiss
          </Button>
        </AlertAction>
      </Alert>
    {/if}
    {#if streamError}
      <Alert class="rounded-none border-x-0 border-t-0 border-amber-500/30 bg-amber-500/10 py-1.5 text-xs text-amber-700 dark:text-amber-400">
        <AlertDescription class="text-amber-700 dark:text-amber-400">{streamError}</AlertDescription>
      </Alert>
    {/if}
    {#if compactionFailure}
      <div class="mx-auto w-full max-w-3xl px-4 pt-2 sm:px-6">
        <Alert variant="destructive" class="py-2 text-xs">
          <AlertDescription class="text-destructive">
            {#if showToolDetails}
              Compaction failed: {compactionFailure.error}
            {:else}
              Couldn't compact conversation context.
            {/if}
          </AlertDescription>
        </Alert>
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
            <Marker role="status" class="justify-center py-16 text-sm">
              <MarkerIcon><Spinner /></MarkerIcon>
              <MarkerContent>Loading workspace…</MarkerContent>
            </Marker>
          {:else if !view}
            <Marker role="status" class="justify-center py-16 text-sm">
              <MarkerIcon><Spinner /></MarkerIcon>
              <MarkerContent>Connecting to conversation…</MarkerContent>
            </Marker>
          {:else}
            {#if view.before}
              <p class="rounded-lg bg-muted/40 px-3 py-2 text-center text-xs text-muted-foreground">
                Earlier transcript entries are outside the UI window. The agent can still retrieve them with
                <code class="rounded bg-background px-1">search_history</code>.
              </p>
            {/if}

            {#if visibleEntries.length === 0 && !liveMessage && !busy}
              <Empty class="border-none py-14 sm:py-20">
                <EmptyHeader>
                  <EmptyMedia variant="icon">
                    <Bot class="h-5 w-5 text-primary" />
                  </EmptyMedia>
                  <EmptyTitle class="text-2xl font-semibold tracking-tight sm:text-[1.7rem]">What should we do?</EmptyTitle>
                  <EmptyDescription class="max-w-md">
                    A durable agent with tools in
                    <code class="rounded bg-muted px-1.5 py-0.5 text-[0.85em]">/workspace</code>, persistent
                    memory, and searchable history.
                  </EmptyDescription>
                </EmptyHeader>
                <EmptyContent class="mt-3">
                  <div class="grid w-full max-w-xl gap-2 text-left sm:grid-cols-2">
                    <Button
                      variant="outline"
                      class="h-auto justify-start rounded-xl border-border/70 bg-popover/60 px-3.5 py-3 text-left"
                      onclick={() => useSuggestion('List your available skills, scripts, and tools, then explain what you can help me with.')}
                    >
                      <span class="flex flex-col">
                        <span class="font-medium">Inspect capabilities</span>
                        <span class="mt-0.5 text-xs text-muted-foreground">Skills, scripts, and live tools</span>
                      </span>
                    </Button>
                    <Button
                      variant="outline"
                      class="h-auto justify-start rounded-xl border-border/70 bg-popover/60 px-3.5 py-3 text-left"
                      onclick={() => useSuggestion('Remember that I prefer concise answers with practical examples.')}
                    >
                      <span class="flex flex-col">
                        <span class="font-medium">Set a standing preference</span>
                        <span class="mt-0.5 text-xs text-muted-foreground">Uses the hot current-state document</span>
                      </span>
                    </Button>
                    <Button
                      variant="outline"
                      class="h-auto justify-start rounded-xl border-border/70 bg-popover/60 px-3.5 py-3 text-left"
                      onclick={() => useSuggestion('Create a reusable script in /workspace/bin that prints a markdown checklist, make it executable, and document it in /workspace/skills/checklist/SKILL.md.')}
                    >
                      <span class="flex flex-col">
                        <span class="font-medium">Extend yourself</span>
                        <span class="mt-0.5 text-xs text-muted-foreground">Write a script + SKILL.md live</span>
                      </span>
                    </Button>
                    <Button
                      variant="outline"
                      class="h-auto justify-start rounded-xl border-border/70 bg-popover/60 px-3.5 py-3 text-left"
                      onclick={() => useSuggestion('Create a summary report in /workspace/artifacts/report.md and list the artifacts.')}
                    >
                      <span class="flex flex-col">
                        <span class="font-medium">Produce an artifact</span>
                        <span class="mt-0.5 text-xs text-muted-foreground">File appears in the Artifacts drawer</span>
                      </span>
                    </Button>
                  </div>
                </EmptyContent>
              </Empty>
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
              <Marker role="status" class="text-sm">
                <MarkerIcon><Spinner class="size-3.5" /></MarkerIcon>
                <MarkerContent>Thinking…</MarkerContent>
              </Marker>
            {/if}

            {#if live.generation?.retry}
              <Alert class="border-amber-500/30 bg-amber-500/5 py-2 text-xs text-amber-700 dark:text-amber-400">
                <AlertDescription class="text-amber-700 dark:text-amber-400">
                  {#if showToolDetails}
                    Model request failed, retrying: {live.generation.retry.error ?? 'temporary error'}
                  {:else}
                    Temporary hiccup — trying again…
                  {/if}
                </AlertDescription>
              </Alert>
            {/if}

            {#if runFailure}
              <Alert variant="destructive" class="px-4 py-3 text-sm">
                <AlertTitle class="text-destructive">
                  {#if showToolDetails}
                    Run ended without an answer: {runFailure.reason}
                  {:else}
                    {runFailureUserMessage(runFailure.reason)}
                  {/if}
                </AlertTitle>
                {#if showToolDetails && runFailure.detail}
                  <AlertDescription class="mt-1 break-words text-xs text-muted-foreground">{runFailure.detail}</AlertDescription>
                {/if}
              </Alert>
            {/if}
          {/if}
        </div>
      </div>

      {#if showJumpToLatest}
        <Tooltip.Root>
          <Tooltip.Trigger>
            {#snippet child({ props })}
              <Button
                {...props}
                variant="outline"
                size="icon-sm"
                class="absolute bottom-3 left-1/2 h-8 w-8 -translate-x-1/2 rounded-full bg-background text-muted-foreground shadow-md"
                onclick={() => scrollToBottom(true)}
                aria-label="Jump to latest"
              >
                <ArrowDown class="h-4 w-4" />
              </Button>
            {/snippet}
          </Tooltip.Trigger>
          <Tooltip.Content>Jump to latest</Tooltip.Content>
        </Tooltip.Root>
      {/if}
    </div>

    <div class="shrink-0 bg-background px-3 pb-3 sm:px-6 sm:pb-4">
      <div class="mx-auto w-full max-w-3xl">
        {#if inboxItems.length > 0}
          <div class="mb-2 flex flex-wrap items-center gap-1.5 px-1">
            <span class="text-xs font-medium text-muted-foreground">Queued</span>
            {#each inboxItems as item (item.id)}
              <Badge variant="outline" class="max-w-[16rem] truncate bg-background font-normal">
                {item.mode === 'write' ? 'display update' : `${item.mode}: ${inboxText(item)}`}
              </Badge>
            {/each}
          </div>
        {/if}

        <div bind:this={composerBox} class="relative">
          {#if slashOpen}
            <Command.Root
              id="slash-command-listbox"
              label="Commands"
              value={slashSuggestions[activeSlashIndex]?.name ?? ''}
              shouldFilter={false}
              loop
              class="absolute inset-x-0 bottom-full z-30 mb-2 max-h-64 rounded-xl border shadow-lg"
            >
              <Command.List class="scroll-thin max-h-64">
                {#each slashSuggestions as command, index (command.name)}
                  <Command.Item
                    id={`slash-command-${index}`}
                    value={command.name}
                    class="items-start gap-2 rounded-lg px-2.5 py-2 text-left"
                    onmousedown={(event) => event.preventDefault()}
                    onmouseenter={() => setSlashIndex(index)}
                    onSelect={() => void runSlashCommand(command)}
                  >
                    <span class="shrink-0 font-mono text-sm">/{command.name}</span>
                    <span class="mt-0.5 min-w-0 flex-1 truncate text-xs text-muted-foreground">{command.description}</span>
                  </Command.Item>
                {/each}
              </Command.List>
            </Command.Root>
          {:else if mentionOpen}
            <Command.Root
              id="skill-mention-listbox"
              label="Skills"
              value={mentionSuggestions[activeMentionIndex]?.path ?? ''}
              shouldFilter={false}
              loop
              class="absolute inset-x-0 bottom-full z-30 mb-2 max-h-64 rounded-xl border shadow-lg"
            >
              <Command.List class="scroll-thin max-h-64">
                {#each mentionSuggestions as skill, index (skill.path)}
                  <Command.Item
                    id={`skill-mention-${index}`}
                    value={skill.path}
                    class="items-start gap-2 rounded-lg px-2.5 py-2 text-left"
                    onmousedown={(event) => event.preventDefault()}
                    onmouseenter={() => setMentionIndex(index)}
                    onSelect={() => selectMention(skill)}
                  >
                    <span class="shrink-0 font-mono text-sm">@{skill.name}</span>
                    {#if skill.description}
                      <span class="mt-0.5 min-w-0 flex-1 truncate text-xs text-muted-foreground">{skill.description}</span>
                    {/if}
                  </Command.Item>
                {/each}
              </Command.List>
            </Command.Root>
          {/if}
          <form onsubmit={(event) => { event.preventDefault(); void sendMessage(); }}>
            <InputGroup.Root class="rounded-[1.5rem] border-border/80 bg-popover shadow-sm">
              <!-- field-sizing-content (Textarea base) auto-sizes height; flex-none keeps flex-1 from collapsing it. -->
              <InputGroup.Textarea
                bind:ref={composerInput}
                bind:value={chat.draft}
                oninput={onComposerInput}
                onkeydown={onComposerKeydown}
                onkeyup={onComposerKeyup}
                onclick={onComposerClick}
                onblur={onComposerBlur}
                aria-expanded={composerPopup !== null}
                aria-controls={composerPopup?.id}
                aria-activedescendant={composerPopup?.option}
                enterkeyhint={coarsePointer ? 'enter' : 'send'}
                placeholder={selectedId ? 'Message your agent…' : 'Select a conversation…'}
                aria-label="Message your agent"
                rows={1}
                class="flex-none max-h-60 min-h-[52px] px-4 py-3.5 text-base leading-relaxed"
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
                    <Tooltip.Root>
                      <Tooltip.Trigger>
                        {#snippet child({ props })}
                          <InputGroup.Button {...props} variant="outline" size="icon-sm" class="rounded-full" onclick={() => void abortRun()} aria-label="Stop">
                            <Square />
                          </InputGroup.Button>
                        {/snippet}
                      </Tooltip.Trigger>
                      <Tooltip.Content>Stop</Tooltip.Content>
                    </Tooltip.Root>
                  {/if}
                  <Tooltip.Root>
                    <Tooltip.Trigger>
                      {#snippet child({ props })}
                        <InputGroup.Button type="submit" {...props}
                          variant="default"
                          size="icon-sm"
                          class="rounded-full"
                          disabled={!selectedId || !chat.draft.trim() || sending || busy || !chosenModel || !thinkingLevel}
                          aria-label="Send message"
                        >
                          {#if sending}<Spinner />{:else}<ArrowUp />{/if}
                        </InputGroup.Button>
                      {/snippet}
                    </Tooltip.Trigger>
                    <Tooltip.Content>Send</Tooltip.Content>
                  </Tooltip.Root>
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
