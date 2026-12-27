# Issue 06 — Production worker firewall smoke and verification

Date: 2026-12-27
Branch: `worker/ticket-06` (base `integration/skill-execution-worker` tip `85c615a`)

## What was run

- Worker default suite (real local subprocesses through the HTTP streaming seam plus unit tests):
  `cd worker && uv run --extra dev pytest`
- Opt-in container checks with real Docker (isolated project names, container prefixes, unique
  control subnet, and temporary project-scoped networks/volumes; the long-running production stack
  was not touched):
  - `WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_NETWORK=1 uv run --extra dev pytest`
    `tests/test_firewall_docker.py`
  - `WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_NETWORK=1 uv run --extra dev pytest`
    `tests/test_isolation_docker.py tests/test_workspace_docker.py`
- Root token preflight script checks (`tests/test_firewall_env_script.py`): valid distinct token
  succeeds; missing/empty/whitespace-only/shared-with-PWA token fails closed; values are never
  echoed.

## Results

- Default worker suite passed: 198 passed, 9 skipped (opt-in Docker tests). Includes lease
  freshness/staleness/sequence-rollback fences, startup wait without listening, active/detached
  command-tree cleanup on lease loss, nonzero exit, firewall config/rule/verifier tamper tests, and
  root `.env` token preflight.
- `tests/test_firewall_docker.py` — 3 passed (re-run after the lease counter-rollback change). From
  the root compose file (isolated project copy):
  - `worker-firewall` and `worker` built and started; firewall became healthy only after ruleset
    verification and lease publication; worker waited for the fresh lease before listening.
  - Rendered compose isolation verified: `worker-firewall` has `NET_ADMIN` only, all caps dropped,
    read-only rootfs, no ports, no Docker socket, attached only to `worker-control` (internal) and
    `worker-egress`; `worker` has no ports/own network, `network_mode: service:worker-firewall`,
    `SETUID`/`SETGID` bootstrap caps only, read-only rootfs, bounded tmpfs, resource limits, and
    only skills/bin (read-only) + artifacts (read-write) + lease (read-only) + worker scratch/home
    mounts; `agent` has `WORKER_URL`/`WORKER_AUTH_TOKEN` and the control-network static IP but no
    worker dependency; `web` and `voice-gateway` remain on `agent-net` only; no service has a Docker
    socket; missing `WORKER_AUTH_TOKEN` fails compose interpolation before startup.
  - Runtime checks: firewall/worker processes report `NoNewPrivs=1`; worker commands run as UID
    1000 with zero effective caps, read-only root, public DNS resolvers only, no agent/PWA/worker
    token in command env, worker-scoped credential present, artifacts writable and readable from
    the host, skills/bin read-only, no agent `/data`/soul/extensions mounts.
  - Network checks: agent helper at the configured control IP reaches `/healthz`; a different
    container on `worker-control` cannot open TCP 8787; worker commands cannot connect to an agent
    listener on the control network; a peer on `worker-egress` cannot open unsolicited inbound to
    the worker/control port; private/egress-peer, metadata `169.254.169.254`, and host gateway/LAN
    targets with a live host listener are blocked; `ip6tables -S` has default DROP policies with
    only loopback accepts and an IPv6 connect attempt fails; firewall healthcheck verifies ruleset
    and fresh lease.
  - Public egress (with `WORKER_TEST_DOCKER_NETWORK=1`): worker DNS resolution, TCP to public
    `1.1.1.1:443`, and HTTP to `example.com` succeeded.
  - Rule-loss fencing/recovery: flushing `iptables` inside the firewall made the firewall withdraw
    the lease and exit; the active command's detached tick writer stopped (verified no further file
    growth), worker/firewall restarted, rules were re-verified/restored with `NoNewPrivs=1` and a
    fresh lease, worker health returned 200, and a new command ran successfully. The interrupted
    HTTP stream can close without a terminal event because the firewall/worker network namespace
    restarts; that is the specified uncertain outcome (agent reports `worker_interrupted`), not a
    retry. In the local process-level lease-loss tests the stream receives the terminal
    `cleanup_failed` event.
- `tests/test_isolation_docker.py tests/test_workspace_docker.py` — 6 passed, including the
  existing real UID/capability/token isolation and pip/uv/npm install/cache-reuse smoke checks.
- Existing suites untouched by this ticket were also run: app Node tests 149 passed;
  `svelte-check` 0 errors/0 warnings; voice-gateway pytest 227 passed.

## Limitations / caveats observed

- This Docker installation is snap-confined and rejects `--security-opt no-new-privileges` at exec.
  `test_firewall_docker.py` detects that and applies a test-only compose override that removes that
  Docker option for the test run only; the production `docker-compose.yml` retains
  `no-new-privileges:true`, and both containers' processes still enable `NoNewPrivs=1` themselves
  (asserted in the test). The Docker-enforced security option was therefore not exercised on this
  host.
- The opt-in compose test starts `worker-firewall` and `worker` from the root compose file and
  verifies `agent`/`web`/`voice-gateway` rendered configuration statically. It did not start the
  full production stack or run `pnpm deploy` (which would touch the running production stack), and
  did not exercise a live agent `run_command` call against this container pair.
- The Docker test networks are IPv4-only, so the non-loopback IPv6 path was verified by actual
  kernel `ip6tables` DROP rules and a failed connect attempt, not by an IPv6 packet to a live peer.
- The host gateway/LAN blocking check uses a host listener on a random port; the firewall reject
  rule is what blocks the worker connection.
- Rule/lease loss by design fences and restarts the worker; an already-started command stream can
  end without a terminal event (uncertain) as noted above. A command shares the runner UID and can
  DoS the runner; that triggers fencing/restart, not a token leak. Output redaction remains
  best-effort exact substring matching only; worker-scoped credentials and shared artifacts are
  exposed to worker code by design, bounded by spend-capped/rotatable credentials and keeping
  secrets out of bin scripts.
