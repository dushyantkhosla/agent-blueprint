import type { Models } from '@earendil-works/pi-ai/models';

export type ModelTarget = {
  provider: string;
  modelId: string;
};

export type AgentProviderDefinition = {
  id: string;
  name: string;
  modelId: string;
  fallbacks?: readonly ModelTarget[];
};

/**
 * Providers exposed in the UI, with default pinned model IDs. The provider
 * chosen during guided setup (MODEL_PROVIDER/MODEL_ID) is the initial active
 * provider, and its MODEL_ID overrides the default model ID below.
 * Fallbacks are tried in order when a model request ends in an error.
 */
export const AGENT_PROVIDERS: readonly AgentProviderDefinition[] = [
  { id: 'openai', name: 'OpenAI', modelId: 'gpt-4o-mini' },
  { id: 'anthropic', name: 'Anthropic', modelId: 'claude-sonnet-4-5' },
  {
    id: 'opencode-go',
    name: 'Opencode GO',
    modelId: 'deepseek-v4.1-flash',
    // OpenCode Go and OpenCode Zen share OPENCODE_API_KEY.
    fallbacks: [
      { provider: 'opencode-go', modelId: 'iceman-contributor-free' },
      { provider: 'opencode-go', modelId: 'beam-contributor' },
      { provider: 'opencode', modelId: 'deepseek-v4.1-flash-free' },
      { provider: 'opencode', modelId: 'muse-ember-1.1-free' }
    ]
  },
  { id: 'openrouter', name: 'OpenRouter', modelId: 'anthropic/claude-sonnet-4.5' },
  { id: 'deepseek', name: 'DeepSeek', modelId: 'deepseek-chat' }
];

/** Parse comma-separated `provider/model` fallback targets from configuration. */
export function parseModelTargets(raw: string | undefined): ModelTarget[] {
  if (!raw?.trim()) return [];
  return raw.split(/[,\n]+/).map((entry) => entry.trim()).filter(Boolean).map((entry) => {
    const slash = entry.indexOf('/');
    if (slash <= 0 || slash === entry.length - 1) {
      throw new Error(`Invalid fallback model "${entry}"; expected provider/model.`);
    }
    return { provider: entry.slice(0, slash), modelId: entry.slice(slash + 1) };
  });
}

/** Fallback chain for a provider: env override when set, else its catalog default. */
export function fallbackTargetsFor(
  providerId: string,
  configuredFallbacks: readonly ModelTarget[] = []
): readonly ModelTarget[] {
  if (configuredFallbacks.length > 0) return configuredFallbacks;
  return providerDefinition(providerId)?.fallbacks ?? [];
}

export type ProviderOption = {
  id: string;
  name: string;
};

export type ProviderSelection = ProviderOption & {
  modelId: string;
};

export type ProviderState = {
  modelProvider: string;
  modelId: string;
  activeProvider?: string;
};

export function providerDefinition(providerId: string): AgentProviderDefinition | undefined {
  return AGENT_PROVIDERS.find((provider) => provider.id === providerId);
}

export function modelIdForProvider(state: Pick<ProviderState, 'modelProvider' | 'modelId'>, providerId: string): string {
  if (providerId === state.modelProvider) return state.modelId;
  return providerDefinition(providerId)?.modelId ?? state.modelId;
}

export async function listProviderSelections(
  models: Models,
  state: Pick<ProviderState, 'modelProvider' | 'modelId'>
): Promise<ProviderSelection[]> {
  const selections: ProviderSelection[] = [];
  for (const provider of AGENT_PROVIDERS) {
    const modelId = modelIdForProvider(state, provider.id);
    if (!models.getModel(provider.id, modelId)) continue;
    const auth = await models.checkAuth(provider.id).catch(() => undefined);
    if (!auth) continue;
    selections.push({ id: provider.id, name: provider.name, modelId });
  }
  return selections;
}

/** Configured providers whose effective model is registered. */
export async function listProviderOptions(
  models: Models,
  state: Pick<ProviderState, 'modelProvider' | 'modelId'>
): Promise<ProviderOption[]> {
  return (await listProviderSelections(models, state)).map(({ id, name }) => ({ id, name }));
}

export async function findProviderSelection(
  models: Models,
  state: Pick<ProviderState, 'modelProvider' | 'modelId'>,
  providerId: string
): Promise<ProviderSelection | undefined> {
  return (await listProviderSelections(models, state)).find((selection) => selection.id === providerId);
}

export function resolveActiveModel(state: ProviderState): { provider: string; modelId: string } {
  const activeProvider = state.activeProvider || state.modelProvider;
  if (activeProvider === state.modelProvider) {
    return { provider: state.modelProvider, modelId: state.modelId };
  }
  const definition = providerDefinition(activeProvider);
  return definition
    ? { provider: definition.id, modelId: definition.modelId }
    : { provider: state.modelProvider, modelId: state.modelId };
}

export function activeProviderName(state: { activeProvider?: string; modelProvider: string }): string {
  const definition = providerDefinition(state.activeProvider ?? '') ?? providerDefinition(state.modelProvider);
  return definition?.name ?? state.activeProvider ?? state.modelProvider;
}
