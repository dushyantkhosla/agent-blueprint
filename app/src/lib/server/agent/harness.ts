import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type { Context } from '@earendil-works/chord/context';
import {
  createRegistry,
  defineExtension,
  defineTool,
  Harness,
  section,
  type PromptInput,
  type Registry
} from '@earendil-works/pi-durable';
import { CodemodeSandbox } from '@earendil-works/pi-codemode';
import { createCodemodeExtension } from '@earendil-works/pi-durable/codemode';
import { NodeExecutionEnv } from '@earendil-works/pi-durable/env/node';
import { openNodeSqliteStorage } from '@earendil-works/pi-durable/storage/sqlite/node';
import { CodingTools, createBashTool, createReadTool } from '@earendil-works/pi-durable/tools';
import { obj } from '@earendil-works/pi-schema';
import { listArtifacts, WORKSPACE_DIR } from '../artifacts';
import { loadWorkspaceExtensions } from './loader';
import { memoizeRetryable } from './memoize';
import { closeHistoryDb, createMemoryTools, MemoryDoc } from './memory';
import { harnessStatus } from './harness-status';
import { createAgentModels } from './models';
import { createPromptAssembly } from './prompt-assembly';
import { closePythonPool, createPythonTool } from './python';
import { createRunCommandTool } from './run-command';
import { createWebSearchTool, resolveSearchConfig } from './web-search';

const DATA_DIR = process.env.DATA_DIR || '/data';
const AGENT_NAME = process.env.AGENT_NAME || 'Assistant';

export type AgentRuntime = {
  harness: Harness;
  registry: Registry;
  models: ReturnType<typeof createAgentModels>['models'];
  workspaceDir: string;
  dataDir: string;
  agentName: string;
  modelProvider: string;
  modelId: string;
  activeProvider: string;
  extensionErrors: string[];
};

let harnessRef: Harness | undefined;
let codemodeSandboxRef: CodemodeSandbox | undefined;
const getRetryableRuntime = memoizeRetryable(initializeRuntime);
let shutdownPromise: Promise<void> | undefined;

function ensureBinOnPath(workspaceDir: string): string {
  const binDir = join(workspaceDir, 'bin');
  const current = process.env.PATH ?? '';
  if (!current.split(':').includes(binDir)) process.env.PATH = `${binDir}:${current}`;
  return process.env.PATH!;
}

/**
 * Singleton Harness: Pi Durable SQLite is single-owner, so this one Node
 * process (SvelteKit adapter-node) is the only opener of /data/agent.sqlite.
 */
export function getRuntime(): Promise<AgentRuntime> {
  return getRetryableRuntime();
}

async function initializeRuntime(): Promise<AgentRuntime> {
  mkdirSync(DATA_DIR, { recursive: true });
  mkdirSync(join(WORKSPACE_DIR, 'artifacts'), { recursive: true });
  const pathWithBin = ensureBinOnPath(WORKSPACE_DIR);
  const { models, modelProvider, modelId } = createAgentModels();
  if (!models.getModel(modelProvider, modelId)) {
    console.warn(`[agent] model ${modelProvider}/${modelId} is not in the catalog; check MODEL_PROVIDER/MODEL_ID.`);
  }

  const registry = createRegistry();
  const list_artifacts = defineTool({
    name: 'list_artifacts',
    description: 'List files in /workspace/artifacts (generated PDFs, reports) with sizes and timestamps.',
    parameters: obj({}),
    replay: 'safe', // Read-only inspection helper.
    execute: async () => {
      const items = await listArtifacts();
      const text = items.length
        ? items.map((i) => `- ${i.path} (${i.size} bytes, ${new Date(i.modifiedAt).toISOString()})`).join('\n')
        : 'No artifacts yet.';
      return { output: [{ type: 'text', text }] };
    }
  });

  const reload_harness = defineTool({
    name: 'reload_harness',
    description:
      'Flush and restart the harness so new /workspace/extensions/*.ts modules load. Durable runs resume from their checkpoint after Docker restarts the container.',
    parameters: obj({}),
    // Side-effecting lifecycle tool: default unsafe replay avoids restart loops.
    execute: async () => {
      setTimeout(() => void shutdownAndExit(0), 1_000); // Let the result commit first.
      return { output: [{ type: 'text', text: 'Harness reload scheduled; the process will flush, close storage, and exit 0.' }] };
    }
  });

  // Re-rendered before every request, so edits/new skills survive compaction and new conversations.
  // Prompt assembly owns the single discovery scan and shared budget per render.
  const promptAssembly = createPromptAssembly({
    workspaceDir: WORKSPACE_DIR,
    readMemorySnapshot: (input: PromptInput, context: Context) => input.read.snapshot(MemoryDoc, context)
  });
  // Same-name registration in this later-installed extension wins over the
  // CodingTools copy, so augment bash's stock description with this image's
  // constraint instead of letting the model discover it via a failed call.
  const bashTool = createBashTool();
  const bashToolWithEnvNote = {
    ...bashTool,
    description: `${bashTool.description} Environment note: this image has no python3/python interpreter (and no pip/uv); never invoke python3 from bash — use the \`run_command\` tool for real Python, uv/pip, Node/npm, ffmpeg, or network work in the isolated execution worker, the \`python\` tool for stateless standard-library Python snippets, and \`codemode\` for JavaScript. Bash does have network access (e.g. curl works). Commands run as the non-root agent user (uid 1000) and /app is root-owned, so expect permission errors outside /workspace. This container's /tmp and environment variables are its own — the worker has separate /tmp and env, so check inside the lane you use. Only /workspace/artifacts, /workspace/bin, /workspace/extensions, and /workspace/skills persist across container recreation; writes elsewhere under /workspace or to /tmp are lost on redeploy — keep durable files in those four directories.`
  };
  // Generic isolated worker execution path; local coding tools stay local.
  const run_command = createRunCommandTool();

  // Web search only when a provider key is configured (SEARCH_PROVIDER + key).
  const searchConfig = resolveSearchConfig();
  const webSearchTool = createWebSearchTool(searchConfig);

  const coreExtension = defineExtension({
    name: 'agent-core',
    sections: promptAssembly.sections.map((promptSection) =>
      section(promptSection.name, (input, context) => promptSection.render(input, context))
    ),
    tools: [
      ...createMemoryTools(() => harnessRef, DATA_DIR),
      // Python (Monty) counterpart of the JS codemode tool below.
      createPythonTool(),
      // Read-only file inspection helper marked replay-safe; bash/write/edit stay unsafe.
      { ...createReadTool(), replay: 'safe' as const },
      bashToolWithEnvNote,
      run_command,
      ...(webSearchTool ? [webSearchTool] : []),
      list_artifacts,
      reload_harness
    ]
  });

  registry.install(CodingTools);
  registry.install(coreExtension);
  // Durable JS codemode: model-written JavaScript in a QuickJS sandbox, calling the
  // conversation's tools as tools.<name>(args); survives restarts by journaled replay.
  codemodeSandboxRef = new CodemodeSandbox({ memoryLimitBytes: 256 * 1024 * 1024 });
  registry.install(createCodemodeExtension({ sandbox: codemodeSandboxRef }));
  const loadedExtensions = await loadWorkspaceExtensions(registry, WORKSPACE_DIR);
  for (const error of loadedExtensions.errors) console.error(`[agent] workspace extension failed: ${error}`);

  const storage = await openNodeSqliteStorage(join(DATA_DIR, 'agent.sqlite'));
  const harness = await Harness.open(
    storage,
    {
      models,
      registry,
      // All coding tools are scoped to /workspace via NodeExecutionEnv.
      env: ({ cwd }) =>
        new NodeExecutionEnv({ cwd: cwd ?? WORKSPACE_DIR, shellEnv: { ...process.env, PATH: pathWithBin } }),
      settings: { toolExecution: 'parallel', retry: { maxRetries: 3 } },
      onReport: (report) => {
        const message = report.error instanceof Error ? report.error.message : String(report.error);
        console.error(`[pi-durable] ${report.kind}: ${message}`);
      }
    },
    BACKGROUND_CONTEXT
  );
  harnessRef = harness;
  harness.resume();
  void harness.closed.then((end) => {
    harnessStatus.markClosed(end);
    if (end.kind === 'failed') console.error('[agent] harness failed and closed:', end.error);
    // Unexpected closure: /api/health now reports not-ready and we exit nonzero
    // so Docker's restart policy revives the process. Deliberate shutdown paths
    // (SIGTERM/SIGINT/reload_harness) have already set shutdownPromise.
    if (!shutdownPromise) {
      if (end.kind !== 'failed') console.error(`[agent] harness closed unexpectedly (${end.kind}); exiting for restart`);
      void shutdownAndExit(1);
    }
  });
  for (const signal of ['SIGTERM', 'SIGINT'] as const) {
    process.on(signal, () => void shutdownAndExit(0));
  }

  console.log(
    `[agent] ${AGENT_NAME} ready — model ${modelProvider}/${modelId}${searchConfig ? ` · web_search: ${searchConfig.provider}` : ''}`
  );
  if (loadedExtensions.loaded.length) console.log(`[agent] workspace extensions: ${loadedExtensions.loaded.join(', ')}`);
  console.log(`[agent] open ${process.env.PUBLIC_URL ?? `http://localhost:${process.env.PORT ?? 3000}`}`);

  return {
    harness, registry, models, workspaceDir: WORKSPACE_DIR, dataDir: DATA_DIR,
    agentName: AGENT_NAME, modelProvider, modelId, activeProvider: modelProvider,
    extensionErrors: loadedExtensions.errors
  };
}

/** Close the single Harness cleanly and exit; Docker's restart policy revives it. */
export function shutdownAndExit(code = 0): Promise<void> {
  shutdownPromise ??= (async () => {
    const harness = harnessRef;
    harnessRef = undefined;
    const sandbox = codemodeSandboxRef;
    codemodeSandboxRef = undefined;
    try {
      await harness?.close(BACKGROUND_CONTEXT);
    } catch (error) {
      console.error('[agent] error while closing harness:', error);
    }
    // Abort in-flight codemode scripts (they resume after restart) and reap Monty workers.
    await sandbox?.close().catch((error) => console.error('[agent] error closing codemode sandbox:', error));
    await closePythonPool().catch((error) => console.error('[agent] error closing python pool:', error));
    try {
      closeHistoryDb();
    } catch (error) {
      console.error('[agent] error closing history database:', error);
    }
    process.exit(code);
  })();
  return shutdownPromise;
}
