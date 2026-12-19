"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import cache

from fastapi import Depends, FastAPI
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from lifecoach import __version__
from lifecoach.audit import AuditSink
from lifecoach.auth.oauth import verifier_from_settings
from lifecoach.auth.users import UserDirectory
from lifecoach.db import get_session, make_engine, make_session_factory
from lifecoach.domains import DomainRegistry
from lifecoach.mcp.goal_tools import ServiceFactory, service_factory_for
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.reminder_tools import reminder_service_factory_for
from lifecoach.mcp.server import HttpAuth, build_server, unprotected_surfaces
from lifecoach.observability import configure_logging
from lifecoach.ratelimit import SlidingWindowRateLimiter
from lifecoach.settings import Settings, get_settings
from lifecoach.storage import StoreKind, StoreRegistry, cloud_factory, cloud_reminder_factory
from lifecoach.storage.postgres import PostgresAuditSink, PostgresUserDirectory

PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"


class AuthNotConfiguredError(RuntimeError):
    """The remote MCP endpoint would be served unauthenticated without an explicit opt-out."""


def create_app(
    settings: Settings | None = None,
    *,
    token_verifier: TokenVerifier | None = None,
    users: UserDirectory | None = None,
    audit: AuditSink | None = None,
) -> FastAPI:
    """Build the app. ``settings``, ``token_verifier`` and ``users`` are injectable for tests.

    ``/mcp`` fails closed: it needs OAuth settings (see ``.env.example``) or the explicit,
    local-only ``LIFECOACH_MCP_AUTH_DISABLED=true``; otherwise this raises
    :class:`AuthNotConfiguredError` instead of starting an open endpoint.
    """
    active = settings or get_settings()
    configure_logging(active.log_level)

    @cache
    def sessions() -> sessionmaker[Session]:
        # One engine and pool, shared by the user directory and the audit sink; opened lazily.
        return make_session_factory(make_engine(active))

    auth = _auth_for(active, token_verifier, users, sessions)
    if audit is None and auth is not None and token_verifier is None and users is None:
        audit = PostgresAuditSink(sessions())
    mcp_server = build_server(
        # Goal tools need a user: without auth (local development) there is none, so omit them.
        service_factory=_cloud_service_factory(sessions()) if auth else None,
        allowed_hosts=active.mcp_allowed_hosts,
        allowed_origins=active.mcp_allowed_origins,
        reminder_service_factory=(
            reminder_service_factory_for(cloud_reminder_factory(sessions())) if auth else None
        ),
        auth=auth,
        guardrails=Guardrails(
            SlidingWindowRateLimiter(active.rate_limit_calls, active.rate_limit_window_seconds),
            audit,
        ),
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

    if auth is not None:
        _add_root_metadata_alias(app, auth.settings)

    # Authentication is enforced by the MCP app itself, on /mcp only (see _auth_for).
    # Mount last, at the root: Starlette's Mount("/mcp") would 307-redirect "/mcp" to "/mcp/",
    # which POST clients may not follow. Trade-off: unknown paths 404 from the sub-app.
    # Routes registered above take precedence.
    unprotected = unprotected_surfaces(mcp_server)
    if unprotected:
        raise AuthNotConfiguredError(
            f"MCP tools, resources or prompts declare no authorization: {', '.join(unprotected)}."
        )
    app.mount("/", mcp_server.streamable_http_app())
    return app


def _cloud_service_factory(sessions: sessionmaker[Session]) -> ServiceFactory:
    """Goal tools of the remote server use the cloud store (connections open lazily).

    ``cloud_factory`` refuses to serve anyone until the database proves it enforces Row Level
    Security, so a misconfigured deployment fails closed on the first tool call.
    """
    registry = StoreRegistry()
    registry.register(StoreKind.CLOUD, cloud_factory(sessions))
    return service_factory_for(registry, StoreKind.CLOUD, DomainRegistry())


def _auth_for(
    settings: Settings,
    token_verifier: TokenVerifier | None,
    users: UserDirectory | None,
    sessions: Callable[[], sessionmaker[Session]],
) -> HttpAuth | None:
    """The protection of ``/mcp``, or ``None`` when explicitly disabled for local development."""
    if settings.mcp_auth_disabled:
        return None
    if not settings.oauth_configured:
        raise AuthNotConfiguredError(
            "Configure OAuth (LIFECOACH_OAUTH_*) or, for local development only, set "
            "LIFECOACH_MCP_AUTH_DISABLED=true."
        )
    directory = users or PostgresUserDirectory(sessions())
    verifier = token_verifier or verifier_from_settings(settings, directory)
    metadata = AuthSettings(
        issuer_url=settings.oauth_issuer,  # type: ignore[arg-type]
        resource_server_url=settings.oauth_resource_url,  # type: ignore[arg-type]
        validate_token_resource=False,  # the verifier checks the audience itself
    )
    return HttpAuth(metadata, verifier)


def _add_root_metadata_alias(app: FastAPI, auth: AuthSettings) -> None:
    """Also serve the metadata at ``/.well-known/oauth-protected-resource`` (RFC 9728 root)."""

    @app.get(PROTECTED_RESOURCE_PATH, include_in_schema=False)
    def protected_resource_metadata() -> dict[str, object]:
        return {
            "resource": str(auth.resource_server_url),
            "authorization_servers": [str(auth.issuer_url)],
            "bearer_methods_supported": ["header"],
        }
