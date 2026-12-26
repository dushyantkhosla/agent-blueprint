import { json } from '@sveltejs/kit';
import { getRuntime } from '$lib/server/agent/harness';
import { listProviderOptions } from '$lib/server/agent/providers.ts';
import type { RequestHandler } from './$types';

export const GET: RequestHandler = async () => {
  const runtime = await getRuntime();
  const providers = await listProviderOptions(runtime.models, runtime);
  if (!providers.some((option) => option.id === runtime.activeProvider)) {
    const fallback = providers.find((option) => option.id === runtime.modelProvider)?.id ?? providers[0]?.id;
    if (fallback) runtime.activeProvider = fallback;
  }
  return json({ activeProvider: runtime.activeProvider, providers });
};
