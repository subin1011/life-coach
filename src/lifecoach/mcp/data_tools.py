"""MCP data-rights tools: ``export_my_data`` and ``delete_my_data`` (T51).

Both act on the current principal's own data in whichever store this server uses (the cloud store
over HTTP, the local files over stdio). Each has its own scope so a client can be allowed to
download a copy without being able to erase it.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from lifecoach.auth.scopes import DATA_DELETE, DATA_EXPORT, requires_scope
from lifecoach.dto import DataExportOut, DeletionOut
from lifecoach.mcp.goal_tools import ServiceFactory, SourceArg, report_errors
from lifecoach.mcp.guardrails import Guardrails, erases_caller
from lifecoach.mcp.server import add_tool

_EXPORT = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
_ERASE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
)


def register_data_tools(
    server: FastMCP, service_factory: ServiceFactory, guardrails: Guardrails | None = None
) -> None:
    """Register ``export_my_data`` and ``delete_my_data`` on ``server``."""

    @requires_scope(DATA_EXPORT)
    @report_errors
    def export_my_data(source: SourceArg = None) -> DataExportOut:
        """Return a complete copy of the user's data: every goal (archived too) and check-in.

        The result is a versioned document (format "lifecoach.export.v1") the user can save as
        a file. Unfinished local drafts are included under drafts. Nothing is changed.
        """
        return service_factory(source).export_data()

    @erases_caller
    @requires_scope(DATA_DELETE)
    @report_errors
    def delete_my_data(confirm: str, source: SourceArg = None) -> DeletionOut:
        """PERMANENTLY erase all of the user's goals, check-ins and drafts in one store.

        Only the store named by source (or the saved default) is erased; the other store is
        untouched. This cannot be undone.

        Before calling this, offer export_my_data and get the user's explicit go-ahead in their
        own words; never call it on your own initiative. confirm must be exactly
        "DELETE ALL MY DATA", otherwise the call fails with VALIDATION_FAILED and nothing is
        erased. Returns how many items were removed. The user's sign-in account is not affected.
        """
        return service_factory(source).delete_all_data(confirm)

    add_tool(server, export_my_data, annotations=_EXPORT, guardrails=guardrails)
    add_tool(server, delete_my_data, annotations=_ERASE, guardrails=guardrails)
