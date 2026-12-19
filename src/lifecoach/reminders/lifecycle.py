"""Pure reminder state transitions. ``now`` is always passed in; nothing here reads a clock.

Delivery contract for T33: *claim, then send*. Save ``mark_sent(reminder, now)`` with the
optimistic token first; only the writer whose save succeeds sends, so a double-dispatch loses with
CONFLICT (at-most-once). Missed occurrences are skipped, never replayed, so downtime cannot flood.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from lifecoach.errors import ValidationFailedError
from lifecoach.reminders.cadence import Cadence, next_occurrence
from lifecoach.reminders.models import (
    DEFAULT_MESSAGE,
    Reminder,
    ReminderChannel,
    new_reminder_id,
)

MAX_SNOOZE = timedelta(days=30)


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValidationFailedError(["Times must include a timezone."])
    return moment.astimezone(timezone.utc)


def new_reminder(
    cadence: Cadence,
    channel: ReminderChannel,
    now: datetime,
    goal_id: str | None = None,
    message_template: str = DEFAULT_MESSAGE,
) -> Reminder:
    """A new enabled reminder, due at the first occurrence after ``now``."""
    return Reminder(
        id=new_reminder_id(),
        channel=channel,
        cadence=cadence,
        goal_id=goal_id,
        message_template=message_template,
        next_due_at=next_occurrence(cadence, _utc(now)),
    )


def is_due(reminder: Reminder, now: datetime) -> bool:
    """Whether the reminder is enabled and its due time has been reached."""
    return (
        reminder.enabled and reminder.next_due_at is not None and reminder.next_due_at <= _utc(now)
    )


def mark_sent(reminder: Reminder, now: datetime) -> Reminder:
    """Record a send at ``now`` and jump to the next occurrence after ``now``."""
    if not reminder.enabled:
        raise ValidationFailedError(["A disabled reminder cannot be sent."])
    moment = _utc(now)
    return replace(
        reminder,
        last_sent_at=moment,
        snooze_until=None,
        next_due_at=next_occurrence(reminder.cadence, moment),
    )


def snooze(reminder: Reminder, until: datetime, now: datetime) -> Reminder:
    """Postpone an enabled reminder to ``until`` (in the future, at most 30 days away)."""
    if not reminder.enabled:
        raise ValidationFailedError(["A disabled reminder cannot be snoozed."])
    moment, target = _utc(now), _utc(until)
    if not moment < target <= moment + MAX_SNOOZE:
        raise ValidationFailedError(["until must be in the future and within 30 days."])
    return replace(reminder, snooze_until=target, next_due_at=target)


def disable(reminder: Reminder) -> Reminder:
    """Stop the reminder; it keeps its cadence and can be enabled again."""
    return replace(reminder, enabled=False, snooze_until=None, next_due_at=None)


def enable(reminder: Reminder, now: datetime) -> Reminder:
    """Turn the reminder on, due at the next occurrence after ``now``."""
    return replace(
        reminder,
        enabled=True,
        snooze_until=None,
        next_due_at=next_occurrence(reminder.cadence, _utc(now)),
    )


def change_cadence(reminder: Reminder, cadence: Cadence, now: datetime) -> Reminder:
    """Swap the cadence (for example after a timezone move); an enabled reminder is rescheduled."""
    changed = replace(reminder, cadence=cadence, snooze_until=None)
    return enable(changed, now) if reminder.enabled else changed
