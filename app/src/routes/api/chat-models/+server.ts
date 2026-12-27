import { json } from '@sveltejs/kit';
import { getRuntime } from '$lib/server/agent/harness';
import { listChatModels } from '$lib/server/agent/chat-models';
import { resolveActiveModel } from '$lib/server/agent/providers';
import type { RequestHandler } from './$types';

export const GET: RequestHandler = async () => {
  const runtime = await getRuntime();
  return json({ models: await listChatModels(runtime.models, runtime), defaultModel: resolveActiveModel(runtime) });
};
