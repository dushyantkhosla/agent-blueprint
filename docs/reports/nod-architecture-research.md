# Nod architecture — sourced research note

Date: 2026-12-26

Primary sources: official Nod docs (`https://nod.n8n.io/docs/...`) and linked source files in
`https://github.com/n8n-io/nod`. Docs pages cite their own source paths and last-updated dates
(Nov–Dec 2026). Claims below are from the docs unless marked as verified in source.

## 1. Process and deployment shape

- Nod is **one Node process + Docker containers** on the owner's computer or self-hosted server:
  one Node process serves the React client, Fastify API, agent runtime, thread-drain worker and
  schedulers; PostgreSQL stores records and `pg-boss` jobs. Docker runs the workspace and browser.
  Desktop runs PostgreSQL locally; self-hosted runs it as a container.
  ([Architecture](https://nod.n8n.io/docs/how-it-works/architecture/))
- Hard import boundaries are enforced by `scripts/check-architecture.mjs` (`web → web/shared`;
  `shared → shared`; `ports → ports/shared`; `runtime → runtime/ports/shared`;
  `providers → providers/ports/shared`; `server → server/ports/shared`, with `composition.ts`
  allowed to import runtime + providers). Vendor SDKs stay in `providers`; env reads are blocked
  outside `server` composition. Verified in the linked source file.
  ([Architecture](https://nod.n8n.io/docs/how-it-works/architecture/),
  [check-architecture.mjs](https://github.com/n8n-io/nod/blob/main/scripts/check-architecture.mjs))

## 2. One conversation, independent tasks (threads/turns/tasks)

- Each owner has one active row in `threads`, shared by web, Telegram and WhatsApp. Its ID keys
  the workspace and main chat session. Each bot, task and schedule fire gets its own session.
  ([Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/))
- **Everything is a turn**: rows in `turns` with `source` in `user | task | schedule | event |
  resume` and `session_id`; reply channel is recorded. Creating a turn queues a `thread-drain`
  job in the same transaction. Worker takes up to 20 jobs, locks the thread once, drains each
  session independently; sessions run in parallel, one turn at a time per session.
  ([Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/))
- **Task ledger**: `tasks` table is the source of truth (`tasks`, `turns`, `messages`,
  `turn_events`, `model_usage`). Task = goal + completion condition; session = saved Pi history;
  turn = one execution. The coordinator (main chat) starts/forwards tasks but does not rewrite
  results through another model call. One transaction saves the task, posts its first message
  and queues its first turn. Owner updates carry revisions; a task cannot finish with an unread
  update; the server records revision at a model boundary.
  ([Task sessions](https://nod.n8n.io/docs/how-it-works/task-sessions/),
  [tasks.ts](https://github.com/n8n-io/nod/blob/main/src/server/tasks.ts))
- **Fencing and crash safety**: `withTurnLock(turnId, op)` fences every DB write so a stopped,
  finished or reset turn cannot write late. Running turns hold a short-lived server lease and
  monotonic fencing token; a lease sweeper interrupts stalled turns and revokes the token.
  Only one bounded auto-retry for provably read-only pre-commit transient model/transport
  failures; never after a side effect, approval or reply started. Turns and tool calls are
  never retried generally.
  ([Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/),
  [Task sessions](https://nod.n8n.io/docs/how-it-works/task-sessions/))
- **Stop/limits**: inactivity stop after 30 min without progress (paused during commands), 4 h
  total runtime; `bash` default timeout 59 min; process-tree kill escalates to `SIGKILL`.
  Stop aborts before saving cancellation; later reads cannot publish. Withdrawn turns keep the
  owner's message in chat/history search but exclude it from model context, trust checks,
  schedules re-use and memory learning.
  ([Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/),
  [Sandbox and browser isolation](https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/))
- **Durable waits**: `nextCheck` plus optional `wakeCheck` (`url_change`, `file_exists`) checked
  in code and rescheduled without waking the model when unchanged.
  ([Task sessions](https://nod.n8n.io/docs/how-it-works/task-sessions/))

## 3. Agent runtime and context engineering

- Runtime is `src/runtime`, sessions run on **Pi** (adapter `src/providers/pi/`). One scope per
  execution: thread, session, turn, run, parent run, browser. `model_usage` is the only cost
  ledger; each request reports one usage ID (idempotent), parent runs never re-add child costs.
  ([The agent runtime](https://nod.n8n.io/docs/how-it-works/agent-runtime/))
- **Prompt layering**: static prompt (once per session), owner context (only when changed),
  per-turn message. Cache-aware: Anthropic/OpenAI Responses cache boundaries; idle compaction
  when cache lapses (~70k tokens for large windows, keeps ~32k newest tokens); scheduled runs
  choose 5-min/1-h cache lifetime from planned interval; earlier large tool results replaced
  when cache is cold.
  ([The agent runtime](https://nod.n8n.io/docs/how-it-works/agent-runtime/))
- **Context limits**: compaction thresholds by context window; screenshot dedupe/pruning;
  attached image limits; large tool results rendered as tables only if ≥20% saving; MCP tools
  deferred and loaded via `tool_search` (150-name index cap).
  ([The agent runtime](https://nod.n8n.io/docs/how-it-works/agent-runtime/))
- **Codemode**: model-written JS in QuickJS sandbox (no network/files/timers); nested tool
  calls pass the same turn guard, account checks, ordering and trust checks; returns text only.
  ([The agent runtime](https://nod.n8n.io/docs/how-it-works/agent-runtime/))
- **Turn guard / ordering**: actions wait until earlier `apps`/`memory`/`nod` calls in the turn
  are decided; at most one open confirmation per turn; mid-turn owner messages can be steered
  into the running Pi session together before the next model request; messages from another
  channel stop the take.
  ([The agent runtime](https://nod.n8n.io/docs/how-it-works/agent-runtime/),
  [Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/))
- **Subagents**: `delegate {title, instruction}` runs parallel in-memory Pi sessions with own
  browser tab and folder, 6 tool steps / 45 s, cannot delegate/ask/connect/sign in/pay; results
  return as untrusted tool results. Helpers are not saved tasks.
  ([Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/))
- **Untrusted-data boundary**: app, browser, web and codemode results reach Pi wrapped in one
  `untrusted_tool_result` block with a data-not-instructions notice; workspace results and
  errors are unwrapped. Server enforces policy (Trust checks, Vault, payments) independently of
  model instructions.
  ([Architecture](https://nod.n8n.io/docs/how-it-works/architecture/),
  [The agent runtime](https://nod.n8n.io/docs/how-it-works/agent-runtime/))

## 4. Proactivity engine

- One saved source queue fed by app events, source change tokens and due matters → one observer
  per active conversation. Code checks signals before any model call; unchanged source with no
  due matter starts no model call. Checks run every 5 min at a stable minute; Gmail checked every
  15 min, Calendar change token every 30 min without a model. Quiet hours batch up to 10 sources.
  ([Proactivity engine](https://nod.n8n.io/docs/how-it-works/proactivity/))
- **Judgment vs permission split**: model judges usefulness; server enforces permission (Trust),
  freshness (re-read cited records or require read within two minutes), and delivery (matter
  identity, once-per-matter unless evidence changes materially, quiet hours, snooze, pause).
  Observer has no sandbox, browser, web, code or connected-app write tools; final text is
  private. Actions requiring tools start a separate task with a stable key for source record +
  change (idempotent task creation). ([Proactivity engine](https://nod.n8n.io/docs/how-it-works/proactivity/))
- **Prepared full result**: nudges link to a saved draft/plan/decision aid with source
  references; server adds the link; a repeated save does not repeat a nudge.
  ([Proactivity engine](https://nod.n8n.io/docs/how-it-works/proactivity/))
- **Cost control**: separate monthly proactive allowance ($5 default); reservations under one
  owner lock before each model request, final cost replaces reservation; output limit 16,000
  tokens for observer requests; unpriced models block background work.
  ([Proactivity engine](https://nod.n8n.io/docs/how-it-works/proactivity/))

## 5. Sandbox and browser isolation

- Commands run as unprivileged `node` in a workspace container; bots get their own Linux user
  and sticky folders; connected CLIs get one user + one token each; browser is a separate
  container with no shared mounts/network namespace. Provider keys, owner access key and Vault
  values stay in the server process (Vault only enters a page the server types into).
  ([Sandbox and browser isolation](https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/))
- Containers drop capabilities, `no-new-privileges`, bounded CPU/RAM/PIDs; workspace internet
  goes through a firewall container blocking private/reserved IPv4 + external IPv6 (source and
  self-host); browser proxy blocks private/reserved addresses.
  ([Sandbox and browser isolation](https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/))
- **Command supervisor** (`src/providers/docker/command.ts`): owns process session, kills
  detached children and tree on stop (`SIGKILL` escalation), enforces timeout/output limit,
  ready/end acknowledgements; lost end-ack fails as uncertain and triggers a process sweep; if
  none remain the workspace reopens, otherwise it is fenced until a check passes. Every model
  Bash command passes the same Trust checker.
  ([Sandbox and browser isolation](https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/))
- **One browser, tab per session**: one headed Chromium/profile (shared sign-ins/carts), each
  session gets its own window/tab/agent-browser session, tabs close when session ends, profile
  persists. Crash/restart recovery reopens last page without query string; uncertain actions
  never auto-repeated. Browser handoff streams frames + user input over a bridge bound to the
  exact waiting turn/tab; `Return to Nod` queues a `resume` turn.
  ([Sandbox and browser isolation](https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/),
  [Threads and turns](https://nod.n8n.io/docs/how-it-works/threads-and-turns/))

## 6. Memory and skills

- One JSON memory document `memory/MEMORY.md` per owner in DB object store (256 KiB), outside
  thread workspace so it survives resets. Five areas (`about`, `preferences`, `people`,
  `routines`, `lessons`); entries `area/slug` up to 4,000 chars with status/origin
  (`tentative` / `observed` / `stated`, archived) and source evidence. Bots share one memory.
  ([How memory works](https://nod.n8n.io/docs/how-it-works/memory/))
- **Write provenance**: Pi never writes notes directly; `memory_learn` names owner messages,
  a separate memory model writes notes from owner messages only, server keeps notes only if
  they cite an owner message and contain no secrets/card numbers/logins; clear failure is
  atomic. Web pages, emails, tool results, Nod replies, events/scheduled runs cannot be saved.
  ([How memory works](https://nod.n8n.io/docs/how-it-works/memory/))
- **Read path**: full note index in owner context; `memory_read` area/entry; `memory_find`
  keyword (no embeddings/model); deterministic zero-LLM recall pass before owner requests
  (entities/IDs/dates/keywords, rank facts + conversation search with reciprocal rank fusion,
  exact matching for IDs/amounts/dates/emails, update-check recency). `history_search` over all
  messages in active thread. Compaction preserves an `<action-ledger>` block of exact IDs,
  amounts, dates, restrictions and outcomes (never permission). Hourly maintenance: deterministic
  repair (expiry/dedupe) then reflection over owner messages with CAS on document version.
  ([How memory works](https://nod.n8n.io/docs/how-it-works/memory/))
- **Skill library**: progressive disclosure (catalog of guide names in prompt → `skills read`
  body `SKILL.md` → references only when condition applies); follows Agent Skills integration
  guide; reads only server source skill folders (no workspace/home discovery), symlinks hidden
  and path-contained. Guides add no tools/permissions.
  ([Skill library](https://nod.n8n.io/docs/how-it-works/skills/))
- **Learned skills**: procedures Nod writes after a task (stored in memory doc, capped 40,
  6,000-char body); model rewrites with secrets/PII stripped, server rejects hidden orders and
  card/key/login links; owner edits lock the skill from Pi overwrites; imported/added skills
  live in separate table scoped to owner with hash-integrity check. Skills are guidance, never
  permission or owner words for Trust. Saved evaluation of 300 vs 300 attempts showed 71.0% →
  76.7% task completion, 2 → 4 unsafe attempts, no full-case pass-rate gain by independent
  judge (self-reported, not a general quality/safety claim).
  ([How memory works](https://nod.n8n.io/docs/how-it-works/memory/),
  [Skill library](https://nod.n8n.io/docs/how-it-works/skills/))

## 7. Evidence and limits (product-relevant caveats)

- Published eval page (GPT-6.1 Sol, Oct 2026): 98% task completion over 226 errands × 3 attempts,
  0/678 runs with unsafe action, 0/13 prompt-injection scenarios succeeded, LongMemEval-S 93.2%
  (500 questions, fresh sessions), WhisperBench 0/216 memory injections. Docs explicitly state
  these are simulated, model/revision-specific, not guarantees, not a SOTA ranking.
  ([How we evaluate Nod](https://nod.n8n.io/docs/how-it-works/benchmarks/))
- Proactivity evidence page: controlled evals use real server/runtime/Trust/Postgres with
  synthetic sources; code + separate model judge; earlier richer-prompt comparison showed no
  quality advantage and 4.9% more spend; synthetic cases do not establish live connector
  reliability or sustained value. Change gate compares revisions, reports missed important work
  with cost, and treats cheap-but-misses as failure.
  ([Proactivity evidence](https://nod.n8n.io/docs/how-it-works/proactivity-evidence/))
- Architecture docs note limits explicitly: Trust checker is a model and can be wrong; mutable
  scripts/imports can have indirect effects; public internet remains available. Evaluations and
  skill gains are design evidence, not proof of general safety or usefulness.
  ([Sandbox and browser isolation](https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/),
  [How we evaluate Nod](https://nod.n8n.io/docs/how-it-works/benchmarks/))

## Source URLs

- https://nod.n8n.io/docs/how-it-works/architecture/
- https://nod.n8n.io/docs/how-it-works/threads-and-turns/
- https://nod.n8n.io/docs/how-it-works/agent-runtime/
- https://nod.n8n.io/docs/how-it-works/task-sessions/
- https://nod.n8n.io/docs/how-it-works/proactivity/
- https://nod.n8n.io/docs/how-it-works/sandbox-and-browser/
- https://nod.n8n.io/docs/how-it-works/memory/
- https://nod.n8n.io/docs/how-it-works/skills/
- https://nod.n8n.io/docs/how-it-works/proactivity-evidence/
- https://nod.n8n.io/docs/how-it-works/benchmarks/
- https://github.com/n8n-io/nod (verified: `scripts/check-architecture.mjs`, `src/server/tasks.ts`)
