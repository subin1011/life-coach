"""MCP resources: read-only context for a host to attach (T17).

Each resource is a thin adapter over a :class:`CoachService` use-case that declares its scope the
same way tools do (``requires_scope`` / ``public_tool``), so a client sees only what its token
allows. A failed read raises ``ValueError`` whose message contains the ``ErrorOut`` JSON; the SDK
wraps that message, so clients locate the JSON inside it.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.resources import FunctionResource
from pydantic import TypeAdapter

from lifecoach.auth.scopes import GOALS_READ, PROGRESS_READ, declared_scope, public_tool
from lifecoach.auth.scopes import requires_scope as _requires_scope
from lifecoach.dto import DomainOut, error_out
from lifecoach.errors import CoachError
from lifecoach.mcp.goal_tools import ServiceFactory
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.guidance import SMART_GUIDE

_log = logging.getLogger(__name__)
JSON = "application/json"
MARKDOWN = "text/markdown"
_DOMAINS = TypeAdapter(list[DomainOut])
F = TypeVar("F", bound=Callable[..., Any])


def report_resource_errors(fn: F) -> F:
    """Turn a :class:`CoachError` into a ``ValueError`` carrying the ``ErrorOut`` JSON."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except CoachError as error:
            raise ValueError(error_out(error).model_dump_json()) from error
        except Exception as error:  # noqa: BLE001 (never leak driver or SQL details to a client)
            _log.exception("Unexpected failure reading resource %s", fn.__name__)
            raise ValueError("Internal error; the failure was logged on the server.") from error

    return wrapper  # type: ignore[return-value]


def _guarded(fn: F, guardrails: Guardrails | None) -> F:
    """``fn`` limited and audited, with every failure (scope, rate limit, use-case) as ``ErrorOut``.

    ``report_resource_errors`` is outermost so authorization and rate-limit refusals carry their
    stable code too. Name and signature are kept, which the SDK needs for URI template parameters.
    """
    return report_resource_errors((guardrails or Guardrails()).wrap(fn))


def _require_declared(fn: Callable[..., Any]) -> None:
    if declared_scope(fn) is None:
        raise ValueError(f"Resource {fn.__name__!r} must declare its scope.")


def register_guide(server: FastMCP) -> None:
    """Register the public, static SMART guide resource."""

    @public_tool
    def smart_guide() -> str:
        """How to shape a goal into SMART form and break it into milestones."""
        return SMART_GUIDE

    # Static public text: neither rate-limited nor audited, like the prompts.
    _require_declared(smart_guide)
    server.add_resource(
        FunctionResource.from_function(
            smart_guide,
            uri="lifecoach://guide/smart",
            name="smart_guide",
            title="SMART goal guide",
            description=smart_guide.__doc__,
            mime_type=MARKDOWN,
        )
    )


def register_resources(
    server: FastMCP, service_factory: ServiceFactory, guardrails: Guardrails | None = None
) -> None:
    """Register the user-data resources and templates on ``server``."""

    @_requires_scope(GOALS_READ)
    def domains() -> str:
        """The configured life domains, with their metrics and review prompts."""
        return _DOMAINS.dump_json(service_factory().domains()).decode()

    @_requires_scope(GOALS_READ)
    def goals() -> str:
        """The user's active and paused goals, oldest first (archived goals and drafts left out)."""
        return service_factory().list_goals().model_dump_json()

    @_requires_scope(GOALS_READ)
    def goal(goal_id: str) -> str:
        """One goal by id (a draft fails with GOAL_NOT_FORMATTED)."""
        return service_factory().get_goal(goal_id).model_dump_json()

    @_requires_scope(PROGRESS_READ)
    def progress(goal_id: str) -> str:
        """Where one goal stands today: latest value, percent complete, pace, next milestone."""
        return service_factory().progress(goal_id).model_dump_json()

    statics: list[tuple[Callable[[], str], str, str]] = [
        (domains, "lifecoach://domains", "Life domains"),
        (goals, "lifecoach://goals", "My goals"),
    ]
    for fn, uri, title in statics:
        _require_declared(fn)
        server.add_resource(
            FunctionResource.from_function(
                _guarded(fn, guardrails),
                uri=uri,
                name=fn.__name__,
                title=title,
                description=fn.__doc__,
                mime_type=JSON,
            )
        )
    templates: list[tuple[Callable[[str], str], str, str]] = [
        (goal, "lifecoach://goals/{goal_id}", "A goal"),
        (progress, "lifecoach://progress/{goal_id}", "Progress on a goal"),
    ]
    for tfn, turi, ttitle in templates:
        _require_declared(tfn)
        server._resource_manager.add_template(  # noqa: SLF001 (mcp 1.30: no public template API)
            _guarded(tfn, guardrails),
            uri_template=turi,
            name=tfn.__name__,
            title=ttitle,
            description=tfn.__doc__,
            mime_type=JSON,
        )
