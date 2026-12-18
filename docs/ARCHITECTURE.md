# Architecture

```
src/lifecoach/
  models.py        pure dataclasses (Goal, CheckIn, Domain, Milestone)
  domains/         DomainRegistry + builtin/*.json  (add a life area = add a JSON file)
  frameworks/      deterministic coaching logic: smart.py, breakdown.py, progress.py
  storage/         Repository (port) + JsonFileRepository (adapter); Postgres adapter later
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
2. `PostgresRepository` against `db/schema.sql`, user_id from auth.
3. API layer (e.g. FastAPI) over `CoachService`; web/mobile or installable app (TBD).
4. MCP: a remote cloud coach (OAuth, Postgres) and a local stdio server (file store plus
   formatter), sharing one server factory. See [ADR-0001](adr/0001-two-mcp-servers.md),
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

## Outputs and errors

Every `CoachService` use-case returns a DTO from `dto.py` and signals failure with a
`CoachError` subclass carrying a stable `ErrorCode`. See [ERRORS.md](ERRORS.md).
