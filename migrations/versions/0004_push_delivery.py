"""Push delivery: a scoped dispatcher role and a webhook endpoint per user (T33).

Revision ID: 0004
Revises: 0003

The delivery worker must find due reminders across all users. It does that as
``lifecoach_dispatcher``, a NOLOGIN, non-superuser, NOBYPASSRLS role reached with ``SET ROLE``
(grant it to the login role the worker uses). It is not a bypass role: it is bound by FORCEd RLS
and sees only what its own policies allow, namely reminders on a push channel (``email`` or
``webhook``), and the ``id``, ``email`` and ``webhook_url`` of users who have an enabled one. It may update only
the scheduling columns of enabled, scheduled push reminders and has no privilege on any other table. A pre-existing role that is SUPERUSER or BYPASSRLS aborts the upgrade.

``users.webhook_url`` is nullable and https-only (a CHECK; the worker re-validates and guards
against private addresses when it sends). Additive and online-safe (nullable column, no rewrite).
``downgrade`` drops the column, so stored endpoints are lost, and leaves the cluster-wide role in
place, like ``lifecoach_app``.
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

PUSH_CHANNELS = "channel IN ('email', 'webhook')"
# PostgreSQL also applies a table's SELECT policy to the *new* row of an UPDATE, so the SELECT
# policy must admit a row after the worker disables it; only the UPDATE policy requires "due".
DUE_PUSH = f"enabled AND next_due_at IS NOT NULL AND {PUSH_CHANNELS}"

UPGRADE = (
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lifecoach_dispatcher') THEN
            CREATE ROLE lifecoach_dispatcher NOLOGIN NOSUPERUSER NOBYPASSRLS;
        ELSIF EXISTS (
            SELECT FROM pg_roles
            WHERE rolname = 'lifecoach_dispatcher' AND (rolsuper OR rolbypassrls)
        ) THEN
            RAISE EXCEPTION 'role lifecoach_dispatcher must not be SUPERUSER or BYPASSRLS';
        END IF;
    END
    $$
    """,
    """
    ALTER TABLE users ADD COLUMN webhook_url TEXT CONSTRAINT users_webhook_url_chk
        CHECK (webhook_url ~ '^https://[^[:space:]]+$' AND char_length(webhook_url) <= 2048)
    """,
    "GRANT UPDATE (webhook_url) ON users TO lifecoach_app",
    f"""
    CREATE POLICY reminders_dispatch_select ON reminders FOR SELECT TO lifecoach_dispatcher
        USING ({PUSH_CHANNELS})
    """,
    f"""
    CREATE POLICY reminders_dispatch_update ON reminders FOR UPDATE TO lifecoach_dispatcher
        USING ({DUE_PUSH}) WITH CHECK ({PUSH_CHANNELS})
    """,
    """
    CREATE POLICY users_dispatch_select ON users FOR SELECT TO lifecoach_dispatcher
        USING (EXISTS (SELECT 1 FROM reminders r WHERE r.user_id = users.id AND r.enabled))
    """,
    "GRANT USAGE ON SCHEMA public TO lifecoach_dispatcher",
    "GRANT SELECT ON reminders TO lifecoach_dispatcher",
    "GRANT UPDATE (enabled, snooze_until, next_due_at, last_sent_at, updated_at) "
    "ON reminders TO lifecoach_dispatcher",
    "GRANT SELECT (id, email, webhook_url) ON users TO lifecoach_dispatcher",
)

DOWNGRADE = (
    "DROP POLICY users_dispatch_select ON users",
    "DROP POLICY reminders_dispatch_update ON reminders",
    "DROP POLICY reminders_dispatch_select ON reminders",
    "REVOKE ALL ON reminders, users FROM lifecoach_dispatcher",
    "REVOKE ALL ON SCHEMA public FROM lifecoach_dispatcher",
    "ALTER TABLE users DROP COLUMN webhook_url",
)


def upgrade() -> None:
    """Apply the 0004 schema."""
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    """Return to the 0003 schema (see module docstring for what is lost)."""
    for statement in DOWNGRADE:
        op.execute(statement)
