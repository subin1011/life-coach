"""MCP tool for the combined local and cloud goal view (T28, D3), local server only.

Read-only. Local goals are read from the local store explicitly, so a saved default of "cloud"
does not change what this view shows; the cloud side is read only when it is configured.
"""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from lifecoach.auth.scopes import PROGRESS_READ, requires_scope
from lifecoach.combined import CloudReader, CombinedViewOut, combined_view
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.service import CoachService

LocalServiceFactory = Callable[[], CoachService]


def register_combined_tools(
    server: FastMCP,
    *,
    local_service: LocalServiceFactory,
    cloud: CloudReader | None,
    guardrails: Guardrails | None = None,
) -> None:
    """Register ``combined_progress``: every active goal across both stores, each shown once."""

    @requires_scope(PROGRESS_READ)
    async def combined_progress() -> CombinedViewOut:
        """Progress of every active, formatted goal on this machine and in the cloud, once each.

        Each goal lists its source. A goal copied to the other store is shown once, with
        also_in naming the other store. The sources field says whether each store was read:
        ok, not_configured, or unavailable (then only local goals are shown). Read-only; the
        cloud is asked only with this user's token and goal ids, never local goal text.
        """
        local = local_service().reports()
        return await combined_view(local, cloud)

    add_tool(
        server,
        combined_progress,
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True),
        guardrails=guardrails,
    )
