"""Local stdio MCP entry point: ``lifecoach-mcp-local`` or ``python -m lifecoach.mcp.local``."""

from __future__ import annotations

from lifecoach.auth import local_principal, principal_scope
from lifecoach.mcp.server import build_server
from lifecoach.settings import get_settings

LOCAL_NAME = "lifecoach-local"
LOCAL_INSTRUCTIONS = "Local Life Coach server. Goal data stays on this machine."


def main() -> None:
    """Serve MCP over stdio until the client disconnects, as the configured local principal."""
    principal = local_principal(get_settings().local_user_id)
    with principal_scope(principal):
        build_server(LOCAL_NAME, LOCAL_INSTRUCTIONS).run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
