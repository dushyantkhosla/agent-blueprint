import http, { type ClientRequest, type IncomingMessage } from 'node:http';
import https from 'node:https';
import { StringDecoder } from 'node:string_decoder';
import { defineTool, type ToolExecutionApi, type ToolExecutionResult } from '@earendil-works/pi-durable';
import { bool, num, obj, opt, str } from '@earendil-works/pi-schema';

/* Worker command execution: one explicit, generic tool for the isolated execution worker.
 * The worker contract is POST /exec returning NDJSON; this module enforces the agent-side
 * request/stream limits and classifies definite-not-started failures separately from
 * uncertain delivery. It is unsafe by default and never retries or falls back to local bash. */

export const DEFAULT_MAX_TIMEOUT_SECONDS = 3600;
export const MAX_COMMAND_BYTES = 32 * 1024;
export const MAX_CWD_BYTES = 4096;
export const MAX_REQUEST_BODY_BYTES = 64 * 1024;
export const MAX_NDJSON_LINE_BYTES = 64 * 1024;
export const MAX_OUTPUT_CHUNK_BYTES = 16 * 1024;
export const MAX_STREAM_OUTPUT_BYTES = 16 * 1024 * 1024;
const MAX_ERROR_BODY_BYTES = 128 * 1024;
const DEFAULT_CONNECT_TIMEOUT_MS = 10_000;
const TERMINAL_ERROR_CODES = new Set([
  'timeout',
  'output_limit',
  'cancelled',
  'shutdown',
  'cleanup_failed',
  'spawn_failed',
  'internal_error'
]);
const HTTP_ERROR_CODE_MAP: Record<string, string> = {
  unauthorized: 'worker_auth_failed',
  invalid_request: 'invalid_request',
  invalid_cwd: 'invalid_cwd',
  invalid_timeout: 'invalid_timeout',
  busy: 'worker_busy',
  fenced: 'worker_fenced',
  shutting_down: 'worker_shutting_down'
};

const RUN_COMMAND_DESCRIPTION =
  'Use to install and run real things in the worker: packages, binaries, downloads, network work, media, and full Python/Node. For quick standard-library Python over local /workspace files use the Monty python tool, and for lightweight local workspace work use local bash — this worker cannot see local /workspace outside its artifacts/skills/bin mounts. ' +
  'Run a shell command in the separate isolated execution worker container (not the local agent container). ' +
  'Use this for real Python with third-party packages, uv/pip installs, Node/npm, Bash pipelines, ffmpeg/media work, ' +
  'and commands needing public IPv4 network access. The worker has persistent scratch and caches, read-only ' +
  '/workspace/skills and /workspace/bin, and shared read-write /workspace/artifacts that the agent can inspect too. ' +
  'Use local bash for lightweight /workspace operations and the Monty python tool for stateless standard-library ' +
  'scripts with no network or third-party packages. Worker code is untrusted: it can read and execute /workspace/bin ' +
  'scripts and use worker-scoped credentials, and files it writes to artifacts are untrusted input; do not put secrets ' +
  'in bin scripts or artifacts. Commands are unsafe and are never retried automatically or fallen back to local bash; ' +
  'errors distinguish definitely-not-started failures from uncertain outcomes where side effects may have occurred. ' +
  'Combined stdout/stderr streams live; output is retained as a bounded tail (last 2000 lines or 50KB). Optional cwd ' +
  'is confined under /workspace (default /workspace); optional timeout is in seconds and clamped to the configured maximum.';

export type WorkerConfig = {
  workerUrl?: string;
  authToken?: string;
  maxTimeoutSeconds?: number;
  connectTimeoutMs?: number;
};

export type RunCommandToolOptions = {
  getConfig?: () => WorkerConfig;
};

export type RunCommandStructuredOutput = {
  output: string;
  truncated: boolean;
  exitCode?: number;
  errorCode?: string;
  started: boolean;
  uncertain: boolean;
};

const structuredOutputSchema = obj(
  {
    output: str({ description: 'Combined stdout and stderr: the retained tail, as the model sees it' }),
    truncated: bool({ description: 'Whether earlier output was dropped by the bounded tail' }),
    exitCode: opt(num({ description: 'Shell exit code for a natural command exit' })),
    errorCode: opt(str({ description: 'Classified worker or command error code' })),
    started: bool({ description: 'Whether the worker confirmed the command started' }),
    uncertain: bool({ description: 'Whether delivery or outcome is uncertain and side effects may have occurred' })
  },
  { open: true }
);

function defaultConfig(): WorkerConfig {
  const env = process.env;
  const maxRaw = env.WORKER_MAX_TIMEOUT_SECONDS;
  const max = maxRaw === undefined || maxRaw.trim() === '' ? NaN : Number(maxRaw);
  return {
    workerUrl: env.WORKER_URL,
    authToken: env.WORKER_AUTH_TOKEN,
    maxTimeoutSeconds: Number.isFinite(max) && max > 0 ? max : DEFAULT_MAX_TIMEOUT_SECONDS
  };
}

type StreamEvent =
  | { type: 'started' }
  | { type: 'output'; data: string }
  | { type: 'heartbeat' }
  | { type: 'exit'; exit_code: number }
  | { type: 'error'; code: string; message: string };

type ParsedOutcome =
  | { kind: 'success'; started: boolean; exitCode: number }
  | { kind: 'failure'; started: boolean; code: string; message: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function byteLength(value: string): number {
  return Buffer.byteLength(value, 'utf8');
}

function parseEvent(value: unknown): StreamEvent | undefined {
  if (!isRecord(value) || typeof value.type !== 'string') return undefined;
  const keys = Object.keys(value);
  const only = (...allowed: string[]) => keys.every((key) => allowed.includes(key));
  switch (value.type) {
    case 'started':
      if (!only('type')) return undefined;
      return { type: 'started' };
    case 'output':
      if (!only('type', 'data') || typeof value.data !== 'string') return undefined;
      return { type: 'output', data: value.data };
    case 'heartbeat':
      if (!only('type')) return undefined;
      return { type: 'heartbeat' };
    case 'exit':
      if (
        !only('type', 'exit_code') ||
        typeof value.exit_code !== 'number' ||
        !Number.isInteger(value.exit_code)
      ) {
        return undefined;
      }
      return { type: 'exit', exit_code: value.exit_code };
    case 'error':
      if (
        !only('type', 'code', 'message') ||
        typeof value.code !== 'string' ||
        typeof value.message !== 'string'
      ) {
        return undefined;
      }
      return { type: 'error', code: value.code, message: value.message };
    default:
      return undefined;
  }
}

function failureResult(
  api: ToolExecutionApi,
  errorCode: string,
  message: string,
  options: { started: boolean; uncertain: boolean; exitCode?: number }
): ToolExecutionResult<RunCommandStructuredOutput> {
  const retained = api.retainedOutput();
  return {
    isError: true,
    structuredOutput: {
      output: retained.text,
      truncated: retained.truncated,
      ...(options.exitCode === undefined ? {} : { exitCode: options.exitCode }),
      errorCode,
      started: options.started,
      uncertain: options.uncertain
    },
    diagnostics: [{ severity: 'error', code: errorCode, message }]
  };
}

function successResult(
  api: ToolExecutionApi,
  started: boolean,
  exitCode: number
): ToolExecutionResult<RunCommandStructuredOutput> {
  const retained = api.retainedOutput();
  if (exitCode === 0) {
    return {
      structuredOutput: {
        output: retained.text,
        truncated: retained.truncated,
        started,
        exitCode,
        uncertain: false
      }
    };
  }
  return {
    isError: true,
    structuredOutput: {
      output: retained.text,
      truncated: retained.truncated,
      started,
      exitCode,
      uncertain: false
    },
    diagnostics: [{ severity: 'error', code: 'exit_code', message: `Command exited with code ${exitCode}` }]
  };
}

type ValidatedRequest =
  | { payload: string }
  | { errorCode: 'invalid_request' | 'invalid_cwd' | 'invalid_timeout'; message: string };

function validateAndBuildRequest(
  args: { command?: unknown; cwd?: unknown; timeout?: unknown },
  config: WorkerConfig
): ValidatedRequest {
  const allowed = new Set(['command', 'cwd', 'timeout']);
  for (const key of Object.keys(args)) {
    if (!allowed.has(key)) {
      return { errorCode: 'invalid_request', message: `Command was not started: unknown argument "${key}".` };
    }
  }
  if (typeof args.command !== 'string' || args.command.length === 0) {
    return { errorCode: 'invalid_request', message: 'Command was not started: command must be a non-empty string.' };
  }
  if (args.command.includes('\0')) {
    return { errorCode: 'invalid_request', message: 'Command was not started: command must not contain NUL.' };
  }
  if (byteLength(args.command) > MAX_COMMAND_BYTES) {
    return {
      errorCode: 'invalid_request',
      message: `Command was not started: command exceeds ${MAX_COMMAND_BYTES} bytes.`
    };
  }
  if (args.cwd !== undefined) {
    if (typeof args.cwd !== 'string') {
      return { errorCode: 'invalid_cwd', message: 'Command was not started: cwd must be a string.' };
    }
    if (args.cwd.includes('\0')) {
      return { errorCode: 'invalid_cwd', message: 'Command was not started: cwd must not contain NUL.' };
    }
    if (byteLength(args.cwd) > MAX_CWD_BYTES) {
      return { errorCode: 'invalid_cwd', message: `Command was not started: cwd exceeds ${MAX_CWD_BYTES} bytes.` };
    }
  }
  let timeout: number | undefined;
  if (args.timeout !== undefined) {
    if (typeof args.timeout !== 'number' || !Number.isFinite(args.timeout) || args.timeout <= 0) {
      return {
        errorCode: 'invalid_timeout',
        message: 'Command was not started: timeout must be a finite positive number of seconds.'
      };
    }
    const configuredMax = config.maxTimeoutSeconds;
    const max =
      configuredMax !== undefined && Number.isFinite(configuredMax) && configuredMax > 0
        ? configuredMax
        : DEFAULT_MAX_TIMEOUT_SECONDS;
    timeout = Math.min(args.timeout, max);
  }
  const body = {
    command: args.command,
    ...(args.cwd === undefined ? {} : { cwd: args.cwd }),
    ...(timeout === undefined ? {} : { timeout })
  };
  const payload = JSON.stringify(body);
  if (byteLength(payload) > MAX_REQUEST_BODY_BYTES) {
    return {
      errorCode: 'invalid_request',
      message: `Command was not started: request body exceeds ${MAX_REQUEST_BODY_BYTES} bytes.`
    };
  }
  return { payload };
}

function resolveEndpoint(rawUrl: string | undefined): URL | undefined {
  const trimmed = rawUrl?.trim();
  if (!trimmed) return undefined;
  try {
    const endpoint = new URL(trimmed);
    if (endpoint.protocol !== 'http:' && endpoint.protocol !== 'https:') return undefined;
    endpoint.pathname = `${endpoint.pathname.replace(/\/+$/, '')}/exec`;
    endpoint.search = '';
    endpoint.hash = '';
    return endpoint;
  } catch {
    return undefined;
  }
}

function classifyHttpError(status: number, bodyText: string): { errorCode: string; message: string } {
  let serverCode: string | undefined;
  let serverMessage: string | undefined;
  try {
    const parsed: unknown = JSON.parse(bodyText);
    if (isRecord(parsed) && isRecord(parsed.error)) {
      if (typeof parsed.error.code === 'string') serverCode = parsed.error.code;
      if (typeof parsed.error.message === 'string') serverMessage = parsed.error.message.trim().slice(0, 500);
    }
  } catch {
    // Non-JSON rejection body: classify from the HTTP status alone.
  }
  const mapped = serverCode === undefined ? undefined : HTTP_ERROR_CODE_MAP[serverCode];
  const errorCode =
    mapped ??
    (status === 401 || status === 403
      ? 'worker_auth_failed'
      : status === 400 || status === 413 || status === 422
        ? 'invalid_request'
        : 'worker_unavailable');
  if (errorCode === 'worker_auth_failed') {
    return { errorCode, message: 'Worker authentication failed; the command was not started.' };
  }
  const label = serverCode ?? `HTTP ${status}`;
  const detail = serverMessage ? `: ${serverMessage}` : '';
  const message =
    errorCode === 'worker_busy'
      ? 'Command was not started: worker is busy.'
      : errorCode === 'worker_fenced'
        ? 'Command was not started: worker is fenced until recovered or restarted.'
        : errorCode === 'worker_shutting_down'
          ? 'Command was not started: worker is shutting down.'
          : `Command was not started: worker rejected the request (${label})${detail}.`;
  return { errorCode, message };
}

export function createRunCommandTool(options: RunCommandToolOptions = {}) {
  const getConfig = options.getConfig ?? defaultConfig;
  return defineTool({
    name: 'run_command',
    description: RUN_COMMAND_DESCRIPTION,
    parameters: obj({
      command: str({ description: 'Shell command to run in the execution worker.' }),
      cwd: opt(str({ description: 'Optional working directory under /workspace (default /workspace).' })),
      timeout: opt(num({ description: 'Optional timeout in seconds; clamped to the configured maximum.' }))
    }),
    structuredOutputSchema,
    outputLimits: { retain: 'tail' },
    // Side-effecting remote execution: never replay automatically after a crash or abort.
    replay: 'unsafe',
    execute: async (args, api, context) => {
      const abortSignal = context.abortSignal;
      if (abortSignal?.aborted) {
        return failureResult(api, 'cancelled', 'Command was cancelled before it was sent; no side effects.', {
          started: false,
          uncertain: false
        });
      }

      const config = getConfig();
      const endpoint = resolveEndpoint(config.workerUrl);
      if (!endpoint) {
        return failureResult(api, 'worker_unavailable', 'Worker is not configured: set a valid WORKER_URL.', {
          started: false,
          uncertain: false
        });
      }
      const authToken = config.authToken?.trim();
      if (!authToken) {
        return failureResult(api, 'worker_auth_failed', 'Worker authentication is not configured: set WORKER_AUTH_TOKEN.', {
          started: false,
          uncertain: false
        });
      }
      const validated = validateAndBuildRequest(args, config);
      if ('errorCode' in validated) {
        return failureResult(api, validated.errorCode, validated.message, { started: false, uncertain: false });
      }
      const payload = validated.payload;
      const transport = endpoint.protocol === 'https:' ? https : http;
      const connectTimeoutMs =
        config.connectTimeoutMs !== undefined && Number.isFinite(config.connectTimeoutMs) && config.connectTimeoutMs > 0
          ? config.connectTimeoutMs
          : DEFAULT_CONNECT_TIMEOUT_MS;

      return await new Promise<ToolExecutionResult<RunCommandStructuredOutput>>((resolve) => {
        let settled = false;
        let started = false;
        let terminal: ParsedOutcome | undefined;
        let buffer = '';
        let outputBytes = 0;
        let connected = false;
        let response: IncomingMessage | undefined;
        let req: ClientRequest | undefined;
        let connectTimer: NodeJS.Timeout | undefined;
        const decoder = new StringDecoder('utf8');

        function cleanup(): void {
          if (connectTimer !== undefined) {
            clearTimeout(connectTimer);
            connectTimer = undefined;
          }
          abortSignal?.removeEventListener('abort', onAbort);
        }

        function finish(result: ToolExecutionResult<RunCommandStructuredOutput>): void {
          if (settled) return;
          settled = true;
          cleanup();
          resolve(result);
        }

        function failUncertain(message: string): void {
          if (settled) return;
          finish(failureResult(api, 'worker_interrupted', message, { started, uncertain: true }));
          req?.destroy();
          response?.destroy();
        }

        function onAbort(): void {
          if (settled) return;
          const delivered = connected || started;
          const message = started
            ? 'Command was cancelled after it started; it was disconnected and side effects may have occurred.'
            : delivered
              ? 'Command was cancelled after delivery before start was confirmed; it may have started and side effects may have occurred.'
              : 'Command was cancelled before delivery; no side effects.';
          finish(failureResult(api, 'cancelled', message, { started, uncertain: delivered }));
          req?.destroy();
          response?.destroy();
        }

        function processLine(rawLine: string): boolean {
          const line = rawLine.replace(/\r$/, '');
          if (line.trim() === '') return true;
          if (terminal !== undefined) {
            failUncertain('Worker sent extra data after its terminal event; outcome is uncertain.');
            return false;
          }
          if (byteLength(line) > MAX_NDJSON_LINE_BYTES) {
            failUncertain('Worker sent an oversized NDJSON event; outcome is uncertain.');
            return false;
          }
          let parsed: unknown;
          try {
            parsed = JSON.parse(line);
          } catch {
            failUncertain('Worker sent a malformed NDJSON event; outcome is uncertain.');
            return false;
          }
          const event = parseEvent(parsed);
          if (!event) {
            failUncertain('Worker sent a malformed NDJSON event; outcome is uncertain.');
            return false;
          }
          switch (event.type) {
            case 'started':
              if (started) {
                failUncertain('Worker sent a duplicate started event; outcome is uncertain.');
                return false;
              }
              started = true;
              break;
            case 'output': {
              const bytes = byteLength(event.data);
              if (bytes > MAX_OUTPUT_CHUNK_BYTES) {
                failUncertain('Worker sent an oversized output event; outcome is uncertain.');
                return false;
              }
              outputBytes += bytes;
              if (outputBytes > MAX_STREAM_OUTPUT_BYTES) {
                failUncertain('Worker output stream exceeded the agent limit; outcome is uncertain.');
                return false;
              }
              api.output(event.data);
              break;
            }
            case 'heartbeat':
              // Progress telemetry only; never shown as output.
              break;
            case 'exit':
              if (!started) {
                failUncertain('Worker exited without confirming the command started; outcome is uncertain.');
                return false;
              }
              terminal = { kind: 'success', started, exitCode: event.exit_code };
              break;
            case 'error':
              if (!TERMINAL_ERROR_CODES.has(event.code)) {
                failUncertain('Worker sent an unknown terminal error code; outcome is uncertain.');
                return false;
              }
              if (!started && event.code !== 'spawn_failed') {
                failUncertain('Worker reported a terminal error without confirming the command started; outcome is uncertain.');
                return false;
              }
              terminal = { kind: 'failure', started, code: event.code, message: event.message };
              break;
          }
          return true;
        }

        function finishTerminal(): void {
          if (settled) return;
          if (terminal === undefined) {
            finish(
              failureResult(
                api,
                'worker_interrupted',
                'Worker stream ended without a terminal event; outcome is uncertain.',
                { started, uncertain: true }
              )
            );
            return;
          }
          if (terminal.kind === 'success') {
            finish(successResult(api, terminal.started, terminal.exitCode));
            return;
          }
          if (terminal.code === 'spawn_failed' && !terminal.started) {
            const detail = terminal.message.trim();
            finish(
              failureResult(
                api,
                'spawn_failed',
                detail
                  ? `${detail} The command was not started.`
                  : 'Worker failed to spawn the command; it was not started.',
                { started: false, uncertain: false }
              )
            );
            return;
          }
          const detail = terminal.message.trim() || `Worker command failed (${terminal.code}).`;
          finish(
            failureResult(
              api,
              terminal.code,
              `${detail} The command had started; side effects may already exist.`,
              { started: true, uncertain: false }
            )
          );
        }

        abortSignal?.addEventListener('abort', onAbort, { once: true });

        req = transport.request(
          endpoint,
          {
            method: 'POST',
            headers: {
              Authorization: `Bearer ${authToken}`,
              'Content-Type': 'application/json',
              'Content-Length': Buffer.byteLength(payload),
              Accept: 'application/x-ndjson'
            },
            agent: false
          },
          (res) => {
            response = res;
            const status = res.statusCode ?? 0;
            if (status !== 200) {
              const chunks: Buffer[] = [];
              let received = 0;
              res.on('data', (chunk: Buffer) => {
                if (received >= MAX_ERROR_BODY_BYTES) return;
                const slice = chunk.subarray(0, MAX_ERROR_BODY_BYTES - received);
                chunks.push(slice);
                received += slice.length;
              });
              const reject = () => {
                if (settled) return;
                const classification = classifyHttpError(status, Buffer.concat(chunks).toString('utf8'));
                finish(
                  failureResult(api, classification.errorCode, classification.message, {
                    started: false,
                    uncertain: false
                  })
                );
              };
              res.on('end', reject);
              res.on('error', reject);
              res.on('aborted', reject);
              return;
            }
            const contentType = String(res.headers['content-type'] ?? '')
              .split(';')[0]
              .trim()
              .toLowerCase();
            if (contentType !== 'application/x-ndjson') {
              failUncertain('Worker returned an unexpected content type; outcome is uncertain.');
              return;
            }
            res.on('data', (chunk: Buffer) => {
              if (settled) return;
              buffer += decoder.write(chunk);
              for (;;) {
                const newline = buffer.indexOf('\n');
                if (newline === -1) {
                  if (byteLength(buffer) > MAX_NDJSON_LINE_BYTES) {
                    failUncertain('Worker sent an oversized NDJSON event; outcome is uncertain.');
                  }
                  break;
                }
                const line = buffer.slice(0, newline);
                buffer = buffer.slice(newline + 1);
                if (!processLine(line)) break;
              }
            });
            res.on('end', () => {
              if (settled) return;
              buffer += decoder.end();
              if (buffer.trim() !== '') {
                if (!processLine(buffer)) return;
              }
              finishTerminal();
            });
            res.on('error', () => {
              if (settled) return;
              failUncertain('Worker response stream failed; outcome is uncertain.');
            });
            res.on('aborted', () => {
              if (settled) return;
              failUncertain('Worker response stream was aborted; outcome is uncertain.');
            });
          }
        );

        req.on('socket', (socket) => {
          const markConnected = () => {
            if (connected) return;
            connected = true;
            if (connectTimer !== undefined) {
              clearTimeout(connectTimer);
              connectTimer = undefined;
            }
          };
          const tls = endpoint.protocol === 'https:';
          if (!socket.connecting) {
            if (!tls) markConnected();
          } else if (tls) {
            socket.once('secureConnect', markConnected);
          } else {
            socket.once('connect', markConnected);
          }
        });
        req.on('error', (error: NodeJS.ErrnoException) => {
          if (settled) return;
          if (!connected) {
            finish(
              failureResult(
                api,
                'worker_unavailable',
                `Worker is unavailable (${error.code ?? 'connection error'}).`,
                { started: false, uncertain: false }
              )
            );
            return;
          }
          failUncertain('Worker connection was lost after the request was delivered; the command may have started and side effects may have occurred.');
        });
        connectTimer = setTimeout(() => {
          if (connected || settled) return;
          finish(
            failureResult(
              api,
              'worker_unavailable',
              'Worker connection timed out before the command was sent.',
              { started: false, uncertain: false }
            )
          );
          req?.destroy();
        }, connectTimeoutMs);
        connectTimer.unref?.();
        req.end(payload);
      });
    }
  });
}
