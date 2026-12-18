"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from lifecoach import __version__
from lifecoach.db import get_session
from lifecoach.mcp.server import build_server
from lifecoach.settings import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. ``settings`` is injectable for tests."""
    active = settings or get_settings()
    mcp_server = build_server(
        allowed_hosts=active.mcp_allowed_hosts, allowed_origins=active.mcp_allowed_origins
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Mounted apps do not get lifespan events, so run the MCP session manager here.
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(title="Life Coach", version=__version__, debug=active.debug, lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "environment": active.env.value}

    @app.get("/health/db")
    def health_db(session: Session = Depends(get_session)) -> dict[str, str]:  # noqa: B008
        session.execute(text("SELECT 1"))
        return {"status": "ok"}

    # NOTE: /mcp is unauthenticated until T10 (OAuth); apply auth to /mcp only, not this catch-all.
    # Mount last, at the root: Starlette's Mount("/mcp") would 307-redirect "/mcp" to "/mcp/",
    # which POST clients may not follow. Trade-off: unknown paths 404 from the sub-app.
    # Routes registered above take precedence.
    app.mount("/", mcp_server.streamable_http_app())
    return app
