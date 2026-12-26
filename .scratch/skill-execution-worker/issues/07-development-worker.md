# 07: Provide a separate development worker

**What to build:** The host development agent can use an authenticated worker without changing the running production worker or its data.

**Blocked by:** 06: Protect production execution with a fail-closed firewall.

**Status:** ready-for-agent

- [ ] `pnpm dev` starts distinct worker and firewall services, egress network, scratch, home and lease volumes, using the separate dev token and credentials.
- [ ] The dev control port is published on host loopback only, requires the dev token, and retains the specified firewall and fail-closed lease protections.
- [ ] Missing dev token produces a clear failure rather than reusing production credentials; the host agent receives the correct worker URL and token.
- [ ] Dev mounts the intended shared workspace paths but does not start, recreate or stop production worker services or use their networks or persistent volumes; production deployment does not start dev services.
- [ ] Configuration and opt-in checks demonstrate authentication, separation and artifact visibility.
