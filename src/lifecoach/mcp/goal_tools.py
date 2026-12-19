"""MCP goal tools: create, list, get, update, archive (T14), check_smart, plan_milestones (T15).

Each tool is a thin adapter: it declares its scope, builds a service for the *current principal*
(never for an id the client sent), calls one use-case and returns a typed DTO. A failed use-case
reaches the client as a tool error whose text is the JSON of ``ErrorOut``
(``{"code", "message", "issues"}``), so a host can branch on the stable code.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from datetime import date
from typing import Any, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from lifecoach.auth.principal import repository_for_principal
from lifecoach.auth.scopes import GOALS_READ, GOALS_WRITE, requires_scope
from lifecoach.domains import DomainRegistry
from lifecoach.dto import GoalListOut, GoalOut, MilestonePlanOut, SmartCheckOut, error_out
from lifecoach.errors import CoachError
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.models import GoalStatus
from lifecoach.service import MILESTONE_COUNT, CoachService, GoalChanges, GoalSpec
from lifecoach.storage.registry import StoreKind, StoreRegistry

_log = logging.getLogger(__name__)
ServiceFactory = Callable[[], CoachService]
F = TypeVar("F", bound=Callable[..., Any])


def service_factory_for(
    registry: StoreRegistry, kind: StoreKind, domains: DomainRegistry
) -> ServiceFactory:
    """A factory of services bound to the current principal's repository in store ``kind``.

    Call it inside a request: it reads the principal at call time, so one server instance safely
    serves many users.
    """

    def build() -> CoachService:
        return CoachService(repository_for_principal(registry, kind), domains)

    return build


def _report_errors(fn: F) -> F:
    """Turn a :class:`CoachError` into a tool error carrying the ``ErrorOut`` JSON."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except CoachError as error:
            raise ToolError(error_out(error).model_dump_json()) from error
        except Exception as error:  # noqa: BLE001 (never leak driver or SQL details to a client)
            _log.exception("Unexpected failure in tool %s", fn.__name__)
            raise ToolError("Internal error; the failure was logged on the server.") from error

    return wrapper  # type: ignore[return-value]


_READ = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
_CREATE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)
_UPDATE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
_ARCHIVE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
)


def register_goal_tools(
    server: FastMCP, service_factory: ServiceFactory, guardrails: Guardrails | None = None
) -> None:
    """Register the seven goal tools on ``server``."""

    @requires_scope(GOALS_WRITE)
    @_report_errors
    def create_goal(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        domain: str,
        title: str,
        unit: str,
        target_value: float,
        deadline: date,
        why: str,
        start_value: float = 0.0,
    ) -> GoalOut:
        """Create a SMART goal and return it.

        The goal must be specific (title), measurable (unit, start and target values that
        differ), time-bound (deadline in the future, within a year) and say why it matters.
        Fails with VALIDATION_FAILED listing what to fix, or NOT_FOUND for an unknown domain.
        """
        spec = GoalSpec(domain, title, unit, target_value, deadline, start_value, why)
        return service_factory().add_goal(spec)

    @requires_scope(GOALS_READ)
    @_report_errors
    def list_goals(
        status: GoalStatus | None = None,
        domain: str | None = None,
        include_archived: bool = False,
    ) -> GoalListOut:
        """List the user's goals, oldest first, optionally by status and domain.

        Archived goals are hidden unless include_archived is true.
        """
        return service_factory().list_goals(status, domain, include_archived)

    @requires_scope(GOALS_READ)
    @_report_errors
    def get_goal(goal_id: str) -> GoalOut:
        """Get one goal by id. Fails with NOT_FOUND when it does not exist."""
        return service_factory().get_goal(goal_id)

    @requires_scope(GOALS_WRITE)
    @_report_errors
    def update_goal(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        goal_id: str,
        title: str | None = None,
        unit: str | None = None,
        start_value: float | None = None,
        target_value: float | None = None,
        deadline: date | None = None,
        why: str | None = None,
        status: GoalStatus | None = None,
    ) -> GoalOut:
        """Change only the fields given; the result must still be a SMART goal.

        status may be set to active or paused. Fails with VALIDATION_FAILED (nothing to change,
        or no longer SMART), CONFLICT (archived, or changed meanwhile: reload and retry),
        GOAL_NOT_FORMATTED for a draft, or NOT_FOUND.
        """
        changes = GoalChanges(title, unit, start_value, target_value, deadline, why, status)
        return service_factory().update_goal(goal_id, changes)

    @requires_scope(GOALS_WRITE)
    @_report_errors
    def archive_goal(goal_id: str) -> GoalOut:
        """Retire a goal: it leaves listings, reports and reviews but its history is kept.

        Archiving is permanent in this version and safe to repeat.
        """
        return service_factory().archive_goal(goal_id)

    @requires_scope(GOALS_READ)
    @_report_errors
    def check_smart(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        domain: str,
        title: str,
        unit: str,
        target_value: float,
        deadline: date,
        why: str,
        start_value: float = 0.0,
    ) -> SmartCheckOut:
        """Check a proposed goal against SMART without saving it.

        Takes the same fields as create_goal. Returns is_smart and, per problem, the SMART
        dimension and what to fix, so the goal can be refined before create_goal. Fails with
        NOT_FOUND for an unknown domain.
        """
        spec = GoalSpec(domain, title, unit, target_value, deadline, start_value, why)
        return service_factory().check_smart(spec)

    @requires_scope(GOALS_READ)
    @_report_errors
    def plan_milestones(goal_id: str, count: int = MILESTONE_COUNT) -> MilestonePlanOut:
        """Propose evenly spaced milestones (dates and values) for an existing goal.

        The last milestone is the goal target. Nothing is stored. count is 1 to 12. Fails with
        VALIDATION_FAILED (bad count), NOT_FOUND, GOAL_NOT_FORMATTED for a draft, or CONFLICT
        for an archived goal.
        """
        return service_factory().plan_milestones(goal_id, count)

    add_tool(server, create_goal, annotations=_CREATE, guardrails=guardrails)
    add_tool(server, list_goals, annotations=_READ, guardrails=guardrails)
    add_tool(server, get_goal, annotations=_READ, guardrails=guardrails)
    add_tool(server, update_goal, annotations=_UPDATE, guardrails=guardrails)
    add_tool(server, archive_goal, annotations=_ARCHIVE, guardrails=guardrails)
    add_tool(server, check_smart, annotations=_READ, guardrails=guardrails)
    add_tool(server, plan_milestones, annotations=_READ, guardrails=guardrails)
