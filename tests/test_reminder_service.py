"""ReminderService use-cases (T32) against an in-memory repository."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.reminder_service import MAX_REMINDERS_PER_USER, ReminderService
from lifecoach.reminders import Frequency, ReminderChannel
from reminder_support import EPOCH, MemoryReminders

NOW = datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc)  # 13:30 in Kolkata


def make(tz: str = "Asia/Kolkata") -> tuple[ReminderService, MemoryReminders, list[datetime]]:
    repo, clock = MemoryReminders(tz), [NOW]
    return ReminderService(repo, lambda: clock[0]), repo, clock


def test_create_defaults_the_timezone_from_the_user_and_uses_the_pull_channel() -> None:
    service, repo, _ = make()
    made = service.create(Frequency.DAILY, "09:00")
    assert made.timezone == "Asia/Kolkata"
    assert made.cadence == "daily at 09:00"
    assert made.next_due_at == datetime(2026, 3, 2, 3, 30, tzinfo=timezone.utc)
    assert repo.rows[made.id].channel is ReminderChannel.PULL
    assert made.message == "Your check-in is due."


def test_create_with_an_explicit_zone_weekdays_and_interval_and_a_readable_description() -> None:
    service, _, _ = make()
    made = service.create(
        Frequency.WEEKLY, "18:30", weekdays=(0, 2), interval=2, timezone="UTC", message="Review"
    )
    assert made.cadence == "weekly on weekdays 0,2 at 18:30 every 2"
    monthly = service.create(Frequency.MONTHLY, "07:00", month_day=31)
    assert monthly.cadence == "monthly on day 31 at 07:00"


@pytest.mark.parametrize(
    "bad", ["9:00", "25:00", "09:00:30", "nine", "09-00", "0900Z", "09.00", "T0900"]
)
def test_create_rejects_a_malformed_time(bad: str) -> None:
    with pytest.raises(ValidationFailedError, match="HH:MM"):
        make()[0].create(Frequency.DAILY, bad)


def test_create_rejects_an_unknown_zone_and_an_invalid_rule() -> None:
    service, repo, _ = make()
    with pytest.raises(ValidationFailedError):
        service.create(Frequency.DAILY, "09:00", timezone="Mars/Base")
    with pytest.raises(ValidationFailedError):
        service.create(Frequency.WEEKLY, "09:00")
    assert repo.rows == {}


def test_the_per_user_cap_counts_disabled_reminders_and_frees_up_on_delete() -> None:
    service, _, _ = make("UTC")
    ids = [service.create(Frequency.DAILY, "09:00").id for _ in range(MAX_REMINDERS_PER_USER)]
    service.update(ids[0], enabled=False)
    with pytest.raises(ValidationFailedError, match="At most 25"):
        service.create(Frequency.DAILY, "09:00")
    service.delete(ids[1])
    assert service.create(Frequency.DAILY, "09:00").id


def test_list_filters_by_goal() -> None:
    service, repo, _ = make()
    first = service.create(Frequency.DAILY, "09:00", goal_id="g1")
    service.create(Frequency.DAILY, "10:00")
    assert [i.id for i in service.list_reminders("g1").items] == [first.id]
    assert len(service.list_reminders().items) == 2
    assert repo.rows[first.id].goal_id == "g1"


def test_update_message_only_keeps_everything_else() -> None:
    service, _, _ = make()
    made = service.create(Frequency.DAILY, "09:00")
    changed = service.update(made.id, message="New words")
    assert changed.message == "New words"
    assert changed.next_due_at == made.next_due_at
    assert changed.enabled


def test_update_merges_cadence_fields_and_reschedules() -> None:
    service, _, _ = make()
    made = service.create(Frequency.WEEKLY, "09:00", weekdays=(0,), interval=2)
    moved = service.update(made.id, at="10:15")
    assert moved.cadence == "weekly on weekdays 0 at 10:15 every 2"
    zone = service.update(made.id, timezone="UTC")
    assert zone.timezone == "UTC"
    assert service.update(made.id, weekdays=(1, 3)).cadence.startswith("weekly on weekdays 1,3")
    assert service.update(made.id, interval=1).cadence == "weekly on weekdays 1,3 at 10:15"


def test_update_frequency_rebuilds_the_rule_and_a_same_frequency_keeps_the_rest() -> None:
    service, _, _ = make()
    made = service.create(Frequency.WEEKLY, "09:00", weekdays=(0,), interval=3)
    monthly = service.update(made.id, frequency=Frequency.MONTHLY, month_day=5)
    assert monthly.cadence == "monthly on day 5 at 09:00"
    with pytest.raises(ValidationFailedError):
        service.update(made.id, frequency=Frequency.MONTHLY)  # rebuilt: month_day is missing
    daily = service.update(made.id, frequency=Frequency.DAILY)
    assert daily.cadence == "daily at 09:00"
    with pytest.raises(ValidationFailedError):
        service.update(made.id, frequency=Frequency.WEEKLY)


def test_update_enable_disable_and_snooze_are_cleared_by_a_cadence_change() -> None:
    service, _, clock = make()
    made = service.create(Frequency.DAILY, "09:00")
    off = service.update(made.id, enabled=False)
    assert not off.enabled
    assert off.next_due_at is None
    assert service.update(made.id, enabled=False).updated_at is not None  # no-op change
    on = service.update(made.id, enabled=True)
    assert on.enabled
    assert on.next_due_at == made.next_due_at
    snoozed = service.snooze(made.id, 60 * 24 * 2)
    assert snoozed.snooze_until == clock[0] + timedelta(days=2)
    assert snoozed.next_due_at == snoozed.snooze_until
    assert service.update(made.id, at="09:30").snooze_until is None
    both = service.update(made.id, enabled=False, at="11:00")
    assert not both.enabled
    assert both.cadence == "daily at 11:00"


def test_update_with_an_expected_token_fails_on_a_newer_change() -> None:
    service, _, _ = make()
    made = service.create(Frequency.DAILY, "09:00")
    service.update(made.id, message="newer")
    with pytest.raises(ConflictError):
        service.update(made.id, message="mine", expected_updated_at=made.updated_at)
    with pytest.raises(ConflictError):
        service.snooze(made.id, 5, made.updated_at)
    with pytest.raises(ValidationFailedError, match="timezone"):
        service.update(made.id, message="x", expected_updated_at=datetime(2026, 1, 1))
    current = service.list_reminders().items[0].updated_at
    assert service.update(made.id, message="ok", expected_updated_at=current).message == "ok"


def test_update_and_snooze_of_a_missing_reminder_are_not_found() -> None:
    service, _, _ = make()
    with pytest.raises(NotFoundError):
        service.update("nope", message="x")
    with pytest.raises(NotFoundError):
        service.snooze("nope", 5)
    with pytest.raises(NotFoundError):
        service.delete("nope")


@pytest.mark.parametrize("minutes", [0, -1, 43201])
def test_snooze_bounds(minutes: int) -> None:
    service, _, _ = make()
    made = service.create(Frequency.DAILY, "09:00")
    with pytest.raises(ValidationFailedError, match="minutes"):
        service.snooze(made.id, minutes)


def test_snoozing_a_disabled_reminder_is_rejected() -> None:
    service, _, _ = make()
    made = service.create(Frequency.DAILY, "09:00")
    service.update(made.id, enabled=False)
    with pytest.raises(ValidationFailedError):
        service.snooze(made.id, 5)


def test_due_nudges_claim_each_reminder_once_and_move_it_forward() -> None:
    service, repo, clock = make()
    made = service.create(Frequency.DAILY, "09:00", message="Weigh in")
    assert service.due_nudges().items == ()
    clock[0] = datetime(2026, 3, 2, 4, 0, tzinfo=timezone.utc)
    nudges = service.due_nudges().items
    assert len(nudges) == 1
    assert nudges[0].reminder_id == made.id
    assert nudges[0].message == "Weigh in"
    assert nudges[0].was_due_at == made.next_due_at
    assert nudges[0].next_due_at == datetime(2026, 3, 3, 3, 30, tzinfo=timezone.utc)
    assert repo.rows[made.id].last_sent_at == clock[0]
    assert service.due_nudges().items == ()


def test_due_nudges_respect_the_limit_and_skip_snoozed_disabled_and_other_channels() -> None:
    service, repo, clock = make("UTC")
    ids = [service.create(Frequency.DAILY, "09:00").id for _ in range(4)]
    service.snooze(ids[0], 60 * 24 * 5)
    service.update(ids[1], enabled=False)
    other = replace(repo.rows[ids[2]], channel=ReminderChannel.EMAIL)
    repo.rows[ids[2]] = other
    clock[0] = NOW + timedelta(days=2)
    assert [n.reminder_id for n in service.due_nudges().items] == [ids[3]]
    repo.rows[ids[0]] = replace(repo.rows[ids[0]], snooze_until=None, next_due_at=NOW)
    extra = service.create(Frequency.DAILY, "10:00").id
    clock[0] = NOW + timedelta(days=4)
    assert len(service.due_nudges(limit=1).items) == 1
    assert {n.reminder_id for n in service.due_nudges().items} <= {ids[0], extra, ids[3]}


def test_due_nudges_validate_the_limit() -> None:
    for bad in (0, 11):
        with pytest.raises(ValidationFailedError):
            make()[0].due_nudges(bad)


def test_a_claim_lost_to_a_racing_caller_or_a_delete_is_skipped() -> None:
    service, repo, clock = make("UTC")
    first = service.create(Frequency.DAILY, "09:00").id
    second = service.create(Frequency.DAILY, "10:00").id
    clock[0] = NOW + timedelta(days=2)
    seen: list[str] = []

    def race(memory: MemoryReminders) -> None:
        seen.append("x")
        memory.hook = None
        if len(seen) == 1:  # someone else claims the first, deletes the second
            mine = memory.rows[first]
            memory.rows[first] = replace(mine, updated_at=EPOCH + timedelta(days=9))
            del memory.rows[second]

    repo.hook = race
    assert service.due_nudges().items == ()


def test_a_deleted_reminder_during_a_claim_is_skipped_but_the_others_are_served() -> None:
    service, repo, clock = make("UTC")
    first = service.create(Frequency.DAILY, "09:00").id
    second = service.create(Frequency.DAILY, "10:00").id
    clock[0] = NOW + timedelta(days=2)

    def delete_first(memory: MemoryReminders) -> None:
        memory.hook = None
        memory.rows.pop(first, None)

    repo.hook = delete_first
    result = service.due_nudges().items
    assert [n.reminder_id for n in result] == [second]


def test_a_same_frequency_update_rebuilds_and_a_same_zone_keeps_the_anchor() -> None:
    service, repo, _ = make()
    made = service.create(Frequency.WEEKLY, "09:00", weekdays=(0, 2), interval=2)
    anchor = repo.rows[made.id].cadence.starts_on
    rebuilt = service.update(made.id, frequency=Frequency.WEEKLY, weekdays=(1,))
    assert rebuilt.cadence == "weekly on weekdays 1 at 09:00"
    clock_zone = service.update(made.id, timezone="Asia/Kolkata", message="x")
    assert clock_zone.timezone == "Asia/Kolkata"
    assert repo.rows[made.id].cadence.starts_on == anchor


def test_an_empty_update_does_not_bump_the_version_token() -> None:
    service, _, _ = make()
    made = service.create(Frequency.DAILY, "09:00")
    assert service.update(made.id).updated_at == made.updated_at
    assert service.update(made.id, enabled=True, message=made.message).updated_at == made.updated_at


def test_a_snooze_cannot_bring_a_reminder_forward() -> None:
    service, _, _ = make()
    made = service.create(Frequency.DAILY, "09:00")  # due in about 14 hours
    with pytest.raises(ValidationFailedError, match="postpone"):
        service.snooze(made.id, 5)
    assert service.snooze(made.id, 60 * 24).snooze_until
