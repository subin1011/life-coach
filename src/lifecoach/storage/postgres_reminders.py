"""PostgreSQL reminder repository, isolated per user by Row Level Security like the goal store."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, Column, DateTime, MetaData, Row, Table, Text, Uuid, delete, select
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.reminders import Cadence, Reminder, ReminderChannel, validate_timezone
from lifecoach.storage.base import next_version, utc_now
from lifecoach.storage.postgres import APP_ROLE, GOALS, USERS, user_transaction
from lifecoach.storage.registry import StoreOwner
from lifecoach.storage.reminders import ReminderRepository

_metadata = MetaData()

# Mirrors db/schema.sql; tests/test_postgres_reminders.py fails when the column names drift.
REMINDERS = Table(
    "reminders",
    _metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", Uuid, nullable=False),
    Column("goal_id", Text),
    Column("channel", Text, nullable=False),
    Column("cadence", JSONB, nullable=False),
    Column("message_template", Text, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("snooze_until", DateTime(timezone=True)),
    Column("next_due_at", DateTime(timezone=True)),
    Column("last_sent_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

_LOG = logging.getLogger(__name__)
_MAX_LIMIT = 100
_GOAL_FK = "reminders_goal_owner_fkey"


DEFAULT_TIMEZONE = "UTC"


def _parse_id(reminder_id: str) -> UUID:
    try:
        return UUID(reminder_id)
    except ValueError:
        raise ValidationFailedError(["Reminder ids are UUIDs."]) from None


class PostgresReminderRepository(ReminderRepository):
    """One user's reminders in PostgreSQL."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        user_id: UUID,
        clock: Callable[[], datetime] = utc_now,
        role: str = APP_ROLE,
    ) -> None:
        """Bind to ``sessions`` for ``user_id``; no connection opens until the first call."""
        self._sessions = sessions
        self._user_id = user_id
        self._clock = clock
        self._role = role

    def save_reminder(self, reminder: Reminder) -> Reminder:
        """Create or update under a row lock; see :meth:`ReminderRepository.save_reminder`."""
        reminder = replace(reminder, id=str(_parse_id(reminder.id)))
        reminder_id = UUID(reminder.id)
        try:
            with user_transaction(self._sessions, self._user_id, self._role) as session:
                return self._save(session, reminder, reminder_id)
        except IntegrityError as error:
            # The goal vanished between the ownership check and the insert (the composite FK).
            if reminder.goal_id is None or _GOAL_FK not in str(error.orig):
                raise
            raise NotFoundError(f"No goal with id '{reminder.goal_id}'") from None

    def _save(self, session: Session, reminder: Reminder, reminder_id: UUID) -> Reminder:
        if reminder.goal_id is not None and not self._owns_goal(session, reminder.goal_id):
            raise NotFoundError(f"No goal with id '{reminder.goal_id}'")
        scope = (REMINDERS.c.id == reminder_id, REMINDERS.c.user_id == self._user_id)
        stored = session.execute(
            select(REMINDERS.c.updated_at).where(*scope).with_for_update()
        ).scalar_one_or_none()
        if stored is None and reminder.updated_at is not None:
            raise NotFoundError(f"No reminder with id '{reminder.id}'")
        if stored is not None and stored != reminder.updated_at:
            raise ConflictError(f"Reminder '{reminder.id}' was changed or already exists.")
        now = self._clock()
        version = next_version(stored, now)
        values = _values(reminder, version)
        if stored is not None:
            session.execute(sql_update(REMINDERS).where(*scope).values(**values))
            return replace(reminder, updated_at=version)
        inserted = session.execute(
            pg_insert(REMINDERS)
            .values(id=reminder_id, user_id=self._user_id, created_at=now, **values)
            .on_conflict_do_nothing(index_elements=[REMINDERS.c.id])
            .returning(REMINDERS.c.id)
        ).first()
        if inserted is None:  # an id that belongs to someone else looks like our own clash
            raise ConflictError(f"Reminder '{reminder.id}' was changed or already exists.")
        return replace(reminder, created_at=now, updated_at=version)

    def _owns_goal(self, session: Session, goal_id: str) -> bool:
        return (
            session.execute(
                select(GOALS.c.id).where(GOALS.c.id == goal_id, GOALS.c.user_id == self._user_id)
            ).first()
            is not None
        )

    def get_reminder(self, reminder_id: str) -> Reminder | None:
        """One reminder by id (and owner), or ``None``."""
        key = _parse_id(reminder_id)
        with user_transaction(self._sessions, self._user_id, self._role) as session:
            row = session.execute(
                select(REMINDERS).where(REMINDERS.c.id == key, REMINDERS.c.user_id == self._user_id)
            ).first()
        return None if row is None else _from_row(row)

    def list_reminders(self, goal_id: str | None = None) -> list[Reminder]:
        """The user's reminders, newest update first."""
        statement = select(REMINDERS).where(REMINDERS.c.user_id == self._user_id)
        if goal_id is not None:
            statement = statement.where(REMINDERS.c.goal_id == goal_id)
        with user_transaction(self._sessions, self._user_id, self._role) as session:
            rows = session.execute(
                statement.order_by(REMINDERS.c.updated_at.desc(), REMINDERS.c.id.desc())
            ).all()
        return _readable(rows)

    def delete_reminder(self, reminder_id: str) -> None:
        """Delete one reminder; ``NOT_FOUND`` when it is absent or someone else's."""
        key = _parse_id(reminder_id)
        with user_transaction(self._sessions, self._user_id, self._role) as session:
            deleted = session.execute(
                delete(REMINDERS)
                .where(REMINDERS.c.id == key, REMINDERS.c.user_id == self._user_id)
                .returning(REMINDERS.c.id)
            ).first()
        if deleted is None:
            raise NotFoundError(f"No reminder with id '{reminder_id}'")

    def user_timezone(self) -> str:
        """The user's ``users.timezone``; ``UTC`` when the row is hidden or the zone is unknown."""
        with user_transaction(self._sessions, self._user_id, self._role) as session:
            stored = session.execute(
                select(USERS.c.timezone).where(USERS.c.id == self._user_id)
            ).scalar_one_or_none()
        try:
            return validate_timezone(stored or "")
        except ValidationFailedError:
            return DEFAULT_TIMEZONE

    def list_due(self, now: datetime, limit: int = 50) -> list[Reminder]:
        """Enabled reminders with ``next_due_at <= now``, earliest first (uses the due index)."""
        if now.utcoffset() is None:
            raise ValidationFailedError(["now must include a timezone."])
        if not 1 <= limit <= _MAX_LIMIT:
            raise ValidationFailedError([f"limit must be 1..{_MAX_LIMIT}."])
        with user_transaction(self._sessions, self._user_id, self._role) as session:
            rows = session.execute(
                select(REMINDERS)
                .where(
                    REMINDERS.c.user_id == self._user_id,
                    REMINDERS.c.enabled,
                    REMINDERS.c.next_due_at <= now,
                )
                .order_by(REMINDERS.c.next_due_at, REMINDERS.c.id)
                .limit(limit)
            ).all()
        return _readable(rows)


def _readable(rows: Sequence[Row[tuple[object, ...]]]) -> list[Reminder]:
    """Parse rows, skipping (and logging the id of) one whose stored cadence no longer parses.

    One unreadable row must not hide or block the user's other reminders.
    """
    reminders: list[Reminder] = []
    for row in rows:
        try:
            reminders.append(_from_row(row))
        except ValidationFailedError:
            _LOG.warning("Skipping reminder %s: stored cadence is unreadable.", row.id)
    return reminders


def _values(reminder: Reminder, version: datetime) -> dict[str, Any]:
    return {
        "goal_id": reminder.goal_id,
        "channel": reminder.channel.value,
        "cadence": reminder.cadence.to_document(),
        "message_template": reminder.message_template,
        "enabled": reminder.enabled,
        "snooze_until": reminder.snooze_until,
        "next_due_at": reminder.next_due_at,
        "last_sent_at": reminder.last_sent_at,
        "updated_at": version,
    }


def _from_row(row: Row[tuple[object, ...]]) -> Reminder:
    return Reminder(
        id=str(row.id),
        channel=ReminderChannel(row.channel),
        cadence=Cadence.from_document(row.cadence),
        goal_id=row.goal_id,
        message_template=row.message_template,
        enabled=row.enabled,
        snooze_until=row.snooze_until,
        next_due_at=row.next_due_at,
        last_sent_at=row.last_sent_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def reminder_factory(
    sessions: sessionmaker[Session],
) -> Callable[[StoreOwner], ReminderRepository]:
    """Factory for the cloud store: one :class:`PostgresReminderRepository` per owner."""

    def build(owner: StoreOwner) -> ReminderRepository:
        try:
            user_id = UUID(owner.user_id)
        except ValueError:
            raise ValidationFailedError(["The cloud store needs a UUID user id."]) from None
        return PostgresReminderRepository(sessions, user_id)

    return build
