# Life Coach

Career guide + accountability coach + progress tracker, built from simple, proven frameworks
(SMART goals, milestone breakdown, weekly reviews, streaks). Career is the first life domain;
fitness, finance, relationships etc. plug in as configuration.

## Quick start
```bash
make setup                      # venv + dev tools
.venv/bin/lifecoach domains
.venv/bin/lifecoach add-goal --title "Land a senior role" --unit interviews \
    --target 10 --deadline 2026-06-30 --why "Growth and income"
.venv/bin/lifecoach checkin <goal_id> 2
.venv/bin/lifecoach goals
.venv/bin/lifecoach review
make check                      # ruff + mypy + pytest (100% coverage gate)
```

## Your data stays out of git
All user data lives under `LIFECOACH_DATA_DIR` (default `./userdata/`), which is git-ignored.
Custom life domains: drop a JSON file in `userdata/domains/` (see
`src/lifecoach/domains/builtin/career.json` for the shape).

Setup guides: [connect an AI app](docs/CLIENT_SETUP.md) (local or remote server) and
[deploy the remote server](docs/DEPLOYMENT.md); identity provider steps are in
[docs/IDP_SETUP.md](docs/IDP_SETUP.md).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and the shared AI guidance in
[AGENTS.md](AGENTS.md). [CLAUDE.md](CLAUDE.md) and `.github/copilot-instructions.md` are
model-specific entry points to that shared guidance.

## Web framework and environments

The app is built on **FastAPI** (HTTP API) with **SQLAlchemy 2 + Alembic** on **PostgreSQL**
(psycopg 3) and **pydantic-settings** for config. The existing CLI and the `Repository` port stay
as they are; `PostgresRepository` plugs in behind the same port (`StoreKind.CLOUD`).

- Environments: `local`, `staging`, `production`, selected with `LIFECOACH_ENV`. Only `local` is
  enabled; the others fail fast with a clear error until they are provisioned.
- Setup: `cp .env.example .env`, fill in the DB user/password (git-ignored), then
  `make db-upgrade` and `make run` (http://127.0.0.1:8000/health, `/health/db`, `/docs`).
- Local database `lifecoach_local` lives in the Docker Postgres container on 127.0.0.1:5432.
- Migrations: `migrations/` (Alembic). `0001` applies a frozen snapshot (`migrations/sql/0001_baseline.sql`); `db/schema.sql` is the current target schema (users, goals, check-ins, reminders, audit log, Row Level Security) and a test proves it matches `alembic upgrade head`.
- Migration and `PostgresRepository` tests need a throwaway Postgres: set `LIFECOACH_TEST_DATABASE_URL` to a superuser URL (see `.env.example`); without it they skip and `make test` leaves `storage/postgres.py` out of the coverage gate (CI and `make check` with the variable set keep 100%).
- MCP: requires Python 3.10+ (MCP SDK). `lifecoach-mcp-local` (or `python -m lifecoach.mcp.local`)
  serves the coach tools over stdio on the local file store (goals stay on this machine). It stores
  data under `LIFECOACH_DATA_DIR` (default `userdata`, made absolute and created owner-only at
  startup, so set an absolute path in your MCP host config), logs to stderr only, and exits with
  code 2 and a one-line message if the folder is unusable. Example host config:
  `{"mcpServers": {"lifecoach": {"command": "lifecoach-mcp-local", "env": {"LIFECOACH_DATA_DIR": "/home/you/lifecoach-data"}}}}`.
  `lifecoach-mcp-formatter` is a separate stdio server that turns rough goals into formatted ones (drafts, questions, answers; see `docs/LOCAL_GOAL_FILE.md`).
  The API mounts streamable HTTP at `/mcp`; `/mcp` is an OAuth 2.1 resource server: configure `LIFECOACH_OAUTH_*` (see `.env.example`) so it validates bearer JWTs from your identity provider; without that the app refuses to start unless you set the local-only `LIFECOACH_MCP_AUTH_DISABLED=true`. Set `LIFECOACH_MCP_ALLOWED_HOSTS` when serving under a non-loopback hostname.
