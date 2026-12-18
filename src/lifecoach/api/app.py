"""FastAPI application factory."""

from __future__ import annotations

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from lifecoach import __version__
from lifecoach.db import get_session
from lifecoach.settings import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. ``settings`` is injectable for tests."""
    active = settings or get_settings()
    app = FastAPI(title="Life Coach", version=__version__, debug=active.debug)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "environment": active.env.value}

    @app.get("/health/db")
    def health_db(session: Session = Depends(get_session)) -> dict[str, str]:  # noqa: B008
        session.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app
