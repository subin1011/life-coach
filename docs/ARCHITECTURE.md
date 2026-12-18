# Architecture

```
src/lifecoach/
  models.py        pure dataclasses (Goal, CheckIn, Domain, Milestone)
  domains/         DomainRegistry + builtin/*.json  (add a life area = add a JSON file)
  frameworks/      deterministic coaching logic: smart.py, breakdown.py, progress.py
  storage/         Repository (port) + JsonFileRepository (adapter); Postgres adapter later
  service.py       CoachService use-cases; time and ids injected for determinism
  cli.py           thin argparse front end
db/schema.sql      target Postgres schema (multi-tenant, user_id on every table)
userdata/          ALL user data. git-ignored.
```

## Principles
- **Deterministic work is code.** SMART validation, milestone maths, pace and streaks are Python
  with tests. The AI (Claude) handles judgment: conversation, motivation, trade-offs, reframing.
- **Domains are data.** Career, fitness, finance, relationships are JSON configs (metrics, review
  prompts). User-defined domains live in `userdata/domains/` and override built-ins.
- **Storage is a port.** Business logic depends on `storage.Repository`. Moving to Postgres means
  adding `PostgresRepository` (+ `LIFECOACH_DATABASE_URL`), not changing the service or CLI.
- **No user data in git.** `userdata/` and `CareerProgress/` are ignored. Never put personal
  goals, notes or check-ins in code, tests, docs or fixtures (use `tmp_path` and synthetic data).

## Path to a product
1. Local CLI + JSON files (now).
2. `PostgresRepository` against `db/schema.sql`, user_id from auth.
3. API layer (e.g. FastAPI) over `CoachService`; web/mobile or installable app (TBD).
4. Convert this repo into a Claude Project: `CLAUDE.md` + `.claude/skills/` are the project
   instructions/knowledge, and the CLI/service becomes the tool surface.

## Adding a life domain
1. Create `src/lifecoach/domains/builtin/<key>.json` (or `userdata/domains/<key>.json` for private).
2. Add a coaching skill under `.claude/skills/` if the domain needs special guidance.
3. Add domain-specific deterministic logic under `frameworks/` with tests.
