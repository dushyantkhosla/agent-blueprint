# 01: Stream commands through `run_command`

**What to build:** The agent can use one explicit worker tool to run commands, see live output, and understand whether a failed call could have had side effects, without changing its local tools or Speech ownership.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] `run_command` accepts command, optional cwd and timeout, describes the worker/local tool split and shared-path risks, and is registered with unsafe replay semantics.
- [ ] Against a fake worker, combined output streams through the existing running-tool display, heartbeats remain invisible, and success/nonzero results include exit status and bounded output with truncation diagnostics.
- [ ] Timeout and output-limit results preserve available output; invalid, busy, auth, fenced, shutdown, unavailable and pre-start spawn failures are distinguished from uncertain delivery, malformed streams and interrupted calls as specified.
- [ ] Timeout is validated and clamped; NDJSON, request and event limits are enforced; abort closes the request; no automatic retry or local fallback occurs.
- [ ] Tests cover these cases, cancellation, registration, and replay safety; Voice keeps its existing display and interrupt/steer Speech ownership semantics.
