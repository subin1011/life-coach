"""Storage contract. Implement this for Postgres without touching business logic."""

from __future__ import annotations

from abc import ABC, abstractmethod

from lifecoach.models import CheckIn, Goal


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
