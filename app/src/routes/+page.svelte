<script lang="ts">
  import { onMount } from 'svelte';
  import {
    ArrowRight,
    AudioLines,
    Check,
    LogOut,
    Menu,
    MessageSquare,
    Monitor,
    Moon,
    Sun
  } from '@lucide/svelte';
  import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuItem,
    DropdownMenuSeparator,
    DropdownMenuTrigger
  } from '$lib/components/ui/dropdown-menu';
  import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
  import { theme, type ThemePreference } from '$lib/theme.svelte';

  let health = $state<{ agent: string; provider?: string; model: string } | null>(null);
  let signingOut = $state(false);

  const themeOptions: Array<{ value: ThemePreference; label: string; icon: typeof Sun }> = [
    { value: 'light', label: 'Light', icon: Sun },
    { value: 'dark', label: 'Dark', icon: Moon },
    { value: 'system', label: 'System', icon: Monitor }
  ];

  onMount(() => {
    void loadContext();
  });

  async function loadContext() {
    try {
      const response = await fetch('/api/health');
      if (response.ok) health = (await response.json()) as { agent: string; provider?: string; model: string };
    } catch {
      // Header falls back to defaults.
    }
  }

  async function logout() {
    if (signingOut) return;
    signingOut = true;
    try {
      await fetch('/api/auth/logout', { method: 'POST' });
    } finally {
      window.location.href = '/login';
    }
  }
</script>

<svelte:head>
  <title>{health?.agent ?? 'Agent'} · Home</title>
</svelte:head>

<div class="claude-theme flex min-h-dvh flex-col bg-background text-foreground">
  <header class="flex h-12 shrink-0 items-center gap-2 px-2 sm:px-3">
    <div class="flex min-w-0 flex-1 items-center gap-2 pl-1">
      <span class="shrink-0 text-base leading-none" aria-hidden="true">🪷</span>
      <span class="truncate text-sm font-medium">{health?.agent ?? 'Assistant'}</span>
    </div>

    <DropdownMenu>
      <DropdownMenuTrigger
        class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition hover:bg-accent hover:text-foreground"
        aria-label="Menu"
      >
        <Menu class="h-4 w-4" />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        sideOffset={8}
        class="claude-theme max-h-[80vh] w-64 overflow-y-auto p-1.5"
      >
        <div class="px-2 pb-1 pt-1.5 text-xs font-medium uppercase tracking-wider text-muted-foreground">
          Theme
        </div>
        {#each themeOptions as option (option.value)}
          <DropdownMenuItem onSelect={() => theme.setPreference(option.value)}>
            <option.icon class="h-4 w-4" />
            <span class="flex-1">{option.label}</span>
            {#if theme.preference === option.value}
              <Check class="h-3.5 w-3.5 text-muted-foreground" />
            {/if}
          </DropdownMenuItem>
        {/each}

        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={signingOut} onSelect={() => void logout()}>
          <LogOut class="h-4 w-4" /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  </header>

  <main class="flex flex-1 items-center justify-center px-4 py-10 sm:px-6">
    <div class="w-full max-w-2xl">
      <div class="mb-8 text-center">
        <div class="mx-auto mb-4 flex size-10 items-center justify-center rounded-full border border-primary/25 bg-primary/10">
          <AudioLines class="h-5 w-5 text-primary" aria-hidden="true" />
        </div>
        <h1 class="text-3xl font-semibold tracking-tight sm:text-4xl">How would you like to talk?</h1>
        <p class="mx-auto mt-2.5 max-w-lg text-sm leading-relaxed text-muted-foreground">
          Choose a mode. Both use the same conversation, hot memory, and workspace.
        </p>
      </div>

      <div class="grid gap-3 sm:grid-cols-2">
        <a
          href="/chat"
          class="group block rounded-2xl text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
        >
          <Card class="h-full gap-4 rounded-2xl border-border/70 bg-popover/60 p-6 shadow-none transition group-hover:border-border group-hover:bg-accent/50">
            <CardHeader class="flex-row items-center justify-between gap-3 space-y-0 p-0">
              <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-secondary text-secondary-foreground">
                <MessageSquare class="h-5 w-5" aria-hidden="true" />
              </div>
              <span class="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition group-hover:text-foreground">
                Open Chat
                <ArrowRight class="h-3.5 w-3.5 transition motion-safe:group-hover:translate-x-0.5" aria-hidden="true" />
              </span>
            </CardHeader>
            <CardContent class="space-y-1 p-0">
              <CardTitle class="text-lg font-semibold tracking-tight">Chat</CardTitle>
              <CardDescription class="leading-relaxed">
                Type messages and read replies with the full transcript, memory, and artifacts.
              </CardDescription>
            </CardContent>
            <CardContent class="mt-auto flex items-center gap-1.5 p-0 text-xs text-muted-foreground">
              <span class="size-1.5 rounded-full bg-muted-foreground/50"></span>
              Text only
            </CardContent>
          </Card>
        </a>

        <a
          href="/voice"
          onclick={() => {
            try {
              sessionStorage.setItem('voice.greetOnce', '1');
            } catch {
              // Storage may be unavailable; the voice screen still works without a greeting.
            }
          }}
          class="group block rounded-2xl text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
        >
          <Card class="h-full gap-4 rounded-2xl border-border/70 bg-popover/60 p-6 shadow-none transition group-hover:border-primary/30 group-hover:bg-accent/50">
            <CardHeader class="flex-row items-center justify-between gap-3 space-y-0 p-0">
              <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-primary text-primary-foreground">
                <AudioLines class="h-5 w-5" aria-hidden="true" />
              </div>
              <span class="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition group-hover:text-foreground">
                Open Voice
                <ArrowRight class="h-3.5 w-3.5 transition motion-safe:group-hover:translate-x-0.5" aria-hidden="true" />
              </span>
            </CardHeader>
            <CardContent class="space-y-1 p-0">
              <CardTitle class="text-lg font-semibold tracking-tight">Voice</CardTitle>
              <CardDescription class="leading-relaxed">
                Speak naturally and hear replies. A minimal, hands-free voice screen.
              </CardDescription>
            </CardContent>
            <CardContent class="mt-auto flex items-center gap-1.5 p-0 text-xs text-muted-foreground">
              <span class="size-1.5 rounded-full bg-primary"></span>
              Voice in · Voice out
            </CardContent>
          </Card>
        </a>
      </div>
    </div>
  </main>
</div>
