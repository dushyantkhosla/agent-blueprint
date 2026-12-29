import { getSupportedThinkingLevels } from '@earendil-works/pi-ai/models';
import type { Api, Model, ModelThinkingLevel } from '@earendil-works/pi-ai';
import type { Models } from '@earendil-works/pi-ai/models';
import {
  AGENT_PROVIDERS,
  modelIdForProvider,
  providerDefinition,
  resolveActiveModel,
  type ProviderState
} from './providers.ts';

// Metadata for models not yet in the bundled pi-ai catalog, from models.dev.
// Prefer bundled metadata automatically when the dependency is updated.
const additional = [
  { provider: 'opencode-go', id: 'muse-ember-1.1', name: 'Muse Ember 1.1', maxTokens: 270000, input: 0.07, output: 0.35, cacheRead: 0.002, levels: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'] },
  { provider: 'openrouter', id: 'tencent/hy4.1-flash', name: 'Hy4.1 Flash', maxTokens: 65536, input: 0.035, output: 0.1405, cacheRead: 0.0015, levels: ['off', 'high'] },
  { provider: 'openrouter', id: 'deepseek/deepseek-v4.1-flash-1214', name: 'DeepSeek V4.1 Flash 1214', maxTokens: 384000, input: 0.02, output: 0.1, cacheRead: 0.018, levels: ['off', 'low', 'high', 'max'] },
  { provider: 'openrouter', id: 'meta/muse-ember-1.1', name: 'Muse Ember 1.1', maxTokens: 524288, input: 0.07, output: 0.35, cacheRead: 0.002, levels: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'] },
  { provider: 'openrouter', id: 'mistralai/mistral-5-nano', name: 'Mistral 5 Nano', maxTokens: 262144, input: 0.042, output: 0.12, cacheRead: 0.005, levels: ['low', 'high', 'max'] }
] as const;

// Curated model lists for providers with large or hand-picked catalogs. Other
// supported providers expose their full bundled catalog plus their configured
// default/current model.
export const CHAT_MODELS: Readonly<Record<string, readonly string[]>> = {
  openai: ['gpt-4o-mini'],
  anthropic: ['claude-sonnet-4-5'],
  'opencode-go': ['beam-contributor', 'deepseek-v4.1-flash', 'hy4-flash', 'iceman-contributor-free', 'muse-ember-1.1'],
  openrouter: ['openrouter/free', 'tencent/hy4.1-flash', 'deepseek/deepseek-v4.1-flash-1214', 'meta/muse-ember-1.1', 'mistralai/mistral-5-nano'],
  deepseek: ['deepseek-flash']
};

// Catalog display names can lag behind provider renames; override them here.
const MODEL_NAME_OVERRIDES: Readonly<Record<string, string>> = {
  'opencode-go:hy4-flash': 'Hy4.1 Flash'
};

const CATALOG_CURATED_PROVIDERS = new Set(['opencode-go', 'openrouter', 'deepseek']);

const levels: ModelThinkingLevel[] = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];

export type ChatModelChoice = {
  provider: string;
  providerName: string;
  id: string;
  name: string;
  thinkingLevels: ModelThinkingLevel[];
};

export type ChatModelState = Pick<ProviderState, 'modelProvider' | 'modelId' | 'activeProvider'>;

export function registerChatModels(models: ReturnType<typeof import('@earendil-works/pi-ai/providers/all').builtinModels>) {
  for (const providerId of new Set([...Object.keys(CHAT_MODELS), ...additional.map((entry) => entry.provider)])) {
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

function catalogModels(models: Models, providerId: string): readonly Model<Api>[] {
  const provider = typeof models.getProvider === 'function' ? models.getProvider(providerId) : undefined;
  if (!provider || typeof provider.getModels !== 'function') return [];
  try {
    return provider.getModels() as readonly Model<Api>[];
  } catch {
    return [];
  }
}

function providerName(models: Models, providerId: string): string {
  const provider = typeof models.getProvider === 'function' ? models.getProvider(providerId) : undefined;
  return provider?.name ?? providerDefinition(providerId)?.name ?? providerId;
}

export async function listChatModels(
  models: Models,
  state?: Partial<ChatModelState>
): Promise<ChatModelChoice[]> {
  const configuredState = state?.modelProvider
    ? { modelProvider: state.modelProvider, modelId: state.modelId ?? '', activeProvider: state.activeProvider }
    : undefined;
  const current = configuredState ? resolveActiveModel(configuredState) : undefined;
  const providerIds = [
    ...AGENT_PROVIDERS.map((provider) => provider.id),
    ...Object.keys(CHAT_MODELS),
    ...(configuredState ? [configuredState.modelProvider] : []),
    ...(configuredState?.activeProvider ? [configuredState.activeProvider] : []),
    ...(current ? [current.provider] : [])
  ].filter((provider, index, all) => all.indexOf(provider) === index);

  const result: ChatModelChoice[] = [];
  const seen = new Set<string>();
  for (const providerId of providerIds) {
    const auth = await models.checkAuth(providerId).catch(() => undefined);
    const isConfigured = configuredState !== undefined && (
      providerId === configuredState.modelProvider ||
      providerId === configuredState.activeProvider ||
      providerId === current?.provider
    );
    if (!auth && !isConfigured) continue;

    const catalog = catalogModels(models, providerId);
    const catalogById = new Map(catalog.map((model) => [model.id, model]));
    const ids: string[] = [];
    const addId = (id: string | undefined) => {
      if (id && !ids.includes(id)) ids.push(id);
    };
    for (const id of CHAT_MODELS[providerId] ?? []) addId(id);
    if (!CATALOG_CURATED_PROVIDERS.has(providerId)) {
      for (const model of catalog) addId(model.id);
    }
    if (configuredState) addId(modelIdForProvider(configuredState, providerId));
    else if (!CATALOG_CURATED_PROVIDERS.has(providerId)) addId(providerDefinition(providerId)?.modelId);
    if (current?.provider === providerId) addId(current.modelId);

    const name = providerName(models, providerId);
    for (const id of ids) {
      const key = `${providerId}:${id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const model = catalogById.get(id) ?? models.getModel(providerId, id);
      if (!model && !(CHAT_MODELS[providerId]?.includes(id) || providerDefinition(providerId)?.modelId === id || current?.provider === providerId || configuredState?.modelProvider === providerId)) {
        continue;
      }
      result.push({
        provider: providerId,
        providerName: name,
        id,
        name: MODEL_NAME_OVERRIDES[key] ?? model?.name ?? id,
        thinkingLevels: model ? getSupportedThinkingLevels(model) : ['off']
      });
    }
  }
  return result;
}
