import { builtinModels } from '@earendil-works/pi-ai/providers/all';
import { createAssistantMessageEventStream } from '@earendil-works/pi-ai/utils/event-stream';
import { isContextOverflow } from '@earendil-works/pi-ai/utils/overflow';
import type {
  Api,
  AssistantMessage,
  AssistantMessageEventStream,
  Context,
  Model
} from '@earendil-works/pi-ai';
import {
  fallbackTargetsFor,
  parseModelTargets,
  providerDefinition,
  type ModelTarget
} from './providers.ts';
import { registerChatModels } from './chat-models.ts';

type AgentModels = ReturnType<typeof builtinModels>;
type SessionPreference = { requested: string; preferred?: string; sequence: number };

function modelKey(model: Model<Api>): string {
  return `${model.provider}/${model.id}`;
}

const ZERO_USAGE = {
  input: 0,
  output: 0,
  cacheRead: 0,
  cacheWrite: 0,
  totalTokens: 0,
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 }
};

function errorAssistantMessage(model: Model<Api>, error: unknown): AssistantMessage {
  return {
    role: 'assistant',
    content: [],
    api: model.api,
    provider: model.provider,
    model: model.id,
    usage: structuredClone(ZERO_USAGE),
    stopReason: 'error',
    errorMessage: error instanceof Error ? error.message : String(error),
    timestamp: Date.now()
  };
}

function shouldFallback(message: AssistantMessage): boolean {
  return message.stopReason === 'error' && !isContextOverflow(message);
}

function pushTerminal(stream: AssistantMessageEventStream, message: AssistantMessage): void {
  if (message.stopReason === 'error' || message.stopReason === 'aborted') {
    stream.push({ type: 'error', reason: message.stopReason, error: message });
  } else {
    stream.push({
      type: 'done',
      reason: message.stopReason as 'stop' | 'length' | 'toolUse' | 'deferred',
      message
    });
  }
  stream.end(message);
}

async function consumeStream(
  source: AssistantMessageEventStream,
  output: AssistantMessageEventStream,
  onOutput: () => void
): Promise<AssistantMessage> {
  let terminal: AssistantMessage | undefined;
  const pending: Parameters<AssistantMessageEventStream['push']>[0][] = [];
  for await (const event of source) {
    if (event.type === 'done') {
      terminal = event.message;
      break;
    }
    if (event.type === 'error') {
      terminal = event.error;
      break;
    }
    if (event.type === 'start') {
      pending.push(event);
    } else {
      for (const buffered of pending.splice(0)) output.push(buffered);
      onOutput();
      output.push(event);
    }
  }
  const result = terminal ?? (await source.result());
  if (result.stopReason !== 'error' && result.stopReason !== 'aborted') {
    for (const buffered of pending) output.push(buffered);
  }
  return result;
}

function streamWithFallback(
  base: AgentModels,
  model: Model<Api>,
  configuredFallbacks: readonly ModelTarget[],
  sessionId: string | undefined,
  preferences: Map<string, SessionPreference>,
  start: (candidate: Model<Api>) => AssistantMessageEventStream
): AssistantMessageEventStream {
  let preference: SessionPreference | undefined;
  let sequence = 0;
  if (sessionId) {
    preference = preferences.get(sessionId);
    if (!preference || preference.requested !== modelKey(model)) {
      preference = { requested: modelKey(model), sequence: 0 };
      preferences.set(sessionId, preference);
    }
    sequence = ++preference.sequence;
  }
  // OpenRouter's ZDR restriction must not be bypassed by a fallback to another provider.
  const targets = model.provider === 'openrouter' ? [] : fallbackTargetsFor(model.provider, configuredFallbacks);
  if (targets.length === 0) return start(model);

  const output = createAssistantMessageEventStream();
  void (async () => {
    const candidates: Model<Api>[] = [model];
    for (const target of targets) {
      const candidate = base.getModel(target.provider, target.modelId);
      if (!candidate) {
        console.warn(`[agent] fallback model ${target.provider}/${target.modelId} is not in the catalog; skipping`);
        continue;
      }
      if (!candidates.some((existing) => modelKey(existing) === modelKey(candidate))) candidates.push(candidate);
    }

    const preferredIndex = candidates.findIndex((candidate) => modelKey(candidate) === preference?.preferred);
    if (preferredIndex > 0) candidates.push(...candidates.splice(0, preferredIndex));
    let final: AssistantMessage | undefined;
    let lastError: AssistantMessage | undefined;
    for (let index = 0; index < candidates.length; index++) {
      const candidate = candidates[index];
      if (modelKey(candidate) !== modelKey(model)) {
        const auth = await base.checkAuth(candidate.provider).catch(() => undefined);
        if (!auth) {
          console.warn(`[agent] fallback provider ${candidate.provider} is not configured; skipping`);
          continue;
        }
      }
      let result: AssistantMessage;
      let emitted = false;
      try {
        result = await consumeStream(start(candidate), output, () => { emitted = true; });
      } catch (error) {
        result = errorAssistantMessage(candidate, error);
      }
      lastError = result;
      if (!emitted && shouldFallback(result) && index < candidates.length - 1) {
        console.warn(
          `[agent] ${candidate.provider}/${candidate.id} failed (${result.errorMessage ?? result.stopReason}); ` +
            `trying fallback ${candidates[index + 1].provider}/${candidates[index + 1].id}`
        );
        continue;
      }
      if (result.stopReason !== 'error' && result.stopReason !== 'aborted' &&
          sessionId && preference && preferences.get(sessionId) === preference && preference.sequence === sequence) {
        preference.preferred = modelKey(candidate);
      }
      final = result;
      break;
    }

    const settled = final ?? lastError ?? errorAssistantMessage(model, new Error('Model returned no response.'));
    pushTerminal(output, settled);
  })();

  return output;
}

/**
 * Wrap the Models collection so a failed chat request is retried on the
 * provider's configured fallback models (for example Opencode GO -> a free
 * OpenCode Zen model). Successful and aborted responses pass through unchanged.
 */
export function withModelFallbacks(base: AgentModels, configuredFallbacks: readonly ModelTarget[] = []): AgentModels {
  const wrapped = Object.create(base) as AgentModels;
  const preferences = new Map<string, SessionPreference>();
  const routing = <T extends { onPayload?: (payload: unknown, model: Model<Api>) => unknown | Promise<unknown> }>(candidate: Model<Api>, options: T | undefined): T | undefined => {
    if (candidate.provider !== 'openrouter') return options;
    return {
      ...options,
      onPayload: async (payload: unknown, model: Model<Api>) => {
        const previous = await options?.onPayload?.(payload, model);
        const body = previous ?? payload;
        if (!body || typeof body !== 'object' || Array.isArray(body)) throw new Error('Invalid OpenRouter request payload');
        return { ...body, provider: { quantizations: ['fp4', 'fp8'], sort: 'price', zdr: true } };
      }
    } as T;
  };
  wrapped.streamSimple = (model, context, options) =>
    streamWithFallback(base, model, configuredFallbacks, options?.sessionId, preferences, (candidate) =>
      base.streamSimple(candidate, context, routing(candidate, options))
    );
  wrapped.completeSimple = async (model, context, options) =>
    wrapped.streamSimple(model, context, options).result();
  wrapped.stream = (model, context, options) =>
    streamWithFallback(base, model, configuredFallbacks, options?.sessionId, preferences, (candidate) =>
      base.stream(candidate, context, routing(candidate, options) as Parameters<AgentModels['stream']>[2])
    );
  wrapped.complete = async (model, context, options) =>
    wrapped.stream(model, context, options).result();
  return wrapped;
}

export type AgentModelsConfig = {
  models: AgentModels;
  modelProvider: string;
  modelId: string;
};

export function createAgentModels(env: Record<string, string | undefined> = process.env): AgentModelsConfig {
  const baseModels = builtinModels();
  registerChatModels(baseModels);
  const configuredFallbacks = parseModelTargets(env.MODEL_FALLBACKS ?? env.MODEL_FALLBACK);
  const models = withModelFallbacks(baseModels, configuredFallbacks);
  const modelProvider = env.MODEL_PROVIDER || env.PI_PROVIDER || inferProvider(env);
  const configuredModelId = (env.MODEL_ID || env.PI_MODEL)?.trim();
  const defaultCatalogModelId = providerDefinition(modelProvider)?.modelId;
  const modelId = configuredModelId
    || defaultCatalogModelId
    || baseModels.getModels(modelProvider)[0]?.id
    || 'gpt-4o-mini';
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
