"""Shared MCP server factory used by both the local (stdio) and remote (HTTP) servers."""

from __future__ import annotations

from dataclasses import dataclass

from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

DEFAULT_NAME = "lifecoach"
DEFAULT_INSTRUCTIONS = "Life Coach: SMART goals, milestones, and accountability."
MCP_PATH = "/mcp"


@dataclass(frozen=True)
class HttpAuth:
    """OAuth resource-server protection of the HTTP endpoint."""

    settings: AuthSettings
    verifier: TokenVerifier


def ping() -> str:
    """Check that the Life Coach server is reachable. Returns the text ``pong``."""
    return "pong"


def build_server(
    name: str = DEFAULT_NAME,
    instructions: str = DEFAULT_INSTRUCTIONS,
    *,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    auth: HttpAuth | None = None,
) -> FastMCP:
    """Build a FastMCP server with the shared tool set.

    Args:
        name: Server name reported during ``initialize``.
        instructions: Guidance for the host model, reported during ``initialize``.
        allowed_hosts: Host headers accepted over HTTP (DNS-rebinding protection). ``None``
            keeps the SDK default, which only trusts loopback hosts.
        allowed_origins: ``Origin`` headers accepted over HTTP (browser clients). Requests with
            an unlisted Origin are rejected; ``None`` or empty means no browser origin is allowed.
        auth: OAuth resource-server protection: the HTTP endpoint then demands a valid bearer
            token and publishes protected-resource metadata. ``None`` for the unauthenticated
            local/stdio server.

    Returns:
        A server whose streamable-HTTP app answers at ``/mcp`` (see ``MCP_PATH``).
    """
    security = (
        TransportSecuritySettings(
            allowed_hosts=allowed_hosts, allowed_origins=allowed_origins or []
        )
        if allowed_hosts is not None
        else None
    )
    server = FastMCP(
        name,
        instructions=instructions,
        streamable_http_path=MCP_PATH,
        transport_security=security,
        auth=auth.settings if auth else None,
        token_verifier=auth.verifier if auth else None,
    )
    server.add_tool(
        ping,
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
    )
    return server
