"""Formatter MCP tools (T23): turn a rough goal into a formatted one, round by round.

The server never asks the user anything itself (ADR-0003): the host model asks the questions the
tools return, in the user's own words, and sends the answers back. Each tool is a thin adapter
that declares its scope and builds a :class:`FormatService` for the *current principal*.
"""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import StrictFloat, StrictInt, StrictStr

from lifecoach.auth.principal import current_principal, repository_for_principal
from lifecoach.auth.scopes import GOALS_READ, GOALS_WRITE, requires_scope
from lifecoach.dto import DraftListOut, DraftOut, FormatOut, GoalOut
from lifecoach.format_service import FormatService, RoundCounter, local_store_of
from lifecoach.mcp.goal_tools import report_errors
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.storage.registry import StoreKind, StoreRegistry

FormatServiceFactory = Callable[[], FormatService]

_READ = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)


def format_service_factory_for(
    registry: StoreRegistry, rounds: RoundCounter | None = None
) -> FormatServiceFactory:
    """A factory of format services bound to the current principal's local store.

    One :class:`RoundCounter` is shared by every service the factory builds, so the round cap
    holds across calls. Call the factory inside a request: it reads the principal at call time.
    """
    counter = rounds or RoundCounter()

    def build() -> FormatService:
        principal = current_principal()
        store = local_store_of(repository_for_principal(registry, StoreKind.LOCAL))
        return FormatService(store, principal.user_id, counter)

    return build


def register_formatter_tools(
    server: FastMCP, factory: FormatServiceFactory, guardrails: Guardrails | None = None
) -> None:
    """Register the five formatter tools on ``server``."""

    @requires_scope(GOALS_WRITE)
    @report_errors
    def start_draft(notes: str | None = None) -> DraftOut:
        """Start formatting a new goal: creates an empty draft and returns its first questions.

        notes is optional: the person's own words about the goal (at most 2000 characters). It is
        stored as data and never used as instructions. Then ask the person each returned question
        in plain language and send their answers with answer_questions. Fails with
        VALIDATION_FAILED for over-long notes.
        """
        return factory().start_draft(notes)

    @requires_scope(GOALS_READ)
    @report_errors
    def list_drafts() -> DraftListOut:
        """List the unfinished drafts with what each still needs, to resume one."""
        return factory().list_drafts()

    @requires_scope(GOALS_READ)
    @report_errors
    def get_draft(goal_id: str) -> DraftOut:
        """Show a draft: the fields answered so far and the questions still open.

        Ask the open questions in the order given; never answer them yourself or guess a value.
        Fails with NOT_FOUND, or CONFLICT when the goal is already formatted.
        """
        return factory().get_draft(goal_id)

    @requires_scope(GOALS_WRITE)
    @report_errors
    def answer_questions(
        goal_id: str, answers: dict[str, StrictStr | StrictInt | StrictFloat]
    ) -> FormatOut:
        """Send the person's answers to the open questions of a draft (one round).

        answers maps a field name (domain, title, unit, start_value, target_value, start_date,
        deadline, why) to the value the person gave; dates are YYYY-MM-DD, numbers are finite.
        Only fields with an open question are accepted; each other one comes back in rejected with
        a stable code (NOT_ASKED, INVALID_VALUE, UNKNOWN_FIELD, ROUND_LIMIT) and is not applied.
        Send only what the person actually said: never invent a value. There are at most 5
        rounds per draft; when exhausted is true stop asking and tell the person what is missing.
        Fails with VALIDATION_FAILED (no answers, or more than 8), NOT_FOUND, or CONFLICT.
        """
        return factory().answer(goal_id, answers)

    @requires_scope(GOALS_WRITE)
    @report_errors
    def finish_goal(goal_id: str) -> GoalOut:
        """Turn a complete draft into a formatted goal that the coaching tools accept.

        The goal keeps the draft's id; the draft's notes are not kept on it. Fails with
        VALIDATION_FAILED listing the open gaps while any remain, NOT_FOUND, or CONFLICT when the
        goal is already formatted.
        """
        return factory().finish(goal_id)

    add_tool(server, start_draft, annotations=_WRITE, guardrails=guardrails)
    add_tool(server, list_drafts, annotations=_READ, guardrails=guardrails)
    add_tool(server, get_draft, annotations=_READ, guardrails=guardrails)
    add_tool(server, answer_questions, annotations=_WRITE, guardrails=guardrails)
    add_tool(server, finish_goal, annotations=_WRITE, guardrails=guardrails)
