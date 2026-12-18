"""Engine and session wiring. Connections are opened lazily, never at import time."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.settings import Settings, get_settings


def make_engine(settings: Settings) -> Engine:
    """Create an engine for ``settings`` (no connection is made until first use)."""
    return create_engine(settings.sqlalchemy_url, pool_pre_ping=True, echo=settings.debug)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to ``engine``."""
    return sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency yielding a session that is always closed."""
    factory = make_session_factory(make_engine(get_settings()))
    with factory() as session:
        yield session
