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
from datetime import date, datetime
from typing import Annotated, Any, Protocol, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from lifecoach.auth.principal import repository_for_principal
from lifecoach.auth.scopes import GOALS_READ, GOALS_WRITE, requires_scope
from lifecoach.domains import DomainRegistry
from lifecoach.dto import GoalListOut, GoalOut, MilestonePlanOut, SmartCheckOut, error_out
from lifecoach.errors import CoachError, StoreNotConfiguredError
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.models import GoalStatus
from lifecoach.paging import DEFAULT_PAGE_SIZE
from lifecoach.routing import parse_source
from lifecoach.service import MILESTONE_COUNT, CoachService, GoalChanges, GoalSpec
from lifecoach.storage.registry import StoreKind, StoreRegistry

_log = logging.getLogger(__name__)
SOURCE_HELP = (
    "source is optional: 'local' or 'cloud'. Pass it only when the user named a store; "
    "otherwise leave it out and the saved default (or the only configured store) is used. "
    "Fails with STORE_NOT_CONFIGURED for a store this server does not offer, SOURCE_REQUIRED "
    "when both stores are configured and no default is saved."
)


SourceArg = Annotated[str | None, Field(description=SOURCE_HELP)]


class ServiceFactory(Protocol):
    """Builds the coach service for the current principal and the routed store."""

    def __call__(self, source: SourceArg = None) -> CoachService:
        """``source`` names the store for this call; ``None`` follows the saved default."""
        ...


F = TypeVar("F", bound=Callable[..., Any])


def service_factory_for(
    registry: StoreRegistry, kind: StoreKind, domains: DomainRegistry
) -> ServiceFactory:
    """A factory of services bound to the current principal's repository in store ``kind``.

    Call it inside a request: it reads the principal at call time, so one server instance safely
    serves many users.
    """

    def build(source: SourceArg = None) -> CoachService:
        if source is not None and parse_source(source) is not kind:
            raise StoreNotConfiguredError(f"The {source} store is not configured on this server.")
        return CoachService(repository_for_principal(registry, kind), domains)

    return build


def report_errors(fn: F) -> F:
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
# idempotentHint stays False for create_goal (and check_in): it is only true when the client sends
# an idempotency_key, which is optional, and the MCP hint describes the tool as called by default.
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
    @report_errors
    def create_goal(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        domain: str,
        title: str,
        unit: str,
        target_value: float,
        deadline: date,
        why: str,
        start_value: float = 0.0,
        idempotency_key: str | None = None,
        source: SourceArg = None,
    ) -> GoalOut:
        """Create a SMART goal and return it.

        The goal must be specific (title), measurable (unit, start and target values that
        differ), time-bound (deadline in the future, within a year) and say why it matters.
        To retry safely after a timeout, send the same idempotency_key (1-128 characters of
        A-Z a-z 0-9 _ . : -, for example a UUID) with identical arguments: the goal is created
        once and the original result is returned. The same key with different arguments fails
        with CONFLICT. Fails with VALIDATION_FAILED listing what to fix (or for a malformed key),
        or NOT_FOUND for an unknown domain.
        """
        spec = GoalSpec(domain, title, unit, target_value, deadline, start_value, why)
        return service_factory(source).add_goal(spec, idempotency_key)

    @requires_scope(GOALS_READ)
    @report_errors
    def list_goals(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        status: GoalStatus | None = None,
        domain: str | None = None,
        include_archived: bool = False,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
        source: SourceArg = None,
    ) -> GoalListOut:
        """List the user's goals one page at a time, oldest first, optionally by status and domain.

        Archived goals are hidden unless include_archived is true; drafts (not yet formatted) are
        never listed. limit is 1 to 100 (default
        50). When next_cursor is not null, pass it back as cursor, with the same status, domain,
        include_archived and limit, to get the next page; null means the last page. A goal
        created while paging shows up only if it sorts after the cursor. Fails with
        VALIDATION_FAILED for a limit out of range or a cursor that did not come from this tool.
        """
        return service_factory(source).list_goals(status, domain, include_archived, limit, cursor)

    @requires_scope(GOALS_READ)
    @report_errors
    def get_goal(goal_id: str, source: SourceArg = None) -> GoalOut:
        """Get one goal by id.

        Fails with NOT_FOUND when it does not exist and GOAL_NOT_FORMATTED for a draft.
        """
        return service_factory(source).get_goal(goal_id)

    @requires_scope(GOALS_WRITE)
    @report_errors
    def update_goal(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        goal_id: str,
        title: str | None = None,
        unit: str | None = None,
        start_value: float | None = None,
        target_value: float | None = None,
        deadline: date | None = None,
        why: str | None = None,
        status: GoalStatus | None = None,
        expected_updated_at: datetime | None = None,
        source: SourceArg = None,
    ) -> GoalOut:
        """Change only the fields given; the result must still be a SMART goal.

        status may be set to active or paused. Pass expected_updated_at (the updated_at you last
        read, with its timezone) to avoid overwriting a change you have not seen: if the goal has
        changed, nothing is written and the call fails with CONFLICT. Fails with
        VALIDATION_FAILED (nothing to change, no longer SMART, or a timezone-less
        expected_updated_at), CONFLICT (archived, or changed meanwhile: reload and retry),
        GOAL_NOT_FORMATTED for a draft, or NOT_FOUND.
        """
        changes = GoalChanges(title, unit, start_value, target_value, deadline, why, status)
        return service_factory(source).update_goal(goal_id, changes, expected_updated_at)

    @requires_scope(GOALS_WRITE)
    @report_errors
    def archive_goal(
        goal_id: str, expected_updated_at: datetime | None = None, source: SourceArg = None
    ) -> GoalOut:
        """Retire a goal: it leaves listings, reports and reviews but its history is kept.

        Archiving is permanent in this version and safe to repeat. Pass expected_updated_at (the
        updated_at you last read, with its timezone) to fail with CONFLICT, writing nothing, if
        the goal changed since; it is ignored for a goal that is already archived. A draft fails
        with GOAL_NOT_FORMATTED. A timezone-less value fails with VALIDATION_FAILED.
        """
        return service_factory(source).archive_goal(goal_id, expected_updated_at)

    @requires_scope(GOALS_READ)
    @report_errors
    def check_smart(  # noqa: PLR0913, PLR0917 (flat tool arguments are the MCP input schema)
        domain: str,
        title: str,
        unit: str,
        target_value: float,
        deadline: date,
        why: str,
        start_value: float = 0.0,
        source: SourceArg = None,
    ) -> SmartCheckOut:
        """Check a proposed goal against SMART without saving it.

        Takes the same fields as create_goal. Returns is_smart and, per problem, the SMART
        dimension and what to fix, so the goal can be refined before create_goal. Fails with
        NOT_FOUND for an unknown domain.
        """
        spec = GoalSpec(domain, title, unit, target_value, deadline, start_value, why)
        return service_factory(source).check_smart(spec)

    @requires_scope(GOALS_READ)
    @report_errors
    def plan_milestones(
        goal_id: str, count: int = MILESTONE_COUNT, source: SourceArg = None
    ) -> MilestonePlanOut:
        """Propose evenly spaced milestones (dates and values) for an existing goal.

        The last milestone is the goal target. Nothing is stored. count is 1 to 12. Fails with
        VALIDATION_FAILED (bad count), NOT_FOUND, GOAL_NOT_FORMATTED for a draft, or CONFLICT
        for an archived goal.
        """
        return service_factory(source).plan_milestones(goal_id, count)

    add_tool(server, create_goal, annotations=_CREATE, guardrails=guardrails)
    add_tool(server, list_goals, annotations=_READ, guardrails=guardrails)
    add_tool(server, get_goal, annotations=_READ, guardrails=guardrails)
    add_tool(server, update_goal, annotations=_UPDATE, guardrails=guardrails)
    add_tool(server, archive_goal, annotations=_ARCHIVE, guardrails=guardrails)
    add_tool(server, check_smart, annotations=_READ, guardrails=guardrails)
    add_tool(server, plan_milestones, annotations=_READ, guardrails=guardrails)
