"""Reminder use-cases (T32): manage a user's reminders and hand out pull-side due nudges.

Everything is scoped to one user by the repository. Reminders created here always use the ``pull``
channel (push channels need destinations, T33); a due one is shown to the person the next time a
coaching session asks for nudges. Showing it *claims* it (T31 claim-then-send), so it is offered
once: a response lost in transit is not repeated, and ``next_due_at`` says when the next one is due.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import Final

from lifecoach.dto import (
    NudgeListOut,
    NudgeOut,
    ReminderItemOut,
    ReminderListOut,
)
from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.reminders import (
    Cadence,
    Frequency,
    Reminder,
    ReminderChannel,
    change_cadence,
    disable,
    enable,
    is_due,
    load_timezone,
    mark_sent,
    new_reminder,
)
from lifecoach.reminders import snooze as snooze_reminder
from lifecoach.reminders.models import DEFAULT_MESSAGE
from lifecoach.storage.base import utc_now
from lifecoach.storage.reminders import ReminderRepository

MAX_REMINDERS_PER_USER: Final = 25
MAX_NUDGES: Final = 10
DEFAULT_NUDGES: Final = 5
MAX_SNOOZE_MINUTES: Final = 30 * 24 * 60
MAX_NUDGES_PER_DAY: Final = 5  # reminders shown to the person in a rolling 24 hours
NUDGE_GAP: Final = timedelta(hours=2)  # no new batch sooner than this after the last one
_SCAN: Final = 100
_HHMM: Final = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d", re.ASCII)


def _time_of_day(text: str) -> time:
    if not _HHMM.fullmatch(text):
        raise ValidationFailedError(["at must be a 24-hour HH:MM time, for example 09:00."])
    return time(int(text[:2]), int(text[3:]))


def _describe(cadence: Cadence) -> str:
    """A short plain-language rule, for example ``weekly on 0,2 at 09:00 (every 2)``."""
    parts = [cadence.frequency.value]
    if cadence.weekdays:
        parts.append("on weekdays " + ",".join(str(d) for d in cadence.weekdays))
    if cadence.month_day is not None:
        parts.append(f"on day {cadence.month_day}")
    parts.append(f"at {cadence.at.strftime('%H:%M')}")
    if cadence.interval > 1:
        parts.append(f"every {cadence.interval}")
    return " ".join(parts)


def nudge_budget(last_sent: Iterable[datetime], now: datetime, limit: int) -> int:
    """How many due reminders may be shown now, given when each was last shown.

    Anti-spam: nothing is shown within :data:`NUDGE_GAP` of the newest send, and at most
    :data:`MAX_NUDGES_PER_DAY` are shown in a rolling 24 hours. ``last_sent`` holds one stamp per
    reminder, so a reminder shown twice in one day counts once: the daily cap is a lower bound.
    A stamp later than ``now`` (clock skew) still counts as a recent send, so the gap stays safe.
    """
    sent = list(last_sent)
    if sent and now - max(sent) < NUDGE_GAP:
        return 0
    recent = sum(1 for stamp in sent if now - stamp < timedelta(hours=24))
    return max(0, min(limit, MAX_NUDGES_PER_DAY - recent))


def _item(reminder: Reminder) -> ReminderItemOut:
    return ReminderItemOut(
        id=reminder.id,
        goal_id=reminder.goal_id,
        message=reminder.message_template,
        enabled=reminder.enabled,
        cadence=_describe(reminder.cadence),
        timezone=reminder.cadence.timezone,
        next_due_at=reminder.next_due_at,
        snooze_until=reminder.snooze_until,
        last_sent_at=reminder.last_sent_at,
        updated_at=reminder.updated_at,
    )


class ReminderService:
    """Reminder use-cases for the current user."""

    def __init__(
        self, repository: ReminderRepository, clock: Callable[[], datetime] = utc_now
    ) -> None:
        """Bind to one user's ``repository``; ``clock`` returns the aware current time."""
        self._repo = repository
        self._clock = clock

    def create(  # noqa: PLR0913 (each argument is one tool input)
        self,
        frequency: Frequency,
        at: str,
        *,
        weekdays: tuple[int, ...] = (),
        month_day: int | None = None,
        interval: int = 1,
        timezone: str | None = None,
        goal_id: str | None = None,
        message: str = DEFAULT_MESSAGE,
    ) -> ReminderItemOut:
        """Create a pull reminder; the timezone defaults to the user's own setting."""
        if len(self._repo.list_reminders()) >= MAX_REMINDERS_PER_USER:
            raise ValidationFailedError(
                [f"At most {MAX_REMINDERS_PER_USER} reminders per user; delete one first."]
            )
        now = self._clock()
        zone = timezone or self._repo.user_timezone()
        cadence = Cadence(
            frequency,
            _time_of_day(at),
            zone,
            now.astimezone(load_timezone(zone)).date(),
            interval=interval,
            weekdays=weekdays,
            month_day=month_day,
        )
        reminder = new_reminder(cadence, ReminderChannel.PULL, now, goal_id, message)
        return _item(self._repo.save_reminder(reminder))

    def list_reminders(self, goal_id: str | None = None) -> ReminderListOut:
        """The user's reminders, optionally for one goal."""
        return ReminderListOut(items=tuple(_item(r) for r in self._repo.list_reminders(goal_id)))

    def update(  # noqa: PLR0913 (each argument is one tool input)
        self,
        reminder_id: str,
        *,
        message: str | None = None,
        enabled: bool | None = None,
        frequency: Frequency | None = None,
        at: str | None = None,
        weekdays: tuple[int, ...] | None = None,
        month_day: int | None = None,
        interval: int | None = None,
        timezone: str | None = None,
        expected_updated_at: datetime | None = None,
    ) -> ReminderItemOut:
        """Change a reminder. ``frequency`` rebuilds the cadence; other fields merge over it."""
        current = self._get(reminder_id, expected_updated_at)
        now = self._clock()
        changed = current
        if message is not None:
            changed = replace(changed, message_template=message)
        cadence_given = any(
            value is not None for value in (frequency, at, weekdays, month_day, interval, timezone)
        )
        if cadence_given:
            changed = change_cadence(
                changed,
                self._merged(
                    current.cadence,
                    now,
                    frequency=frequency,
                    at=at,
                    weekdays=weekdays,
                    month_day=month_day,
                    interval=interval,
                    timezone=timezone,
                ),
                now,
            )
        if enabled is not None and enabled != changed.enabled:
            changed = enable(changed, now) if enabled else disable(changed)
        if changed == current:
            return _item(current)  # nothing to change: do not bump the version token
        return _item(self._repo.save_reminder(changed))

    def _merged(  # noqa: PLR0913
        self,
        old: Cadence,
        now: datetime,
        *,
        frequency: Frequency | None,
        at: str | None,
        weekdays: tuple[int, ...] | None,
        month_day: int | None,
        interval: int | None,
        timezone: str | None,
    ) -> Cadence:
        fresh = frequency is not None
        zone = timezone or old.timezone
        return Cadence(
            frequency or old.frequency,
            _time_of_day(at) if at is not None else old.at,
            zone,
            now.astimezone(load_timezone(zone)).date() if zone != old.timezone else old.starts_on,
            interval=interval if interval is not None else (1 if fresh else old.interval),
            weekdays=tuple(weekdays) if weekdays is not None else (() if fresh else old.weekdays),
            month_day=month_day if month_day is not None else (None if fresh else old.month_day),
        )

    def snooze(
        self, reminder_id: str, minutes: int, expected_updated_at: datetime | None = None
    ) -> ReminderItemOut:
        """Postpone an enabled reminder by ``minutes`` (1 minute to 30 days) from now."""
        if not 1 <= minutes <= MAX_SNOOZE_MINUTES:
            raise ValidationFailedError([f"minutes must be 1..{MAX_SNOOZE_MINUTES}."])
        current = self._get(reminder_id, expected_updated_at)
        now = self._clock()
        target = now + timedelta(minutes=minutes)
        if current.next_due_at is not None and target <= current.next_due_at:
            raise ValidationFailedError(
                ["A snooze must postpone the reminder, not bring it forward."]
            )
        postponed = snooze_reminder(current, target, now)
        return _item(self._repo.save_reminder(postponed))

    def delete(self, reminder_id: str) -> None:
        """Delete a reminder; ``NOT_FOUND`` when it is absent or not the user's."""
        self._repo.delete_reminder(reminder_id)

    def due_nudges(self, limit: int = DEFAULT_NUDGES) -> NudgeListOut:
        """Claim and return up to ``limit`` due pull reminders, within the anti-spam caps.

        Each reminder is returned only once. Due reminders beyond the caps stay due and are
        counted in ``held_back``; they show on a later call once the caps allow.
        """
        if not 1 <= limit <= MAX_NUDGES:
            raise ValidationFailedError([f"limit must be 1..{MAX_NUDGES}."])
        now = self._clock()
        budget = nudge_budget(
            (r.last_sent_at for r in self._repo.list_reminders() if r.last_sent_at), now, limit
        )
        # Counted within the scan window only; ``held_back`` is exact up to that window.
        due = [
            r
            for r in self._repo.list_due(now, _SCAN)
            if r.channel is ReminderChannel.PULL and is_due(r, now)
        ]
        nudges: list[NudgeOut] = []
        for reminder in due:
            if len(nudges) == budget:
                break
            try:
                claimed = self._repo.save_reminder(mark_sent(reminder, now))
            except (ConflictError, NotFoundError):
                continue  # another caller claimed it, or it was deleted meanwhile
            nudges.append(
                NudgeOut(
                    reminder_id=claimed.id,
                    goal_id=claimed.goal_id,
                    message=claimed.message_template,
                    was_due_at=reminder.next_due_at,  # type: ignore[arg-type]
                    next_due_at=claimed.next_due_at,
                )
            )
        return NudgeListOut(items=tuple(nudges), held_back=len(due) - len(nudges))

    def _get(self, reminder_id: str, expected: datetime | None) -> Reminder:
        reminder = self._repo.get_reminder(reminder_id)
        if reminder is None:
            raise NotFoundError(f"No reminder with id '{reminder_id}'")
        if expected is not None:
            if expected.utcoffset() is None:
                raise ValidationFailedError(["expected_updated_at must include a timezone."])
            if expected != reminder.updated_at:
                raise ConflictError(f"Reminder '{reminder_id}' was changed; reload and retry.")
        return reminder
