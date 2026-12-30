<script lang="ts">
  import { Monitor, Moon, Sun } from '@lucide/svelte';
  import { Button } from '$lib/components/ui/button';
  import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuRadioGroup,
    DropdownMenuRadioItem,
    DropdownMenuTrigger
  } from '$lib/components/ui/dropdown-menu';
  import { cn } from '$lib/utils';
  import { theme, type ThemePreference } from '$lib/theme.svelte';

  let { class: className = '' }: { class?: string } = $props();

  const options: Array<{ value: ThemePreference; label: string; icon: typeof Sun }> = [
    { value: 'light', label: 'Light', icon: Sun },
    { value: 'dark', label: 'Dark', icon: Moon },
    { value: 'system', label: 'System', icon: Monitor }
  ];

  const ActiveIcon = $derived(
    options.find((option) => option.value === theme.preference)?.icon ?? Monitor
  );
</script>

<DropdownMenu>
  <DropdownMenuTrigger>
    {#snippet child({ props })}
      <Button {...props} variant="outline" size="icon-sm" class={cn('h-8 w-8', className)} aria-label="Theme">
        <ActiveIcon class="h-4 w-4" aria-hidden="true" />
      </Button>
    {/snippet}
  </DropdownMenuTrigger>
  <DropdownMenuContent align="end">
    <DropdownMenuRadioGroup value={theme.preference} onValueChange={(value) => theme.setPreference(value as ThemePreference)}>
      {#each options as option (option.value)}
        <DropdownMenuRadioItem value={option.value}>
          <option.icon class="h-4 w-4" aria-hidden="true" />
          {option.label}
        </DropdownMenuRadioItem>
      {/each}
    </DropdownMenuRadioGroup>
  </DropdownMenuContent>
</DropdownMenu>
