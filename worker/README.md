# Skill execution worker

The worker is a small internal command server for isolated skill execution.
It exposes `GET /healthz` and `POST /exec` (NDJSON streaming) on its internal
port. The agent calls it through the `run_command` tool; the agent's local
tools and durable storage remain separate.

## Process topology and isolation

`skill-worker-bootstrap` is the container entrypoint. It runs briefly as root
with only the `SETUID` and `SETGID` capabilities, validates configuration,
creates an anonymous inherited `socketpair`, and then:

- starts the command runner (`skill_worker.runner`) as the unprivileged
  `worker` identity (`WORKER_UID`/`WORKER_GID`, default `1000:1000`);
- switches itself to the separate unprivileged `control` identity
  (`WORKER_CONTROL_UID`/`WORKER_CONTROL_GID`, default `10001:10001`), drops
  capabilities, and execs the HTTP control server as PID 1.

No root process or effective capabilities remain in steady state. Both
processes set `PR_SET_DUMPABLE=0`, disable core dumps, and enable
no-new-privileges before exec. The control process receives the worker auth
token and control settings only; the runner receives the runner settings and
validated worker-scoped credential values only. Neither receives the other's
secret, and commands receive only the fixed clean environment plus configured
worker credentials. The socketpair has no filesystem path and its descriptor
is not inherited by commands, so commands cannot reach runner IPC.

Commands run as the `worker` UID, cannot read the `control` process's
environment, memory, or file descriptors, cannot signal it, and can reach the
HTTP API only by authenticating with the worker token. Commands share the
runner's UID, so a command can signal or kill the runner as a denial of
service; that fails closed through worker fencing and nonzero exit for
container restart, never as a token leak.

## Command cleanup and fencing

The runner is a child subreaper, and each command gets a short-lived supervisor
process that is itself a child subreaper and starts `/bin/bash` in its own
session/process group. Detached and double-forked descendants reparent to the
supervisor. On normal shell exit, timeout, output cap, client disconnect,
worker shutdown, or fencing, the supervisor terminates the process group and
every descendant (SIGTERM, a configurable grace period, then SIGKILL),
reaps zombies, and scans `/proc` until no descendants remain before emitting
its terminal event. Commands cannot leave background work behind across calls.

Worker-wide fences are triggered by unexpected supervisor death, stray
runner-UID descendants, or an unverified cleanup. A fence immediately rejects
new `/exec` requests and makes `/healthz` unhealthy, cancels all concurrent
command trees, and re-verifies cleanup. If verification succeeds the worker
reopens after the fenced commands receive a `cleanup_failed` terminal event.
If cleanup cannot be verified, or the runner/control IPC is lost or exits, the
control server exits nonzero so the container supervisor restarts the worker.
The runner also cleans up its command trees when control-server IPC is lost or
the control server dies. Runner death interrupts active streams without a
terminal event, so callers treat the outcome as uncertain and do not
automatically replay the command.

This is containment for ordinary processes, not a guarantee against
kernel-uninterruptible (D-state) processes, which can delay termination and
cleanup verification. Unobserved network partitions cannot trigger an
immediate disconnect; cleanup is bounded by transport failure detection and
the command timeout, and heartbeats are progress telemetry only.

`WORKER_BOOTSTRAP_TEST_SAME_UID=1` exists only for local/unit tests that cannot
switch UIDs. It is not for production and is never set by deployment configs.
Running `python -m skill_worker.server` directly is likewise a local protocol
test seam; production must use the bootstrap entrypoint in the hardened
container.

## Configuration

- `WORKER_AUTH_TOKEN` (required, non-empty, distinct from `PWA_AUTH_TOKEN`)
  authenticates `/exec`. Missing or empty configuration fails closed before
  listening.
- `WORKER_CREDENTIALS` (optional) is a JSON object mapping valid environment
  variable names to string values. Only these entries are added to the command
  environment, and their values are redacted from streamed output. Invalid
  JSON, non-string values, NUL values, invalid names, and reserved names
  (`PATH`, `HOME`, `TMPDIR`, fixed runtime variables, `WORKER_*`/`PWA_*`
  tokens, loader/shell hook variables, etc.) fail worker startup closed without
  echoing values. Provider key names such as `OPENROUTER_API_KEY` are allowed
  as worker-scoped credentials; the operator supplies a separate, independently
  rotatable worker value.
- Request limits, timeouts, concurrency, output cap, heartbeat, and termination
  grace use the variables documented by the worker contract
  (`WORKER_DEFAULT_TIMEOUT_SECONDS`, `WORKER_MAX_TIMEOUT_SECONDS`,
  `WORKER_MAX_CONCURRENCY`, `WORKER_QUEUE_TIMEOUT_SECONDS`,
  `WORKER_MAX_OUTPUT_BYTES`, `WORKER_HEARTBEAT_SECONDS`,
  `WORKER_TERMINATE_GRACE_SECONDS`, `WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS`,
  `WORKER_WORKSPACE_ROOT`, `WORKER_HOME_DIR`, `WORKER_TZ`, `WORKER_HOST`,
  `WORKER_PORT`). `WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS` bounds how long a
  supervisor or runner waits for `/proc` verification after SIGKILL before
  fencing and declaring cleanup unverified.

## Redaction and logging limitations

The runner redacts configured credential values from output before sending it
over the internal socketpair; the control server additionally redacts the
worker auth token before emitting NDJSON. Redaction is exact-substring best
effort across output chunk boundaries and replaces matches with `[REDACTED]`.

This is **not a security boundary** and has these limits:

- Exact secret values split across ordinary output chunk boundaries are
  buffered up to the longest known secret and redacted, but transformed,
  encoded, hashed, character-interleaved, or otherwise obfuscated values are
  not detected.
- Data written to files or `/workspace/artifacts`, or sent over the network, is
  not redacted.
- A malicious command can intentionally exfiltrate worker-scoped credentials;
  bind the blast radius with spend-capped, independently rotatable credentials
  and public-egress assumptions rather than relying on output redaction.

The control server disables uvicorn access logs and logs only minimal
operational events; it never logs the worker token, request headers or bodies,
command text, command output, or command environment values. Configuration
errors mention variable names, never configured values.

## Tests

```bash
cd worker && uv run --extra dev pytest
```

The default suite runs real local subprocesses through the HTTP streaming
boundary and bootstrap process tests, including attempts to read control/runner
`/proc` env, memory, and fds, access runner IPC fds, and call `/exec` without
the token. It also tests credential validation, clean command environments,
cross-chunk credential/token redaction, and safe logging. Cleanup and fencing
boundary tests cover detached and double-forked descendant cleanup on normal
exit, timeout, output cap, disconnect and shutdown; concurrent fencing on
supervisor death with verified reopening; failed cleanup verification exiting
for restart; runner death interrupting active streams; control-server loss
cleanup; and SIGTERM handling.

An opt-in container test verifies real UID and capability separation (including
signaling denial) with Docker:

```bash
WORKER_TEST_DOCKER=1 uv run --extra dev pytest tests/test_isolation_docker.py
```

Set `WORKER_TEST_DOCKER_DIR` to a directory visible to the Docker daemon if
needed (for example with constrained/snap Docker setups). The test builds a
temporary test-only image and removes it afterwards.
