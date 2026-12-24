import { builtinModels } from '@earendil-works/pi-ai/providers/all';
import { openAICompletionsApi } from '@earendil-works/pi-ai/api/openai-completions.lazy';
import { createProvider } from '@earendil-works/pi-ai/models';

const SELF_HOSTED_PROVIDER = 'openai-compatible';
const ZERO_COST = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 };
type OpenAICompletionsApi = ReturnType<typeof openAICompletionsApi>;
const withoutAuthorization: typeof globalThis.fetch = (input, init) => {
  const headers = new Headers(init?.headers);
  headers.delete('authorization');
  return globalThis.fetch(input, { ...init, headers });
};

function keylessOpenAICompletionsApi(api: OpenAICompletionsApi): OpenAICompletionsApi {
  return {
    ...api,
    stream: (model, context, options) => api.stream(model, context, { ...options, fetch: withoutAuthorization }),
    streamSimple: (model, context, options) =>
      api.streamSimple(model, context, { ...options, fetch: withoutAuthorization })
  };
}

export type AgentModelsConfig = {
  models: ReturnType<typeof builtinModels>;
  modelProvider: string;
  modelId: string;
};

export function createAgentModels(env: Record<string, string | undefined> = process.env): AgentModelsConfig {
  const models = builtinModels();
  const modelProvider = env.MODEL_PROVIDER || env.PI_PROVIDER || inferProvider(env);
  const configuredModelId = env.MODEL_ID || env.PI_MODEL;

  if (modelProvider === SELF_HOSTED_PROVIDER) {
    const baseUrl = env.MODEL_BASE_URL?.trim();
    const modelId = configuredModelId?.trim();
    if (!baseUrl) throw new Error('MODEL_BASE_URL is required for MODEL_PROVIDER=openai-compatible.');
    if (!modelId) throw new Error('MODEL_ID is required for MODEL_PROVIDER=openai-compatible.');

    let parsedBaseUrl: URL;
    try {
      parsedBaseUrl = new URL(baseUrl);
    } catch {
      throw new Error('MODEL_BASE_URL must be a valid HTTP or HTTPS URL.');
    }
    if (!['http:', 'https:'].includes(parsedBaseUrl.protocol)) {
      throw new Error('MODEL_BASE_URL must be a valid HTTP or HTTPS URL.');
    }
    const normalizedBaseUrl = parsedBaseUrl.toString().replace(/\/$/, '');

    const apiKey = env.MODEL_API_KEY?.trim();
    models.setProvider(createProvider({
      id: SELF_HOSTED_PROVIDER,
      name: 'Self-hosted OpenAI-compatible',
      baseUrl: normalizedBaseUrl,
      auth: {
        apiKey: {
          name: 'Self-hosted API key',
          resolve: async ({ signal }) => {
            signal.throwIfAborted();
            return {
              // The OpenAI client requires a key; compatible local servers commonly ignore this placeholder.
              auth: { apiKey: apiKey || 'local' },
              source: apiKey ? 'MODEL_API_KEY' : 'keyless local provider'
            };
          }
        }
      },
      models: [{
        id: modelId,
        name: modelId,
        api: 'openai-completions',
        provider: SELF_HOSTED_PROVIDER,
        baseUrl: normalizedBaseUrl,
        reasoning: false,
        input: ['text'],
        contextWindow: 32768,
        maxTokens: 4096,
        cost: ZERO_COST
      }],
      api: apiKey ? openAICompletionsApi() : keylessOpenAICompletionsApi(openAICompletionsApi())
    }));

    return { models, modelProvider, modelId };
  }

  const modelId = configuredModelId || models.getModels(modelProvider)[0]?.id || 'gpt-4o-mini';
  return { models, modelProvider, modelId };
}

function inferProvider(env: Record<string, string | undefined>): string {
  if (env.OPENAI_API_KEY) return 'openai';
  if (env.ANTHROPIC_API_KEY) return 'anthropic';
  if (env.OPENCODE_API_KEY) return 'opencode-go';
  if (env.OPENROUTER_API_KEY) return 'openrouter';
  if (env.DEEPSEEK_API_KEY) return 'deepseek';
  return 'openai';
}
