import { getSupportedThinkingLevels } from '@earendil-works/pi-ai/models';
import type { Model, ModelThinkingLevel } from '@earendil-works/pi-ai';
import type { Models } from '@earendil-works/pi-ai/models';

// Metadata for models not yet in the bundled pi-ai catalog, from models.dev.
// Prefer bundled metadata automatically when the dependency is updated.
const additional = [
  { provider: 'opencode-go', id: 'muse-ember-1.1', name: 'Muse Ember 1.1', maxTokens: 270000, input: 0.07, output: 0.35, cacheRead: 0.002, levels: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'] },
  { provider: 'openrouter', id: 'tencent/hy4.1-flash', name: 'Hy4.1 Flash', maxTokens: 65536, input: 0.035, output: 0.1405, cacheRead: 0.0015, levels: ['off', 'high'] },
  { provider: 'openrouter', id: 'deepseek/deepseek-v4.1-flash-1214', name: 'DeepSeek V4.1 Flash 1214', maxTokens: 384000, input: 0.02, output: 0.1, cacheRead: 0.018, levels: ['off', 'low', 'high', 'max'] },
  { provider: 'openrouter', id: 'meta/muse-ember-1.1', name: 'Muse Ember 1.1', maxTokens: 524288, input: 0.07, output: 0.35, cacheRead: 0.002, levels: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'] },
  { provider: 'openrouter', id: 'mistralai/mistral-5-nano', name: 'Mistral 5 Nano', maxTokens: 262144, input: 0.042, output: 0.12, cacheRead: 0.005, levels: ['low', 'high', 'max'] }
] as const;

export const CHAT_MODELS: Readonly<Record<string, readonly string[]>> = {
  'opencode-go': ['beam-contributor', 'deepseek-v4.1-flash', 'hy4-flash', 'iceman-contributor-free', 'muse-ember-1.1'],
  openrouter: ['tencent/hy4.1-flash', 'deepseek/deepseek-v4.1-flash-1214', 'meta/muse-ember-1.1', 'mistralai/mistral-5-nano']
};

const levels: ModelThinkingLevel[] = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];

export function registerChatModels(models: ReturnType<typeof import('@earendil-works/pi-ai/providers/all').builtinModels>) {
  for (const providerId of Object.keys(CHAT_MODELS)) {
    const provider = models.getProvider(providerId);
    if (!provider) continue;
    const extras: Model<'openai-completions'>[] = additional.filter((entry) => entry.provider === providerId).map((entry) => ({
      id: entry.id, name: entry.name, provider: entry.provider, api: 'openai-completions',
      baseUrl: providerId === 'openrouter' ? 'https://openrouter.ai/api/v1' : 'https://opencode.ai/inference/go/openai/v1',
      input: ['text', 'image'], reasoning: true, contextWindow: 1048576, maxTokens: entry.maxTokens,
      cost: { input: entry.input, output: entry.output, cacheRead: entry.cacheRead, cacheWrite: 0 },
      thinkingLevelMap: Object.fromEntries(levels.map((level) => [level, (entry.levels as readonly string[]).includes(level) ? (level === 'off' ? 'none' : level) : null])),
      compat: providerId === 'openrouter' ? { thinkingFormat: 'openrouter' } : { supportsStore: false, maxTokensField: 'max_tokens' }
    }));
    const missing = () => extras.filter((model) => !provider.getModels().some((existing) => existing.id === model.id));
    models.setProvider({
      ...provider,
      getModels: () => [...provider.getModels(), ...missing()],
      getAllModels: () => [...(provider.getAllModels?.() ?? provider.getModels()), ...missing()]
    });
  }
}

export async function listChatModels(models: Models) {
  const result: Array<{ provider: string; providerName: string; id: string; name: string; thinkingLevels: ModelThinkingLevel[] }> = [];
  for (const [provider, ids] of Object.entries(CHAT_MODELS)) {
    if (!await models.checkAuth(provider).catch(() => undefined)) continue;
    for (const id of ids) {
      const model = models.getModel(provider, id);
      if (model) result.push({ provider, providerName: provider === 'openrouter' ? 'OpenRouter' : 'OpenCode Go', id, name: model.name, thinkingLevels: getSupportedThinkingLevels(model) });
    }
  }
  return result;
}
