"""Local reminder store: reminders for local-only goals, kept in ``reminders.json`` on this machine.

Reminders are content-free (ADR D6): ids, cadence, channel and a short plain template, never goal
text. Nothing here touches the network. Only the pull-style channels are accepted, because email
and webhook delivery needs the cloud push worker and would mean uploading the reminder.

The file lives beside ``goals.json`` and uses the same atomic, locked, backed-up writes (and the
same lock) through :class:`LocalGoalStore`. This store is stricter than the Postgres adapter: it
refuses push channels and reminders on draft goals, so callers must not assume a channel valid on
one store is valid on the other.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from lifecoach.errors import (
    ConflictError,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.models import GoalState
from lifecoach.reminders import Cadence, Reminder, ReminderChannel, validate_timezone
from lifecoach.storage.base import next_version, utc_now, validate_user_id
from lifecoach.storage.local_store import REMINDERS_FILE, LocalGoalStore
from lifecoach.storage.registry import StoreOwner
from lifecoach.storage.reminders import ReminderRepository

LOCAL_CHANNELS = frozenset({ReminderChannel.PULL, ReminderChannel.ICS})
_MAX_LIMIT = 100
_LOG = logging.getLogger(__name__)
_LOCALTIME = Path("/etc/localtime")
_ZONEINFO = "zoneinfo/"


def system_timezone(env: str | None = None, localtime: Path = _LOCALTIME) -> str:
    """This machine's IANA timezone: ``TZ`` if valid, else the ``/etc/localtime`` link, else UTC."""
    candidates = [os.environ.get("TZ", "") if env is None else env]
    candidates.append(str(localtime.resolve()).partition(_ZONEINFO)[2])
    for name in candidates:
        try:
            return validate_timezone(name)
        except ValidationFailedError:
            continue
    return "UTC"


def _parse_id(reminder_id: str) -> str:
    try:
        return str(UUID(reminder_id))
    except ValueError:
        raise ValidationFailedError(["Reminder ids are UUIDs."]) from None


def _loggable_id(row: dict[str, Any]) -> str:
    """The row's id when it is a canonical UUID, else a placeholder (never arbitrary file text)."""
    try:
        return _parse_id(row["id"])
    except (KeyError, ValidationFailedError, AttributeError):
        return "<invalid id>"


def _stamp(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _moment(value: Any) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _to_row(reminder: Reminder) -> dict[str, Any]:
    return {
        "id": reminder.id,
        "goal_id": reminder.goal_id,
        "channel": reminder.channel.value,
        "cadence": reminder.cadence.to_document(),
        "message_template": reminder.message_template,
        "enabled": reminder.enabled,
        "snooze_until": _stamp(reminder.snooze_until),
        "next_due_at": _stamp(reminder.next_due_at),
        "last_sent_at": _stamp(reminder.last_sent_at),
        "created_at": _stamp(reminder.created_at),
        "updated_at": _stamp(reminder.updated_at),
    }


def _from_row(row: dict[str, Any]) -> Reminder:
    """Parse one row; raises :class:`ValidationFailedError` when it is unreadable or not local."""
    try:
        if type(row["enabled"]) is not bool or not isinstance(row["id"], str):
            raise ValueError("bad field type")
        if _parse_id(row["id"]) != row["id"]:
            raise ValueError("bad field type")
        if row["updated_at"] is None or row["created_at"] is None:
            raise ValueError("missing version")
        if row["goal_id"] is not None and not isinstance(row["goal_id"], str):
            raise ValueError("bad field type")
        channel = ReminderChannel(row["channel"])
        if channel not in LOCAL_CHANNELS:
            raise ValidationFailedError([f"Channel '{channel.value}' is not local."])
        return Reminder(
            id=row["id"],
            channel=channel,
            cadence=Cadence.from_document(row["cadence"]),
            goal_id=row["goal_id"],
            message_template=row["message_template"],
            enabled=row["enabled"],
            snooze_until=_moment(row["snooze_until"]),
            next_due_at=_moment(row["next_due_at"]),
            last_sent_at=_moment(row["last_sent_at"]),
            created_at=_moment(row["created_at"]),
            updated_at=_moment(row["updated_at"]),
        )
    except (KeyError, ValueError, TypeError) as error:
        raise ValidationFailedError(["A stored reminder is not readable."]) from error


class LocalReminderStore(ReminderRepository):
    """One local user's reminders, stored as ``reminders.json``."""

    def __init__(
        self,
        goals: LocalGoalStore,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """Bind to the goal store whose folder, lock and goals this store shares."""
        self._goals = goals
        self._clock = clock

    def save_reminder(self, reminder: Reminder) -> Reminder:
        """Create or update under the store lock; see :meth:`ReminderRepository.save_reminder`.

        A new reminder, or one whose ``goal_id`` changes, must point at a formatted local goal. An
        update that keeps its goal is not re-checked, so archiving a goal never blocks its reminder.
        """
        reminder = replace(reminder, id=_parse_id(reminder.id))
        if reminder.channel not in LOCAL_CHANNELS:
            raise ValidationFailedError(
                ["Local reminders support only the 'pull' and 'ics' channels."]
            )
        with self._goals.file_lock():
            rows = self._goals.read_file_rows(REMINDERS_FILE)
            index = next((i for i, r in enumerate(rows) if r.get("id") == reminder.id), None)
            stored = None if index is None else self._readable_row(rows[index])
            if stored is None and reminder.updated_at is not None and index is None:
                raise NotFoundError(f"No reminder with id '{reminder.id}'")
            if index is not None and (stored is None or stored.updated_at != reminder.updated_at):
                raise ConflictError(f"Reminder '{reminder.id}' was changed or already exists.")
            if reminder.goal_id is not None and (
                stored is None or stored.goal_id != reminder.goal_id
            ):
                self._check_goal(reminder.goal_id)
            now = self._clock()
            version = next_version(None if stored is None else stored.updated_at, now)
            saved = replace(
                reminder,
                created_at=now if stored is None else stored.created_at,
                updated_at=version,
            )
            if index is None:
                rows.append(_to_row(saved))
            else:
                rows[index] = _to_row(saved)
            self._goals.write_file_rows(REMINDERS_FILE, rows)
            return saved

    @staticmethod
    def _readable_row(row: dict[str, Any]) -> Reminder | None:
        try:
            return _from_row(row)
        except ValidationFailedError:
            return None

    def _check_goal(self, goal_id: str) -> None:
        goal = self._goals.get(goal_id)  # unlocked read: the caller already holds the lock
        if goal is None:
            raise NotFoundError(f"No goal with id '{goal_id}'")
        if goal.state is GoalState.DRAFT:
            raise GoalNotFormattedError(f"Goal '{goal_id}' is still a draft.")

    def get_reminder(self, reminder_id: str) -> Reminder | None:
        """One reminder by id, or ``None``. Raises when its stored row is unreadable."""
        key = _parse_id(reminder_id)
        row = next(
            (r for r in self._goals.read_file_rows(REMINDERS_FILE) if r.get("id") == key), None
        )
        return None if row is None else _from_row(row)

    def list_reminders(self, goal_id: str | None = None) -> list[Reminder]:
        """The reminders, newest update first, optionally for one goal."""
        found = [r for r in self._all() if goal_id is None or r.goal_id == goal_id]
        return sorted(found, key=lambda r: (r.updated_at, r.id), reverse=True)

    def delete_reminder(self, reminder_id: str) -> None:
        """Delete one reminder; ``NOT_FOUND`` when absent."""
        key = _parse_id(reminder_id)
        with self._goals.file_lock():
            rows = self._goals.read_file_rows(REMINDERS_FILE)
            kept = [r for r in rows if r.get("id") != key]
            if len(kept) == len(rows):
                raise NotFoundError(f"No reminder with id '{reminder_id}'")
            self._goals.write_file_rows(REMINDERS_FILE, kept)

    def user_timezone(self) -> str:
        """The machine's timezone (a local install has one user and no ``users`` row)."""
        return system_timezone()

    def list_due(self, now: datetime, limit: int = 50) -> list[Reminder]:
        """Enabled reminders with ``next_due_at <= now``, earliest first (at most ``limit``)."""
        if now.utcoffset() is None:
            raise ValidationFailedError(["now must include a timezone."])
        if not 1 <= limit <= _MAX_LIMIT:
            raise ValidationFailedError([f"limit must be 1..{_MAX_LIMIT}."])
        due = [
            r
            for r in self._all()
            if r.enabled and r.next_due_at is not None and r.next_due_at <= now
        ]
        return sorted(due, key=lambda r: (r.next_due_at, r.id))[:limit]

    def _all(self) -> list[Reminder]:
        """Every readable reminder; an unreadable row is skipped and logged by id only."""
        reminders: list[Reminder] = []
        for row in self._goals.read_file_rows(REMINDERS_FILE):
            try:
                reminders.append(_from_row(row))
            except ValidationFailedError:
                _LOG.warning("Skipping reminder %s: stored row is unreadable.", _loggable_id(row))
        return reminders


def local_reminder_factory(root: Path) -> Callable[[StoreOwner], ReminderRepository]:
    """Factory for the local store: one :class:`LocalReminderStore` per owner under ``root``."""

    def build(owner: StoreOwner) -> ReminderRepository:
        validate_user_id(owner.user_id)
        return LocalReminderStore(LocalGoalStore(root, owner.user_id))

    return build


__all__ = ["LOCAL_CHANNELS", "LocalReminderStore", "local_reminder_factory", "system_timezone"]
