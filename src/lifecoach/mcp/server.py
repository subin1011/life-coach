"""Shared MCP server factory used by both the local (stdio) and remote (HTTP) servers."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from lifecoach.auth.scopes import declared_scope, public_tool
from lifecoach.format_service import FormatService
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.guidance import COACHING_FLOW
from lifecoach.reminder_service import ReminderService
from lifecoach.skillpacks import PackRegistry

if TYPE_CHECKING:
    from lifecoach.mcp.goal_tools import ServiceFactory
    from lifecoach.routing import SourcePreferenceStore
    from lifecoach.storage.registry import StoreKind

DEFAULT_NAME = "lifecoach"
DEFAULT_INSTRUCTIONS = COACHING_FLOW
MCP_PATH = "/mcp"


@dataclass(frozen=True)
class HttpAuth:
    """OAuth resource-server protection of the HTTP endpoint."""

    settings: AuthSettings
    verifier: TokenVerifier


@public_tool
def ping() -> str:
    """Check that the Life Coach server is reachable. Returns the text ``pong``."""
    return "pong"


def add_tool(
    server: FastMCP,
    fn: Callable[..., Any],
    *,
    annotations: ToolAnnotations | None = None,
    guardrails: Guardrails | None = None,
) -> None:
    """Register ``fn`` as a tool, refusing one that declared no authorization.

    ``fn`` must be decorated with ``requires_scope(...)`` or ``public_tool`` (see
    ``lifecoach.auth.scopes``), so every tool states who may call it. ``guardrails``
    adds per-user rate limiting and the metadata-only audit log.
    """
    if declared_scope(fn) is None:
        raise ValueError(
            f"Tool {fn.__name__!r} must declare its scope with @requires_scope or @public_tool."
        )
    server.add_tool((guardrails or Guardrails()).wrap(fn), annotations=annotations)


def unprotected_tools(server: FastMCP) -> list[str]:
    """Names of registered tools that declared no authorization (should always be empty)."""
    tools = server._tool_manager.list_tools()  # noqa: SLF001
    return sorted(tool.name for tool in tools if declared_scope(tool.fn) is None)


def unprotected_surfaces(server: FastMCP) -> list[str]:
    """Names of tools, resources, templates and prompts that declared no authorization."""
    from lifecoach.mcp.prompts import prompt_functions  # noqa: PLC0415 (import cycle)

    manager = server._resource_manager  # noqa: SLF001
    named: list[tuple[str, Callable[..., Any]]] = [
        *((t.name, t.fn) for t in server._tool_manager.list_tools()),  # noqa: SLF001
        *((r.name or str(r.uri), r.fn) for r in manager.list_resources() if hasattr(r, "fn")),
        *((t.name, t.fn) for t in manager.list_templates()),
        *((fn.__name__, fn) for fn in prompt_functions(server)),
    ]
    return sorted(name for name, fn in named if declared_scope(fn) is None)


def build_server(  # noqa: PLR0913 - one optional collaborator per concern
    name: str = DEFAULT_NAME,
    instructions: str = DEFAULT_INSTRUCTIONS,
    *,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    auth: HttpAuth | None = None,
    guardrails: Guardrails | None = None,
    service_factory: ServiceFactory | None = None,
    packs: PackRegistry | None = None,
    reminder_service_factory: Callable[[], ReminderService] | None = None,
    formatter_factory: Callable[[], FormatService] | None = None,
    coach_surfaces: bool = True,
    source_preference: SourcePreferenceStore | None = None,
    configured_sources: Callable[[], Collection[StoreKind]] | None = None,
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
        guardrails: Per-user rate limit and metadata-only audit log for every tool call;
            ``None`` for neither.
        service_factory: Builds the coach service for the *current principal* on each call. When
            given, the goal tools are registered; without it the server only offers ``ping``.
        packs: Skill packs served as public resources. Defaults to the built-in packs only; only
            the single-user local server may add a user directory (it is process-wide).
        reminder_service_factory: Builds the reminder service for the current principal. When
            given, the reminder tools are registered (cloud only; local reminders are T34).
        formatter_factory: Builds the format service for the current principal; when given, the
            formatter tools are registered (the separate formatter server, T23).
        coach_surfaces: Register the coaching guide, skill packs and prompts. The formatter server
            turns it off: those name coach tools it does not offer.
        source_preference: The saved default source (local server only). With it and
            ``configured_sources``, the get/set/clear source preference tools are registered.
        configured_sources: The stores this server has, read on each call.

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
    add_tool(
        server,
        ping,
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
        guardrails=guardrails,
    )
    from lifecoach.mcp.pack_resources import register_packs  # noqa: PLC0415
    from lifecoach.mcp.prompts import register_prompts  # noqa: PLC0415 (import cycle)
    from lifecoach.mcp.resources import register_guide, register_resources  # noqa: PLC0415
    from lifecoach.mcp.safety_tools import register_safety_tools  # noqa: PLC0415

    if coach_surfaces:
        register_guide(server)
        register_packs(server, packs or PackRegistry())
        register_safety_tools(server, guardrails)
        register_prompts(server)
    if service_factory is not None:
        from lifecoach.mcp.data_tools import register_data_tools  # noqa: PLC0415 (import cycle)
        from lifecoach.mcp.goal_tools import register_goal_tools  # noqa: PLC0415 (import cycle)
        from lifecoach.mcp.progress_tools import register_progress_tools  # noqa: PLC0415

        register_goal_tools(server, service_factory, guardrails)
        register_progress_tools(server, service_factory, guardrails)
        register_data_tools(server, service_factory, guardrails)
        register_resources(server, service_factory, guardrails)
    if source_preference is not None and configured_sources is not None:
        from lifecoach.mcp.source_tools import register_source_tools  # noqa: PLC0415

        register_source_tools(server, source_preference, configured_sources, guardrails)
    if reminder_service_factory is not None:
        from lifecoach.mcp.reminder_tools import register_reminder_tools  # noqa: PLC0415

        register_reminder_tools(server, reminder_service_factory, guardrails)
    if formatter_factory is not None:
        from lifecoach.mcp.formatter_tools import register_formatter_tools  # noqa: PLC0415

        register_formatter_tools(server, formatter_factory, guardrails)
    return server
