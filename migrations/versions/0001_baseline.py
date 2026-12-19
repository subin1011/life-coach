"""Baseline: users, domains, goals, check_ins (frozen in migrations/sql/0001_baseline.sql).

Revision ID: 0001
Revises:
"""
from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = Path(__file__).resolve().parents[1] / "sql" / "0001_baseline.sql"


def upgrade() -> None:
    op.execute(SCHEMA.read_text())


def downgrade() -> None:
    op.execute("DROP TABLE check_ins, goals, domains, users")
