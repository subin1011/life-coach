"""MCP progress tools: check in, see progress, run the weekly review (T16).

Same shape as the goal tools: thin adapters over :class:`CoachService`, each declaring its scope
and returning a typed DTO. Progress and review results embed the goal itself, so ``progress:read``
also reveals goal contents (deliberate: a client that may read progress may read what it measures).
Reading needs ``progress:read``; recording a check-in needs ``progress:write``. The weekly review
only reads, so it needs no write scope.
"""

from __future__ import annotations

from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from lifecoach.auth.scopes import PROGRESS_READ, PROGRESS_WRITE, requires_scope
from lifecoach.dto import AccountabilityOut, CheckInOut, ProgressOut, ReviewOut
from lifecoach.mcp.goal_tools import ServiceFactory, SourceArg, report_errors
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.service import MAX_NOTE_LENGTH

_READ = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
# idempotentHint stays False: a retry is only deduplicated when the client sends idempotency_key.
_RECORD = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)


def register_progress_tools(
    server: FastMCP, service_factory: ServiceFactory, guardrails: Guardrails | None = None
) -> None:
    """Register ``check_in``, ``get_progress`` and ``weekly_review`` on ``server``."""

    @requires_scope(PROGRESS_WRITE)
    @report_errors
    def check_in(
        goal_id: str,
        value: float,
        note: Annotated[str, Field(max_length=MAX_NOTE_LENGTH)] = "",
        idempotency_key: str | None = None,
        source: SourceArg = None,
    ) -> CheckInOut:
        """Record today's measured value for a goal, in the goal's own unit.

        value is where the user stands now (for example 62.5 kg), not the change since last time.
        When it reaches the target the goal is marked done; read it back with get_goal. Each call
        without an idempotency_key adds a new entry, so do not repeat it to retry. To retry
        safely, send an idempotency_key (1-128 characters of A-Z a-z 0-9 _ . : -, for example a
        UUID) and repeat the same arguments with it: the entry is recorded once and the original
        result is returned; the same key with different arguments fails with CONFLICT. Fails with
        VALIDATION_FAILED (value not finite, note over 2000 characters, or a malformed key),
        NOT_FOUND, GOAL_NOT_FORMATTED for a draft, or CONFLICT for an archived goal.
        """
        return service_factory(source).check_in(goal_id, value, note, idempotency_key)

    @requires_scope(PROGRESS_READ)
    @report_errors
    def get_progress(goal_id: str, source: SourceArg = None) -> ProgressOut:
        """Where one goal stands today: latest value, percent complete, pace and next milestone.

        pace compares the latest value with a straight line from start to deadline. Works for
        active, paused and done goals. Fails with NOT_FOUND, GOAL_NOT_FORMATTED for a draft, or
        CONFLICT for an archived goal.
        """
        return service_factory(source).progress(goal_id)

    @requires_scope(PROGRESS_READ)
    @report_errors
    def weekly_review(domain: str | None = None, source: SourceArg = None) -> ReviewOut:
        """Everything for a weekly review: check-in streak, progress of each active goal, prompts.

        Optionally limited to one life domain (reports and streak). The streak counts check-ins on
        paused and done goals too. Use the reports to say what moved, then ask the
        user the prompts. Fails with NOT_FOUND for an unknown domain.
        """
        return service_factory(source).weekly_review(domain)

    @requires_scope(PROGRESS_READ)
    @report_errors
    def accountability_status(
        domain: str | None = None, source: SourceArg = None
    ) -> AccountabilityOut:
        """Whether the person is on track with weekly check-ins, and what to say about it.

        status is new (no check-in yet), on_track, due (this week is still open), missed (last
        week was skipped) or lapsed (two or more weeks skipped). message is fixed guidance for that
        status. Use it to decide how to open a session: a missed or lapsed week calls for a smaller
        next step, never for guilt. Optionally limited to one domain. Fails with NOT_FOUND for an
        unknown domain.
        """
        return service_factory(source).accountability(domain)

    add_tool(server, check_in, annotations=_RECORD, guardrails=guardrails)
    add_tool(server, get_progress, annotations=_READ, guardrails=guardrails)
    add_tool(server, weekly_review, annotations=_READ, guardrails=guardrails)
    add_tool(server, accountability_status, annotations=_READ, guardrails=guardrails)
