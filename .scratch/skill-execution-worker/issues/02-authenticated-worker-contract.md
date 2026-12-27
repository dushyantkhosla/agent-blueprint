# 02: Execute authenticated commands through the worker contract

**What to build:** A locally testable execution worker accepts valid authenticated commands and returns independent, bounded streams of combined output and final status.

**Blocked by:** None (can start immediately).

**Status:** resolved

- [x] Missing or empty worker token prevents listening; incorrect or absent bearer authentication fails before execution without exposing secrets.
- [x] Requests enforce the spec's JSON, field, size, timeout and cwd restrictions, including symlink escapes, and reject invalid requests before spawning.
- [x] Accepted commands emit the specified NDJSON started, combined output, heartbeat and exactly one terminal event with the specified chunk and line limits; nonzero exit is reported as an exit event.
- [x] Configurable concurrency and queue timeout produce isolated streams and a definitely-not-started busy response; timeout and hard output cap produce their distinct errors.
- [x] HTTP-boundary tests cover validation, streaming, errors, concurrency and health using real subprocesses where appropriate; no incomplete worker is exposed for real skill execution.
