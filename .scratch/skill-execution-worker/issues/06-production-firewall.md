# 06: Protect production execution with a fail-closed firewall

**What to build:** The production deployment runs the execution worker behind a verified, continuously monitored firewall, reachable only through its dedicated authenticated control path.

**Blocked by:** 05: Run generic skills with persistent workspace exchange.

**Status:** resolved

- [x] The root production deployment starts the worker, firewall, isolated control and egress networks, and volumes; only the firewall has network administration capability, and neither agent nor worker has a Docker socket.
- [x] The worker has no production host port or app-network membership; only the agent can initiate control connections, and the worker cannot initiate connections to the agent or internal services.
- [x] Public IPv4 egress works while private, reserved, host, LAN, metadata, non-loopback IPv6 and unsolicited egress-network inbound traffic are blocked as specified.
- [x] A verified, fresh firewall lease gates listening, health and every command; ruleset or lease loss fences and terminates active commands and triggers restart/recovery only after verification.
- [x] Required dedicated token configuration fails closed, is distinct from the PWA token, and uses the root configuration; the agent starts independently if the worker is unavailable.
- [x] Automated lease tests and opt-in container checks verify startup, network isolation, rule-loss fencing and recovery.

## Comments

Verified on 2026-12-27; see `docs/reports/issue-06-production-firewall-smoke.md` for commands, results, and
environment limitations (snap Docker `no-new-privileges` test override, static-only full-stack config
with worker/firewall started from root compose, IPv4-only Docker test networks for IPv6 packet-path
verification, and no full `pnpm deploy` against the running production stack).
