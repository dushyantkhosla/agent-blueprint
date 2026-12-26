# 03: Isolate worker control from command processes

**What to build:** Worker commands run without access to the control server's token, process or private IPC, while explicitly configured worker-scoped credentials are usable and protected from accidental output disclosure.

**Blocked by:** 02: Execute authenticated commands through the worker contract.

**Status:** ready-for-agent

- [ ] Bootstrap separates control and runner into the specified unprivileged identities, passes their respective secrets only to the intended process, uses inherited anonymous IPC, and removes capabilities in steady state.
- [ ] Commands cannot read the control server's environment, memory or file descriptors, signal it, access runner IPC or authenticate to its API without the token; tests actively attempt each path.
- [ ] Commands receive the specified clean environment and validated worker-scoped credentials, never the control token or agent secrets; invalid credential configuration and reserved names fail closed.
- [ ] Worker credential values and the control token are redacted from streamed output across chunk boundaries as specified; logs never include secrets, headers, bodies, command text or output.
- [ ] Tests verify identity, token and process isolation, credential validation, redaction and safe logging; limitations of best-effort redaction are recorded.
