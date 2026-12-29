import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import { harnessStatus } from '$lib/server/agent/harness-status';
import { getRuntime } from '$lib/server/agent/harness';
import { activeProviderName, resolveActiveModel } from '$lib/server/agent/providers.ts';

export const GET: RequestHandler = async () => {
  try {
    const runtime = await getRuntime();
    const closedError = harnessStatus.closedError();
    if (closedError) {
      return json({ status: 'error', ready: false, error: closedError }, { status: 503 });
    }
    const model = resolveActiveModel(runtime);
    return json({
      status: 'ok',
      ready: true,
      agent: runtime.agentName,
      provider: activeProviderName(runtime),
      model: `${model.provider}/${model.modelId}`,
      workspace: runtime.workspaceDir
    });
  } catch (error) {
    return json(
      { status: 'error', ready: false, error: error instanceof Error ? error.message : String(error) },
      { status: 503 }
    );
  }
};
