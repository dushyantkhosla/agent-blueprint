// Behavior tests for the worker `run_command` tool against an in-process fake
// worker HTTP server. Run from the repo root (or app/):
// node --experimental-strip-types --test app/tests/run-command.test.ts
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import type { AddressInfo } from 'node:net';
import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { BACKGROUND_CONTEXT, withAbortSignal, type Context } from '@earendil-works/chord/context';
import type { ToolExecutionApi, ToolExecutionResult } from '@earendil-works/pi-durable';
import { createRunCommandTool, type RunCommandStructuredOutput } from '../src/lib/server/agent/run-command.ts';

type RecordedRequest = {
  method: string | undefined;
  url: string | undefined;
  headers: IncomingMessage['headers'];
  body: string;
};

type FakeWorker = {
  url: string;
  requests: RecordedRequest[];
  close: () => Promise<void>;
};

type FakeApi = {
  api: ToolExecutionApi;
  outputCalls: string[];
  diagnostics: Array<{ severity: string; message: string; code?: string }>;
};

type StructuredResult = ToolExecutionResult & { structuredOutput?: RunCommandStructuredOutput };
type RunResult = FakeApi & { result: StructuredResult };

const cleanup: Array<() => Promise<void>> = [];

afterEach(async () => {
  while (cleanup.length) await cleanup.pop()!();
});

async function startWorker(
  handler: (req: RecordedRequest, res: ServerResponse, raw: IncomingMessage) => void
): Promise<FakeWorker> {
  const requests: RecordedRequest[] = [];
  const server: Server = createServer((raw, res) => {
    const chunks: Buffer[] = [];
    raw.on('data', (chunk: Buffer) => chunks.push(chunk));
    raw.on('end', () => {
      const recorded: RecordedRequest = {
        method: raw.method,
        url: raw.url,
        headers: raw.headers,
        body: Buffer.concat(chunks).toString('utf8')
      };
      requests.push(recorded);
      handler(recorded, res, raw);
    });
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const address = server.address() as AddressInfo;
  const close = () =>
    new Promise<void>((resolve) => {
      server.closeAllConnections?.();
      server.close(() => resolve());
    });
  const worker = { url: `http://127.0.0.1:${address.port}`, requests, close };
  cleanup.push(close);
  return worker;
}

function writeEvents(res: ServerResponse, events: unknown[]): void {
  res.writeHead(200, { 'content-type': 'application/x-ndjson; charset=utf-8' });
  for (const event of events) res.write(`${JSON.stringify(event)}\n`);
  res.end();
}

function makeFakeApi(options: { maxRetainedBytes?: number; retain?: 'tail' | 'head' } = {}): FakeApi {
  // Minimal ToolExecutionApi surface used by run_command: output, retainedOutput, diagnostic.
  const outputCalls: string[] = [];
  const diagnostics: FakeApi['diagnostics'] = [];
  let retained = '';
  let retainedBytes = 0;
  let droppedBytes = 0;
  const maxBytes = options.maxRetainedBytes ?? Number.POSITIVE_INFINITY;
  const retain = options.retain ?? 'tail';

  const api = {
    output(chunk: string | Uint8Array) {
      const text = typeof chunk === 'string' ? chunk : Buffer.from(chunk).toString('utf8');
      outputCalls.push(text);
      const bytes = Buffer.byteLength(text);
      if (retain === 'head') {
        const room = maxBytes - retainedBytes;
        if (room > 0) retained += Buffer.from(text).subarray(0, room).toString('utf8');
        retainedBytes = Math.min(maxBytes, retainedBytes + bytes);
        droppedBytes += Math.max(0, bytes - Math.max(0, room));
      } else {
        retained += text;
        retainedBytes += bytes;
        if (retainedBytes > maxBytes) {
          const overflow = retainedBytes - maxBytes;
          droppedBytes += overflow;
          const buffer = Buffer.from(retained);
          retained = buffer.subarray(buffer.length - maxBytes).toString('utf8');
          retainedBytes = maxBytes;
        }
      }
    },
    retainedOutput() {
      return { text: retained, truncated: droppedBytes > 0 };
    },
    diagnostic(diagnostic: FakeApi['diagnostics'][number]) {
      diagnostics.push(diagnostic);
    }
  };
  return {
    api: api as unknown as ToolExecutionApi,
    outputCalls,
    diagnostics
  };
}

async function runTool(
  tool: ReturnType<typeof createRunCommandTool>,
  args: Record<string, unknown>,
  options: { context?: Context; maxRetainedBytes?: number } = {}
): Promise<RunResult> {
  const fake = makeFakeApi({ maxRetainedBytes: options.maxRetainedBytes });
  const result = (await tool.execute(
    args as never,
    fake.api,
    options.context ?? BACKGROUND_CONTEXT
  )) as StructuredResult;
  return { ...fake, result };
}

function toolConfig(worker: Pick<FakeWorker, 'url'>, token = 'worker-secret-token') {
  return { getConfig: () => ({ workerUrl: worker.url, authToken: token, maxTimeoutSeconds: 3600 }) };
}

describe('run_command against a fake worker', () => {
  it('streams combined output through api.output, hides heartbeats, and returns exit 0', async () => {
    const worker = await startWorker((_req, res) => {
      res.writeHead(200, { 'content-type': 'application/x-ndjson' });
      res.write(`${JSON.stringify({ type: 'started' })}\n`);
      res.write(`${JSON.stringify({ type: 'output', data: 'hello ' })}\n`);
      res.write(`${JSON.stringify({ type: 'heartbeat' })}\n`);
      res.write(`${JSON.stringify({ type: 'output', data: 'world\n' })}\n`);
      res.write(`${JSON.stringify({ type: 'exit', exit_code: 0 })}\n`);
      res.end();
    });
    const tool = createRunCommandTool(toolConfig(worker));

    const result = await runTool(tool, {
      command: 'printf "hello world\\n"',
      cwd: '/workspace/scratch',
      timeout: 12
    });

    assert.equal(worker.requests.length, 1);
    assert.equal(worker.requests[0]!.method, 'POST');
    assert.equal(worker.requests[0]!.url, '/exec');
    assert.equal(worker.requests[0]!.headers.authorization, 'Bearer worker-secret-token');
    assert.equal(worker.requests[0]!.headers['content-type'], 'application/json');
    assert.deepEqual(JSON.parse(worker.requests[0]!.body), {
      command: 'printf "hello world\\n"',
      cwd: '/workspace/scratch',
      timeout: 12
    });

    assert.deepEqual(result.outputCalls, ['hello ', 'world\n']);
    assert.equal(result.result.isError, undefined);
    assert.equal(result.result.output, undefined, 'omitting output lets the harness use retained output');
    assert.deepEqual(result.result.structuredOutput, {
      output: 'hello world\n',
      truncated: false,
      started: true,
      exitCode: 0,
      uncertain: false
    });
    assert.equal(result.result.diagnostics, undefined);
  });

  it('validates and clamps timeout, rejects invalid input locally without any request, and enforces request limits', async () => {
    const worker = await startWorker((_req, res) => writeEvents(res, [{ type: 'started' }, { type: 'exit', exit_code: 0 }]));
    const tool = createRunCommandTool({
      getConfig: () => ({ workerUrl: worker.url, authToken: 'token', maxTimeoutSeconds: 45 })
    });

    const clamped = await runTool(tool, { command: 'echo ok', timeout: 999 });
    assert.equal(clamped.result.isError, undefined);
    assert.deepEqual(JSON.parse(worker.requests[0]!.body), { command: 'echo ok', timeout: 45 });

    const before = worker.requests.length;
    for (const args of [
      { command: '' },
      { command: 'x\0y' },
      { command: 'x'.repeat(32 * 1024 + 1) },
      { command: 'echo ok', cwd: 'x'.repeat(4097) },
      { command: 'echo ok', cwd: 'bad\0cwd' },
      { command: 'echo ok', timeout: 0 },
      { command: 'echo ok', timeout: -1 },
      { command: 'echo ok', timeout: Number.NaN },
      { command: 'echo ok', timeout: Number.POSITIVE_INFINITY },
      { command: 'echo ok', extra: true }
    ]) {
      const result = await runTool(tool, args);
      assert.equal(result.result.isError, true, JSON.stringify(args));
      assert.equal(result.result.structuredOutput?.started, false);
      assert.equal(result.result.structuredOutput?.uncertain, false);
      assert.match(String(result.result.structuredOutput?.errorCode), /^invalid_/);
    }
    // A command of quotes expands beyond the 64 KiB request body limit even though it is under 32 KiB.
    const escaped = await runTool(tool, { command: '"'.repeat(32 * 1024) });
    assert.equal(escaped.result.structuredOutput?.errorCode, 'invalid_request');
    assert.equal(worker.requests.length, before, 'local validation failures must not send a request');

    const timeoutResult = await runTool(tool, { command: 'echo ok', timeout: 0 });
    assert.equal(timeoutResult.result.structuredOutput?.errorCode, 'invalid_timeout');
  });

  it('reports nonzero exit as an error result with exit code and retained output, truncating to a tail', async () => {
    const worker = await startWorker((_req, res) =>
      writeEvents(res, [
        { type: 'started' },
        { type: 'output', data: 'head ' },
        { type: 'output', data: 'middle ' },
        { type: 'output', data: 'tail\n' },
        { type: 'exit', exit_code: 7 }
      ])
    );
    const tool = createRunCommandTool(toolConfig(worker));

    const full = await runTool(tool, { command: 'exit 7' });
    assert.equal(full.result.isError, true);
    assert.deepEqual(full.result.structuredOutput, {
      output: 'head middle tail\n',
      truncated: false,
      started: true,
      exitCode: 7,
      uncertain: false
    });
    assert.deepEqual(full.result.diagnostics, [
      { severity: 'error', code: 'exit_code', message: 'Command exited with code 7' }
    ]);

    const bounded = await runTool(tool, { command: 'exit 7' }, { maxRetainedBytes: 5 });
    assert.deepEqual(bounded.result.structuredOutput, {
      output: 'tail\n',
      truncated: true,
      started: true,
      exitCode: 7,
      uncertain: false
    });
    assert.deepEqual(tool.outputLimits, { retain: 'tail' });
  });

  it('preserves available output for timeout and output_limit terminal errors', async () => {
    for (const code of ['timeout', 'output_limit'] as const) {
      const worker = await startWorker((_req, res) =>
        writeEvents(res, [
          { type: 'started' },
          { type: 'output', data: 'partial output' },
          { type: 'error', code, message: code === 'timeout' ? 'Command timed out' : 'Output limit exceeded' }
        ])
      );
      const tool = createRunCommandTool(toolConfig(worker));
      const result = await runTool(tool, { command: 'long running' });

      assert.equal(result.result.isError, true);
      assert.deepEqual(result.outputCalls, ['partial output']);
      assert.deepEqual(result.result.structuredOutput, {
        output: 'partial output',
        truncated: false,
        errorCode: code,
        started: true,
        uncertain: false
      });
      assert.equal(result.result.diagnostics?.[0]?.severity, 'error');
      assert.equal(result.result.diagnostics?.[0]?.code, code);
      assert.match(result.result.diagnostics?.[0]?.message ?? '', /side effects may/i);
    }
  });

  it('classifies HTTP rejection codes as definitely not started with no fallback or retry', async () => {
    const cases: Array<{ status: number; code: string; expected: string }> = [
      { status: 401, code: 'unauthorized', expected: 'worker_auth_failed' },
      { status: 400, code: 'invalid_request', expected: 'invalid_request' },
      { status: 400, code: 'invalid_cwd', expected: 'invalid_cwd' },
      { status: 400, code: 'invalid_timeout', expected: 'invalid_timeout' },
      { status: 503, code: 'busy', expected: 'worker_busy' },
      { status: 503, code: 'fenced', expected: 'worker_fenced' },
      { status: 503, code: 'shutting_down', expected: 'worker_shutting_down' }
    ];
    for (const item of cases) {
      const worker = await startWorker((_req, res) => {
        res.writeHead(item.status, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ error: { code: item.code, message: `server says ${item.code}` } }));
      });
      const tool = createRunCommandTool(toolConfig(worker));
      const result = await runTool(tool, { command: 'echo hi' });

      assert.equal(worker.requests.length, 1, `${item.code}: exactly one request, no retry`);
      assert.equal(result.result.isError, true, item.code);
      assert.deepEqual(result.result.structuredOutput, {
        output: '',
        truncated: false,
        errorCode: item.expected,
        started: false,
        uncertain: false
      });
      assert.equal(result.result.diagnostics?.[0]?.code, item.expected);
      assert.doesNotMatch(result.result.diagnostics?.[0]?.message ?? '', /worker-secret-token/);
    }
  });

  it('classifies missing config, connection refusal and pre-start spawn_failed as definitely not started', async () => {
    const noUrl = createRunCommandTool({ getConfig: () => ({ workerUrl: '', authToken: 'token' }) });
    const noUrlResult = await runTool(noUrl, { command: 'echo hi' });
    assert.equal(noUrlResult.result.structuredOutput?.errorCode, 'worker_unavailable');
    assert.equal(noUrlResult.result.structuredOutput?.started, false);
    assert.equal(noUrlResult.result.structuredOutput?.uncertain, false);

    const noToken = createRunCommandTool({ getConfig: () => ({ workerUrl: 'http://127.0.0.1:1' }) });
    const noTokenResult = await runTool(noToken, { command: 'echo hi' });
    assert.equal(noTokenResult.result.structuredOutput?.errorCode, 'worker_auth_failed');
    assert.equal(noTokenResult.result.structuredOutput?.started, false);
    assert.equal(noTokenResult.result.structuredOutput?.uncertain, false);

    // Reserve and immediately close a port so connecting refuses deterministically.
    const closed = await startWorker(() => {});
    const closedUrl = closed.url;
    await closed.close();
    const unavailable = createRunCommandTool({
      getConfig: () => ({ workerUrl: closedUrl, authToken: 'token' })
    });
    const unavailableResult = await runTool(unavailable, { command: 'echo hi' });
    assert.equal(unavailableResult.result.structuredOutput?.errorCode, 'worker_unavailable');
    assert.equal(unavailableResult.result.structuredOutput?.started, false);
    assert.equal(unavailableResult.result.structuredOutput?.uncertain, false);

    const spawnWorker = await startWorker((_req, res) =>
      writeEvents(res, [{ type: 'error', code: 'spawn_failed', message: 'execve failed' }])
    );
    const spawnTool = createRunCommandTool(toolConfig(spawnWorker));
    const spawnResult = await runTool(spawnTool, { command: 'echo hi' });
    assert.deepEqual(spawnResult.result.structuredOutput, {
      output: '',
      truncated: false,
      errorCode: 'spawn_failed',
      started: false,
      uncertain: false
    });
    assert.match(spawnResult.result.diagnostics?.[0]?.message ?? '', /spawn_failed|execve failed|not started/i);
  });

  it('treats malformed, oversized, abbreviated and interrupted streams as uncertain worker_interrupted', async () => {
    type Case = {
      name: string;
      handle: (res: ServerResponse, raw: IncomingMessage) => void;
      output?: string;
      started?: boolean;
    };
    const cases: Case[] = [
      {
        name: 'malformed JSON line',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write(`${JSON.stringify({ type: 'output', data: 'kept' })}\n`);
          res.write('{not-json}\n');
          res.end();
        },
        output: 'kept',
        started: true
      },
      {
        name: 'oversized NDJSON line',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write(`${JSON.stringify({ type: 'heartbeat', extra: 'x'.repeat(70 * 1024) })}\n`);
          res.end();
        },
        started: true
      },
      {
        name: 'oversized output chunk',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write(`${JSON.stringify({ type: 'output', data: 'x'.repeat(16 * 1024 + 1) })}\n`);
          res.end();
        },
        started: true
      },
      {
        name: 'missing terminal event',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write(`${JSON.stringify({ type: 'output', data: 'partial' })}\n`);
          res.end();
        },
        output: 'partial',
        started: true
      },
      {
        name: 'abbreviated terminal line',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write('{"type":"exit","exit_co');
          res.end();
        },
        started: true
      },
      {
        name: 'exit before started',
        handle: (res) => writeEvents(res, [{ type: 'exit', exit_code: 0 }]),
        started: false
      },
      {
        name: 'timeout error before started',
        handle: (res) => writeEvents(res, [{ type: 'error', code: 'timeout', message: 'too slow' }]),
        started: false
      },
      {
        name: 'event after terminal',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write(`${JSON.stringify({ type: 'exit', exit_code: 0 })}\n`);
          res.write(`${JSON.stringify({ type: 'heartbeat' })}\n`);
          res.end();
        },
        started: true
      },
      {
        name: 'unknown terminal error code',
        handle: (res) =>
          writeEvents(res, [
            { type: 'started' },
            { type: 'error', code: 'mystery', message: '???' }
          ]),
        started: true
      },
      {
        name: 'wrong content type',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'text/plain' });
          res.end(`${JSON.stringify({ type: 'started' })}\n${JSON.stringify({ type: 'exit', exit_code: 0 })}\n`);
        }
      },
      {
        name: 'connection lost mid-stream',
        handle: (res) => {
          res.writeHead(200, { 'content-type': 'application/x-ndjson' });
          res.write(`${JSON.stringify({ type: 'started' })}\n`);
          res.write(`${JSON.stringify({ type: 'output', data: 'before-drop' })}\n`);
          setTimeout(() => res.destroy(), 20);
        },
        output: 'before-drop',
        started: true
      },
      {
        name: 'connection lost after delivery before response',
        handle: (_res, raw) => {
          raw.socket.destroy();
        }
      }
    ];

    for (const item of cases) {
      const worker = await startWorker((_req, res, raw) => item.handle(res, raw));
      const tool = createRunCommandTool(toolConfig(worker));
      const result = await runTool(tool, { command: 'echo hi' });

      assert.equal(worker.requests.length, 1, `${item.name}: no retry`);
      assert.equal(result.result.isError, true, item.name);
      assert.equal(result.result.structuredOutput?.errorCode, 'worker_interrupted', item.name);
      assert.equal(result.result.structuredOutput?.uncertain, true, item.name);
      assert.equal(result.result.structuredOutput?.started, item.started ?? false, item.name);
      assert.equal(result.result.structuredOutput?.output, item.output ?? '', item.name);
      assert.match(result.result.diagnostics?.[0]?.message ?? '', /uncertain|may have/i, item.name);
    }
  });

  it('closes the worker request on abort, preserves streamed output, and does not retry', async () => {
    let markClosed!: () => void;
    const serverSawClose = new Promise<void>((resolve) => {
      markClosed = resolve;
    });
    const worker = await startWorker((_req, res) => {
      res.writeHead(200, { 'content-type': 'application/x-ndjson' });
      res.write(`${JSON.stringify({ type: 'started' })}\n`);
      res.write(`${JSON.stringify({ type: 'output', data: 'working...' })}\n`);
      res.on('close', () => markClosed());
    });
    const controller = new AbortController();
    const context = withAbortSignal(controller.signal, BACKGROUND_CONTEXT);
    const tool = createRunCommandTool(toolConfig(worker));

    const pending = runTool(tool, { command: 'sleep 60' }, { context });
    await new Promise((resolve) => setTimeout(resolve, 30));
    controller.abort();
    const result = await pending;

    assert.equal(worker.requests.length, 1, 'no retry on cancellation');
    assert.equal(result.result.structuredOutput?.errorCode, 'cancelled');
    assert.equal(result.result.structuredOutput?.started, true);
    assert.equal(result.result.structuredOutput?.uncertain, true);
    assert.equal(result.result.structuredOutput?.output, 'working...');
    assert.match(result.result.diagnostics?.[0]?.message ?? '', /cancelled|canceled/i);
    await Promise.race([
      serverSawClose,
      new Promise((_resolve, reject) => setTimeout(() => reject(new Error('server did not observe close')), 1000))
    ]);
  });

  it('does not send a request when cancelled before start, and marks cancellation after delivery uncertain', async () => {
    const worker = await startWorker(() => {
      // Hold the request open without responding until the client aborts.
    });
    const tool = createRunCommandTool(toolConfig(worker));

    const preAborted = new AbortController();
    preAborted.abort();
    const before = await runTool(
      tool,
      { command: 'echo hi' },
      { context: withAbortSignal(preAborted.signal, BACKGROUND_CONTEXT) }
    );
    assert.equal(before.result.structuredOutput?.errorCode, 'cancelled');
    assert.equal(before.result.structuredOutput?.started, false);
    assert.equal(before.result.structuredOutput?.uncertain, false);
    assert.equal(worker.requests.length, 0);

    let markClose!: () => void;
    const closed = new Promise<void>((resolve) => {
      markClose = resolve;
    });
    const holdingWorker = await startWorker((_req, res) => {
      res.on('close', () => markClose());
    });
    const holdingTool = createRunCommandTool(toolConfig(holdingWorker));
    const controller = new AbortController();
    const pending = runTool(
      holdingTool,
      { command: 'echo hi' },
      { context: withAbortSignal(controller.signal, BACKGROUND_CONTEXT) }
    );
    await new Promise((resolve) => setTimeout(resolve, 30));
    controller.abort();
    const afterDelivery = await pending;
    assert.equal(afterDelivery.result.structuredOutput?.errorCode, 'cancelled');
    assert.equal(afterDelivery.result.structuredOutput?.started, false);
    assert.equal(afterDelivery.result.structuredOutput?.uncertain, true);
    assert.equal(holdingWorker.requests.length, 1);
    await Promise.race([
      closed,
      new Promise((_resolve, reject) => setTimeout(() => reject(new Error('server did not observe close')), 1000))
    ]);
  });

  it('decodes UTF-8 split across chunks, handles CRLF and multiple events per chunk, and enforces the stream output cap', async () => {
    const worker = await startWorker((_req, res) => {
      res.writeHead(200, { 'content-type': 'application/x-ndjson; charset=utf-8' });
      const payload = `${JSON.stringify({ type: 'started' })}\r\n${JSON.stringify({ type: 'output', data: 'héllo ' })}\n${JSON.stringify({ type: 'output', data: 'wörld' })}\n${JSON.stringify({ type: 'exit', exit_code: 0 })}\n`;
      const bytes = Buffer.from(payload, 'utf8');
      const splitAt = bytes.indexOf(Buffer.from('é', 'utf8')) + 1; // Split inside the two-byte UTF-8 sequence.
      res.write(bytes.subarray(0, splitAt));
      setTimeout(() => {
        res.write(bytes.subarray(splitAt));
        res.end();
      }, 10);
    });
    const tool = createRunCommandTool(toolConfig(worker));
    const decoded = await runTool(tool, { command: 'say hello' });
    assert.equal(decoded.result.isError, undefined);
    assert.deepEqual(decoded.outputCalls, ['héllo ', 'wörld']);
    assert.equal(decoded.result.structuredOutput?.output, 'héllo wörld');

    const { MAX_STREAM_OUTPUT_BYTES } = await import('../src/lib/server/agent/run-command.ts');
    const chunk = 'x'.repeat(16 * 1024);
    const chunksNeeded = Math.floor(MAX_STREAM_OUTPUT_BYTES / Buffer.byteLength(chunk)) + 2;
    const hugeWorker = await startWorker((_req, res) => {
      res.writeHead(200, { 'content-type': 'application/x-ndjson' });
      res.write(`${JSON.stringify({ type: 'started' })}\n`);
      for (let i = 0; i < chunksNeeded; i += 1) {
        res.write(`${JSON.stringify({ type: 'output', data: chunk })}\n`);
      }
      res.write(`${JSON.stringify({ type: 'exit', exit_code: 0 })}\n`);
      res.end();
    });
    const hugeTool = createRunCommandTool(toolConfig(hugeWorker));
    const oversized = await runTool(hugeTool, { command: 'yes' });
    assert.equal(oversized.result.structuredOutput?.errorCode, 'worker_interrupted');
    assert.equal(oversized.result.structuredOutput?.uncertain, true);
    assert.equal(oversized.result.structuredOutput?.started, true);
    assert.equal(hugeWorker.requests.length, 1);
  });

  it('handles all worker terminal error codes as command failures preserving output', async () => {
    const codes = ['cancelled', 'shutdown', 'cleanup_failed', 'internal_error'] as const;
    for (const code of codes) {
      const worker = await startWorker((_req, res) =>
        writeEvents(res, [
          { type: 'started' },
          { type: 'output', data: `before ${code}` },
          { type: 'error', code, message: `worker reported ${code}` }
        ])
      );
      const tool = createRunCommandTool(toolConfig(worker));
      const result = await runTool(tool, { command: 'echo hi' });
      assert.equal(result.result.isError, true, code);
      assert.deepEqual(result.result.structuredOutput, {
        output: `before ${code}`,
        truncated: false,
        errorCode: code,
        started: true,
        uncertain: false
      });
      assert.equal(result.result.diagnostics?.[0]?.code, code);
      assert.match(result.result.diagnostics?.[0]?.message ?? '', /side effects may/i);
    }
  });

  it('reports output_limit with a truncated bounded tail when retained output drops data', async () => {
    const worker = await startWorker((_req, res) =>
      writeEvents(res, [
        { type: 'started' },
        { type: 'output', data: '12345' },
        { type: 'output', data: '67890' },
        { type: 'error', code: 'output_limit', message: 'Output limit exceeded' }
      ])
    );
    const tool = createRunCommandTool(toolConfig(worker));
    const result = await runTool(tool, { command: 'yes' }, { maxRetainedBytes: 5 });
    assert.equal(result.result.isError, true);
    assert.deepEqual(result.result.structuredOutput, {
      output: '67890',
      truncated: true,
      errorCode: 'output_limit',
      started: true,
      uncertain: false
    });
  });

  it('registers run_command with the routing guidance, unsafe replay, and bounded tail output', async () => {
    const tool = createRunCommandTool();
    assert.equal(tool.name, 'run_command');
    assert.equal(tool.replay, 'unsafe');
    assert.notEqual(tool.replay, 'safe');
    assert.deepEqual(tool.outputLimits, { retain: 'tail' });
    const schema = tool.parameters as { properties?: Record<string, unknown>; required?: string[] };
    assert.deepEqual(Object.keys(schema.properties ?? {}).sort(), ['command', 'cwd', 'timeout']);
    assert.deepEqual(schema.required, ['command']);
    assert.match(tool.description, /isolated execution worker/i);
    assert.match(tool.description, /local bash/i);
    assert.match(tool.description, /Monty python/i);
    assert.match(tool.description, /\/workspace\/artifacts/);
    assert.match(tool.description, /\/workspace\/bin/);
    assert.match(tool.description, /untrusted/i);
    assert.match(tool.description, /credentials/i);
    assert.match(tool.description, /never retried|unsafe/i);

    const { readFileSync } = await import('node:fs');
    const harnessSource = readFileSync(new URL('../src/lib/server/agent/harness.ts', import.meta.url), 'utf8');
    assert.match(harnessSource, /createRunCommandTool/);
    assert.match(harnessSource, /run_command/);
    assert.match(harnessSource, /run_command.*for real Python|run_command.*worker/i);
  });

  it('soul instructions explain worker routing, shared paths, skill promotion, and trust boundaries', async () => {
    const { readFileSync } = await import('node:fs');
    const soul = readFileSync(new URL('../../workspace/soul.md', import.meta.url), 'utf8');
    assert.match(soul, /run_command/);
    assert.match(soul, /local\s+`?bash|local shell/i);
    assert.match(soul, /Monty\s+`?python|`python` tool/i);
    assert.match(soul, /\/workspace\/artifacts/);
    assert.match(soul, /\/workspace\/skills/);
    assert.match(soul, /\/workspace\/bin/);
    assert.match(soul, /promot/i);
    assert.match(soul, /untrusted/i);
    assert.match(soul, /worker-scoped credentials/i);
    assert.match(soul, /public IPv4|public internet|egress/i);
    assert.match(soul, /best-effort|not a security boundary/i);
    // Detail lives in sister files the core soul points to, read on demand.
    for (const sister of ['soul-worker.md', 'soul-memory.md', 'soul-voice.md']) {
      assert.match(soul, new RegExp(sister.replace('.', '\\.')));
      readFileSync(new URL(`../../workspace/${sister}`, import.meta.url), 'utf8');
    }
    const workerDetail = readFileSync(new URL('../../workspace/soul-worker.md', import.meta.url), 'utf8');
    assert.match(workerDetail, /Staging and skill promotion/);
    assert.match(workerDetail, /not a security boundary/i);
  });

  it('reads WORKER_URL, WORKER_AUTH_TOKEN and WORKER_MAX_TIMEOUT_SECONDS by default', async () => {
    const worker = await startWorker((_req, res) => writeEvents(res, [{ type: 'started' }, { type: 'exit', exit_code: 0 }]));
    const previous = {
      WORKER_URL: process.env.WORKER_URL,
      WORKER_AUTH_TOKEN: process.env.WORKER_AUTH_TOKEN,
      WORKER_MAX_TIMEOUT_SECONDS: process.env.WORKER_MAX_TIMEOUT_SECONDS
    };
    process.env.WORKER_URL = `${worker.url}/`;
    process.env.WORKER_AUTH_TOKEN = 'env-worker-token';
    process.env.WORKER_MAX_TIMEOUT_SECONDS = '17';
    try {
      const tool = createRunCommandTool();
      const result = await runTool(tool, { command: 'echo hi', timeout: 99 });
      assert.equal(result.result.isError, undefined);
      assert.equal(worker.requests.length, 1);
      assert.equal(worker.requests[0]!.headers.authorization, 'Bearer env-worker-token');
      assert.deepEqual(JSON.parse(worker.requests[0]!.body), { command: 'echo hi', timeout: 17 });
    } finally {
      for (const [key, value] of Object.entries(previous)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    }
  });
});
