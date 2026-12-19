"""MCP tools for the saved default source: ``get_``, ``set_`` and ``clear_source_preference``.

Local server only (T30). The preference is a per-machine file, so these tools never go through a
routed service: reading or clearing a corrupt file must still work, and the error names the file.
"""

from __future__ import annotations

from collections.abc import Callable, Collection

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from lifecoach.auth.scopes import GOALS_READ, GOALS_WRITE, requires_scope
from lifecoach.errors import SourceRequiredError, StoreNotConfiguredError
from lifecoach.mcp.goal_tools import report_errors
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.routing import SourcePreferenceStore, resolve_source
from lifecoach.storage.registry import StoreKind

_READ = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
)


class SourcePreferenceOut(BaseModel):
    """The saved default and what calls without a source will use. Holds no goal content."""

    saved_default: str | None
    configured: list[str]
    effective: str | None
    note: str


def _describe(
    preference: SourcePreferenceStore, configured: Collection[StoreKind]
) -> SourcePreferenceOut:
    saved = preference.get()
    try:
        effective: str | None = resolve_source(None, saved, configured).value
        note = f"Calls without source use the {effective} store."
    except (StoreNotConfiguredError, SourceRequiredError) as error:
        effective = None
        note = error.message
    return SourcePreferenceOut(
        saved_default=saved.value if saved else None,
        configured=sorted(kind.value for kind in configured),
        effective=effective,
        note=note,
    )


def register_source_tools(
    server: FastMCP,
    preference: SourcePreferenceStore,
    configured: Callable[[], Collection[StoreKind]],
    guardrails: Guardrails | None = None,
) -> None:
    """Register the three preference tools on ``server``."""

    @requires_scope(GOALS_READ)
    @report_errors
    def get_source_preference() -> SourcePreferenceOut:
        """Show the saved default source, the stores this server has, and what calls will use.

        Fails with VALIDATION_FAILED when the preferences file is corrupt; clear_source_preference
        repairs it.
        """
        return _describe(preference, configured())

    @requires_scope(GOALS_WRITE)
    @report_errors
    def set_source_preference(source: str) -> SourcePreferenceOut:
        """Save 'local' or 'cloud' as the default source for calls that name none.

        Only do this when the user asks for a default. A default for a store this server does not
        have is saved but makes calls fail with STORE_NOT_CONFIGURED until it is cleared. Fails
        with VALIDATION_FAILED for any other value.
        """
        preference.set(source)
        return _describe(preference, configured())

    @requires_scope(GOALS_WRITE)
    @report_errors
    def clear_source_preference() -> SourcePreferenceOut:
        """Remove the saved default source. Works even when the preferences file is corrupt."""
        preference.clear()
        return _describe(preference, configured())

    add_tool(server, get_source_preference, annotations=_READ, guardrails=guardrails)
    add_tool(server, set_source_preference, annotations=_WRITE, guardrails=guardrails)
    add_tool(server, clear_source_preference, annotations=_WRITE, guardrails=guardrails)
