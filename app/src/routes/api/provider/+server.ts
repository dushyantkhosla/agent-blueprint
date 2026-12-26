import { json } from '@sveltejs/kit';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import { getConversation } from '$lib/server/conversations';
import { getRuntime } from '$lib/server/agent/harness';
import { findProviderSelection, listProviderOptions } from '$lib/server/agent/providers.ts';
import type { RequestHandler } from './$types';

export const POST: RequestHandler = async ({ request }) => {
  const runtime = await getRuntime();
  const body = (await request.json().catch(() => ({}))) as {
    provider?: unknown;
    conversationId?: unknown;
  };
  const providerId = typeof body.provider === 'string' ? body.provider.trim() : '';
  if (!providerId) return json({ error: 'provider is required' }, { status: 400 });

  const selection = await findProviderSelection(runtime.models, runtime, providerId);
  if (!selection) {
    return json({ error: `Provider "${providerId}" is not available.` }, { status: 400 });
  }

  runtime.activeProvider = selection.id;
  const model = { provider: selection.id, modelId: selection.modelId };

  // Apply to the open conversation right away so an in-flight run's next LLM
  // call uses the new provider (idle conversations are updated on next submit).
  const rawConversationId =
    typeof body.conversationId === 'number' || typeof body.conversationId === 'string'
      ? String(body.conversationId)
      : undefined;
  if (rawConversationId) {
    const conversation = await getConversation(runtime, rawConversationId);
    if (conversation) {
      try {
        await conversation.configure({ model }, BACKGROUND_CONTEXT);
      } catch (error) {
        return json(
          { error: error instanceof Error ? error.message : String(error) },
          { status: 409 }
        );
      }
    }
  }

  return json({
    activeProvider: selection.id,
    providers: await listProviderOptions(runtime.models, runtime)
  });
};
