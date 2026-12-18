"""Alembic environment: URL and enabled-environment check come from lifecoach.settings."""

from alembic import context
from sqlalchemy import create_engine

from lifecoach.settings import get_settings

config = context.config
url = get_settings().sqlalchemy_url


def run_migrations_offline() -> None:
    """Emit SQL without a DB connection."""
    context.configure(url=url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against the configured database."""
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
