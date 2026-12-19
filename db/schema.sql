-- Target PostgreSQL schema for the hosted/product version (the state after `alembic upgrade head`).
-- Mirrors lifecoach.models. Every user-owned row carries user_id and is protected by Row Level
-- Security keyed on the `app.user_id` setting, which the app sets per transaction:
--     SELECT set_config('app.user_id', '<uuid>', true);
-- RLS is ENABLED and FORCED, and the application connects as `lifecoach_app`, which owns nothing.
-- With no `app.user_id` set, every user-owned table reads as empty and rejects writes (fail closed);
-- a malformed value raises an error instead. Set both `app.user_id` and `app.idp_subject` with
-- set_config(..., true) (transaction-local) so pooled connections never leak a previous identity.
-- The app must connect as (or SET ROLE to) `lifecoach_app`, never as the owner or a superuser.
-- Maintenance that must cross tenants (seeding built-in domains) needs its own BYPASSRLS role:
-- FORCE means even the owner sees no rows without `app.user_id`. The reminder delivery worker (T33)
-- does not: it uses `lifecoach_dispatcher`, which is bound by RLS and has narrow policies of its own.
-- Deleting a user cascades to all their rows, audit_log included (privacy-rights deletion, T51).
-- Not applied by the local CLI, which uses JsonFileRepository under LIFECOACH_DATA_DIR.
-- tests/test_migrations.py proves this file and the migration chain produce the same schema.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lifecoach_app') THEN
        CREATE ROLE lifecoach_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lifecoach_dispatcher') THEN
        CREATE ROLE lifecoach_dispatcher NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END
$$;

-- NULL when unset or blank, so unauthenticated sessions match no row instead of erroring.
CREATE FUNCTION app_user_id() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$;

CREATE TABLE users (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    idp_subject  TEXT NOT NULL CONSTRAINT users_idp_subject_key UNIQUE
                 CONSTRAINT users_idp_subject_chk CHECK (idp_subject <> ''),
    -- Legacy baseline column, kept nullable: the IdP subject identifies users, not their email.
    email        TEXT UNIQUE,
    timezone     TEXT NOT NULL DEFAULT 'UTC' CONSTRAINT users_timezone_chk CHECK (timezone <> ''),
    -- Where the push worker POSTs webhook reminders (T33); https only.
    webhook_url  TEXT CONSTRAINT users_webhook_url_chk
                 CHECK (webhook_url ~ '^https://[^[:space:]]+$' AND char_length(webhook_url) <= 2048),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Built-in domains have user_id NULL (readable by everyone); users may add their own.
CREATE TABLE domains (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id        UUID REFERENCES users(id) ON DELETE CASCADE,
    key            TEXT NOT NULL,
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    metrics        JSONB NOT NULL DEFAULT '[]',
    review_prompts JSONB NOT NULL DEFAULT '[]',
    UNIQUE (user_id, key)
);

CREATE TABLE goals (
    id             TEXT PRIMARY KEY,
    user_id        UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    domain_key     TEXT NOT NULL,
    title          TEXT NOT NULL,
    unit           TEXT NOT NULL,
    start_value    DOUBLE PRECISION NOT NULL,
    target_value   DOUBLE PRECISION NOT NULL,
    start_date     DATE NOT NULL,
    deadline       DATE NOT NULL,
    why            TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'done', 'paused')),
    -- A goal lives in exactly one store (ADR 0004); this is the cloud store.
    source         TEXT NOT NULL DEFAULT 'cloud' CONSTRAINT goals_source_chk CHECK (source = 'cloud'),
    state          TEXT NOT NULL DEFAULT 'formatted'
                   CONSTRAINT goals_state_chk CHECK (state IN ('draft', 'formatted', 'archived')),
    schema_version INTEGER NOT NULL DEFAULT 1 CONSTRAINT goals_schema_version_chk CHECK (schema_version >= 1),
    origin_id      TEXT CONSTRAINT goals_origin_id_chk CHECK (origin_id <> ''),
    -- Set by the application on every write; it is the optimistic-concurrency token (T08).
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Lets child tables reference (user_id, id) so a child can never point at another user's goal.
    CONSTRAINT goals_user_id_id_key UNIQUE (user_id, id)
);
CREATE INDEX goals_user_idx ON goals (user_id, status);
CREATE INDEX goals_user_updated_idx ON goals (user_id, updated_at DESC, id DESC);
-- Keyset paging (`id > :after ORDER BY id COLLATE "C"`): code-point order, whatever the collation.
CREATE INDEX goals_user_id_c_idx ON goals (user_id, id COLLATE "C");

CREATE TABLE check_ins (
    id       BIGSERIAL PRIMARY KEY,
    user_id  UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    goal_id  TEXT NOT NULL,
    on_date  DATE NOT NULL,
    value    DOUBLE PRECISION NOT NULL,
    note     TEXT NOT NULL DEFAULT '',
    -- Set when the check-in was recorded under an idempotency key (see idempotency_keys).
    idempotency_key TEXT CONSTRAINT check_ins_idempotency_key_chk CHECK (idempotency_key <> ''),
    CONSTRAINT check_ins_goal_owner_fkey FOREIGN KEY (user_id, goal_id)
        REFERENCES goals (user_id, id) ON DELETE CASCADE
);
CREATE INDEX check_ins_user_goal_date_idx ON check_ins (user_id, goal_id, on_date);

-- Reminder rows are content-free by design (D6): the message template never holds goal text.
-- `cadence` is the versioned JSON document of `lifecoach.reminders.cadence` (T31); the database does
-- not validate it. An enabled reminder always has `next_due_at` (kept by the Python lifecycle).
CREATE TABLE reminders (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    goal_id          TEXT,
    channel          TEXT NOT NULL CONSTRAINT reminders_channel_chk
                     CHECK (channel IN ('email', 'webhook', 'ics', 'pull')),
    cadence          JSONB NOT NULL,
    message_template TEXT NOT NULL DEFAULT 'Your check-in is due.'
                     CONSTRAINT reminders_message_template_chk CHECK (message_template <> ''),
    enabled          BOOLEAN NOT NULL DEFAULT true,
    snooze_until     TIMESTAMPTZ,
    next_due_at      TIMESTAMPTZ,
    last_sent_at     TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT reminders_goal_owner_fkey FOREIGN KEY (user_id, goal_id)
        REFERENCES goals (user_id, id) ON DELETE CASCADE
);
CREATE INDEX reminders_user_updated_idx ON reminders (user_id, updated_at DESC, id DESC);
CREATE INDEX reminders_due_idx ON reminders (next_due_at) WHERE enabled AND next_due_at IS NOT NULL;

-- Metadata only (who called what, with which outcome). Never goal content. Append-only for the app.
CREATE TABLE audit_log (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tool        TEXT NOT NULL CONSTRAINT audit_log_tool_chk CHECK (tool <> ''),
    outcome     TEXT NOT NULL CONSTRAINT audit_log_outcome_chk CHECK (outcome <> ''),
    request_id  TEXT NOT NULL CONSTRAINT audit_log_request_id_chk CHECK (request_id <> ''),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_user_occurred_idx ON audit_log (user_id, occurred_at DESC, id DESC);

-- One row per (user, tool, client-chosen key): the request fingerprint and the response returned,
-- written in the same transaction as the operation it protects. Kept (not deleted) so a retry is
-- answered; created_at allows a later purge. The app role cannot delete rows.
CREATE TABLE idempotency_keys (
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tool        TEXT NOT NULL CONSTRAINT idempotency_keys_tool_chk CHECK (tool <> ''),
    key         TEXT NOT NULL CONSTRAINT idempotency_keys_key_chk
                CHECK (char_length(key) BETWEEN 1 AND 128),
    fingerprint TEXT NOT NULL CONSTRAINT idempotency_keys_fingerprint_chk CHECK (fingerprint <> ''),
    response    JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, tool, key)
);

-- Row Level Security: enabled and forced on every user-owned table.
ALTER TABLE users     ENABLE ROW LEVEL SECURITY;
ALTER TABLE users     FORCE  ROW LEVEL SECURITY;
ALTER TABLE domains   ENABLE ROW LEVEL SECURITY;
ALTER TABLE domains   FORCE  ROW LEVEL SECURITY;
ALTER TABLE goals     ENABLE ROW LEVEL SECURITY;
ALTER TABLE goals     FORCE  ROW LEVEL SECURITY;
ALTER TABLE check_ins ENABLE ROW LEVEL SECURITY;
ALTER TABLE check_ins FORCE  ROW LEVEL SECURITY;
ALTER TABLE reminders ENABLE ROW LEVEL SECURITY;
ALTER TABLE reminders FORCE  ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log FORCE  ROW LEVEL SECURITY;
ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE idempotency_keys FORCE  ROW LEVEL SECURITY;

CREATE POLICY users_self ON users
    USING (id = app_user_id()) WITH CHECK (id = app_user_id());
-- First-login provisioning: the token's subject is known before the user's id is. The app sets
-- `app.idp_subject` from the validated token, then looks up or inserts the row by subject.
CREATE POLICY users_by_subject_select ON users FOR SELECT
    USING (idp_subject = current_setting('app.idp_subject', true));
CREATE POLICY users_by_subject_insert ON users FOR INSERT
    WITH CHECK (idp_subject = current_setting('app.idp_subject', true));

-- Push delivery worker (T33): scheduling columns of enabled push-channel reminders, and the
-- destination of users who have one. Nothing else.
-- (PostgreSQL also applies the SELECT policy to an UPDATE's new row, so it must admit disabled rows.)
CREATE POLICY reminders_dispatch_select ON reminders FOR SELECT TO lifecoach_dispatcher
    USING (channel IN ('email', 'webhook'));
CREATE POLICY reminders_dispatch_update ON reminders FOR UPDATE TO lifecoach_dispatcher
    USING (enabled AND next_due_at IS NOT NULL AND channel IN ('email', 'webhook'))
    WITH CHECK (channel IN ('email', 'webhook'));
CREATE POLICY users_dispatch_select ON users FOR SELECT TO lifecoach_dispatcher
    USING (EXISTS (SELECT 1 FROM reminders r WHERE r.user_id = users.id AND r.enabled));

CREATE POLICY domains_select ON domains FOR SELECT
    USING (user_id IS NULL OR user_id = app_user_id());
CREATE POLICY domains_insert ON domains FOR INSERT WITH CHECK (user_id = app_user_id());
CREATE POLICY domains_update ON domains FOR UPDATE
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());
CREATE POLICY domains_delete ON domains FOR DELETE USING (user_id = app_user_id());

CREATE POLICY goals_owner ON goals
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());
CREATE POLICY check_ins_owner ON check_ins
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());
CREATE POLICY idempotency_keys_owner ON idempotency_keys
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());
CREATE POLICY reminders_owner ON reminders
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());
CREATE POLICY audit_log_select ON audit_log FOR SELECT USING (user_id = app_user_id());
CREATE POLICY audit_log_insert ON audit_log FOR INSERT WITH CHECK (user_id = app_user_id());

GRANT USAGE ON SCHEMA public TO lifecoach_app;
-- users: identity columns (id, idp_subject, created_at) are immutable for the app.
GRANT SELECT, INSERT, DELETE, UPDATE (email, timezone, webhook_url) ON users TO lifecoach_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON domains, goals, check_ins, reminders TO lifecoach_app;
GRANT SELECT, INSERT ON audit_log TO lifecoach_app;
GRANT SELECT, INSERT, UPDATE ON idempotency_keys TO lifecoach_app;
GRANT USAGE ON SEQUENCE check_ins_id_seq, audit_log_id_seq TO lifecoach_app;

GRANT USAGE ON SCHEMA public TO lifecoach_dispatcher;
GRANT SELECT ON reminders TO lifecoach_dispatcher;
GRANT UPDATE (enabled, snooze_until, next_due_at, last_sent_at, updated_at)
    ON reminders TO lifecoach_dispatcher;
GRANT SELECT (id, email, webhook_url) ON users TO lifecoach_dispatcher;
