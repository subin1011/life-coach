"""Local stdio MCP entry point: ``lifecoach-mcp-local`` or ``python -m lifecoach.mcp.local``."""

from __future__ import annotations

from lifecoach.auth import local_principal, principal_scope
from lifecoach.auth.scopes import ALL_SCOPES
from lifecoach.config import data_dir
from lifecoach.domains import DomainRegistry
from lifecoach.mcp.goal_tools import service_factory_for
from lifecoach.mcp.guidance import COACHING_FLOW
from lifecoach.mcp.server import build_server
from lifecoach.observability import configure_logging
from lifecoach.settings import get_settings
from lifecoach.skillpacks import PackRegistry
from lifecoach.storage import StoreKind, StoreRegistry

LOCAL_NAME = "lifecoach-local"
LOCAL_INSTRUCTIONS = "Local Life Coach server. Goal data stays on this machine.\n\n" + COACHING_FLOW


def main() -> None:
    """Serve MCP over stdio until the client disconnects, as the configured local principal.

    The process owner is the only caller of a stdio server, so it holds every scope.
    """
    settings = get_settings()
    configure_logging(settings.log_level)
    principal = local_principal(settings.local_user_id, ALL_SCOPES)
    root = data_dir()
    factory = service_factory_for(
        StoreRegistry.for_local(root), StoreKind.LOCAL, DomainRegistry(root / "domains")
    )
    with principal_scope(principal):
        build_server(
            LOCAL_NAME,
            LOCAL_INSTRUCTIONS,
            service_factory=factory,
            packs=PackRegistry(root / "packs"),
        ).run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
