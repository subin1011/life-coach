"""Storage contract. Implement this for Postgres without touching business logic."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

from lifecoach.errors import ValidationFailedError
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


class Repository(ABC):
    """Persistence port, scoped to one user."""

    @abstractmethod
    def save_goal(self, goal: Goal) -> None:
        """Insert or update a goal by id."""

    @abstractmethod
    def list_goals(self) -> list[Goal]:
        """All goals, oldest first."""

    @abstractmethod
    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in."""

    @abstractmethod
    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        """Check-ins in chronological order, optionally for one goal."""
