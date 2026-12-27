import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createAssistantMessageEventStream } from '@earendil-works/pi-ai/utils/event-stream';
import type { Api, AssistantMessage, Context, Model } from '@earendil-works/pi-ai';
import { createAgentModels, withModelFallbacks } from '../src/lib/server/agent/models.ts';
import {
  activeProviderName,
  fallbackTargetsFor,
  listProviderOptions,
  parseModelTargets,
  resolveActiveModel
} from '../src/lib/server/agent/providers.ts';

describe('createAgentModels', () => {
  it('selects the built-in provider and its catalog model', () => {
    const config = createAgentModels({
      MODEL_PROVIDER: 'openai',
      MODEL_ID: 'gpt-4o-mini'
    });

    assert.equal(config.modelProvider, 'openai');
    assert.equal(config.modelId, 'gpt-4o-mini');
    assert.ok(config.models.getModel('openai', 'gpt-4o-mini'));
  });

  it('honors MODEL_ID for the provider chosen in guided setup', () => {
    const custom = createAgentModels({
      MODEL_PROVIDER: 'openai',
      MODEL_ID: 'my-custom-model'
    });
    assert.equal(custom.modelId, 'my-custom-model');

    const catalogDefault = createAgentModels({
      MODEL_PROVIDER: 'opencode-go'
    });
    assert.equal(catalogDefault.modelId, 'deepseek-v4.1-flash');
  });

  it('does not register a self-hosted OpenAI-compatible provider', () => {
    const config = createAgentModels({
      MODEL_PROVIDER: 'openai',
      FREELLM_BASE_URL: 'http://127.0.0.1:3001',
      MODEL_BASE_URL: 'http://127.0.0.1:3001'
    });

    assert.equal(config.modelProvider, 'openai');
    assert.equal(config.models.getProvider('openai-compatible'), undefined);
  });
});

describe('UI provider catalog', () => {
  const catalogModels: Record<string, string> = {
    openai: 'gpt-4o-mini',
    anthropic: 'claude-sonnet-4-5',
    'opencode-go': 'deepseek-v4.1-flash',
    openrouter: 'anthropic/claude-sonnet-4.5',
    deepseek: 'deepseek-chat'
  };

  function fakeModels(authProviders: string[], extraModels: Record<string, string[]> = {}) {
    return {
      getModel: (provider: string, modelId: string) => {
        if (catalogModels[provider] === modelId) return {};
        if (extraModels[provider]?.includes(modelId)) return {};
        return undefined;
      },
      checkAuth: async (provider: string) =>
        authProviders.includes(provider) ||
        Object.keys(extraModels).includes(provider)
          ? { source: 'test', type: 'api_key' }
          : undefined
    } as never;
  }

  it('lists only configured providers whose effective model is registered', async () => {
    const defaultState = { modelProvider: 'opencode-go', modelId: 'deepseek-v4.1-flash' };
    assert.deepEqual(await listProviderOptions(fakeModels(['opencode-go', 'openai']), defaultState), [
      { id: 'openai', name: 'OpenAI' },
      { id: 'opencode-go', name: 'Opencode GO' }
    ]);
    assert.deepEqual(await listProviderOptions(fakeModels(['opencode-go']), defaultState), [
      { id: 'opencode-go', name: 'Opencode GO' }
    ]);
    assert.deepEqual(
      await listProviderOptions(
        fakeModels([], { openai: ['my-custom-model'] }),
        { modelProvider: 'openai', modelId: 'my-custom-model' }
      ),
      [{ id: 'openai', name: 'OpenAI' }]
    );
  });

  it('resolves the active provider to its own model, with MODEL_ID winning for the default provider', () => {
    assert.deepEqual(
      resolveActiveModel({
        activeProvider: 'openai',
        modelProvider: 'opencode-go',
        modelId: 'deepseek-v4.1-flash'
      }),
      { provider: 'openai', modelId: 'gpt-4o-mini' }
    );
    assert.deepEqual(
      resolveActiveModel({
        activeProvider: 'openai',
        modelProvider: 'openai',
        modelId: 'my-custom-model'
      }),
      { provider: 'openai', modelId: 'my-custom-model' }
    );
    assert.equal(
      activeProviderName({ activeProvider: 'openai', modelProvider: 'opencode-go' }),
      'OpenAI'
    );
  });
});

describe('model fallback configuration', () => {
  type AgentModels = Parameters<typeof withModelFallbacks>[0];
  type Scripted = {
    stopReason: AssistantMessage['stopReason'];
    text?: string;
    errorMessage?: string;
  };

  function fakeModel(provider: string, id: string): Model<Api> {
    return {
      id,
      name: id,
      api: 'openai-completions',
      provider,
      baseUrl: 'http://127.0.0.1:1/v1',
      reasoning: false,
      input: ['text'],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 32768,
      maxTokens: 4096
    };
  }

  function assistantMessage(model: Model<Api>, script: Scripted): AssistantMessage {
    return {
      role: 'assistant',
      content: script.text ? [{ type: 'text', text: script.text }] : [],
      api: model.api,
      provider: model.provider,
      model: model.id,
      usage: {
        input: 0,
        output: 0,
        cacheRead: 0,
        cacheWrite: 0,
        totalTokens: 0,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 }
      },
      stopReason: script.stopReason,
      ...(script.errorMessage ? { errorMessage: script.errorMessage } : {}),
      timestamp: Date.now()
    };
  }

  function fakeBase(scripts: Record<string, Scripted | Scripted[]>) {
    const calls: string[] = [];
    const models = new Map<string, Model<Api>>();
    for (const key of Object.keys(scripts)) {
      const slash = key.indexOf('/');
      models.set(key, fakeModel(key.slice(0, slash), key.slice(slash + 1)));
    }
    const base = {
      getModel: (provider: string, id: string) => models.get(`${provider}/${id}`),
      checkAuth: async () => ({ source: 'test', type: 'api_key' }),
      streamSimple: (model: Model<Api>) => {
        const key = `${model.provider}/${model.id}`;
        calls.push(key);
        const script = scripts[key];
        const next = Array.isArray(script) ? script.shift() : script;
        if (!next) throw new Error(`No script for ${key}`);
        const result = assistantMessage(model, next);
        const stream = createAssistantMessageEventStream();
        queueMicrotask(() => {
          if (result.stopReason === 'error' || result.stopReason === 'aborted') {
            stream.push({ type: 'error', reason: result.stopReason, error: result });
          } else {
            stream.push({
              type: 'done',
              reason: result.stopReason as 'stop' | 'length' | 'toolUse' | 'deferred',
              message: result
            });
          }
          stream.end(result);
        });
        return stream;
      }
    } as unknown as AgentModels;
    return { base, calls };
  }

  const context: Context = { messages: [{ role: 'user', content: 'hi', timestamp: 0 }] };

  it('does not fall back away from OpenRouter when its ZDR-restricted request fails', async () => {
    const { base, calls } = fakeBase({
      'openrouter/model': { stopReason: 'error', errorMessage: 'no matching endpoint' },
      'opencode-go/fallback': { stopReason: 'stop', text: 'not ZDR' }
    });
    const models = withModelFallbacks(base, [{ provider: 'opencode-go', modelId: 'fallback' }]);
    const result = await models.streamSimple(models.getModel('openrouter', 'model')!, context).result();
    assert.equal(result.stopReason, 'error');
    assert.deepEqual(calls, ['openrouter/model']);
  });

  it('parses configured fallbacks and defaults Opencode GO to its free model', () => {
    assert.deepEqual(parseModelTargets('opencode/deepseek-v4.1-flash-free, openrouter/anthropic/claude'), [
      { provider: 'opencode', modelId: 'deepseek-v4.1-flash-free' },
      { provider: 'openrouter', modelId: 'anthropic/claude' }
    ]);
    assert.throws(() => parseModelTargets('not-a-target'), /provider\/model/);
    assert.deepEqual(fallbackTargetsFor('opencode-go'), [
      { provider: 'opencode-go', modelId: 'iceman-contributor-free' },
      { provider: 'opencode-go', modelId: 'beam-contributor' },
      { provider: 'opencode', modelId: 'deepseek-v4.1-flash-free' },
      { provider: 'opencode', modelId: 'muse-ember-1.1-free' }
    ]);
    assert.deepEqual(
      fallbackTargetsFor('opencode-go', [{ provider: 'openai', modelId: 'gpt-4o-mini' }]),
      [{ provider: 'openai', modelId: 'gpt-4o-mini' }]
    );
    assert.deepEqual(fallbackTargetsFor('openai'), []);
  });

  it('falls back to the configured model when the primary request errors', async () => {
    const { base, calls } = fakeBase({
      'opencode-go/deepseek-v4.1-flash': { stopReason: 'error', errorMessage: '429 GoUsageLimitError' },
      'opencode/deepseek-v4.1-flash-free': { stopReason: 'stop', text: 'fallback answer' },
      'opencode/muse-ember-1.1-free': { stopReason: 'stop', text: 'muse answer' },
      'opencode-go/iceman-contributor-free': { stopReason: 'stop', text: 'iceman answer' },
      'opencode-go/beam-contributor': { stopReason: 'stop', text: 'beam answer' }
    });
    const models = withModelFallbacks(base, [{ provider: 'opencode', modelId: 'deepseek-v4.1-flash-free' }]);
    const primary = models.getModel('opencode-go', 'deepseek-v4.1-flash');
    assert.ok(primary);

    const result = await models.completeSimple(primary, context);

    assert.equal(result.stopReason, 'stop');
    assert.equal(result.provider, 'opencode');
    assert.equal(result.model, 'deepseek-v4.1-flash-free');
    assert.equal(result.content[0]?.type, 'text');
    assert.deepEqual(calls, ['opencode-go/deepseek-v4.1-flash', 'opencode/deepseek-v4.1-flash-free']);
  });

  it('leaves successful and aborted requests on the primary model', async () => {
    const success = fakeBase({
      'opencode-go/deepseek-v4.1-flash': { stopReason: 'stop', text: 'direct answer' },
      'opencode/deepseek-v4.1-flash-free': { stopReason: 'stop', text: 'fallback answer' },
      'opencode/muse-ember-1.1-free': { stopReason: 'stop', text: 'muse answer' },
      'opencode-go/iceman-contributor-free': { stopReason: 'stop', text: 'iceman answer' },
      'opencode-go/beam-contributor': { stopReason: 'stop', text: 'beam answer' }
    });
    const successModels = withModelFallbacks(success.base);
    const primary = successModels.getModel('opencode-go', 'deepseek-v4.1-flash');
    assert.ok(primary);
    const successResult = await successModels.completeSimple(primary, context);
    assert.equal(successResult.model, 'deepseek-v4.1-flash');
    assert.deepEqual(success.calls, ['opencode-go/deepseek-v4.1-flash']);

    const aborted = fakeBase({
      'opencode-go/deepseek-v4.1-flash': { stopReason: 'aborted', errorMessage: 'aborted' },
      'opencode/deepseek-v4.1-flash-free': { stopReason: 'stop', text: 'fallback answer' },
      'opencode/muse-ember-1.1-free': { stopReason: 'stop', text: 'muse answer' },
      'opencode-go/iceman-contributor-free': { stopReason: 'stop', text: 'iceman answer' },
      'opencode-go/beam-contributor': { stopReason: 'stop', text: 'beam answer' }
    });
    const abortedModels = withModelFallbacks(aborted.base);
    const abortedPrimary = abortedModels.getModel('opencode-go', 'deepseek-v4.1-flash');
    assert.ok(abortedPrimary);
    const abortedResult = await abortedModels.completeSimple(abortedPrimary, context);
    assert.equal(abortedResult.stopReason, 'aborted');
    assert.deepEqual(aborted.calls, ['opencode-go/deepseek-v4.1-flash']);
  });

  it('tries each configured fallback in order until one succeeds', async () => {
    const { base, calls } = fakeBase({
      'opencode-go/deepseek-v4.1-flash': { stopReason: 'error', errorMessage: 'GoUsageLimitError' },
      'opencode/deepseek-v4.1-flash-free': { stopReason: 'error', errorMessage: 'FreeUsageLimitError' },
      'opencode/flint-v1.1-free': { stopReason: 'stop', text: 'second fallback answer' }
    });
    const models = withModelFallbacks(base, [
      { provider: 'opencode', modelId: 'deepseek-v4.1-flash-free' },
      { provider: 'opencode', modelId: 'flint-v1.1-free' }
    ]);
    const primary = models.getModel('opencode-go', 'deepseek-v4.1-flash');
    assert.ok(primary);

    const result = await models.completeSimple(primary, context);

    assert.equal(result.stopReason, 'stop');
    assert.equal(result.model, 'flint-v1.1-free');
    assert.deepEqual(calls, [
      'opencode-go/deepseek-v4.1-flash',
      'opencode/deepseek-v4.1-flash-free',
      'opencode/flint-v1.1-free'
    ]);
  });

  it('remembers a successful fallback per session and respects selection changes', async () => {
    const { base, calls } = fakeBase({
      'opencode-go/primary': { stopReason: 'error', errorMessage: 'quota' },
      'opencode-go/fallback': { stopReason: 'stop', text: 'answer' },
      'openai/other': { stopReason: 'stop', text: 'other' }
    });
    const models = withModelFallbacks(base, [{ provider: 'opencode-go', modelId: 'fallback' }]);
    const primary = models.getModel('opencode-go', 'primary')!;
    const other = models.getModel('openai', 'other')!;
    await models.completeSimple(primary, context, { sessionId: 'one' });
    await models.completeSimple(primary, context, { sessionId: 'one' });
    await models.completeSimple(primary, context, { sessionId: 'two' });
    await models.completeSimple(other, context, { sessionId: 'one' });
    await models.completeSimple(primary, context, { sessionId: 'one' });
    assert.deepEqual(calls, [
      'opencode-go/primary', 'opencode-go/fallback',
      'opencode-go/fallback',
      'opencode-go/primary', 'opencode-go/fallback',
      'openai/other',
      'opencode-go/primary', 'opencode-go/fallback'
    ]);
  });

  it('tries the rest of the chain when a sticky fallback stops working', async () => {
    const { base, calls } = fakeBase({
      'opencode-go/primary': { stopReason: 'error', errorMessage: 'quota' },
      'opencode-go/first': [
        { stopReason: 'stop', text: 'first' },
        { stopReason: 'error', errorMessage: 'unavailable' }
      ],
      'opencode-go/second': { stopReason: 'stop', text: 'second' }
    });
    const models = withModelFallbacks(base, [
      { provider: 'opencode-go', modelId: 'first' },
      { provider: 'opencode-go', modelId: 'second' }
    ]);
    const primary = models.getModel('opencode-go', 'primary')!;
    await models.completeSimple(primary, context, { sessionId: 'one' });
    await models.completeSimple(primary, context, { sessionId: 'one' });
    await models.completeSimple(primary, context, { sessionId: 'one' });
    assert.deepEqual(calls, [
      'opencode-go/primary', 'opencode-go/first',
      'opencode-go/first', 'opencode-go/second',
      'opencode-go/second'
    ]);
  });

  it('does not combine a partial failed stream with a fallback response', async () => {
    const primary = fakeModel('opencode-go', 'primary');
    const fallback = fakeModel('opencode-go', 'fallback');
    const calls: string[] = [];
    const base = {
      getModel: (_provider: string, id: string) => id === 'fallback' ? fallback : primary,
      checkAuth: async () => ({ source: 'test', type: 'api_key' }),
      streamSimple: (model: Model<Api>) => {
        calls.push(model.id);
        const stream = createAssistantMessageEventStream();
        const result = assistantMessage(model, { stopReason: 'error', errorMessage: 'connection lost' });
        queueMicrotask(() => {
          stream.push({ type: 'start', partial: result });
          stream.push({ type: 'text_delta', contentIndex: 0, delta: 'partial', partial: result });
          stream.push({ type: 'error', reason: 'error', error: result });
          stream.end(result);
        });
        return stream;
      }
    } as unknown as AgentModels;
    const models = withModelFallbacks(base, [{ provider: 'opencode-go', modelId: 'fallback' }]);
    const events = [];
    for await (const event of models.streamSimple(primary, context, { sessionId: 'one' })) events.push(event.type);
    assert.deepEqual(calls, ['primary']);
    assert.deepEqual(events, ['start', 'text_delta', 'error']);
  });

  it('does not let an older in-flight call overwrite a newer model selection', async () => {
    const { base, calls } = fakeBase({
      'opencode-go/primary': { stopReason: 'error', errorMessage: 'quota' },
      'opencode-go/fallback': { stopReason: 'stop', text: 'answer' },
      'openai/other': { stopReason: 'stop', text: 'other' }
    });
    const original = base.streamSimple.bind(base);
    let release!: () => void;
    base.streamSimple = (model, context, options) => {
      if (model.id !== 'fallback') return original(model, context, options);
      const stream = createAssistantMessageEventStream();
      release = () => {
        const result = assistantMessage(model, { stopReason: 'stop', text: 'answer' });
        stream.push({ type: 'done', reason: 'stop', message: result });
        stream.end(result);
      };
      return stream;
    };
    const models = withModelFallbacks(base, [{ provider: 'opencode-go', modelId: 'fallback' }]);
    const primary = models.getModel('opencode-go', 'primary')!;
    const other = models.getModel('openai', 'other')!;
    const oldCall = models.completeSimple(primary, context, { sessionId: 'one' });
    while (!release) await new Promise<void>((resolve) => setImmediate(resolve));
    await models.completeSimple(other, context, { sessionId: 'one' });
    release();
    await oldCall;
    const next = models.completeSimple(primary, context, { sessionId: 'one' });
    while (calls.filter((call) => call === 'opencode-go/primary').length < 2) {
      await new Promise<void>((resolve) => setImmediate(resolve));
    }
    // Let the fallback start before resolving it.
    await new Promise<void>((resolve) => setImmediate(resolve));
    release();
    await next;
    assert.deepEqual(calls, ['opencode-go/primary', 'openai/other', 'opencode-go/primary']);
  });
});
