<script lang="ts">
  import type { Snippet } from 'svelte';
  import * as Dialog from '$lib/components/ui/dialog';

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
  <Dialog.Content class={className}>
    {#if title || description}
      <Dialog.Header>
        {#if title}
          <Dialog.Title class="pr-8 text-lg font-semibold tracking-tight">{title}</Dialog.Title>
        {/if}
        {#if description}
          <Dialog.Description class="text-sm text-muted-foreground">{description}</Dialog.Description>
        {/if}
      </Dialog.Header>
    {/if}
    <div class="mt-4">{@render children?.()}</div>
  </Dialog.Content>
</Dialog.Root>
