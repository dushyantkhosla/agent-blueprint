# Skill execution worker

The worker is a small internal command server for isolated skill execution.
It exposes `GET /healthz` and `POST /exec` (NDJSON streaming) on its internal
port. The agent calls it through the `run_command` tool; the agent's local
tools and durable storage remain separate.

## Image and generic toolchain

`worker/Dockerfile` builds the hardened execution image (build context is the
`worker/` directory):

```bash
docker build -t agent-skill-worker ./worker
# Match a host UID/GID other than the default 1000:1000:
docker build --build-arg WORKER_UID="$(id -u)" --build-arg WORKER_GID="$(id -g)" \
  -t agent-skill-worker ./worker
```

The image provides a general Linux environment: Bash and coreutils, `git`,
`curl`, CA certificates, `jq`, Python 3 with a non-externally-managed
interpreter (no PEP 668 marker), `pip`, `uv`, Node.js/npm/`npx`, `ffmpeg`,
and basic build/unpack tools (`make`, `gcc`, `tar`, `gzip`, `unzip`, etc.). It
preinstalls no skill-specific packages or endpoints; the only HTTP endpoints
are `GET /healthz` and `POST /exec`. The worker's own Python server lives in a
root-owned read-only venv (`/opt/worker-venv`) outside the command `PATH`.

The image defines two unprivileged identities: `worker` (UID/GID from the
`WORKER_UID`/`WORKER_GID` build args, default `1000:1000`, baked into the
image as `WORKER_UID`/`WORKER_GID` for the bootstrap) and `control` (fixed
`10001:10001`). It creates `/workspace` and `/home/worker` owned by `worker`,
`/workspace/artifacts` writable by `worker`, and `/workspace/skills` and
`/workspace/bin` as read-only placeholders (deployment mounts the real
directories read-only).

## Workspace layout, persistence, and exchange

| Container path | Mount / storage | Access |
|---|---|---|
| `/workspace/skills` | agent workspace `skills/` bind mount | read-only |
| `/workspace/bin` | agent workspace `bin/` bind mount, on `PATH` | read-only, executable |
| `/workspace/artifacts` | agent workspace `artifacts/` bind mount | read-write, shared |
| rest of `/workspace` | worker-local persistent named volume | read-write scratch |
| `/home/worker` | worker-local persistent named volume (`HOME`) | read-write cache/home |
| `/tmp` | size-bounded tmpfs | transient only |

The worker never mounts the agent's durable `/data`, workspace extensions,
`soul.md`, application source, voice service data, or Docker socket. Python,
Bash, Node, `uv`, and installed binaries all run as ordinary commands in this
one persistent environment.

Startup runs a write probe as the `worker` identity against scratch
(`/workspace`), home (`/home/worker`), and `/workspace/artifacts`. If any is
missing or not writable, the runner logs the failing path labels (never
secrets), `/healthz` returns `503 {"status":"not_ready"}`, and `/exec` rejects
commands with HTTP 503 `not_ready` without starting anything. Fix ownership or
mounts and restart the worker.

Named volumes inherit ownership from the image on first start. The shared
`/workspace/artifacts` host bind mount must let the worker UID/GID (default
`1000:1000`) write, matching the existing agent container constraint. If the
host user/group differs, rebuild with matching `WORKER_UID`/`WORKER_GID`
build args and ensure the agent container can also write artifacts, or fix
host ownership/ACL. An existing mis-owned named volume is unsupported: stop
the worker, back up/clean the volume, remove it, and let the next start
recreate it with the image ownership.

Persistent scratch and home volumes are not quota-enforced. To reclaim space,
stop the worker and remove/reset the scratch and home volumes (or clear their
contents); artifacts are user-managed deliverables.

### Staging inputs and promoting skills

- **Agent → worker input:** the agent copies or writes input files into
  `/workspace/artifacts/...` with local tools. The worker reads them at the
  same shared path. Inputs appear in the Artifacts drawer and are visible to
  worker code; remove temporary inputs when done.
- **Worker → agent output:** the worker writes deliverables under
  `/workspace/artifacts`; they are immediately visible to the agent's local
  `read`/`list_artifacts` and the PWA Artifacts drawer. Files written by the
  worker (including staged skill files) are **untrusted external content** to
  the agent; inspect before acting on them.
- **Skill promotion:** the worker downloads or generates a candidate skill in
  its scratch or artifacts directory, copies it to `/workspace/artifacts/...`;
  the agent then copies that directory from artifacts into the local
  `/workspace/skills/<name>/` with local tools. Discovery sees the skill on the
  next turn and the worker sees its read-only copy under `/workspace/skills`.
- **Trust boundary for `/workspace/bin`:** worker commands (including
  untrusted skill code) can read and execute these scripts, so keep secrets
  and agent-local assumptions out of them. Worker-oriented scripts should be
  self-contained against the worker toolchain.

### Install recipes and command environment

Commands get a fixed clean environment (also shown in the worker contract):
`HOME=/home/worker`, `USER=worker`, `TMPDIR=/tmp`, `LANG=C.UTF-8`,
configurable `TZ`, `PIP_USER=1`, `PYTHONDONTWRITEBYTECODE=1`,
`UV_CACHE_DIR=$HOME/.cache/uv`, `UV_TOOL_DIR=$HOME/.local/share/uv/tools`,
`UV_TOOL_BIN_DIR=$HOME/.local/bin`, `NPM_CONFIG_PREFIX=$HOME/.local`,
`NPM_CONFIG_CACHE=$HOME/.npm`, `XDG_CACHE_HOME=$HOME/.cache`,
`XDG_CONFIG_HOME=$HOME/.config`, and
`PATH=/home/worker/.local/bin:/workspace/bin:<system toolchain paths>`, plus
only explicitly configured worker-scoped credentials. Supported recipes:

```bash
# pip: installs into $HOME/.local, persists, console scripts resolve on PATH
pip install <package>

# uv: cached in $HOME/.cache/uv; use project/venv scratch under /workspace
uv run --with <package> script.py
uv venv .venv && uv pip install --python .venv/bin/python <package>

# npm: local installs in /workspace scratch or global prefix under $HOME/.local
npm install <package>
npm install -g <package>
npx <package>
```

`uv pip install --system` is not supported because the image's Python and
system directories are read-only; `pip install` works because
`PIP_USER=1` targets persistent `$HOME/.local`. `npx` and package caches live
in `/home/worker`, so repeated runs reuse them across commands and worker
restarts.

## Runtime hardening contract

The root production compose file runs the image with: root entrypoint only for
the brief bootstrap, `cap-drop: ALL` plus only `SETUID`/`SETGID`,
`no-new-privileges`, a read-only root filesystem, a size-bounded `/tmp` tmpfs,
CPU/memory/PID limits, no Docker socket, and no production host ports (only the
explicit dev loopback port exception belongs to development). The bootstrap
drops all capabilities when it becomes `control`. The image has no `USER`
override because the bootstrap must start as root to switch to the two
unprivileged identities; no steady-state worker/control process is root.

## Production firewall and fail-closed lifecycle

The root production stack (`docker-compose.yml`) adds a `worker-firewall`
sidecar and runs `worker` with `network_mode: service:worker-firewall`:

- Compose networks: internal `worker-control` (no default route; only `agent`
  and the firewall/worker namespace via static addresses, default subnet
  `172.30.0.0/24`, agent `.2`, firewall/worker `.10`) and `worker-egress`
  (public IPv4 egress; only the firewall/worker namespace). `web` and
  `voice-gateway` remain on `agent-net` only. Neither `agent` nor `worker` has
  a Docker socket or a production host port; only `worker-firewall` has
  `NET_ADMIN`.
- The agent calls `WORKER_URL` (default `http://worker:8787`, the control-network
  alias) with the required dedicated `WORKER_AUTH_TOKEN` from root `.env`
  (validated non-empty/distinct from `PWA_AUTH_TOKEN` by `scripts/deploy.sh`
  and refused by worker startup). The agent has no dependency on the worker
  and starts independently, reporting worker errors through `run_command`.
- `worker/firewall/Dockerfile` builds a small Python/iptables sidecar with a
  read-only root filesystem, `NET_ADMIN` only, no host ports, and a tmpfs
  `/run` (for the iptables lock) plus `/tmp`. It renders and installs:
  - IPv4 filter table with default `DROP` policies on INPUT/OUTPUT/FORWARD:
    loopback; control interface INPUT established/related plus new TCP 8787
    only from the configured agent IP; control interface OUTPUT
    established/related then REJECT new worker→control connections; egress
    INPUT established/related only; egress OUTPUT established/related, new DNS
    UDP/TCP 53 to public resolvers (`1.1.1.1`, `8.8.8.8` by default), then
    REJECT for all private/reserved ranges (`0.0.0.0/8`, `10/8`,
    `100.64/10`, `127/8`, `169.254/16`, `172.16/12`, `192.0.0.0/24`,
    `192.0.2.0/24`, `192.88.99.0/24`, `192.168/16`, `198.18/15`,
    `198.51.100/24`, `203.0.113/24`, `224/3`), then public IPv4 egress allow;
    FORWARD dropped.
  - IPv6 filter table default `DROP` on INPUT/OUTPUT/FORWARD with only
    loopback accepts, blocking non-loopback IPv6.
- The sidecar clears any prior lease immediately at startup, installs the
  rules, re-reads the actual kernel ruleset (`iptables -S`/`ip6tables -S`) and
  verifies it exactly, then writes/refreshes `lease.json` (version, epoch
  timestamp, counter; no secrets) into the shared `worker_firewall_lease`
  volume mounted read-write only there and read-only at
  `/run/worker-firewall` in the worker. Its watchdog repeats verification and
  lease refresh every `FIREWALL_LEASE_REFRESH_SECONDS`; its healthcheck checks
  both the kernel ruleset and lease freshness. On any failure it withholds or
  clears the lease, logs a concise reason, and exits nonzero for Docker
  restart.
- Worker-side DNS uses the mounted public `worker/firewall/resolv.conf`
  (`nameserver 1.1.1.1`, `8.8.8.8`) so Docker's internal service DNS is not
  used. The worker control server waits for a fresh lease before binding a
  listener (`WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS`, default 30s), checks it
  on `/healthz`, before and after acquiring a command slot on `/exec`, and
  periodically while commands run (`WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS`,
  default 1s; `WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS`, default 10s). A missing,
  stale, invalid, or failed lease fences the worker, sends a fence to the
  runner to cancel and verify cleanup of active command trees, rejects new
  work, and makes `/healthz` return 503. After the fence settles, the
  still-fenced worker waits up to `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` for
  the restarted firewall to publish a fresh lease before exiting nonzero.
  Waiting for that fresh lease keeps the stop/release order reliable: Docker
  restarts the worker only once the firewall container is running again, so the
  worker can join the current firewall network namespace instead of failing
  start with Docker's `cannot join network namespace ... is restarting` error
  (Docker does not retry that failed start). The worker remains fenced
  throughout the wait and never reopens commands in the stale namespace; if no
  fresh lease appears before the timeout it still exits nonzero for fail-closed
  restart/operator recovery. Prolonged firewall outage caveat: if the firewall
  remains unavailable beyond `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` (default
  30s), the worker exits nonzero by design and Docker can later race a restart
  into a still-restarting network namespace; an operator must restart the
  firewall and then the worker once the firewall is healthy (the worker never
  runs unguarded). Docker's restart policy restarts worker/firewall, and the
  worker becomes ready again only after joining the current firewall network
  namespace and seeing a fresh verified lease. An active HTTP stream
  interrupted by a firewall/worker restart can end without a terminal event
  (uncertain); the agent reports `worker_interrupted` and never retries
  automatically.
- Compose worker/firewall services use project-scoped volumes
  `worker_workspace`, `worker_home`, and `worker_firewall_lease` (no fixed
  global volume names). See root `.env.example` for all worker/firewall
  settings, resource limits, static control-network addresses, and operational
  notes including volume cleanup and UID/GID mapping.
- `FIREWALL_LOOPBACK_FORWARD_SOURCE_IP` is unset in production and only set by
  `compose.dev.yaml`: it adds one explicit input rule allowing new TCP 8787 on
  the egress interface from the Docker host gateway IP that fronts the
  loopback-only dev port mapping. All other production firewall rules and
  verification stay the same.

## Development worker

`pnpm dev` (`scripts/dev.sh`) uses `compose.dev.yaml` with the root compose
file to start `worker-dev` and `worker-firewall-dev` next to the host Vite dev
server and `voice-gateway-dev`. Development is intentionally separate from the
production worker stack:

- Containers: `worker-dev` and `worker-firewall-dev` (production keeps
  `<prefix>-worker` and `<prefix>-worker-firewall`; dev never removes, starts,
  recreates, or depends on production worker services).
- Networks/volumes: dev-only project-scoped `worker-dev-control` (internal) and
  `worker-dev-egress` networks, plus `worker_dev_workspace`,
  `worker_dev_home`, and `worker_dev_firewall_lease` volumes.
- Control port: published only on host loopback
  (`127.0.0.1:${WORKER_DEV_PORT:-8002}:8787`). The dev firewall still defaults
  to DROP and only permits new TCP 8787 on its egress interface from
  `WORKER_DEV_EGRESS_GATEWAY_IP` (the host gateway of the loopback mapping);
  other egress-network peers, private/host/LAN/metadata destinations, and
  non-loopback IPv6 remain blocked. The firewall installs and verifies the same
  ruleset and refreshes the same lease volume; the worker still waits for a
  fresh lease and fences on loss.
- Auth/credentials: `WORKER_DEV_AUTH_TOKEN` is required, non-empty, and
  distinct from both `PWA_AUTH_TOKEN` and `WORKER_AUTH_TOKEN`;
  `scripts/check-worker-dev-env.sh` (run by `scripts/dev.sh` before Docker is
  touched) fails closed with a clear message instead of reusing production
  credentials. `WORKER_DEV_CREDENTIALS` supplies optional dev-only
  worker-scoped credentials and is passed to `worker-dev` only.
- Env parsing: `scripts/dev.sh` and the worker token preflight scripts parse
  root `.env` through `scripts/worker-env-lib.sh`, which requires host
  `python3` (or `python`) and follows Compose quoting/interpolation/precedence.
  It fails closed on malformed or unsupported syntax, including trailing text
  after a quoted value. Keys that are valid in Compose but not in bash (for
  example `A-B`, `A.B`, leading digits) are parsed for checks but not exported
  into the host dev shell; Compose reads those directly from `.env`.
- Host dev agent: `scripts/dev.sh` hands the host Node process
  `WORKER_URL=http://127.0.0.1:<WORKER_DEV_PORT>` and
  `WORKER_AUTH_TOKEN=<dev token>`; production token/credentials and dev
  credentials are not inherited by the host dev agent.
- Workspace: dev mounts the host repository's `workspace/skills` (read-only),
  `workspace/bin` (read-only), and `workspace/artifacts` (read-write, shared
  with the host dev agent), matching the dev agent's workspace. Artifacts
  written by `worker-dev` appear immediately on the host and in the PWA.
- Dev addressing defaults: control `172.31.1.0/24` (host `.1`, firewall `.10`)
  and egress `172.31.0.0/24` (gateway `.1`), overridable through
  `WORKER_DEV_CONTROL_*`/`WORKER_DEV_EGRESS_*` in root `.env.example`. Keep
  them clear of production `WORKER_CONTROL_SUBNET` and local Docker networks.

Dev images are tagged `skill-worker-dev:local` and
`skill-worker-firewall-dev:local` so local dev builds do not overwrite
production image tags. Production deployment (`docker-compose.yml` only) never
starts dev services and does not require any `WORKER_DEV_*` variable.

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
  `WORKER_MAX_OUTPUT_BYTES`, `WORKER_RESPONSE_SEND_TIMEOUT_SECONDS`,
  `WORKER_HEARTBEAT_SECONDS`, `WORKER_TERMINATE_GRACE_SECONDS`,
  `WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS`, `WORKER_WORKSPACE_ROOT`,
  `WORKER_HOME_DIR`, `WORKER_TZ`, `WORKER_HOST`, `WORKER_PORT`).
  `WORKER_RESPONSE_SEND_TIMEOUT_SECONDS` (default `30`, positive finite
  seconds) bounds how long a single streamed HTTP response send may remain
  blocked by a stalled reader before the response is abandoned and its
  concurrency slot/output buffer are released; shutdown uses a separate short
  send grace. `WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS` bounds how long a
  supervisor or runner waits for `/proc` verification after SIGKILL before
  fencing and declaring cleanup unverified.
- Firewall lease gating (`WORKER_FIREWALL_LEASE_PATH` default
  `/run/worker-firewall/lease.json`; `WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS`
  default `10`; `WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS` default `1`;
  `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` default `30`). An explicitly empty
  lease path is a configuration error; a missing/stale/corrupt lease never
  opens the listener or accepts commands. `WORKER_FIREWALL_LEASE_PATH` is
  mounted read-only in production (and dev) and the sidecar clears it before
  installing rules. `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` bounds both the
  initial wait for a fresh lease before listening and the post-lease-loss wait
  for a fresh lease from a restarted firewall before the fenced worker exits
  nonzero for restart.
- Firewall dev-only ingress option: `FIREWALL_LOOPBACK_FORWARD_SOURCE_IP`
  (optional, unset in production) must be a non-loopback IPv4 address; it adds
  the single rule accepting new TCP control-port connections on the egress
  interface from that source (the dev Docker host gateway), verified with the
  rest of the ruleset. Production compose never sets it.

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

Default tests also cover workspace writability detection (healthy `healthz`
and `/exec` rejection when scratch, home, or artifacts is not writable),
staging/artifacts visibility at the host path, and bin scripts on `PATH`.
Lease tests cover atomic lease write/read validation/freshness, startup waiting
without listening, stale/missing lease health and `/exec` fencing, lease-loss
cancellation of active/detached command trees, staying fenced until a restarted
firewall publishes a fresh lease before exit, and nonzero process exit;
firewall unit tests cover config validation, rendered rules/order, kernel
ruleset verification/tamper detection, and root token preflight.

Opt-in container tests verify real UID/capability separation, the built worker
image, the production firewall topology, and the separate development
worker/firewall stack with Docker:

```bash
WORKER_TEST_DOCKER=1 uv run --extra dev pytest \
  tests/test_isolation_docker.py tests/test_workspace_docker.py \
  tests/test_firewall_docker.py tests/test_worker_dev_docker.py \
  tests/test_e2e_acceptance_docker.py
# Add WORKER_TEST_DOCKER_NETWORK=1 to include public IPv4 egress and
# pip/uv/npm install/cache-reuse checks.
```

`test_e2e_acceptance_docker.py` is the opt-in end-to-end acceptance smoke
check. It starts only `worker-firewall` and `worker` from an isolated copy of
the root compose file (unique project, prefix, subnet, and images; no
production container is touched), drives commands through the authenticated
agent control path, and exercises unrelated command types, two synthetic
multi-step skill workflows (media processing and staged data/skill promotion),
pip/uv/npm installs and offline cache reuse after restart, scratch/home/artifact
persistence, read-only skills/bin mounts, environment/UID/token/process
isolation, cross-chunk redaction and clean logs, blocked/private/host/metadata/
IPv6/control-network paths and public IPv4 egress, detached-child cleanup on
normal exit/timeout/disconnect, firewall rule-loss fencing and automatic
worker/firewall restart recovery, and the rendered production-vs-dev compose
separation. See `docs/reports/issue-08-end-to-end-acceptance-smoke.md` for the
verified run, commands, and unverified/infeasible items. On snap-confined Docker
set `WORKER_TEST_DOCKER_DIR` to a host path visible to the Docker daemon, and
also set `TMPDIR` to such a path when running `test_workspace_docker.py` (it
writes temporary lease files under `TMPDIR` for bind mounting into containers).

`test_worker_dev_docker.py` copies the root compose inputs into an isolated
project, starts only `worker-dev`/`worker-firewall-dev` from
`docker-compose.yml` + `compose.dev.yaml`, and checks rendered and runtime
separation (distinct containers/networks/volumes/mounts/tokens/credentials),
loopback-only port binding and bearer auth (dev token accepted; missing/prod
token rejected), shared host artifact visibility, firewall rules/lease
verification, production compose not requiring dev vars, and rule-loss fencing
plus automatic recovery of the dev stack without any test-side manual container
start (including verifying the worker restarted only after the firewall restart
timestamp). The production firewall Docker check asserts the same recovery
ordering. Default tests in
`tests/test_worker_dev_env_script.py` verify the dev token preflight and
`scripts/dev.sh` host-agent environment without Docker. On snap-confined Docker,
set `WORKER_TEST_DOCKER_DIR` to a host path visible to the daemon.

`test_firewall_docker.py` copies the root compose inputs into an isolated
project (unique compose project, container prefix, and control subnet), starts
`worker-firewall` and `worker` from the root compose file, and checks root
compose rendered isolation (agent control path, no worker dependency for agent,
no host ports/app-network membership/Docker socket, capability and resource
limits), startup/health/lease, worker mounts/environment/read-only root,
control authentication restriction to the agent IP, worker→agent/internal block,
private/metadata/host-gateway/egress-peer blocking, unsolicited egress inbound
block, IPv6 DROP kernel rules, rule-loss fencing of an active detached command
tree, firewall/worker restart and recovery only after fresh verification, and
(with `WORKER_TEST_DOCKER_NETWORK=1`) public IPv4 egress/DNS. On constrained
Docker setups (for example snap Docker) where the daemon rejects
`--security-opt no-new-privileges` at exec, the test detects that condition and
uses a test-only compose override removing that Docker option while still
asserting the worker and firewall processes enable `NoNewPrivs=1` themselves;
the production compose file retains `no-new-privileges`. Set
`WORKER_TEST_DOCKER_DIR` to a path visible to the Docker daemon if needed. The
test does not start `web`, `agent`, or `voice-gateway` containers (their
production compose config is verified rendered); full-stack deployment and
real agent-to-worker calls remain covered by the opt-in end-to-end acceptance
and smoke checks.

`tests/test_isolation_docker.py` tests real identity/token process isolation
(including signaling denial). `tests/test_workspace_docker.py` builds
`worker/Dockerfile` and checks tool availability, no skill-specific packages,
command environment, read-only `skills`/`bin`, writable shared artifacts,
staging/skill-promotion flows, scratch/home persistence across restart,
read-only root/tmpfs limits/capabilities/resource limits, unwritable-volume
startup health, and custom `WORKER_UID`/`WORKER_GID` build args. Set
`WORKER_TEST_DOCKER_DIR` to a path visible to the Docker daemon if needed
(for example with constrained/snap Docker setups). The tests build temporary
images/containers/volumes and remove them afterwards. The package install and
cache-reuse check needs external package registries and is gated behind
`WORKER_TEST_DOCKER_NETWORK=1`; it tests pip user installs, `uv run --with`,
npm local/global installs, and offline cache reuse after a worker restart. On
some constrained Docker setups the daemon rejects
`--security-opt no-new-privileges` at exec; the worker also enables
no-new-privileges itself before running control, runner, and commands, which
the tests assert via `/proc/self/status`.

Limits of the opt-in container security tests:

- On hosts where the Docker daemon rejects `--security-opt
  no-new-privileges` (for example snap-confined Docker), the tests apply a
  test-only compose override removing that option for the test run. Production
  compose retains `no-new-privileges:true` and the tests still assert
  `NoNewPrivs=1` from `/proc` in the worker, control, firewall, and command
  processes, but the Docker-enforced option itself is not exercised on those
  hosts.
- The Docker test networks are IPv4-only. Non-loopback IPv6 blocking is
  verified by the actual kernel `ip6tables` default-DROP/loopback-only rules
  and a failed IPv6 connect attempt, not by sending an IPv6 packet to a live
  peer.
