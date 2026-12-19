# Architecture

```
src/lifecoach/
  models.py        pure dataclasses (Goal, CheckIn, Domain, Milestone)
  skillpacks/      skill pack format, loader and registry (docs/SKILL_PACKS.md, T36)
  evals/           golden sets and scripted-model harness (docs/EVALS.md, T43)
  safety/          fixed safety boundaries engine behind the safety_check tool (T37)
  domains/         DomainRegistry + builtin/*.json  (add a life area = add a JSON file)
  frameworks/      deterministic coaching logic: smart.py, breakdown.py, progress.py
  storage/         Repository (port) + LocalGoalStore (files) and PostgresRepository (adapters)
                   StoreRegistry.get(StoreKind, owner) -> user-scoped Repository; the service
                   only ever receives a repository. Unconfigured store -> STORE_NOT_CONFIGURED
  ids.py           ULID goal ids (globally unique, so cross-store copies cannot collide)
  service.py       CoachService use-cases; time and ids injected for determinism
  dto.py           pydantic output DTOs (the MCP outputSchema); errors.py: stable error codes
  cli.py           thin argparse front end
db/schema.sql      target Postgres schema (multi-tenant, user_id on every table)
userdata/          ALL user data. git-ignored.
```

## Principles
- **Deterministic work is code.** SMART validation, milestone maths, pace and streaks are Python
  with tests. The AI assistant handles judgment: conversation, motivation, trade-offs, reframing.
- **Domains are data.** Career, fitness, finance, relationships are JSON configs (metrics, review
  prompts). User-defined domains live in `userdata/domains/` and override built-ins.
- **Storage is a port.** Business logic depends on `storage.Repository`. Moving to Postgres means
  adding `PostgresRepository` (+ `LIFECOACH_DATABASE_URL`), not changing the service or CLI.
- **No user data in git.** `userdata/` and `CareerProgress/` are ignored. Never put personal
  goals, notes or check-ins in code, tests, docs or fixtures (use `tmp_path` and synthetic data).

## Path to a product
Decisions are recorded in [docs/adr](adr/README.md).

1. Local CLI + JSON files (now).
2. `PostgresRepository` (done, T08) against `db/schema.sql`; user_id comes from the request `Principal` (T09, `lifecoach.auth`).
3. API layer (e.g. FastAPI) over `CoachService`; web/mobile or installable app (TBD).
4. MCP: a remote cloud coach (OAuth, Postgres) and a local stdio server (file store plus
   formatter), sharing one server factory. The remote `/mcp` endpoint validates bearer JWTs from an
   external IdP (`auth/oauth.py`, keys via `auth/jwks.py`); the verified subject maps to a `users` row
   (`PostgresUserDirectory`) and a `Principal`. Fails closed without OAuth settings. Each tool declares
   its required scope (`auth/scopes.py`, `@requires_scope`), checked on the token's principal per call;
   see [IdP setup](IDP_SETUP.md). Tools: goals (`mcp/goal_tools.py`, T14) and progress
   (`check_in`, `get_progress`, `weekly_review` in `mcp/progress_tools.py`, T16; scopes `progress:read`/`progress:write`).
   Resources (`mcp/resources.py`, T17): `lifecoach://domains`, `lifecoach://goals`,
   `lifecoach://goals/{goal_id}` (`goals:read`), `lifecoach://progress/{goal_id}` (`progress:read`)
   the public `lifecoach://guide/smart`, and the public skill pack resources `lifecoach://packs`,
   `lifecoach://packs/{key}` (`mcp/pack_resources.py`, [Skill packs](SKILL_PACKS.md)).
   Prompts (`mcp/prompts.py`): `set_goal`, `check_in`,
   `weekly_review`, `break_down_goal`; they name tools and embed no user data, so they are public.
   The server `instructions` (`mcp/guidance.py`) describe the coaching flow. Every tool, resource
   and prompt must declare its authorization (`unprotected_surfaces` is empty, checked at startup).
   The formatter is a separate stdio entry point (`mcp/formatter_server.py`, tools in
   `mcp/formatter_tools.py`, use-cases in `format_service.py`, T23).
   See [ADR-0001](adr/0001-two-mcp-servers.md),
   [ADR-0002](adr/0002-login-required-local-data.md),
   [ADR-0003](adr/0003-formatter-never-calls-an-llm.md) and
   [ADR-0004](adr/0004-multi-store-model.md).
5. Support AI coding and coaching harnesses through shared `AGENTS.md` guidance, with
   model-specific entry points and the CLI/service as the tool surface.

## Adding a life domain
1. Create `src/lifecoach/domains/builtin/<key>.json` (or `userdata/domains/<key>.json` for private).
2. Add a coaching skill under `.claude/skills/` if the domain needs special guidance.
3. Add domain-specific deterministic logic under `frameworks/` with tests.

## Formatted-goal contract

`schemas/goal.v1.json` is the one authoritative JSON Schema (draft 2020-12) for a formatted goal:
the `Goal` fields plus two contract-level extras, `milestones` (`[{on, value}]`) and
`review_cadence` (`weekly|biweekly|monthly`). It is generated from the model by `make schemas`
and a drift test fails if the committed file and the model diverge. `validate_formatted_goal`
(`frameworks/smart.py`) checks a payload in pure Python and returns `Issue(code, pointer, message)`
items with stable codes (`MISSING_TARGET`, `NO_DEADLINE`, ...) and RFC 6901 pointers. Rules that
need a clock (deadline in the future, horizon length) stay in `validate_goal`.

Local files may also hold an unfinished `draft`; see [LOCAL_GOAL_FILE.md](LOCAL_GOAL_FILE.md)
for the file spec (`schemas/goal.draft.v1.json`, `validate_draft_goal`, `parse_goal_file`).

## Outputs and errors

Every `CoachService` use-case returns a DTO from `dto.py` and signals failure with a
`CoachError` subclass carrying a stable `ErrorCode`. See [ERRORS.md](ERRORS.md).

## Repository contract (T08)

`tests/storage_contract.py` is the behavioural spec for every `Repository`; the file store and
PostgreSQL both run it unchanged.

- **Optimistic concurrency.** `Goal.updated_at` is the version token. `save_goal` returns the goal
  as stored with a new, strictly greater `updated_at`. Pass back the goal you read to update it;
  `updated_at=None` creates. A stale token, or creating an id that is taken, raises `CONFLICT`;
  updating a goal that does not exist raises `NOT_FOUND`.
- **Provenance.** Each store stamps its own `source` (`cloud` for PostgreSQL, `local` for files).
- **Isolation.** `PostgresRepository` runs every call in one transaction that switches to the
  non-owner `lifecoach_app` role and sets `app.user_id` locally, so RLS applies even on an owner
  connection. A goal id is globally unique, and a clash with another user's id is indistinguishable
  from a clash with your own.
- **Milestones are derived, not stored.** They are a pure function of the goal
  (`frameworks.breakdown.milestones`); a table would be a second source of truth that could drift
  from the goal's dates, and the file store has no equivalent. Add persistence only if milestones
  become user-editable.
- **Ordering.** Goals come back in creation order (PostgreSQL orders by ULID id, which sorts by
  creation time to the millisecond; goals created in the same millisecond may swap). Check-ins come back by date, then arrival.
- Enable the cloud store with `registry.register(StoreKind.CLOUD, cloud_factory(sessions))`
  (`create_app` does, for the goal tools of the remote server). `cloud_factory` is `postgres_factory` behind
  `verify_rls_enforced`, which runs once on first use and fails closed with `RlsNotEnforcedError`
  unless the app role cannot bypass RLS or own tables (directly or through role membership), the connection can switch to it, and every
  table with a `user_id` column (and `users`) has forced RLS and a policy. A table added later
  without policies therefore stops the cloud store instead of leaking. It is a structural check:
  it does not judge what a policy allows, and tenant tables must be `public.*` with a `user_id`
  column to be seen, so keep to that convention.
- **Test matrix** (`tests/test_isolation.py`, needs `LIFECOACH_TEST_DATABASE_URL`): every RLS table
  x select/update/delete/insert x owner, other user, stranger, unset and empty identity with no
  WHERE filter; forged `user_id`s; a least-privilege login that cannot escape the app role;
  Principal -> registry -> repository across two users on one pooled connection; and the guard.
  Add a row for each new user-scoped table (reminders already, T31 builds on it).
- Legacy local goals have no `updated_at`; they can be updated with a `None` token and get their
  first token on that write (so a `None`-token create over such a row cannot be told apart).
- A user must already have a `users` row (provisioned by auth, T09/T10) before writing cloud data.

Data export and erasure (T51) are described in [DATA_PORTABILITY.md](DATA_PORTABILITY.md).

## Lookups, paging and idempotency (T18)

- **Single goal.** `Repository.get_goal(goal_id)` is a primary-key plus owner lookup in PostgreSQL
  and one id match in the file store. `CoachService` uses it for every by-id use-case; only the
  weekly review and reports still call `list_goals()`.
- **Paging.** `list_goals` takes `limit` (1..100, default 50) and an opaque `cursor`, and returns
  `next_cursor` (`None` on the last page). The service builds a frozen `GoalQuery` (status, domain,
  include_archived, `after`, `limit`) and calls `Repository.query_goals`, which filters in the
  store and sorts by id explicitly: PostgreSQL runs
  `WHERE ... AND id COLLATE "C" > :after ORDER BY id COLLATE "C" LIMIT :limit + 1` (index
  `goals_user_id_c_idx`), the file store sorts in Python; both are code-point order. The cursor is
  `v1.` plus url-safe base64 of the last id: a bookmark, not a token, so it carries no user data and
  does not require a ULID (legacy 8-hex ids exist). Clients repeat the same filters on every page.
  Keyset paging is stable under concurrent inserts only for ids that sort after the cursor; a goal
  whose id sorts before it is not revisited.
- **Idempotency keys.** `create_goal` and `check_in` accept an optional `idempotency_key`
  (1-128 of `A-Za-z0-9_.:-`). The scope is user, store and tool. The service fingerprints the
  tool's validated arguments (SHA-256 of canonical JSON: sorted keys, ISO dates, float values,
  `goal_id` included for `check_in`, never the key) and calls the single port operation
  `Repository.run_idempotent(tool, key, fingerprint, operation, ref)`. The same key and
  fingerprint returns the originally stored response and writes nothing, even if the goal changed
  since; the same key with other arguments is `CONFLICT`. A call that fails (validation, not found,
  conflict) does not consume its key. Replays skip the goal-state checks on purpose: the first call
  already passed them.
  - *PostgreSQL:* one transaction inserts the `idempotency_keys` row (`ON CONFLICT DO NOTHING` on
    `(user_id, tool, key)`; a concurrent caller waits, then reads the winner's response), runs the
    operation (the check-in insert, the done-mark and the goal insert all go through the same
    transaction), and stores the response. Exactly one write, atomically.
  - A failure that is not a `CoachError` (a bug, a crash) leaves the key reserved without a
    response; a retry with the same arguments resumes it, but one with different arguments gets
    `CONFLICT`. Stored responses are re-validated against the output model on replay.
  - *File store:* each write is file-locked; `run_idempotent` is additionally serialized per store
    object by an in-process lock, so a same-key retry during an in-flight call waits and replays
    its response. A check-in carrying the key is always looked up before writing. It reserves the key
    in `idempotency.json` (fingerprint and, for `create_goal`, the pre-allocated goal id), writes the
    goal or check-in, then stores the response. A crash in between leaves a reservation that the
    next call resumes: the goal id is reused (an existing goal with it counts as done) and a
    check-in is found by the `idempotency_key` stored on it (also a column on `check_ins`), so
    neither a duplicate nor a lost record results. Two racing *processes* are not protected.
  - Retention: keys are never purged yet; `created_at` makes a later purge job possible.
  - `idempotentHint` stays `false` on both tools because deduplication only applies when the client
    sends a key.
- **Optimistic concurrency for clients.** `GoalOut.updated_at` is the version. `update_goal` and
  `archive_goal` take `expected_updated_at` (timezone required); the service compares it with the
  version it just read (after not found, archived and draft checks, before SMART validation) and
  raises `CONFLICT` without writing. `save_goal` still enforces the version atomically. Archiving
  an already archived goal stays idempotent and ignores the value.

## Reminders (T31)

Domain in `lifecoach/reminders/`, storage port `storage/reminders.py`, Postgres adapter
`storage/postgres_reminders.py` (the `reminders` table from migration 0002; no schema change).
Reminders are content-free (D6): they hold a goal *id*, a channel and a short plain template, never goal text.

- **Cadence** (`cadence.py`) is the JSON document in `reminders.cadence`: `frequency`
  (`daily|weekly|monthly`), `interval` 1..52 (biweekly = weekly, interval 2), `at` (wall time
  `HH:MM`), `timezone` (IANA), `weekdays` (weekly, 0 = Monday), `month_day` (monthly, clamped to the
  month's last day) and `starts_on` (anchor for intervals). Documents are versioned (`v: 1`) and
  parsed strictly. `next_occurrence(cadence, after)` is pure and returns an aware UTC instant
  strictly after `after`.
- **Timezone and DST.** Occurrences are wall-clock times in the cadence's own zone. A time inside a
  spring-forward gap is shifted forward by the gap (02:30 becomes 03:30); an ambiguous fall-back time fires once, at its first
  occurrence. Intervals count local calendar days/weeks/months from `starts_on`, never elapsed
  hours. A user who moves timezone gets a new cadence via `change_cadence`, which reschedules.
  The tool layer (T32) defaults the zone from `users.timezone`.
- **Lifecycle** (`lifecycle.py`, pure, `now` always passed in): `new_reminder`, `mark_sent` (jumps to
  the next occurrence after now; missed occurrences are skipped, never replayed), `snooze`
  (future, at most 30 days; sets `snooze_until` and `next_due_at`), `disable`/`enable`,
  `change_cadence`, `is_due`. An enabled reminder always has `next_due_at`.
- **Repository.** `save_reminder` uses the same `updated_at` optimistic-concurrency token as goals.
  `list_due` returns only the caller's own enabled reminders and uses `reminders_due_idx`.
## Push delivery (T33)

`lifecoach/delivery/` (adapters, worker, wiring), port `storage/dispatch.py`, adapter
`storage/postgres_dispatch.py`, migration 0004. Run it with `lifecoach deliver-reminders [--once]`.
Only the `email` and `webhook` channels are pushed; `pull` and `ics` stay pull-side (T32).

- **Claim, then send.** `claim_due` selects due rows `FOR UPDATE SKIP LOCKED`, applies the pure
  `mark_sent` and commits, and only then does the worker send. Concurrent dispatchers get disjoint
  claims, so an occurrence is delivered at most once; a failed send or a crash after the claim loses
  that occurrence (no retry, by design: anti-spam, and downtime never replays a backlog). A row whose
  stored cadence is unreadable is disabled and logged by id so it cannot block the queue.
- **Dispatcher role.** The cross-tenant scan runs as `lifecoach_dispatcher` (NOLOGIN, NOBYPASSRLS,
  reached by `SET ROLE`; grant it to the worker's login role). It is bound by FORCEd RLS and has its
  own narrow policies: it reads push-channel reminders and `users.id/email/webhook_url` of their
  owners, may update only `enabled, snooze_until, next_due_at, last_sent_at, updated_at` of enabled,
  scheduled push reminders, and has no privilege on any other table or column. PostgreSQL checks the
  SELECT policy against an UPDATE's new row too, which is why that policy admits disabled rows.
  The 0002 owner policies apply to PUBLIC, so a dispatcher session that set `app.user_id` itself could
  touch that user's reminder scheduling columns; this needs arbitrary SQL in the worker and is left as is.
  The worker refuses to start unless `verify_rls_enforced(sessions, "lifecoach_dispatcher")` passes.
- **Destinations.** Email goes to `users.email`, webhooks to `users.webhook_url` (https only, CHECK
  constraint; the app role may update it). A reminder whose owner has no destination for its channel is not claimed (it fires, once, when
  the owner sets one; missed occurrences are never replayed).
  Managing these from tools or the API is T32/T35.
- **Adapters** (`ChannelAdapter.deliver(claim) -> DeliveryOutcome`; they return outcomes instead of
  raising). Email: stdlib SMTP with STARTTLS. Webhook: signed JSON (`X-LifeCoach-Timestamp`,
  `X-LifeCoach-Signature: sha256=HMAC(secret, timestamp + "." + body)`), timeout, no redirects, and an
  SSRF guard: https on port 443 only, no embedded credentials, every resolved address must be globally routable,
  and the connection is pinned to the validated IP (Host and TLS server name kept) against DNS
  rebinding (NAT64, IPv4-compatible and 6to4 forms are judged by their embedded IPv4); the response body is never read. Payloads hold the template text and ids only, never goal text; logs hold reminder ids
  and outcomes only. A channel is delivered only if configured (`LIFECOACH_SMTP_*` + `MAIL_FROM`,
  `WEBHOOK_SIGNING_SECRET`), and the worker claims only channels it can deliver.

### Local reminders (T34)

`storage/local_reminders.py` (`LocalReminderStore`, `local_reminder_factory`) keeps reminders for
local-only goals in `reminders.json` beside `goals.json`, using the goal store's atomic, locked,
backed-up writes and the same lock (so `.bak.1-3` backups apply). Nothing is uploaded: the file holds
ids, cadence, channel and the plain template, never goal text.

- Same port and `updated_at` token contract as Postgres (UUID ids, `CONFLICT`/`NOT_FOUND`,
  `list_reminders` newest first, `list_due` earliest first, limit 1..100, aware `now`).
- **Stricter than Postgres, by design:** only `pull` and `ics` channels (push channels would mean
  uploading the reminder to the cloud worker), and a new reminder's goal must be a formatted local
  goal (drafts raise `GOAL_NOT_FORMATTED`). T32 tools must not assume a channel valid on one store is
  valid on the other.
- The goal link is checked on create and when `goal_id` changes, not on every update, so archiving or
  removing a goal never blocks its reminder. The check reads goals without the lock; it runs inside the
  single lock `save_reminder` takes (the lock is not reentrant).
- Unreadable rows, or hand-edited rows with a push channel, are skipped and logged by id in list
  paths; `get_reminder` raises. A corrupt file fails the call and is left untouched.
- `LocalGoalStore.file_lock/read_file_rows/write_file_rows` only accept the allow-listed
  `reminders.json`, so they cannot rewrite `goals.json`.

### Reminder tools and pull nudges (T32)

`reminder_service.py` (use-cases) and `mcp/reminder_tools.py` (tools, scope `reminders:manage`):
`create_reminder`, `list_reminders`, `update_reminder`, `snooze_reminder`, `delete_reminder`,
`due_reminders`. Both servers offer them: the remote server uses the cloud store, the local stdio server the
local `reminders.json` store (T34), whose timezone default is the machine's (`TZ`, then
`/etc/localtime`, else UTC) and which only accepts `pull` reminders on formatted local goals.
- Reminders made here use the `pull` channel; push channels need destinations (T33).
- The cadence timezone defaults from `users.timezone` (UTC when missing or unknown). At most 25
  reminders per user (best effort under concurrent creates). A reminder whose stored cadence no
  longer parses stays hidden from lists (T31) and does not count toward the cap; delete it by id.
- `due_reminders` *claims* what it returns (claim, then show): each due pull reminder is shown once
  and moves to its next occurrence, so a lost response is not repeated; `list_reminders` shows
  `next_due_at` and `last_sent_at`. A claim lost to a concurrent caller is skipped, never doubled.
- `create_reminder` has no idempotency key; the cap bounds a retried create.
- `update_reminder`: sending `frequency` (even the same one) rebuilds the rule from the sent fields; otherwise sent
  fields merge over it. A rule or zone change reschedules and ends a snooze; a snooze only postpones.

## Observability and log redaction (T53)

`lifecoach/observability.py` configures one JSON-per-line handler on stderr (`LIFECOACH_LOG_LEVEL`).
Code never logs tool arguments or goal content; as a safety net a `RedactingFilter` on the handler
masks JWTs, bearer/basic credentials, URL passwords, e-mail addresses and the values of sensitive
keys (token, password, secret, note, content, title...) in the message, `%` arguments, tracebacks
and stack text. Each tool call binds the same request id used by its audit event, so a log line can
be joined to its audit row. Metrics and tracing are out of scope.

## Source routing (T27)

`routing.py` resolves the store per call: explicit source, saved default (`preferences.json` in the data dir), the only configured store, else `SOURCE_REQUIRED`. See ADR-0004.

## Combined local and cloud view (T28)
The local MCP server offers `combined_progress`: every active goal across both stores, each shown
once, with per-store status (see ADR-0004). The cloud is read only when `LIFECOACH_CLOUD_URL` and
`LIFECOACH_CLOUD_TOKEN` are set; the token is read from the environment and never stored. The
cloud reader makes one `get_progress` call per active goal (N+1), which is fine for a personal goal
count. Logic: `lifecoach/combined.py`; client: `lifecoach/cloud_client.py`; tool:
`lifecoach/mcp/combined_tools.py`.

## Source switch (T30)
Tools take an optional `source`; the local server adds `get/set/clear_source_preference`; the CLI adds `lifecoach source show|set|clear` and `--source`. Preference tools and the `source` command bypass routing so a corrupt file can be repaired.


## Accountability (T35)

`frameworks/accountability.py` classifies a person's weekly check-in status (`new`, `on_track`,
`due`, `missed`, `lapsed`) from whole ISO weeks since the last check-in, using the same week maths as
the streak. `accountability_status` and `CoachService.accountability` expose it with fixed,
server-written guidance. `due_nudges` applies anti-spam caps: nothing within 2 hours of the newest
send across all of the user's reminders, and at most 5 reminders in a rolling 24 hours. The daily
count is a lower bound (one stamp per reminder), so a reminder re-shown within 24 hours counts once.
Held-back reminders stay due and are reported as `held_back`.
