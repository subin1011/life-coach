"""Idempotency keys, a check-in key column and a code-point id index (T18).

Revision ID: 0003
Revises: 0002

``idempotency_keys`` holds one row per ``(user_id, tool, key)`` with the request fingerprint and the
JSON response that was returned, written in the same transaction as the operation it protects.
Rows are kept (``created_at`` allows a later purge job); the app role may read, claim and complete
a key but never delete one. ``goals_user_id_c_idx`` serves keyset paging, which orders by
``id COLLATE "C"`` to match the file store's code-point order whatever the database collation.
Everything here is additive: a new table, a nullable column (no rewrite) and a plain
``CREATE INDEX`` (not ``CONCURRENTLY``), which blocks writes to ``goals`` while it builds, so
apply it in a quiet window on a large table. ``downgrade`` drops it all; stored keys are lost, so a retry after a
downgrade is not deduplicated.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = (
    """
    CREATE TABLE idempotency_keys (
        user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        tool        TEXT NOT NULL CONSTRAINT idempotency_keys_tool_chk CHECK (tool <> ''),
        key         TEXT NOT NULL CONSTRAINT idempotency_keys_key_chk
                    CHECK (char_length(key) BETWEEN 1 AND 128),
        fingerprint TEXT NOT NULL CONSTRAINT idempotency_keys_fingerprint_chk
                    CHECK (fingerprint <> ''),
        response    JSONB NOT NULL,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, tool, key)
    )
    """,
    "ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY",
    """
    CREATE POLICY idempotency_keys_owner ON idempotency_keys
        USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id())
    """,
    "GRANT SELECT, INSERT, UPDATE ON idempotency_keys TO lifecoach_app",
    """
    ALTER TABLE check_ins ADD COLUMN idempotency_key TEXT
        CONSTRAINT check_ins_idempotency_key_chk CHECK (idempotency_key <> '')
    """,
    'CREATE INDEX goals_user_id_c_idx ON goals (user_id, id COLLATE "C")',
)

DOWNGRADE = (
    "DROP INDEX goals_user_id_c_idx",
    "ALTER TABLE check_ins DROP COLUMN idempotency_key",
    "DROP POLICY idempotency_keys_owner ON idempotency_keys",
    "DROP TABLE idempotency_keys",
)


def upgrade() -> None:
    """Apply the 0003 schema."""
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    """Return to the 0002 schema (see module docstring for what is lost)."""
    for statement in DOWNGRADE:
        op.execute(statement)
