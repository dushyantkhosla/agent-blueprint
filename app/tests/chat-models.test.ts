import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createAgentModels, withModelFallbacks } from '../src/lib/server/agent/models.ts';
import { CHAT_MODELS, listChatModels } from '../src/lib/server/agent/chat-models.ts';

describe('chat model selection', () => {
  it('registers every whitelisted model with model-specific thinking levels', async () => {
    const { models } = createAgentModels({});
    const authenticated = Object.create(models);
    authenticated.checkAuth = async () => ({ source: 'test', type: 'api_key' });
    const choices = await listChatModels(authenticated);
    assert.equal(choices.length, 9);
    for (const [provider, ids] of Object.entries(CHAT_MODELS)) {
      for (const id of ids) assert.ok(choices.some((model) => model.provider === provider && model.id === id));
    }
    assert.deepEqual(choices.find((model) => model.id === 'tencent/hy4.1-flash')?.thinkingLevels, ['off', 'high']);
    assert.deepEqual(choices.find((model) => model.id === 'mistralai/mistral-5-nano')?.thinkingLevels, ['low', 'high', 'max']);
  });

  it('only exposes authenticated providers', async () => {
    const { models } = createAgentModels({});
    const authenticated = Object.create(models);
    authenticated.checkAuth = async (provider: string) => provider === 'openrouter' ? {} : undefined;
    const choices = await listChatModels(authenticated);
    assert.equal(choices.length, 4);
    assert.ok(choices.every((model) => model.provider === 'openrouter'));
  });

  it('adds OpenRouter routing preferences after an existing payload transform', async () => {
    const { models: base } = createAgentModels({});
    let captured: unknown;
    const fake = Object.create(base);
    fake.streamSimple = (model: unknown, _context: unknown, options: { onPayload: (body: unknown, model: unknown) => Promise<unknown> }) => {
      captured = options.onPayload({ model: 'original' }, model);
      return {};
    };
    const models = withModelFallbacks(fake);
    const model = base.getModel('openrouter', 'tencent/hy4.1-flash')!;
    models.streamSimple(model, { messages: [] }, { onPayload: () => ({ model: 'changed', provider: { zdr: false } }) });
    assert.deepEqual(await captured, { model: 'changed', provider: { quantizations: ['fp4', 'fp8'], sort: 'price', zdr: true } });
  });
});
