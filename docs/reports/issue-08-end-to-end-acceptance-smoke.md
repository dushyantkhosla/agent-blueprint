# Issue 08 — End-to-end worker acceptance smoke and verification

Date: 2026-12-27
Branch: `worker/ticket-08` (base `integration/skill-execution-worker` tip `ded6bff`)

## What was built

- `worker/tests/test_e2e_acceptance_docker.py`: a new opt-in Compose smoke
  check that copies the root compose inputs into an isolated project (unique
  compose project/container prefix/control subnet/images plus temporary
  volumes) and starts only `worker-firewall` and `worker` from the production
  root `docker-compose.yml`. It drives every command through the configured
  agent control IP path and never starts or touches the long-running production
  stack. It covers:
  - unrelated command types: Bash pipeline, Python, Node, `ffmpeg`, `jq`,
    `git`, the workspace `bin` script, and the generic toolchain check;
  - two synthetic multi-step skill workflows: (1) media generation with
    `ffmpeg` lavfi, conversion across commands with persistent scratch, Python
    `wave` analysis and a JSON artifact deliverable; (2) staged input in
    shared artifacts → worker-generated candidate skill in artifacts → local
    agent-style promotion into read-only `/workspace/skills` → execution from
    the read-only skill and ranked report artifact;
  - pip/uv/npm installs and offline cache reuse across worker restart (gated by
    `WORKER_TEST_DOCKER_NETWORK=1`);
  - scratch/home/artifact persistence across worker restart and read-only
    skills/bin mounts;
  - environment, UID/capability/NoNewPrivs/read-only-root checks, token/process
    isolation (`/proc` env/mem/fd denied, control process signaling denied,
    runner process probes, unauthenticated and wrong/PWA-token API calls
    rejected before start), split-chunk credential and token redaction, and
    clean worker/firewall logs;
  - blocked private/host-gateway/metadata/egress-peer/worker→agent paths,
    restricted control-port access to the configured agent IP, egress-packets
    inbound blocking, IPv6 DROP kernel rules plus failed IPv6 connect, firewall
    healthcheck/lease, public IPv4 DNS/TCP/HTTP egress with the network flag,
    detached-child cleanup on normal exit/timeout/client disconnect, firewall
    rule-loss fencing with automatic firewall/worker restart recovery and fresh
    rules/lease, and static rendered production-vs-dev compose separation.
- `workspace/soul.md`: added the model-facing execution-worker instructions
  (when to use `run_command` versus local `bash`/Monty `python`, shared paths
  and read-only boundaries, staging and skill promotion through artifacts,
  trust boundary for readable bin scripts/untrusted artifacts, worker-scoped
  credentials, public egress, best-effort redaction, and unsafe/no-retry
  semantics).
- `app/tests/run-command.test.ts`: added a registration/instruction assertion
  that the shipped `soul.md` explains worker routing, shared paths, skill
  promotion, and trust boundaries.
- `README.md`, `worker/README.md`: documented the new opt-in acceptance check
  and made the prolonged-firewall-outage recovery caveat explicit (if the
  firewall remains down beyond `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS`, the
  worker exits nonzero by design and Docker can race a later restart into a
  still-restarting network namespace; restart the firewall, wait until healthy,
  then restart the worker; the worker never runs unguarded).

Root configuration examples, operator docs, rotation, UID/GID mapping, safe
volume cleanup, resource limits, and the token/credential settings were
already present from tickets 05–07 in `.env.example`, `README.md`, and
`worker/README.md`; this ticket verified them and added the caveat above.

## What was run

- Default worker suite:
  `cd worker && uv run --extra dev pytest -o addopts="" -q`
- Opt-in end-to-end Compose acceptance check (isolated project copy under
  `WORKER_TEST_DOCKER_DIR=/home/dusht/Code/worker-ticket08-e2e-test`; production
  services were not touched):
  `WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_NETWORK=1 WORKER_TEST_DOCKER_DIR=... uv run --extra dev pytest tests/test_e2e_acceptance_docker.py -o addopts="" -q`
- Existing opt-in container checks (isolated project copies/images; snap Docker
  required `TMPDIR` on a daemon-visible host path for the workspace lease
  bind mounts):
  - `TMPDIR=/home/dusht/Code/worker-ticket08-e2e-test WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_NETWORK=1 WORKER_TEST_DOCKER_DIR=... uv run --extra dev pytest tests/test_isolation_docker.py tests/test_workspace_docker.py -o addopts="" -q`
  - `... uv run --extra dev pytest tests/test_firewall_docker.py -o addopts="" -q`
  - `... uv run --extra dev pytest tests/test_worker_dev_docker.py -o addopts="" -q`
- App unit tests (worktree `app/node_modules` was absent; a temporary symlink
  to the main checkout's installed dependencies was used and removed):
  `node --experimental-strip-types --test app/tests/*.test.ts`
- App type/Svelte check: `cd app && npm run check`
- Voice gateway suite: `cd voice-gateway && uv run --extra dev pytest -o addopts="" -q`

## Results

- Default worker suite: **212 passed, 18 skipped** (skips are the opt-in Docker
  suites, including the new 7-test end-to-end acceptance file).
- New end-to-end acceptance check: **7 passed in 63.09s** with
  `WORKER_TEST_DOCKER=1 WORKER_TEST_DOCKER_NETWORK=1`. (An initial run had 6
  passed/1 failed only because the new test's static dev-port assertion
  expected a string while Compose renders a port object; the assertion was
  fixed and the full file re-ran green.)
- Existing opt-in Docker checks:
  - `tests/test_isolation_docker.py tests/test_workspace_docker.py`: **6
    passed** (the first run without `TMPDIR` failed on the workspace tests
    because snap-confined Docker could not see the host `/tmp` lease file;
    re-run with a daemon-visible `TMPDIR` passed all 6).
  - `tests/test_firewall_docker.py`: **3 passed** (including public egress and
    rule-loss recovery).
  - `tests/test_worker_dev_docker.py`: **2 passed** (including dev runtime
    separation, loopback auth, artifact visibility and rule-loss recovery).
- App tests: **150 passed**; `svelte-check`: **0 errors, 0 warnings**.
- Voice gateway: **227 passed** (no voice protocol/UI changes were made).
- No production services were restarted, stopped, or recreated; isolated test
  images/containers/volumes/networks were removed afterwards.

## Acceptance item status

- **Opt-in Compose smoke check and report with unrelated commands, two
  synthetic multi-step workflows, pip/uv/npm installs/cache reuse, scratch
  persistence, shared artifacts and read-only mounts: VERIFIED.** All of these
  ran green in the new `test_e2e_acceptance_docker.py` with the network flag.
- **Environment, UID, token and process isolation, redaction, blocked/allowed
  network paths, firewall startup/failure recovery, detached-child cleanup,
  fencing and worker restart; dev separation where feasible: VERIFIED with
  caveats below.** The new check verifies all of these against the isolated
  production compose worker/firewall pair (public egress verified with
  `WORKER_TEST_DOCKER_NETWORK=1`); full runtime dev separation additionally
  passed in `test_worker_dev_docker.py`. E2E dev separation itself is rendered
  compose config only.
- **Root configuration examples and operator documentation (tokens/scoped
  credentials, settings/defaults, deployment/rotation, UID/GID mapping, safe
  volume cleanup, resource limits): VERIFIED.** Present in `.env.example`,
  `README.md`, and `worker/README.md`; prolonged firewall outage caveat added
  in both READMEs.
- **Agent instructions (worker vs local tools, shared paths, staging/skill
  promotion, bin/artifact/scoped-credential/public-egress/redaction risks):
  VERIFIED.** Added to `workspace/soul.md` and asserted by the app
  registration test; tool description was already covered by ticket 01.
- **Existing local tool, app and voice behavior intact; relevant existing
  suites pass; no voice protocol/UI changes: VERIFIED.** Worker default suite,
  app tests, svelte-check and voice-gateway suite all passed.
- **Real-skill acceptance check optional and contingent on separately
  completed skill adaptations: NOT RUN / INFEASIBLE FOR MANDATORY BAR.** No
  real skill is required and no platform-specific skill adaptations were done
  in this ticket.

## Unverified / infeasible items and caveats

- **Full production stack / live agent `run_command` call:** not run (would
  require deploying or starting the agent/web/voice stack and touching the
  long-running production environment). The e2e check drives the real
  containerized worker through the configured agent control IP, while the
  agent-side `run_command` HTTP contract is covered by
  `app/tests/run-command.test.ts` against a fake worker; a live agent-container
  tool call to the worker was not exercised here.
- **Docker-enforced `no-new-privileges`:** this host's snap-confined Docker
  rejects Docker's `--security-opt no-new-privileges` at exec. The e2e check
  detects that and applies a test-only compose override removing the Docker
  option; production `docker-compose.yml`/`compose.dev.yaml` retain it, and
  command/control/firewall processes still report `NoNewPrivs=1` via `/proc`.
  The Docker-enforced flag itself was not exercised on this host.
- **Prolonged firewall outage:** the opt-in tests verify startup gating and
  rule-loss fencing plus automatic recovery when the firewall returns within
  `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS` (15s in tests, 30s default). A
  firewall kept down beyond that timeout was not run/exercised; by design the
  worker exits nonzero and Docker may race a later restart into a
  still-restarting network namespace, requiring the operator to restart the
  firewall, wait for health, and then restart the worker. The worker never
  reopens commands unguarded.
- **IPv6 packet path:** Docker test networks are IPv4-only; non-loopback IPv6
  blocking was verified by actual `ip6tables` default-DROP/loopback-only rules
  and a failed IPv6 connect attempt, not a live IPv6 peer.
- **Docker Desktop / dev loopback source:** dev loopback-source behavior was
  verified on Linux Docker; Docker Desktop or other proxy implementations may
  present a different source address and were not exercised.
- **Full `pnpm deploy` / `pnpm dev` with Vite:** not run to avoid touching
  production; deploy token preflight, compose rendering, dev script behavior
  and isolated dev container runtime were verified separately.
- **Snap Docker paths:** opt-in container tests require
  `WORKER_TEST_DOCKER_DIR` (and `TMPDIR` for the workspace tests' lease bind
  mounts) on a host path visible to the daemon, not under `/tmp/opencode`.
