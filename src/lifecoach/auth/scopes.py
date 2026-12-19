"""OAuth scopes and tool-level authorization.

Scopes are the coarse permissions an identity provider can grant a client. Every MCP tool declares
exactly one required scope (or is explicitly public) with :func:`requires_scope` /
:func:`public_tool`, and :func:`lifecoach.mcp.server.add_tool` refuses a tool that declares
neither, so a new tool cannot ship unprotected by accident. The check runs inside the tool call,
on the principal of the verified bearer token, and fails closed: a missing token is
``UNAUTHENTICATED`` and a missing scope is ``FORBIDDEN``.

Scopes only gate *what kind* of action a client may take. Which user's data it touches is decided
solely by the token's subject (see ``principal.py`` and Row Level Security), never by a scope.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable
from typing import Any, Final, TypeVar

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.lowlevel.server import request_ctx

from lifecoach.auth.oauth import principal_from_access_token
from lifecoach.auth.principal import Principal, current_principal, principal_scope

GOALS_READ: Final = "goals:read"
GOALS_WRITE: Final = "goals:write"
PROGRESS_READ: Final = "progress:read"
PROGRESS_WRITE: Final = "progress:write"
REMINDERS_MANAGE: Final = "reminders:manage"
DATA_EXPORT: Final = "data:export"
DATA_DELETE: Final = "data:delete"

SCOPE_DESCRIPTIONS: Final[dict[str, str]] = {
    GOALS_READ: "View your goals, milestones and domains.",
    GOALS_WRITE: "Create, change and archive your goals and milestones.",
    PROGRESS_READ: "View your check-ins, progress and weekly reviews.",
    PROGRESS_WRITE: "Record check-ins.",
    REMINDERS_MANAGE: "View and change your reminders.",
    DATA_EXPORT: "Download a copy of all your data.",
    DATA_DELETE: "Permanently erase all your data.",
}
ALL_SCOPES: Final[frozenset[str]] = frozenset(SCOPE_DESCRIPTIONS)

SCOPE_ATTRIBUTE: Final = "__lifecoach_scope__"
PUBLIC: Final = ""  # marker value: needs no scope and touches no user data

F = TypeVar("F", bound=Callable[..., Any])


def _call_access_token() -> AccessToken | None:
    """The access token of the HTTP request carrying *this* call.

    In stateful streamable-HTTP the tool runs in the session's task, whose ``get_access_token()``
    contextvar still holds the token that opened the session. Scopes must come from the token on
    the call itself (a refreshed or down-scoped token takes effect at once), so read it from the
    request the SDK attached to this message, falling back to the contextvar.
    """
    context = request_ctx.get(None)
    user = getattr(getattr(context, "request", None), "user", None)
    per_call = getattr(user, "access_token", None)
    return per_call if per_call is not None else get_access_token()


def request_principal_or_current() -> Principal:
    """The caller: the verified bearer token's principal over HTTP, else the process principal.

    A bearer token always wins. The process principal (stdio, CLI) is only consulted when no token
    is present, and a token that did not resolve to a user is never downgraded to it.
    """
    access_token = _call_access_token()
    if access_token is not None:
        return principal_from_access_token(access_token)
    return current_principal()


def authorize(scope: str) -> Principal:
    """The current principal if it holds ``scope``; raises Unauthenticated/Forbidden otherwise."""
    principal = request_principal_or_current()
    principal.require_scope(scope)
    return principal


def _guard(fn: F, scope: str) -> F:
    """Wrap ``fn`` so it runs only for a principal holding ``scope``, as the current principal."""
    if inspect.iscoroutinefunction(fn):
        coroutine: Callable[..., Awaitable[Any]] = fn

        @functools.wraps(fn)
        async def guarded_async(*args: Any, **kwargs: Any) -> Any:
            with principal_scope(authorize(scope)):
                return await coroutine(*args, **kwargs)

        wrapper: Any = guarded_async
    else:

        @functools.wraps(fn)
        def guarded(*args: Any, **kwargs: Any) -> Any:
            with principal_scope(authorize(scope)):
                return fn(*args, **kwargs)

        wrapper = guarded
    setattr(wrapper, SCOPE_ATTRIBUTE, scope)
    return wrapper  # type: ignore[no-any-return]


def requires_scope(scope: str) -> Callable[[F], F]:
    """Decorator: the tool needs ``scope`` (one of :data:`ALL_SCOPES`)."""
    if scope not in ALL_SCOPES:
        raise ValueError(f"Unknown scope: {scope!r}.")
    return lambda fn: _guard(fn, scope)


def public_tool(fn: F) -> F:
    """Decorator: the tool needs no scope (the HTTP transport still demands a valid token).

    Only for tools that read nothing user-specific, such as ``ping``.
    """
    setattr(fn, SCOPE_ATTRIBUTE, PUBLIC)
    return fn


def declared_scope(fn: Callable[..., Any]) -> str | None:
    """The scope ``fn`` declared (``PUBLIC`` if none needed); ``None`` if it declared nothing."""
    declared = getattr(fn, SCOPE_ATTRIBUTE, None)
    return declared if isinstance(declared, str) else None
