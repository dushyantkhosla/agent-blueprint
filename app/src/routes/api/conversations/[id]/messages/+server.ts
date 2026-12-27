import { json } from '@sveltejs/kit';
import { getConversation } from '$lib/server/conversations';
import { validateMessageContent } from '$lib/server/message-limit';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';
import { resolveActiveModel } from '$lib/server/agent/providers.ts';
import { listChatModels } from '$lib/server/agent/chat-models';
import { submitChatTurn } from '$lib/server/agent/chat-turn';

export const POST: RequestHandler = async ({ params, request }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });

  const body = (await request.json().catch(() => ({}))) as {
    content?: unknown;
    whenBusy?: unknown;
    requestId?: unknown;
    model?: unknown;
    thinkingLevel?: unknown;
  };
  const validation = validateMessageContent(body.content);
  if (!validation.ok) return json({ error: validation.error }, { status: 400 });
  const content = validation.content;

  // whenBusy is native Pi Durable concurrency: "steer" joins the running
  // turn, "followUp" queues and starts the next run. No custom lock queue.
  const whenBusy = body.whenBusy === 'steer' ? 'steer' : 'followUp';
  const requestId = typeof body.requestId === 'string' && body.requestId ? body.requestId : undefined;

  try {
    if (body.model !== undefined || body.thinkingLevel !== undefined) {
      const requested = body.model as { provider?: unknown; id?: unknown } | null;
      const models = await listChatModels(runtime.models, runtime);
      const chosen = models.find((model) => model.provider === requested?.provider && model.id === requested?.id);
      if (!chosen || typeof body.thinkingLevel !== 'string' || !chosen.thinkingLevels.includes(body.thinkingLevel as typeof chosen.thinkingLevels[number])) {
        return json({ error: 'Model or thinking level is not available.' }, { status: 400 });
      }
      const thinkingLevel = body.thinkingLevel as typeof chosen.thinkingLevels[number];
      const id = await submitChatTurn(conversation, {
        content, requestId, model: { provider: chosen.provider, modelId: chosen.id }, thinkingLevel
      });
      return json({ id }, { status: 202 });
    }
    // The UI provider choice is global and applies to the next LLM call.
    await conversation.configure({ model: resolveActiveModel(runtime) }, BACKGROUND_CONTEXT);
    const submission = await conversation.submit(
      { type: 'input', content, whenBusy, ...(requestId ? { requestId } : {}) },
      BACKGROUND_CONTEXT
    );
    return json({ id: submission.id }, { status: 202 });
  } catch (error) {
    return json(
      { error: error instanceof Error ? error.message : String(error) },
      { status: 409 }
    );
  }
};
