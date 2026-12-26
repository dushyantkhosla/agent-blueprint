# 06: Protect production execution with a fail-closed firewall

**What to build:** The production deployment runs the execution worker behind a verified, continuously monitored firewall, reachable only through its dedicated authenticated control path.

**Blocked by:** 05: Run generic skills with persistent workspace exchange.

**Status:** ready-for-agent

- [ ] The root production deployment starts the worker, firewall, isolated control and egress networks, and volumes; only the firewall has network administration capability, and neither agent nor worker has a Docker socket.
- [ ] The worker has no production host port or app-network membership; only the agent can initiate control connections, and the worker cannot initiate connections to the agent or internal services.
- [ ] Public IPv4 egress works while private, reserved, host, LAN, metadata, non-loopback IPv6 and unsolicited egress-network inbound traffic are blocked as specified.
- [ ] A verified, fresh firewall lease gates listening, health and every command; ruleset or lease loss fences and terminates active commands and triggers restart/recovery only after verification.
- [ ] Required dedicated token configuration fails closed, is distinct from the PWA token, and uses the root configuration; the agent starts independently if the worker is unavailable.
- [ ] Automated lease tests and opt-in container checks verify startup, network isolation, rule-loss fencing and recovery.
