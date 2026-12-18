"""Users, goal columns, reminders, audit log and Row Level Security (T07).

Revision ID: 0002
Revises: 0001

Online-safe where cheap: columns are added with constant defaults (no table rewrite), the new
foreign keys are validated in the same transaction (the tables are small at this stage) and the
role/grant statements are idempotent. Run it as a role that may CREATE ROLE (or create
``lifecoach_app`` beforehand as NOLOGIN, non-superuser, NOBYPASSRLS; a pre-existing role that is
SUPERUSER or BYPASSRLS aborts the upgrade). Grant ``lifecoach_app`` to the login role the app
connects with, and have the app ``SET ROLE lifecoach_app`` (or connect as it). ``downgrade`` is lossy for users created through an IdP
(their ``email`` is back-filled with a placeholder) and leaves the cluster-wide
``lifecoach_app`` role in place, because other databases may still use it.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

RLS_TABLES = ("users", "domains", "goals", "check_ins", "reminders", "audit_log")

UPGRADE = (
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lifecoach_app') THEN
            CREATE ROLE lifecoach_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
        ELSIF EXISTS (
            SELECT FROM pg_roles WHERE rolname = 'lifecoach_app' AND (rolsuper OR rolbypassrls)
        ) THEN
            RAISE EXCEPTION 'role lifecoach_app must not be SUPERUSER or BYPASSRLS';
        END IF;
    END
    $$
    """,
    """
    CREATE FUNCTION app_user_id() RETURNS uuid
        LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$
    """,
    # The baseline never enforced that a check-in's user matches its goal's user. Fail loudly
    # with the offending ids rather than silently re-owning rows.
    """
    DO $$
    DECLARE bad text;
    BEGIN
        SELECT string_agg(c.id::text, ', ') INTO bad FROM check_ins c
            JOIN goals g ON g.id = c.goal_id WHERE g.user_id <> c.user_id;
        IF bad IS NOT NULL THEN
            RAISE EXCEPTION 'check_ins ids [%] belong to a different user than their goal; '
                'fix or delete them, then re-run', bad;
        END IF;
    END
    $$
    """,
    # users: identify by IdP subject; email becomes optional legacy data.
    "ALTER TABLE users ADD COLUMN idp_subject TEXT",
    "UPDATE users SET idp_subject = 'legacy:' || id::text",
    "ALTER TABLE users ALTER COLUMN idp_subject SET NOT NULL",
    "ALTER TABLE users ADD CONSTRAINT users_idp_subject_key UNIQUE (idp_subject)",
    "ALTER TABLE users ADD CONSTRAINT users_idp_subject_chk CHECK (idp_subject <> '')",
    "ALTER TABLE users ALTER COLUMN email DROP NOT NULL",
    "ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT 'UTC'",
    "ALTER TABLE users ADD CONSTRAINT users_timezone_chk CHECK (timezone <> '')",
    # goals: columns from T03, concurrency token and the (user_id, id) key children reference.
    "ALTER TABLE goals ADD COLUMN source TEXT NOT NULL DEFAULT 'cloud'",
    "ALTER TABLE goals ADD COLUMN state TEXT NOT NULL DEFAULT 'formatted'",
    "ALTER TABLE goals ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE goals ADD COLUMN origin_id TEXT",
    "ALTER TABLE goals ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT now()",
    "ALTER TABLE goals ADD CONSTRAINT goals_source_chk CHECK (source = 'cloud')",
    """
    ALTER TABLE goals ADD CONSTRAINT goals_state_chk
        CHECK (state IN ('draft', 'formatted', 'archived'))
    """,
    "ALTER TABLE goals ADD CONSTRAINT goals_schema_version_chk CHECK (schema_version >= 1)",
    "ALTER TABLE goals ADD CONSTRAINT goals_origin_id_chk CHECK (origin_id <> '')",
    "ALTER TABLE goals ADD CONSTRAINT goals_user_id_id_key UNIQUE (user_id, id)",
    "CREATE INDEX goals_user_updated_idx ON goals (user_id, updated_at DESC, id DESC)",
    # check_ins: a check-in must belong to a goal of the same user.
    "ALTER TABLE check_ins DROP CONSTRAINT check_ins_goal_id_fkey",
    """
    ALTER TABLE check_ins ADD CONSTRAINT check_ins_goal_owner_fkey
        FOREIGN KEY (user_id, goal_id) REFERENCES goals (user_id, id) ON DELETE CASCADE
    """,
    "DROP INDEX check_ins_goal_idx",
    "CREATE INDEX check_ins_user_goal_date_idx ON check_ins (user_id, goal_id, on_date)",
    """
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
    )
    """,
    "CREATE INDEX reminders_user_updated_idx ON reminders (user_id, updated_at DESC, id DESC)",
    """
    CREATE INDEX reminders_due_idx ON reminders (next_due_at)
        WHERE enabled AND next_due_at IS NOT NULL
    """,
    """
    CREATE TABLE audit_log (
        id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        tool        TEXT NOT NULL CONSTRAINT audit_log_tool_chk CHECK (tool <> ''),
        outcome     TEXT NOT NULL CONSTRAINT audit_log_outcome_chk CHECK (outcome <> ''),
        request_id  TEXT NOT NULL CONSTRAINT audit_log_request_id_chk CHECK (request_id <> ''),
        occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX audit_log_user_occurred_idx ON audit_log (user_id, occurred_at DESC, id DESC)",
    *(
        statement
        for table in RLS_TABLES
        for statement in (
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        )
    ),
    "CREATE POLICY users_self ON users USING (id = app_user_id()) WITH CHECK (id = app_user_id())",
    """
    CREATE POLICY users_by_subject_select ON users FOR SELECT
        USING (idp_subject = current_setting('app.idp_subject', true))
    """,
    """
    CREATE POLICY users_by_subject_insert ON users FOR INSERT
        WITH CHECK (idp_subject = current_setting('app.idp_subject', true))
    """,
    """
    CREATE POLICY domains_select ON domains FOR SELECT
        USING (user_id IS NULL OR user_id = app_user_id())
    """,
    "CREATE POLICY domains_insert ON domains FOR INSERT WITH CHECK (user_id = app_user_id())",
    """
    CREATE POLICY domains_update ON domains FOR UPDATE
        USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id())
    """,
    "CREATE POLICY domains_delete ON domains FOR DELETE USING (user_id = app_user_id())",
    """
    CREATE POLICY goals_owner ON goals
        USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id())
    """,
    """
    CREATE POLICY check_ins_owner ON check_ins
        USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id())
    """,
    """
    CREATE POLICY reminders_owner ON reminders
        USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id())
    """,
    "CREATE POLICY audit_log_select ON audit_log FOR SELECT USING (user_id = app_user_id())",
    "CREATE POLICY audit_log_insert ON audit_log FOR INSERT WITH CHECK (user_id = app_user_id())",
    "GRANT USAGE ON SCHEMA public TO lifecoach_app",
    # users: identity columns (id, idp_subject, created_at) are immutable for the app.
    "GRANT SELECT, INSERT, DELETE, UPDATE (email, timezone) ON users TO lifecoach_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON domains, goals, check_ins, reminders TO lifecoach_app",
    "GRANT SELECT, INSERT ON audit_log TO lifecoach_app",
    "GRANT USAGE ON SEQUENCE check_ins_id_seq, audit_log_id_seq TO lifecoach_app",
)

POLICIES = (
    ("users", "users_self"),
    ("users", "users_by_subject_select"),
    ("users", "users_by_subject_insert"),
    ("domains", "domains_select"),
    ("domains", "domains_insert"),
    ("domains", "domains_update"),
    ("domains", "domains_delete"),
    ("goals", "goals_owner"),
    ("check_ins", "check_ins_owner"),
)

DOWNGRADE = (
    # Policies and RLS go first: the owner is subject to FORCEd policies and the policies
    # reference columns and the helper function that are dropped below.
    *(f"DROP POLICY {name} ON {table}" for table, name in POLICIES),
    *(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY" for table in RLS_TABLES[:4]),
    *(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY" for table in RLS_TABLES[:4]),
    "DROP TABLE audit_log, reminders",
    "DROP FUNCTION app_user_id()",
    "REVOKE ALL ON users, domains, goals, check_ins FROM lifecoach_app",
    "REVOKE ALL ON SEQUENCE check_ins_id_seq FROM lifecoach_app",
    "REVOKE ALL ON SCHEMA public FROM lifecoach_app",
    "DROP INDEX check_ins_user_goal_date_idx",
    "ALTER TABLE check_ins DROP CONSTRAINT check_ins_goal_owner_fkey",
    "CREATE INDEX check_ins_goal_idx ON check_ins (goal_id, on_date)",
    """
    ALTER TABLE check_ins ADD CONSTRAINT check_ins_goal_id_fkey
        FOREIGN KEY (goal_id) REFERENCES goals(id) ON DELETE CASCADE
    """,
    "DROP INDEX goals_user_updated_idx",
    "ALTER TABLE goals DROP CONSTRAINT goals_user_id_id_key",
    "ALTER TABLE goals DROP COLUMN source, DROP COLUMN state, DROP COLUMN schema_version, "
    "DROP COLUMN origin_id, DROP COLUMN updated_at",
    "UPDATE users SET email = 'unknown+' || id::text || '@invalid.local' WHERE email IS NULL",
    "ALTER TABLE users ALTER COLUMN email SET NOT NULL",
    "ALTER TABLE users DROP COLUMN timezone, DROP COLUMN idp_subject",
)


def upgrade() -> None:
    """Apply the 0002 schema."""
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    """Return to the 0001 baseline (see module docstring for what is lossy)."""
    for statement in DOWNGRADE:
        op.execute(statement)
