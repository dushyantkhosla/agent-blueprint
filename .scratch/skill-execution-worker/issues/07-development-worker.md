# 07: Provide a separate development worker

**What to build:** The host development agent can use an authenticated worker without changing the running production worker or its data.

**Blocked by:** 06: Protect production execution with a fail-closed firewall.

**Status:** resolved

- [x] `pnpm dev` starts distinct worker and firewall services, egress network, scratch, home and lease volumes, using the separate dev token and credentials.
- [x] The dev control port is published on host loopback only, requires the dev token, and retains the specified firewall and fail-closed lease protections.
- [x] Missing dev token produces a clear failure rather than reusing production credentials; the host agent receives the correct worker URL and token.
- [x] Dev mounts the intended shared workspace paths but does not start, recreate or stop production worker services or use their networks or persistent volumes; production deployment does not start dev services.
- [x] Configuration and opt-in checks demonstrate authentication, separation and artifact visibility.

## Comments

Verified on 2026-12-27; see `docs/reports/issue-07-development-worker-smoke.md` for commands, results, and
environment limitations (snap Docker `no-new-privileges` test override and `/tmp` path restriction,
isolated dev-only containers, Docker restart race on shared network namespace, and Docker Desktop
loopback-source caveat).

Follow-up verification: replaced the dev test's manual Docker start retry with worker-side lease-restart coordination (the fenced worker waits for a fresh lease from the restarted firewall before exiting nonzero, bounded by `WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS`). Isolated prod and dev rule-loss tests now recover automatically with no test-side restart and assert worker restarts after the firewall restart timestamp; see the updated smoke report.
