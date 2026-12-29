<script lang="ts">
  import type { Snippet } from 'svelte';
  import * as Dialog from '$lib/components/ui/dialog';
  import { X } from '@lucide/svelte';

  let {
    open = $bindable(false),
    title,
    description,
    class: className = '',
    children
  }: {
    open?: boolean;
    title?: string;
    description?: string;
    class?: string;
    children?: Snippet;
  } = $props();
</script>

<Dialog.Root bind:open>
  <Dialog.Content class={className} showCloseButton={false}>
    {#if title}
      <Dialog.Title class="pr-8 text-lg font-semibold tracking-tight">{title}</Dialog.Title>
    {/if}
    {#if description}
      <Dialog.Description class="mt-1 text-sm text-muted-foreground">{description}</Dialog.Description>
    {/if}
    <div class="mt-4">{@render children?.()}</div>
    <Dialog.Close
      class="absolute right-4 top-4 rounded-md p-1 text-muted-foreground opacity-80 transition hover:bg-accent hover:opacity-100"
      aria-label="Close"
    >
      <X class="h-4 w-4" />
    </Dialog.Close>
  </Dialog.Content>
</Dialog.Root>
