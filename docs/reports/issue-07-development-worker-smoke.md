# Issue 07 — Development worker smoke and verification

Date: 2026-12-27
Branch: `worker/ticket-07` (base `integration/skill-execution-worker` tip `271367c`)

## What was built

- `compose.dev.yaml` now defines separate `worker-dev` and
  `worker-firewall-dev` services/containers, dev-only `worker-dev-control`
  (internal) and `worker-dev-egress` networks, and
  `worker_dev_workspace`/`worker_dev_home`/`worker_dev_firewall_lease`
  volumes, with distinct `skill-worker-dev:local` and
  `skill-worker-firewall-dev:local` image tags. The firewall publishes its
  control port only on `127.0.0.1:${WORKER_DEV_PORT:-8002}:8787`.
- `scripts/check-worker-dev-env.sh` validates the required
  `WORKER_DEV_AUTH_TOKEN` (non-empty and distinct from `PWA_AUTH_TOKEN` and
  `WORKER_AUTH_TOKEN`) without echoing values; `scripts/dev.sh` runs it before
  any Docker command, fails clearly instead of reusing production credentials,
  starts only the three dev services (never production worker/firewall),
  hands the host dev agent `WORKER_URL=http://127.0.0.1:<WORKER_DEV_PORT>` and
  `WORKER_AUTH_TOKEN=<dev token>`, and keeps worker-scoped credentials out of
  the host agent environment.
- `FIREWALL_LOOPBACK_FORWARD_SOURCE_IP` (optional, unset in production) adds
  one verified input rule in the dev firewall for new TCP 8787 on the dev
  egress interface from the Docker host gateway that fronts the loopback port
  mapping. All other default-drop/fail-closed firewall and lease behavior is
  unchanged; production rendered rules are unchanged when the option is unset.
- **Restart-race coordination (prod + dev):** a lease loss keeps the worker
  fenced and, after the fence settles, waits up to
  `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` for the restarted firewall to
  publish a fresh lease before exiting nonzero. Docker therefore restarts the
  worker only while the firewall container is already running, avoiding its
  non-retried `cannot join network namespace ... is restarting` start failure.
  The worker never reopens commands in the stale namespace; if no fresh lease
  appears within the timeout it still exits nonzero for fail-closed
  restart/operator recovery. Both production and dev isolated rule-loss tests
  now recover automatically with no test-side manual container start and assert
  the restarted worker's start timestamp is not earlier than the firewall's.
- Root `.env.example`, `README.md`, and `worker/README.md` document dev tokens,
  credentials, loopback port, dev networks/volumes/addresses, isolation from
  production, and reset paths. Production `docker-compose.yml` does not include
  dev services and requires no `WORKER_DEV_*` variables.

## What was run

- Default worker suite:
  `cd worker && uv run --extra dev pytest -o addopts="" -q`
- Opt-in dev container check (isolated project copy under
  `WORKER_TEST_DOCKER_DIR=/home/dusht/Code/worker-dev-docker-test`; production
  containers/data were not touched):
  `WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_DIR=... uv run --extra dev pytest tests/test_worker_dev_docker.py -o addopts="" -q`
- Existing production firewall container check (isolated project copy):
  `WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_DIR=... uv run --extra dev pytest tests/test_firewall_docker.py -o addopts="" -q`
- App unit tests and Svelte check (the fresh worktree lacked `app/node_modules`;
  no app files changed, so tests ran with a temporary symlink to the main
  checkout's installed dependencies):
  `node --experimental-strip-types --test app/tests/*.test.ts`,
  `cd app && npm run check`
- Voice gateway suite: `cd voice-gateway && uv run --extra dev pytest -o addopts="" -q`

## Results

- Default worker suite: **212 passed, 11 skipped** (skips are the existing
  opt-in Docker suites plus the new opt-in `test_worker_dev_docker.py`).
  Includes new `test_worker_lease.py` coverage proving the worker stays fenced
  and alive until a restarted firewall publishes a fresh lease, then exits
  nonzero without reopening commands; new `test_worker_dev_env_script.py` (dev
  token preflight fails closed on missing/empty/shared tokens without leaking
  secrets; `dev.sh` fails before Docker when dev token missing; host agent
  receives dev URL/token and no production/dev credential values); and new
  firewall rule/config tests (dev ingress rule only when configured, exact
  rule verification and tamper rejection, production rules unchanged).
- `tests/test_worker_dev_docker.py`: **2 passed** (repeated 3 full-file runs
  plus a final run; all passed without any test-side container restart). Covers:
  - Production compose config contains no dev services/networks/volumes and
    works without `WORKER_DEV_AUTH_TOKEN`; dev compose requires the dev token
    and renders distinct containers, images, internal/egress networks,
    scratch/home/lease volumes, mounts (host skills/bin read-only, artifacts
    read-write), resource/capability/read-only-root hardening, and 127.0.0.1
    port binding.
  - Runtime firewall and worker containers have no production secrets/tokens;
    worker has only the dev token and dev credential; commands run as UID 1000
    with `NoNewPrivs=1`, see dev credential present and prod/PWA/worker tokens
    absent, and can read the fresh lease file.
  - Loopback `/healthz` returns 200; `/exec` rejects missing, wrong, and
    production tokens with 401 before starting anything and accepts the dev
    token; a command writes a deliverable under the shared host
    `workspace/artifacts` path immediately.
  - Firewall kernel rules contain default DROP policies, blocked private ranges,
    the explicit dev loopback-mapping allow rule, IPv6 loopback-only rules, and
    pass the sidecar healthcheck; only dev project volumes/networks/containers
    exist (no production worker resources).
  - Flushing the dev firewall rules causes lease loss, fences and stops an
    active detached command tree (artifacts stop growing), restarts firewall and
    worker automatically, verifies the worker restarted after the firewall
    restart timestamp, and a new authenticated command succeeds after recovery.
- Existing production firewall check: **2 passed, 1 skipped** in the full run
  (public egress check gated by `WORKER_TEST_DOCKER_NETWORK=1`); its isolated
  rule-loss recovery test also passed 3 repeated runs with no test-side manual
  restart and the same worker-after-firewall restart ordering assertion.
  Production rules/hardening unaffected.
- App tests: **149 passed**; `svelte-check`: **0 errors, 0 warnings**.
- Voice gateway: **227 passed**.

## Limitations / caveats observed

- This Docker installation is snap-confined and rejects Docker's
  `--security-opt no-new-privileges` at exec. `test_worker_dev_docker.py`
  detects this and applies a test-only compose override removing that Docker
  option; both firewall and command processes still report `NoNewPrivs=1`
  from `/proc`, and production `docker-compose.yml`/`compose.dev.yaml` retain
  `no-new-privileges:true`. The Docker-enforced flag was therefore not exercised
  on this host. Snap Docker also cannot read paths under `/tmp/opencode`, so
  opt-in tests ran with `WORKER_TEST_DOCKER_DIR` under `/home/dusht/Code`.
- The opt-in test starts only the dev services from an isolated project copy; it
  does not run a full `pnpm dev` with Vite or touch the long-running production
  stack (`lola`/`lola-*` were left untouched). `scripts/dev.sh` host behavior
  is covered by its shell-level tests with fake `docker`/`npm` commands.
- The shared-network-namespace restart race was reproduced against Docker 29:
  if the worker exits while the firewall container is restarting, Docker fails
  the worker start with `cannot join network namespace ... is restarting` and
  leaves it exited without retrying. The worker-side coordination above fixes
  the single-failure path for both prod and dev without new containers or
  topology changes. Residual caveat: if the firewall stays unavailable beyond
  `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` (default 30s), the worker exits
  nonzero by design and Docker could still race a later restart; if the
  firewall never returns, operator intervention is required anyway. A network
  namespace anchor or firewall in-place recovery would be alternative options
  if arbitrary-duration firewall outages must also auto-recover without a
  timeout, but either changes the current two-container/restart semantics.
- Dev firewall binding assumes the loopback-published port's source address is
  the configured `WORKER_DEV_EGRESS_GATEWAY_IP` (observed on Linux Docker).
  Docker Desktop/other proxy implementations may present a different source
  address; if so, set the dev egress gateway/source variables to match. This was
  not exercised on Docker Desktop.
- Dev firewall rules/lease/fencing use the same image and code as production;
  public egress, IPv6 packet paths, Docker Desktop, and full `pnpm deploy` were
  not re-run for this ticket (production firewall checks were re-run
  without external-network flag).
