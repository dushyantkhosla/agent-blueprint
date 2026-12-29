<script lang="ts">
  import type { Snippet } from 'svelte';
  import * as Sheet from '$lib/components/ui/sheet';
  import { X } from '@lucide/svelte';

  let {
    open = $bindable(false),
    side = 'right',
    title,
    titleIcon,
    class: className = '',
    children
  }: {
    open?: boolean;
    side?: 'left' | 'right';
    title: string;
    titleIcon?: Snippet;
    class?: string;
    children?: Snippet;
  } = $props();
</script>

<Sheet.Root bind:open>
  <Sheet.Content {side} class={className} showCloseButton={false}>
    <div class="flex items-center justify-between border-b px-4 py-3">
      <Sheet.Title class="flex items-center gap-2 text-sm font-semibold">
        {@render titleIcon?.()}{title}
      </Sheet.Title>
      <Sheet.Close class="rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-foreground" aria-label="Close">
        <X class="h-4 w-4" />
      </Sheet.Close>
    </div>
    <div class="min-h-0 flex-1 overflow-hidden">{@render children?.()}</div>
  </Sheet.Content>
</Sheet.Root>
