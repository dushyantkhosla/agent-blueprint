# Skill execution worker — code-review fixes

Date: 2026-12-27
Branch: `worker/review-fixes` (base `integration/skill-execution-worker` at `e62a74b`)

## Review findings — accepted and fixed

1. **`pnpm dev` failed when the production worker token was absent.**
   Compose interpolates the merged root file, including unselected production
   services with `${WORKER_AUTH_TOKEN:?...}`. `scripts/dev.sh` now supplies a
   dev-only placeholder for that compose invocation only when the production
   token is unset/empty. Dev services still use `WORKER_DEV_AUTH_TOKEN`; no
   production service is selected or started, and the placeholder is not passed
   to the host dev agent. Documented in `README.md`. Regression test:
   `test_dev_script_compose_interpolation_succeeds_without_production_worker_token`.

2. **Token preflight compared raw dotenv strings and ignored shell
   precedence.**
   Added shared `scripts/worker-env-lib.sh`, sourced by
   `check-worker-env.sh` and `check-worker-dev-env.sh`. It takes a set shell
   environment variable over `.env` (matching Compose interpolation
   precedence; an explicitly empty environment variable still fails closed),
   and parses the last active assignment with basic dotenv quoting, escapes,
   `export`, and inline-comment handling. Values are never printed.
   Regression tests cover quoted equal tokens, padded quoted values, comments,
   environment overrides in both directions, empty environment overrides, and
   the production/dev script variants.

3. **Server/runner race emitted out-of-schema `fenced`/`shutting_down` NDJSON
   after HTTP 200, causing an uncertain classification.**
   `POST /exec` now prefetches the runner's first event before sending HTTP 200
   headers. A pre-start `fenced` or `shutting_down` rejection from the runner is
   returned as HTTP 503 JSON (`fenced`/`shutting_down`) and releases the
   concurrency slot, so the agent classifies it as definitely not started
   (`worker_fenced`/`worker_shutting_down`, `started: false`, `uncertain:
   false`). Normal `started`/`spawn_failed` first events remain HTTP 200 NDJSON.
   Regression test:
   `test_runner_pre_start_rejection_is_a_not_started_http_error_not_ndjson`.

4. **Output cap counted pre-redaction bytes; redaction expansion could exceed
   the streamed cap and be classified uncertain.**
   The server now enforces `WORKER_MAX_OUTPUT_BYTES` on final streamed output
   data after both credential and control-token redaction. It trims a UTF-8
   prefix to the exact cap, cancels the runner command with reason
   `output_limit`, drops subsequent output, and ensures the terminal event is
   `output_limit` (while preserving a `cleanup_failed` terminal if cleanup
   verification failed). Added a `CommandControl` handle in the runner IPC
   client for server-initiated cancellation. Regression tests cover credential
   expansion while running, control-token expansion, and expansion over a
   natural exit.

5. **A huge integer `timeout` caused `OverflowError` / HTTP 500.**
   `validate_exec_payload` now range-checks integers before float conversion
   (and catches conversion overflow), returning HTTP 400 `invalid_timeout`
   without spawning. Regression test includes `10**400` in the invalid-timeout
   cases.

6. **Security test limitations were not explicit in the operator test docs.**
   Added a “Limits of the opt-in container security tests” section to
   `worker/README.md`: on hosts where Docker rejects `--security-opt
   no-new-privileges`, tests use a test-only override and only verify
   process-level `NoNewPrivs=1` (the Docker-enforced option is not exercised);
   Docker test networks are IPv4-only, so non-loopback IPv6 blocking is
   verified by kernel `ip6tables` rules plus a failed connect, not a live IPv6
   peer. The existing issue-06/08 smoke reports already recorded the same
   caveats.

## Standards review — accepted and dismissed

- **Same dev/compose issue:** fixed as finding 1 above.
- **Alleged worker contract pin requirement:** **dismissed.** `AGENTS.md`'s
  `contracts/voice-contract.json` pin rule explicitly applies to voice wire
  frames, kinds, and the reply marker. No worker frames/kinds changed here,
  and the worker HTTP contract is covered by its own server and agent tests;
  applying the voice pin rule to the worker would be a misapplication.
- **Missing worker test command in `AGENTS.md`:** **accepted.** Added
  `cd worker && uv run --extra dev pytest` to the canonical Tests block in the
  existing one-line style. Opt-in container test commands remain documented in
  `worker/README.md`.
- **Subjective smells:**
  - **Protocol/config:** accepted the small dedupe of UTF-8 prefix logic
    (`take_utf8_prefix` now shared by `split_output_chunks`, supervisor, and
    server) and extracted `_invalid_timeout`. Config validation structure was
    left unchanged (clear, central, no behavioral defect; refactor not
    warranted).
  - **Supervisor:** accepted deduping the two identical stdin cancel-parser
    loops into `_consume_control_lines`; no protocol behavior changed. Broader
    supervisor restructuring was dismissed as unnecessary risk.
  - **Runner:** **dismissed.** The parallel fence/shutdown cleanup paths are
    intentionally separate around fatal/verified/shutdown-done semantics;
    refactoring concurrency-critical cleanup for style would risk behavior.
  - **Scripts:** env lookup duplication was fixed by the shared
    `worker-env-lib.sh` (finding 2). Remaining script structure left alone.
  - **Compose:** **dismissed.** Explicit prod/dev worker service duplication
    preserves the isolation contract and avoids YAML anchors/profiles
    indirection; dev selection remains an explicit service list.
  - **Run-command tool:** **dismissed.** No behavior change was required for
    the race/cap fixes because the worker now returns proper HTTP 503 or
    in-schema NDJSON; restructuring the long streaming state machine would be
    a speculative refactor, and the existing fake-worker tests keep covering
    its contract.

## Tests run

- `cd worker && uv run --extra dev pytest` — **235 passed, 18 skipped**
  (skips are the opt-in Docker suites). Includes all new regression tests.
- `node --experimental-strip-types --test app/tests/*.test.ts` — **150
  passed** (run with a temporary symlink to the main checkout's
  `app/node_modules`, removed before commit).
- `cd app && npm run check` — **0 errors, 0 warnings**.
- `cd voice-gateway && uv run --extra dev pytest` — **227 passed**.

## Outstanding / not rerun

- Opt-in Docker suites (`WORKER_TEST_DOCKER=1 ...`) were not rerun in this
  review-fix pass; they require a Docker-daemon-visible workdir (this host's
  snap-confined Docker could not access `/tmp/opencode`) and are deliberately
  opt-in. Their known limits (Docker-enforced `no-new-privileges` override on
  snap hosts, no live IPv6 peer) remain documented in `worker/README.md` and
  the issue-06/08 reports.
- Actual `docker compose config` for the dev stack could not be run against
  this snap-confined worktree path; finding 1 is covered by the dev-script
  regression test asserting the scoped placeholder reaches the compose process
  while the host agent still receives the dev token.
- Full production stack / live agent-to-worker call was not run (touching the
  production stack is out of scope); worker HTTP-boundary regressions and the
  existing fake-worker agent tests cover the changed contract behavior.
