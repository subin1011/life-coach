"""Rate limiting and audit logging around every tool call.

:meth:`Guardrails.wrap` wraps a tool (already guarded by ``requires_scope`` / ``public_tool``) so
each call by an identified caller is (1) counted against that user's rate limit and (2) recorded in
the audit log with its outcome. The caller is the verified principal only. A call with no principal
is left to the tool's own authorization to refuse, and is neither counted nor audited because there
is no user to attribute it to. Refused calls (over the limit, missing scope) are audited too.
"""

from __future__ import annotations

import functools
import inspect
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import Token
from dataclasses import dataclass
from typing import Any, TypeVar

from lifecoach.audit import AuditEvent, AuditSink, outcome_of, record_safely
from lifecoach.auth.principal import Principal
from lifecoach.auth.scopes import request_principal_or_current
from lifecoach.errors import RateLimitedError, UnauthenticatedError
from lifecoach.observability import request_id_var
from lifecoach.ratelimit import RateLimiter

_log = logging.getLogger(__name__)
F = TypeVar("F", bound=Callable[..., Any])

ERASES_CALLER_ATTRIBUTE = "__lifecoach_erases_caller__"


def erases_caller(fn: F) -> F:
    """Mark a tool whose success deletes the caller's own user row (and with it, their audit rows).

    A successful call is then not audited: the row the audit entry would point at is gone, so the
    insert could only fail. A refused or failed call is audited as usual.
    """
    setattr(fn, ERASES_CALLER_ATTRIBUTE, True)
    return fn


@dataclass(frozen=True)
class Guardrails:
    """Per-user rate limit and audit sink applied to tool calls; either may be ``None``."""

    limiter: RateLimiter | None = None
    audit: AuditSink | None = None

    def wrap(self, fn: F) -> F:
        """``fn`` limited and audited; returned unchanged when neither is configured."""
        if self.limiter is None and self.audit is None:
            return fn
        if inspect.iscoroutinefunction(fn):
            return self._wrap_async(fn)
        return self._wrap_sync(fn)

    def _before(self, tool: str) -> tuple[Principal | None, str, Token[str | None]]:
        """Identify the caller and count the call; a refusal is audited and raised."""
        try:
            principal: Principal | None = request_principal_or_current()
        except UnauthenticatedError:
            principal = None
        request_id = uuid.uuid4().hex
        token = request_id_var.set(request_id)
        try:
            if principal is not None and self.limiter is not None:
                self.limiter.hit(principal.user_id)
        except Exception as error:
            self._after(principal, tool, request_id, error)
            request_id_var.reset(token)
            raise
        return principal, request_id, token

    def _after(  # noqa: PLR0913, PLR0917 (the call's context; one private call site each)
        self,
        principal: Principal | None,
        tool: str,
        request_id: str,
        error: Exception | None,
        erased: bool = False,
    ) -> None:
        """Audit the outcome for an identified caller.

        A repeated refusal inside one limit window is not audited again, so a client that keeps
        hammering cannot turn the limit into a stream of database writes. A successful call of an
        :func:`erases_caller` tool (``erased``) is not audited at all. Cancellation
        (``CancelledError``) is not an ``Exception``, so an abandoned call is not audited as a
        failure.
        """
        repeat = isinstance(error, RateLimitedError) and error.repeat
        if principal is not None and self.audit is not None and not repeat and not erased:
            event = AuditEvent(principal.user_id, tool, outcome_of(error), request_id)
            record_safely(self.audit, event)
        if erased and principal is not None and error is None:
            # The audit rows went with the user, so leave an operator trace (ids only, no content).
            _log.warning("erasure completed (user=%s request_id=%s)", principal.user_id, request_id)

    def _wrap_sync(self, fn: F) -> F:
        @functools.wraps(fn)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            principal, request_id, token = self._before(fn.__name__)
            try:
                try:
                    result = fn(*args, **kwargs)
                except Exception as error:
                    self._after(principal, fn.__name__, request_id, error)
                    raise
                self._after(principal, fn.__name__, request_id, None, _erases(fn))
                return result
            finally:
                request_id_var.reset(token)

        return wrapped  # type: ignore[return-value]

    def _wrap_async(self, fn: F) -> F:
        coroutine: Callable[..., Awaitable[Any]] = fn

        @functools.wraps(fn)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            principal, request_id, token = self._before(fn.__name__)
            try:
                try:
                    result = await coroutine(*args, **kwargs)
                except Exception as error:
                    self._after(principal, fn.__name__, request_id, error)
                    raise
                self._after(principal, fn.__name__, request_id, None, _erases(fn))
                return result
            finally:
                request_id_var.reset(token)

        return wrapped  # type: ignore[return-value]


def _erases(fn: Callable[..., Any]) -> bool:
    return bool(getattr(fn, ERASES_CALLER_ATTRIBUTE, False))
