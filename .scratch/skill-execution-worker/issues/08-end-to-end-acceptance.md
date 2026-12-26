# 08: Prove and document the complete worker workflow

**What to build:** An operator can configure, run, verify and maintain the generic execution worker with an explicit understanding of its security boundaries and residual risks.

**Blocked by:** 01: Stream commands through `run_command`; 06: Protect production execution with a fail-closed firewall; 07: Provide a separate development worker.

**Status:** ready-for-agent

- [ ] An opt-in Compose smoke check and report exercise unrelated command types and two synthetic multi-step skill workflows, pip/uv/npm installation and cache reuse, scratch persistence, shared artifacts and read-only mounts.
- [ ] The smoke check verifies environment, UID, token and process isolation, redaction, blocked and allowed network paths, firewall startup and failure/recovery, detached-child cleanup, fencing and worker restart; dev separation is checked where feasible.
- [ ] Root configuration examples and operator documentation cover tokens and scoped credentials, settings and defaults, deployment and rotation, UID/GID mapping, safe volume cleanup and resource limits.
- [ ] Agent instructions explain worker versus local tools, shared paths, staging and skill promotion, and the risks of readable bin scripts, untrusted artifacts, scoped credentials, public egress and best-effort redaction.
- [ ] Existing local tool, app and voice behavior remains intact and the relevant existing suites pass; no voice protocol or UI changes are required.
- [ ] A real-skill acceptance check is optional and contingent on separately completed skill adaptations; no real skill is required for the mandatory smoke check.
