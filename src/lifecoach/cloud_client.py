"""Read-only client of the user's cloud coach, used by the combined view (T28, D3).

The local server connects to the cloud ``/mcp`` endpoint as the user, with the user's own bearer
token, and calls only ``list_goals`` and ``get_progress``. It sends the token and cloud goal ids,
never local goal content. The token comes from ``LIFECOACH_CLOUD_TOKEN`` and is never written to a
file or logged; any failure surfaces as :class:`CloudUnavailableError` with a short reason only.
"""

from __future__ import annotations

from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import CallToolResult

from lifecoach.combined import CloudUnavailableError
from lifecoach.dto import GoalListOut, GoalOut, ProgressOut
from lifecoach.models import GoalStatus
from lifecoach.settings import Settings

CLOUD_PAGE_SIZE = 100


class CloudGoalReader:
    """Reads the active goal progress of the cloud store over MCP streamable HTTP."""

    def __init__(self, url: str, token: str) -> None:
        """Connect to the cloud MCP endpoint ``url`` as the holder of ``token``."""
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"}

    async def reports(self) -> list[ProgressOut]:
        """Progress of every active, formatted cloud goal, read through one session."""
        try:
            async with (
                streamablehttp_client(self._url, headers=self._headers) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                goals = await _active_goals(session)
                return [await _progress(session, goal) for goal in goals]
        except Exception as error:  # the SDK wraps transport failures in task groups
            raise CloudUnavailableError(type(error).__name__) from error


async def _active_goals(session: ClientSession) -> list[GoalOut]:
    """Every active goal, following the cloud's pages. Drafts and archived goals are not listed."""
    goals: list[GoalOut] = []
    cursor: str | None = None
    while True:
        arguments: dict[str, Any] = {"status": GoalStatus.ACTIVE.value, "limit": CLOUD_PAGE_SIZE}
        if cursor is not None:
            arguments["cursor"] = cursor
        page = GoalListOut.model_validate(await _call(session, "list_goals", arguments))
        goals.extend(page.items)
        if page.next_cursor is None:
            return goals
        cursor = page.next_cursor


async def _progress(session: ClientSession, goal: GoalOut) -> ProgressOut:
    """Progress of one cloud goal."""
    return ProgressOut.model_validate(await _call(session, "get_progress", {"goal_id": goal.id}))


async def _call(session: ClientSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call one cloud tool and return its structured result; a tool error is unavailable."""
    result: CallToolResult = await session.call_tool(tool, arguments)
    data = result.structuredContent
    if result.isError or not isinstance(data, dict):
        raise CloudUnavailableError(f"{tool} did not return goal data")
    return data


def cloud_reader_from_settings(settings: Settings) -> CloudGoalReader | None:
    """The cloud reader when a cloud URL and token are configured, otherwise ``None``."""
    if not settings.cloud_url or not settings.cloud_token:
        return None
    return CloudGoalReader(settings.cloud_url, settings.cloud_token)
