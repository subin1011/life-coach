"""PostgreSQL dispatcher: claims due push reminders across users as ``lifecoach_dispatcher``.

The role is bound by Row Level Security like every other (migration 0004): it sees only enabled,
scheduled push-channel reminders and the destination columns of their owners, and may update only
scheduling columns. ``app.user_id`` is deliberately never set here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from datetime import datetime
from typing import Any

from sqlalchemy import Column, Row, Table, Text, Uuid, and_, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.errors import ValidationFailedError
from lifecoach.reminders import Reminder, ReminderChannel, mark_sent
from lifecoach.storage.base import next_version, utc_now
from lifecoach.storage.dispatch import Claim, DispatchRepository
from lifecoach.storage.postgres import _metadata
from lifecoach.storage.postgres_reminders import REMINDERS, _from_row

DISPATCHER_ROLE = "lifecoach_dispatcher"
MAX_CLAIM = 100

_LOG = logging.getLogger(__name__)

# Only the columns the dispatcher role may read (mirrors db/schema.sql).
DISPATCH_USERS = Table(
    "users",
    _metadata,
    Column("id", Uuid, primary_key=True),
    Column("email", Text),
    Column("webhook_url", Text),
    extend_existing=True,
)


class PostgresDispatchRepository(DispatchRepository):
    """Claims due reminders in one short transaction, so sending never holds a lock."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        clock: Callable[[], datetime] = utc_now,
        role: str = DISPATCHER_ROLE,
    ) -> None:
        """Bind to ``sessions``; no connection opens until the first claim."""
        self._sessions = sessions
        self._clock = clock
        self._role = role

    def claim_due(self, channels: Collection[ReminderChannel], limit: int) -> list[Claim]:
        """Claim due reminders; see :meth:`DispatchRepository.claim_due`."""
        if not 1 <= limit <= MAX_CLAIM:
            raise ValidationFailedError([f"limit must be 1..{MAX_CLAIM}."])
        names = sorted(channel.value for channel in channels)
        if not names:
            return []
        claims: list[Claim] = []
        with self._sessions.begin() as session:
            session.execute(select(func.set_config("role", self._role, True)))
            now = self._clock()
            rows = session.execute(
                select(REMINDERS, DISPATCH_USERS.c.email, DISPATCH_USERS.c.webhook_url)
                .join(DISPATCH_USERS, DISPATCH_USERS.c.id == REMINDERS.c.user_id)
                .where(
                    REMINDERS.c.enabled,
                    REMINDERS.c.next_due_at <= now,
                    REMINDERS.c.channel.in_(names),
                    # Without a destination nothing can be sent, so leave the occurrence unclaimed
                    # (it fires once the owner sets one) instead of burning it.
                    or_(
                        and_(REMINDERS.c.channel == "email", DISPATCH_USERS.c.email.is_not(None)),
                        and_(
                            REMINDERS.c.channel == "webhook",
                            DISPATCH_USERS.c.webhook_url.is_not(None),
                        ),
                    ),
                )
                .order_by(REMINDERS.c.next_due_at, REMINDERS.c.id)
                .limit(limit)
                .with_for_update(of=REMINDERS, skip_locked=True)
            ).all()
            for row in rows:
                claim = self._claim(session, row, now)
                if claim is not None:
                    claims.append(claim)
        return claims

    def _claim(self, session: Session, row: Row[Any], now: datetime) -> Claim | None:
        try:
            reminder = _from_row(row)
        except ValidationFailedError:
            _LOG.warning("Disabling reminder %s: stored cadence is unreadable.", row.id)
            self._write(session, row, {"enabled": False, "next_due_at": None}, now)
            return None
        sent = mark_sent(reminder, now)
        self._write(session, row, _scheduling(sent), now)
        return Claim(
            reminder_id=reminder.id,
            user_id=str(row.user_id),
            channel=reminder.channel,
            message=reminder.message_template,
            due_at=_due(reminder),
            claimed_at=now,
            goal_id=reminder.goal_id,
            email=row.email,
            webhook_url=row.webhook_url,
        )

    def _write(
        self, session: Session, row: Row[Any], values: dict[str, Any], now: datetime
    ) -> None:
        session.execute(
            update(REMINDERS)
            .where(REMINDERS.c.id == row.id)
            .values(updated_at=next_version(row.updated_at, now), **values)
        )


def _due(reminder: Reminder) -> datetime:
    assert reminder.next_due_at is not None  # an enabled reminder always has it
    return reminder.next_due_at


def _scheduling(sent: Reminder) -> dict[str, Any]:
    return {
        "snooze_until": sent.snooze_until,
        "next_due_at": sent.next_due_at,
        "last_sent_at": sent.last_sent_at,
    }
