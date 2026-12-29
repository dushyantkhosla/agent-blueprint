<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import * as Sidebar from '$lib/components/ui/sidebar';

  let { children }: { children?: Snippet } = $props();

  // Desktop open/collapsed state, persisted under the same localStorage key
  // the hand-rolled sidebar used ('1' = collapsed). The Provider also writes
  // its own `sidebar:state` cookie; ours keeps existing preferences working.
  const SIDEBAR_COLLAPSED_KEY = 'agent.chat.sidebarCollapsed';
  let sidebarOpen = $state(true);

  onMount(() => {
    try {
      sidebarOpen = localStorage.getItem(SIDEBAR_COLLAPSED_KEY) !== '1';
    } catch {
      sidebarOpen = true;
    }
  });

  function persistSidebarOpen(open: boolean) {
    try {
      localStorage.setItem(SIDEBAR_COLLAPSED_KEY, open ? '0' : '1');
    } catch {
      // Storage unavailable; choice still applies for this session.
    }
  }
</script>

<Sidebar.Provider bind:open={sidebarOpen} onOpenChange={persistSidebarOpen}>
  {@render children?.()}
</Sidebar.Provider>
