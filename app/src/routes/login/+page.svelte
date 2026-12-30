<script lang="ts">
  import { goto } from '$app/navigation';
  import { Bot } from '@lucide/svelte';
  import ThemeToggle from '$lib/components/ThemeToggle.svelte';
  import { Alert, AlertDescription } from '$lib/components/ui/alert';
  import { Button } from '$lib/components/ui/button';
  import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
  import { Field, FieldLabel } from '$lib/components/ui/field';
  import { Input } from '$lib/components/ui/input';
  import { Spinner } from '$lib/components/ui/spinner';

  let token = $state('');
  let error = $state('');
  let submitting = $state(false);

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    if (!token.trim() || submitting) return;
    error = '';
    submitting = true;
    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ token: token.trim() })
      });
      if (!response.ok) {
        const data = (await response.json().catch(() => ({}))) as { error?: string };
        error = data.error ?? 'Authentication failed';
        return;
      }
      const params = new URLSearchParams(window.location.search);
      const next = params.get('next');
      const target =
        next && next.startsWith('/') && !next.startsWith('//') ? next : '/';
      await goto(target, { replaceState: true });
    } catch {
      error = 'Network error — is the agent server running?';
    } finally {
      submitting = false;
    }
  }
</script>

<svelte:head>
  <title>Sign in · Agent Blueprint</title>
</svelte:head>

<div class="relative flex min-h-full items-center justify-center bg-gradient-to-b from-background to-muted/50 p-4">
  <div class="absolute right-4 top-4">
    <ThemeToggle />
  </div>
  <Card class="w-full max-w-sm rounded-2xl p-7 shadow-sm">
    <CardHeader class="mb-6 flex-row items-center gap-3 space-y-0 p-0">
      <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-primary text-primary-foreground">
        <Bot class="h-5 w-5" />
      </div>
      <div class="space-y-0.5">
        <CardTitle class="text-lg tracking-tight">Agent Blueprint</CardTitle>
        <CardDescription class="text-xs">Enter your access token to continue</CardDescription>
      </div>
    </CardHeader>

    <CardContent class="p-0">
      <form onsubmit={submit} class="space-y-4">
        <Field>
          <FieldLabel for="token">Access token</FieldLabel>
          <Input
            id="token"
            type="password"
            bind:value={token}
            placeholder="PWA_AUTH_TOKEN"
            autocomplete="current-password"
            autofocus
          />
        </Field>
        {#if error}
          <Alert variant="destructive">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        {/if}
        <Button type="submit" class="w-full" disabled={submitting || !token.trim()}>
          {#if submitting}
            <Spinner /> Signing in…
          {:else}
            Continue
          {/if}
        </Button>
      </form>
      <p class="mt-5 text-xs leading-relaxed text-muted-foreground">
        The token is set with <code class="rounded bg-muted px-1 py-0.5">PWA_AUTH_TOKEN</code> in your
        <code class="rounded bg-muted px-1 py-0.5">.env</code>. The browser keeps an httpOnly session cookie.
      </p>
    </CardContent>
  </Card>
</div>
