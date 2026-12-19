"""Storage contract. Implement this for Postgres without touching business logic."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone

from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.models import CheckIn, Goal

_SAFE_USER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def validate_user_id(user_id: str) -> str:
    """Return ``user_id`` if it is safe to use in a path or key, else raise.

    Raises :class:`ValidationFailedError` for anything that is not 1-128 letters, digits,
    ``_`` or ``-`` (so it can never escape its folder).
    """
    if not _SAFE_USER_ID.fullmatch(user_id):
        raise ValidationFailedError(["user_id must be 1-128 letters, digits, '_' or '-'."])
    return user_id


def utc_now() -> datetime:
    """Current time as an aware UTC datetime (the default repository clock)."""
    return datetime.now(timezone.utc)


def next_version(previous: datetime | None, now: datetime) -> datetime:
    """Version token for a write made at ``now`` over a row last written at ``previous``.

    Strictly greater than ``previous`` even when the clock is coarse or frozen, so two writes can
    never share a token and a stale writer is always detectable. Microsecond resolution is what
    both PostgreSQL and ISO-8601 round-trip.
    """
    if previous is None or now > previous:
        return now
    return previous + timedelta(microseconds=1)


def check_version(
    goal_id: str, *, exists: bool, stored: datetime | None, expected: datetime | None
) -> None:
    """Enforce the optimistic-concurrency contract of :meth:`Repository.save_goal`.

    ``expected`` is the ``updated_at`` the caller last read (``None`` when creating). Raises
    :class:`NotFoundError` when updating a goal that does not exist and :class:`ConflictError`
    when the stored version differs (a stale update, or creating an id that is taken).
    """
    if not exists:
        if expected is not None:
            raise NotFoundError(f"No goal with id '{goal_id}'")
        return
    if stored != expected:
        raise ConflictError(f"Goal '{goal_id}' was changed or already exists; reload and retry.")


class Repository(ABC):
    """Persistence port, scoped to one user.

    Each store stamps its own provenance: a goal read back reports the ``source`` of the store
    it lives in, and ``updated_at`` is the store-assigned version token.
    """

    @abstractmethod
    def save_goal(self, goal: Goal) -> Goal:
        """Create or update a goal and return it as stored (new ``updated_at``, own ``source``).

        ``goal.updated_at`` is the version the caller last read, or ``None`` to create. Raises
        :class:`NotFoundError` when it names a goal that does not exist and
        :class:`ConflictError` when the stored version differs (stale update, id already taken).
        """

    @abstractmethod
    def list_goals(self) -> list[Goal]:
        """All goals, oldest first (creation order; ULID ids sort by creation time)."""

    @abstractmethod
    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in. Raises :class:`NotFoundError` when the goal does not exist.

        The local store also raises :class:`GoalNotFormattedError` for a draft; the service layer
        gates on state for every store.
        """

    @abstractmethod
    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        """Check-ins in chronological order, optionally for one goal."""
