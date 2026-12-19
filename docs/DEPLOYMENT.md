# Deploy the remote server

This guide is for the person who hosts Life Coach for themselves or a small group. If you only
want goals on your own computer, skip it and use the local server in
[CLIENT_SETUP.md](CLIENT_SETUP.md).

**Current limit, stated plainly.** Only `LIFECOACH_ENV=local` starts today. `staging` and
`production` are reserved names and stop the app with "not enabled yet". So a deployment today
runs with `LIFECOACH_ENV=local`, which does not weaken any check: sign-in, scopes and row
isolation work the same. The health reply shows `"environment": "local"`.

What you need:

- Python 3.10+ and this repository
- PostgreSQL (a recent version with `gen_random_uuid()`, so 13 or newer)
- An identity provider (Auth0, Okta, Keycloak, Entra ID, Cognito...). Life Coach never issues
  tokens. See [IDP_SETUP.md](IDP_SETUP.md).
- A public `https` name and a proxy that provides TLS (Caddy, nginx, a cloud load balancer...)

## 1. Prepare Postgres

Use two database logins, not one.

| Login | Used for | Needs |
| --- | --- | --- |
| Owner (say `lifecoach_owner`) | Running migrations only | Owns the database and can create tables. It needs `CREATEROLE` the first time, or create the role below yourself |
| App login (say `lifecoach_login`) | The running server | Can log in. Is a member of `lifecoach_app`. Is not a superuser |

`lifecoach_app` is a role that cannot log in and cannot bypass row security. Every request
switches to it and sets the user's id, so the database itself keeps users apart. Migration 0002
creates it if missing and refuses to run if it is a superuser or can bypass row security. To
create it yourself first:

```sql
CREATE ROLE lifecoach_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
```

After the migration, let the app login use it:

```sql
GRANT lifecoach_app TO lifecoach_login;
```

## 2. Configure

Copy `.env.example` to `.env` or set real environment variables. `.env` is git-ignored. Never
commit real values.

| Setting | Meaning |
| --- | --- |
| `LIFECOACH_ENV` | `local` (the only enabled value) |
| `LIFECOACH_DATABASE_URL` | Full database URL, for example `postgresql+psycopg://user:password@db-host:5432/lifecoach` |
| `LIFECOACH_OAUTH_ISSUER`, `LIFECOACH_OAUTH_JWKS_URL`, `LIFECOACH_OAUTH_AUDIENCE`, `LIFECOACH_OAUTH_RESOURCE_URL` | The four identity provider values. Set all four. If any is missing the server refuses to start |
| `LIFECOACH_MCP_ALLOWED_HOSTS` | JSON list with your public host, for example `["coach.example.com"]` |
| `LIFECOACH_MCP_ALLOWED_ORIGINS` | JSON list of browser app origins, leave the default if you have none |
| `LIFECOACH_RATE_LIMIT_CALLS` and `LIFECOACH_RATE_LIMIT_WINDOW_SECONDS` | Per-user call limit. Counted per process |
| `LIFECOACH_LOG_LEVEL` | `INFO` by default |

Do not set `LIFECOACH_MCP_AUTH_DISABLED=true` on a server other people can reach. It is for
local development only, serves no goal tools, and cannot be combined with the OAuth settings.

## 3. Create the tables

Both Alembic and the app read `LIFECOACH_DATABASE_URL`, so use a different URL for each step.

1. If the owner login does not have `CREATEROLE`, a Postgres superuser must first run the
   `CREATE ROLE lifecoach_app ...` line from step 1. Otherwise the migration fails.
2. Take a backup.
3. Run the migration with the **owner** URL:

   ```bash
   LIFECOACH_ENV=local \
   LIFECOACH_DATABASE_URL='postgresql+psycopg://lifecoach_owner:...@db-host/lifecoach' \
   make db-upgrade
   ```

4. Run the `GRANT lifecoach_app TO lifecoach_login;` line from step 1.
5. Start the server (step 4) with the **app login** URL.

Migration 0003 builds an index the plain way, so writes to goals wait while it builds. Do
upgrades in a quiet moment. Going back (`make db-downgrade`) loses data added by the later
migrations.

## 4. Run the server

```bash
.venv/bin/python -m uvicorn lifecoach.api:create_app --factory \
  --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1
```

Do not use `--reload` outside development. Keep the app on a private address and let the proxy
face the internet. The proxy must:

- terminate TLS and forward `/mcp`, `/health` and `/.well-known/` to the app
- pass the original `Host` header unchanged. Otherwise requests fail with `421 Invalid Host header`
- not buffer or cut off long responses (streaming)
- not log request bodies or `Authorization` headers

Use a service manager (systemd, a container restart policy) to keep it running. Each extra
worker has its own rate-limit counter, so the effective limit is the setting times the number of
workers.

## 5. Check it works

1. `curl https://coach.example.com/health` returns `{"status":"ok", ...}`.
2. `curl https://coach.example.com/health/db` returns ok, which proves the database login works.
   The proxy's public name is what `LIFECOACH_MCP_ALLOWED_HOSTS` allows. It replaces the localhost
   defaults, so calling the app directly on `127.0.0.1:8000/mcp` then returns 421. Both health URLs need no login and show nothing private. Do not put anything secret in them.
3. `curl -i -X POST https://coach.example.com/mcp` returns `401` with a `WWW-Authenticate` header
   that points at `/.well-known/oauth-protected-resource/mcp`.
4. Connect a client as described in [CLIENT_SETUP.md](CLIENT_SETUP.md). Calling `ping` should work
   with any valid token. A goal tool with a token that has no scopes should say
   "Missing required scope". Getting a test token is done in your identity provider, see
   [IDP_SETUP.md](IDP_SETUP.md) (section 5).

## Day-two care

- **Backups.** Back up the database with your usual tool (`pg_dump` or provider snapshots). Test a
  restore once.
- **Logs.** The server writes JSON lines to stderr with secrets and e-mail addresses removed.
  The `audit_log` table records which tool a user called and whether it worked. It never stores
  goal text.
- **Privacy rights.** Deleting a user row removes all their data, audit entries included. Row
  security applies to everyone, even the owner, so a plain `DELETE` finds nothing. In one
  transaction run `SELECT set_config('app.user_id', '<user uuid>', true);` and then
  `DELETE FROM users WHERE id = '<user uuid>';`.
- **Updates.** Pull the new code, take a backup, run `make db-upgrade` with the owner URL, restart.
- **What the server owner can see.** A database superuser, or anyone who can set the user id as
  above, can read stored goals. Tell your users who that is.
