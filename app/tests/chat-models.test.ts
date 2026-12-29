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
    assert.equal(choices.length, CHAT_MODELS.openrouter.length);
    assert.ok(choices.every((model) => model.provider === 'openrouter'));
  });

  it('exposes every supported authenticated provider and its default or catalog models', async () => {
    const { models } = createAgentModels({});
    const authenticated = Object.create(models);
    authenticated.checkAuth = async () => ({ source: 'test', type: 'api_key' });
    const choices = await listChatModels(authenticated);
    for (const [provider, id] of [
      ['openai', 'gpt-4o-mini'],
      ['openai', 'gpt-5'],
      ['anthropic', 'claude-sonnet-4-5'],
      ['anthropic', 'claude-sonnet-4-6'],
      ['deepseek', 'deepseek-flash'],
      ['openrouter', 'openrouter/free'],
      ['opencode-go', 'deepseek-v4.1-flash'],
      ['openrouter', 'tencent/hy4.1-flash']
    ]) {
      assert.ok(choices.some((model) => model.provider === provider && model.id === id), `${provider}/${id}`);
    }
    assert.ok(choices.some((model) => model.provider === 'opencode-go' && model.providerName === 'OpenCode Go'));
    assert.ok(choices.some((model) => model.provider === 'openai' && model.providerName === 'OpenAI'));
    assert.equal(choices.find((model) => model.provider === 'opencode-go' && model.id === 'hy4-flash')?.name, 'Hy4.1 Flash');
    assert.ok(!choices.some((model) => model.id === 'anthropic/claude-sonnet-4.5' || model.id === 'deepseek-chat' || model.id === 'deepseek-v4-pro'));
  });

  it('preserves the configured current model even when it is outside the curated catalog', async () => {
    const { models } = createAgentModels({});
    const authenticated = Object.create(models);
    authenticated.checkAuth = async () => ({ source: 'test', type: 'api_key' });
    const choices = await listChatModels(authenticated, {
      modelProvider: 'openai',
      modelId: 'my-custom-model',
      activeProvider: 'openai'
    });
    assert.ok(choices.some((model) => model.provider === 'openai' && model.id === 'my-custom-model'));

    const openaiOnly = Object.create(models);
    openaiOnly.checkAuth = async (provider: string) => provider === 'openai' ? { source: 'test', type: 'api_key' } : undefined;
    const choicesForProvider = await listChatModels(openaiOnly, {
      modelProvider: 'openai',
      modelId: 'gpt-4o-mini',
      activeProvider: 'openai'
    });
    assert.ok(choicesForProvider.length > 0);
    assert.ok(choicesForProvider.every((model) => model.provider === 'openai'));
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
