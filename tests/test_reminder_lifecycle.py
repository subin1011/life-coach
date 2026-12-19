"""Reminder model rules and pure lifecycle transitions."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID

import pytest

from lifecoach.errors import ValidationFailedError
from lifecoach.reminders import (
    Cadence,
    Frequency,
    Reminder,
    ReminderChannel,
    change_cadence,
    disable,
    enable,
    is_due,
    mark_sent,
    new_reminder,
    snooze,
    validate_message,
)
from lifecoach.reminders.models import MAX_MESSAGE_LENGTH, new_reminder_id

UTC = timezone.utc
NOW = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)


def cadence(tz: str = "UTC") -> Cadence:
    return Cadence(Frequency.DAILY, time(9, 0), tz, date(2026, 1, 1))


def reminder(**overrides: object) -> Reminder:
    return new_reminder(cadence(), ReminderChannel.PULL, NOW, **overrides)  # type: ignore[arg-type]


def test_a_new_reminder_is_enabled_and_due_at_the_next_occurrence() -> None:
    made = reminder(goal_id="g1")
    assert (made.enabled, made.goal_id, made.next_due_at) == (True, "g1", NOW.replace(hour=9))
    UUID(made.id)
    assert new_reminder_id() != new_reminder_id()
    assert made.message_template == "Your check-in is due."


def test_is_due_needs_enabled_and_a_reached_due_time() -> None:
    made = reminder()
    assert not is_due(made, NOW)
    assert is_due(made, NOW.replace(hour=9))
    assert not is_due(disable(made), NOW.replace(hour=12))
    with pytest.raises(ValidationFailedError):
        is_due(made, datetime(2026, 3, 1))


def test_after_a_long_outage_mark_sent_yields_one_future_due_time() -> None:
    made = reminder()
    later = NOW + timedelta(days=40)
    sent = mark_sent(made, later)
    assert sent.last_sent_at == later
    assert sent.next_due_at == datetime(2026, 4, 10, 9, tzinfo=UTC)
    assert not is_due(sent, later)


def test_a_disabled_reminder_cannot_be_marked_sent() -> None:
    with pytest.raises(ValidationFailedError, match="disabled"):
        mark_sent(disable(reminder()), NOW)


def test_mark_sent_clears_a_snooze() -> None:
    sent = mark_sent(snooze(reminder(), NOW + timedelta(hours=2), NOW), NOW + timedelta(hours=2))
    assert sent.snooze_until is None


def test_snooze_moves_the_due_time_within_bounds() -> None:
    until = NOW + timedelta(days=2)
    snoozed = snooze(reminder(), until, NOW)
    assert (snoozed.snooze_until, snoozed.next_due_at) == (until, until)
    snooze(reminder(), NOW + timedelta(days=30), NOW)
    for bad in (NOW, NOW - timedelta(minutes=1), NOW + timedelta(days=30, seconds=1)):
        with pytest.raises(ValidationFailedError, match="30 days"):
            snooze(reminder(), bad, NOW)
    with pytest.raises(ValidationFailedError, match="disabled"):
        snooze(disable(reminder()), until, NOW)


def test_disable_clears_the_due_time_and_enable_recomputes_it() -> None:
    off = disable(snooze(reminder(), NOW + timedelta(days=1), NOW))
    assert (off.enabled, off.next_due_at, off.snooze_until) == (False, None, None)
    on = enable(off, NOW + timedelta(days=3))
    assert (on.enabled, on.next_due_at) == (True, datetime(2026, 3, 4, 9, tzinfo=UTC))


def test_changing_the_timezone_reschedules_an_enabled_reminder() -> None:
    moved = change_cadence(reminder(), cadence("Asia/Kolkata"), NOW)
    assert moved.next_due_at == datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
    assert moved.cadence.timezone == "Asia/Kolkata"


def test_changing_the_cadence_of_a_disabled_reminder_keeps_it_off() -> None:
    moved = change_cadence(disable(reminder()), cadence("Asia/Tokyo"), NOW)
    assert (moved.enabled, moved.next_due_at) == (False, None)


@pytest.mark.parametrize(
    "message", ["", "   ", "x" * (MAX_MESSAGE_LENGTH + 1), "a\nb", "a\x00b", "a\u2028b"]
)
def test_bad_messages_are_rejected(message: str) -> None:
    with pytest.raises(ValidationFailedError):
        validate_message(message)


def test_a_plain_unicode_message_is_accepted() -> None:
    assert validate_message("Café ☕ time") == "Café ☕ time"
    assert validate_message("x" * MAX_MESSAGE_LENGTH)
    assert validate_message("👨\u200d👩\u200d👧 family")


def test_an_enabled_reminder_without_a_due_time_cannot_exist() -> None:
    with pytest.raises(ValidationFailedError, match="next_due_at"):
        Reminder(id=new_reminder_id(), channel=ReminderChannel.PULL, cadence=cadence())


def test_naive_reminder_times_are_rejected() -> None:
    with pytest.raises(ValidationFailedError, match="timezone"):
        Reminder(
            id=new_reminder_id(),
            channel=ReminderChannel.EMAIL,
            cadence=cadence(),
            next_due_at=datetime(2026, 3, 1, 9),
        )


def test_naive_now_is_rejected_by_transitions() -> None:
    with pytest.raises(ValidationFailedError):
        mark_sent(reminder(), datetime(2026, 3, 1))
