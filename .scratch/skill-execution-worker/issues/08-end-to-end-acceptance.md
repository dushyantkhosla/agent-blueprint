# 08: Prove and document the complete worker workflow

**What to build:** An operator can configure, run, verify and maintain the generic execution worker with an explicit understanding of its security boundaries and residual risks.

**Blocked by:** 01: Stream commands through `run_command`; 06: Protect production execution with a fail-closed firewall; 07: Provide a separate development worker.

**Status:** resolved

- [x] An opt-in Compose smoke check and report exercise unrelated command types and two synthetic multi-step skill workflows, pip/uv/npm installation and cache reuse, scratch persistence, shared artifacts and read-only mounts.
- [x] The smoke check verifies environment, UID, token and process isolation, redaction, blocked and allowed network paths, firewall startup and failure/recovery, detached-child cleanup, fencing and worker restart; dev separation is checked where feasible.
- [x] Root configuration examples and operator documentation cover tokens and scoped credentials, settings and defaults, deployment and rotation, UID/GID mapping, safe volume cleanup and resource limits.
- [x] Agent instructions explain worker versus local tools, shared paths, staging and skill promotion, and the risks of readable bin scripts, untrusted artifacts, scoped credentials, public egress and best-effort redaction.
- [x] Existing local tool, app and voice behavior remains intact and the relevant existing suites pass; no voice protocol or UI changes are required.
- [x] A real-skill acceptance check is optional and contingent on separately completed skill adaptations; no real skill is required for the mandatory smoke check.

## Comments

Verified on 2026-12-27; see `docs/reports/issue-08-end-to-end-acceptance-smoke.md` for commands, results,
acceptance-item status, unverified/infeasible items (full production stack/live agent-container tool call,
Docker-enforced `no-new-privileges` under snap Docker, live IPv6 peer, Docker Desktop, full `pnpm deploy`/`pnpm dev`,
optional real-skill check not run) and the prolonged firewall outage recovery caveat (if firewall downtime exceeds
`WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS`, the worker exits nonzero by design and Docker may race a later restart;
restart firewall, wait for health, then restart worker).
