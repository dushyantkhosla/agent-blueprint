import { it } from 'node:test';
import assert from 'node:assert/strict';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import { Harness, createRegistry } from '@earendil-works/pi-durable';
import { MemoryStorage } from '@earendil-works/pi-durable/storage/memory';
import { createAssistantMessageEventStream } from '@earendil-works/pi-ai/utils/event-stream';
import { createAgentModels } from '../src/lib/server/agent/models.ts';
import { submitChatTurn } from '../src/lib/server/agent/chat-turn.ts';

it('atomically rejects busy turns and leaves settings unchanged on retries', async () => {
  const { models } = createAgentModels({});
  const controlled = Object.create(models);
  controlled.streamSimple = () => createAssistantMessageEventStream();
  const harness = await Harness.open(new MemoryStorage(), { models: controlled, registry: createRegistry() }, BACKGROUND_CONTEXT);
  try {
    const conversation = await harness.createConversation({ ownership: { kind: 'ownerless' } }, BACKGROUND_CONTEXT);
    const first = { content: 'first', requestId: 'one', model: { provider: 'opencode-go', modelId: 'beam-contributor' }, thinkingLevel: 'high' as const };
    const id = await submitChatTurn(conversation, first);
    const second = { content: 'second', requestId: 'two', model: { provider: 'openrouter', modelId: 'tencent/hy4.1-flash' }, thinkingLevel: 'off' as const };
    await assert.rejects(submitChatTurn(conversation, second));
    assert.equal(await submitChatTurn(conversation, { ...second, requestId: 'one' }), id);
    const agent = await conversation.agent(BACKGROUND_CONTEXT);
    assert.deepEqual(agent.model, first.model);
    assert.equal(agent.thinkingLevel, 'high');
  } finally {
    await harness.close(BACKGROUND_CONTEXT);
  }
});
