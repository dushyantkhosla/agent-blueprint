import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import { configure, type Conversation } from '@earendil-works/pi-durable';
import type { ModelThinkingLevel } from '@earendil-works/pi-ai';

/** Admit and configure together: a rejected or retried input must not alter an active run. */
export function submitChatTurn(
  conversation: Conversation,
  input: { content: string; requestId?: string; model: { provider: string; modelId: string }; thinkingLevel: ModelThinkingLevel }
) {
  return conversation.commit(async (tx) => {
    if (input.requestId) {
      const existing = await tx.submissionByRequest(conversation.id, input.requestId);
      if (existing) {
        if (existing.type !== 'input') throw new Error('Request ID already belongs to another submission.');
        return existing.id;
      }
    }
    const id = await conversation.admit(tx, {
      type: 'input', content: input.content, whenBusy: 'reject', ...(input.requestId ? { requestId: input.requestId } : {})
    });
    await configure(tx, conversation.id, { model: input.model, thinkingLevel: input.thinkingLevel });
    return id;
  }, BACKGROUND_CONTEXT);
}
