"""Reminder storage port. Every method is scoped to one user; nothing here crosses tenants."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from lifecoach.reminders import Reminder


class ReminderRepository(ABC):
    """Persistence for one user's reminders (Postgres, or ``LocalReminderStore`` locally)."""

    @abstractmethod
    def save_reminder(self, reminder: Reminder) -> Reminder:
        """Create (``updated_at=None``) or update a reminder; returns it as stored.

        ``updated_at`` is the optimistic-concurrency token, exactly as for goals: a stale token, or
        creating an id that is taken, raises ``CONFLICT``; updating a missing reminder raises
        ``NOT_FOUND``; a ``goal_id`` that is not the caller's goal raises ``NOT_FOUND``.
        """

    @abstractmethod
    def get_reminder(self, reminder_id: str) -> Reminder | None:
        """One reminder, or ``None`` when absent or not the caller's."""

    @abstractmethod
    def list_reminders(self, goal_id: str | None = None) -> list[Reminder]:
        """The caller's reminders, newest first, optionally for one goal."""

    @abstractmethod
    def delete_reminder(self, reminder_id: str) -> None:
        """Delete a reminder; raises ``NOT_FOUND`` when absent or not the caller's."""

    @abstractmethod
    def list_due(self, now: datetime, limit: int = 50) -> list[Reminder]:
        """The caller's enabled reminders due at ``now``, earliest first (at most ``limit``)."""

    @abstractmethod
    def user_timezone(self) -> str:
        """The caller's configured IANA timezone (``users.timezone``), or ``UTC`` if unknown."""
