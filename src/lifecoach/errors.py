"""Stable error taxonomy shared by the service, CLI, API and MCP layers.

Codes are a public contract: never rename or reuse one, only add.
"""

from __future__ import annotations

from enum import Enum
from typing import ClassVar


class ErrorCode(str, Enum):
    """Stable machine codes for failed use-cases (documented in docs/ERRORS.md)."""

    GOAL_NOT_FORMATTED = "GOAL_NOT_FORMATTED"
    NOT_FOUND = "NOT_FOUND"
    FORBIDDEN = "FORBIDDEN"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    RATE_LIMITED = "RATE_LIMITED"
    CONFLICT = "CONFLICT"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    STORE_NOT_CONFIGURED = "STORE_NOT_CONFIGURED"
    SOURCE_REQUIRED = "SOURCE_REQUIRED"


class CoachError(Exception):
    """Base class: every subclass binds exactly one :class:`ErrorCode`."""

    code: ClassVar[ErrorCode]

    def __init__(self, message: str, issues: list[str] | None = None) -> None:
        """Keep a human message and optional per-problem details."""
        super().__init__(message)
        self.message = message
        self.issues = list(issues or [])


class GoalNotFormattedError(CoachError):
    """The goal has not passed the formatter (state is not ``formatted``)."""

    code = ErrorCode.GOAL_NOT_FORMATTED


class NotFoundError(CoachError):
    """A goal, domain or other entity does not exist (or is not visible to the caller)."""

    code = ErrorCode.NOT_FOUND


class ForbiddenError(CoachError):
    """The caller is authenticated but not allowed to do this."""

    code = ErrorCode.FORBIDDEN


class ValidationFailedError(CoachError):
    """Input failed validation, for example a goal that is not SMART.

    Unlike the other errors it is built from the list of issues (the message is derived).
    """

    code = ErrorCode.VALIDATION_FAILED

    def __init__(self, issues: list[str]) -> None:
        """Join the issues into the message and keep them as details."""
        super().__init__("; ".join(issues), issues)


class RateLimitedError(CoachError):
    """The caller exceeded a usage limit; ``retry_after_seconds`` says when to try again."""

    code = ErrorCode.RATE_LIMITED

    def __init__(
        self,
        message: str,
        issues: list[str] | None = None,
        *,
        retry_after_seconds: int | None = None,
        repeat: bool = False,
    ) -> None:
        """Keep the message, optional details, a retry hint and whether this repeats a refusal."""
        super().__init__(message, issues)
        self.retry_after_seconds = retry_after_seconds
        self.repeat = repeat  # True for a further refusal in the same window (audit once)


class ConflictError(CoachError):
    """The write conflicts with the current state (stale version, duplicate)."""

    code = ErrorCode.CONFLICT


class UnauthenticatedError(CoachError):
    """No valid credentials were supplied."""

    code = ErrorCode.UNAUTHENTICATED


class StoreNotConfiguredError(CoachError):
    """The requested goal store (for example cloud) has no backend configured."""

    code = ErrorCode.STORE_NOT_CONFIGURED


class SourceRequiredError(CoachError):
    """More than one store is configured and neither the call nor a preference picked one."""

    code = ErrorCode.SOURCE_REQUIRED
