# 04: Clean up command trees and fence uncertain workers

**What to build:** Commands cannot silently leave background work behind, and uncertain cleanup makes the entire worker unavailable until safe recovery or restart.

**Blocked by:** 02: Execute authenticated commands through the worker contract.

**Status:** ready-for-agent

- [ ] Per-command supervision and subreaper containment terminate and verify descendants, including detached and double-forked processes, on normal exit, timeout, output cap, observed disconnect, abort and shutdown.
- [ ] Terminal completion follows verified cleanup; unobserved network partitions are bounded by transport failure detection and command timeout rather than promised immediate cancellation.
- [ ] Supervisor failure, lost runner IPC, stray processes or failed verification fence all concurrent commands; the worker rejects new work and either verifies cleanup before reopening or exits for container restart.
- [ ] Runner death and shutdown do not leave the worker accepting work; uncertain calls are not automatically replayed.
- [ ] Boundary tests demonstrate detached-child cleanup, concurrent fencing, supervisor failure, failed verification and shutdown behavior.
