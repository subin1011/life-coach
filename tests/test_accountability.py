"""Accountability rules (T35): check-in status, fixed guidance, and the anti-spam nudge caps."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from lifecoach.domains import DomainRegistry
from lifecoach.errors import NotFoundError
from lifecoach.frameworks.accountability import (
    MESSAGES,
    AccountabilityStatus,
    assess,
    message_for,
)
from lifecoach.reminder_service import (
    MAX_NUDGES_PER_DAY,
    NUDGE_GAP,
    ReminderService,
    nudge_budget,
)
from lifecoach.reminders import Frequency, ReminderChannel
from lifecoach.service import CoachService, GoalSpec
from lifecoach.storage import JsonFileRepository
from reminder_support import MemoryReminders

TODAY = date(2026, 12, 19)  # a Saturday; its week started Monday 2026-12-14
NOW = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)


# --- status rules -------------------------------------------------------------------------------


def test_no_check_in_yet_is_new() -> None:
    result = assess([], TODAY)
    assert result.status is AccountabilityStatus.NEW
    assert (result.streak_weeks, result.last_check_in_on, result.weeks_since_check_in) == (
        0,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("last", "status", "weeks"),
    [
        (date(2026, 12, 15), AccountabilityStatus.ON_TRACK, 0),  # earlier this week
        (date(2026, 12, 20), AccountabilityStatus.ON_TRACK, 0),  # later this week
        (date(2026, 12, 26), AccountabilityStatus.ON_TRACK, 0),  # future-dated counts as now
        (date(2026, 12, 10), AccountabilityStatus.DUE, 1),  # last week; this week still open
        (date(2026, 12, 2), AccountabilityStatus.MISSED, 2),  # one full week skipped
        (date(2026, 11, 20), AccountabilityStatus.LAPSED, 4),  # several weeks skipped
    ],
)
def test_status_follows_the_whole_weeks_since_the_last_check_in(
    last: date, status: AccountabilityStatus, weeks: int
) -> None:
    result = assess([last], TODAY)
    assert result.status is status
    assert result.last_check_in_on == last
    assert result.weeks_since_check_in == weeks


def test_the_last_of_several_check_ins_decides_the_status() -> None:
    dates = [date(2026, 11, 2), date(2026, 12, 10), date(2026, 11, 20)]
    assert assess(dates, TODAY).status is AccountabilityStatus.DUE


def test_streak_agrees_with_the_status_across_a_year_boundary() -> None:
    dates = [date(2027, 1, 4), date(2026, 12, 28), date(2026, 12, 21)]
    result = assess(dates, date(2027, 1, 6))
    assert result.status is AccountabilityStatus.ON_TRACK
    assert result.streak_weeks == 3


def test_a_streak_survives_one_open_week_but_a_gap_breaks_it() -> None:
    assert assess([date(2026, 12, 10), date(2026, 12, 3)], TODAY).streak_weeks == 2
    assert assess([date(2026, 11, 20)], TODAY).streak_weeks == 0


def test_every_status_has_fixed_guidance_and_none_of_it_is_user_text() -> None:
    assert set(MESSAGES) == set(AccountabilityStatus)
    assert message_for(AccountabilityStatus.MISSED).startswith("You missed last week")
    assert all(text.endswith(".") for text in MESSAGES.values())


# --- use-case -----------------------------------------------------------------------------------


class Coach:
    """A CoachService whose day can be moved by the test."""

    def __init__(self, root: Path) -> None:
        (root / "domains").mkdir()
        (root / "domains" / "fitness.json").write_text(
            '{"key": "fitness", "name": "Fitness", "review_prompts": ["How did training go?"]}'
        )
        self.day = TODAY
        self.service = CoachService(
            JsonFileRepository(root), DomainRegistry(root / "domains"), today=lambda: self.day
        )

    def goal(self, domain: str = "career") -> str:
        spec = GoalSpec(domain, "Goal", "pages", 10, date(2027, 4, 19), 0, "why")
        return self.service.add_goal(spec).id

    def check_in_on(self, goal_id: str, day: date) -> None:
        self.day = day
        self.service.check_in(goal_id, 1)
        self.day = TODAY


@pytest.fixture
def coach(tmp_path: Path) -> Coach:
    return Coach(tmp_path)


def test_accountability_for_a_fresh_user_is_new(coach: Coach) -> None:
    coach.goal()
    out = coach.service.accountability()
    assert out.status is AccountabilityStatus.NEW
    assert out.message == MESSAGES[AccountabilityStatus.NEW]
    assert out.streak_weeks == 0


def test_accountability_counts_the_same_check_ins_as_the_weekly_review(coach: Coach) -> None:
    goal = coach.goal()
    coach.check_in_on(goal, date(2026, 12, 15))
    coach.check_in_on(goal, date(2026, 12, 8))
    out = coach.service.accountability()
    assert out.status is AccountabilityStatus.ON_TRACK
    assert out.streak_weeks == coach.service.weekly_review().streak_weeks == 2
    assert out.last_check_in_on == date(2026, 12, 15)
    assert out.weeks_since_check_in == 0


def test_accountability_can_be_limited_to_one_domain(coach: Coach) -> None:
    career = coach.goal("career")
    coach.goal("fitness")
    coach.check_in_on(career, date(2026, 12, 15))
    assert coach.service.accountability("career").status is AccountabilityStatus.ON_TRACK
    assert coach.service.accountability("fitness").status is AccountabilityStatus.NEW


def test_accountability_rejects_unknown_domains(coach: Coach) -> None:
    with pytest.raises(NotFoundError):
        coach.service.accountability("nope")


def test_a_missed_week_reports_missed_with_its_guidance(coach: Coach) -> None:
    goal = coach.goal()
    coach.check_in_on(goal, date(2026, 12, 2))
    out = coach.service.accountability()
    assert out.status is AccountabilityStatus.MISSED
    assert out.weeks_since_check_in == 2
    assert out.message.startswith("You missed last week")


# --- nudge caps (pure) --------------------------------------------------------------------------


def test_no_recent_send_allows_up_to_the_limit_and_the_daily_cap() -> None:
    assert nudge_budget([], NOW, 3) == 3
    assert nudge_budget([], NOW, 10) == MAX_NUDGES_PER_DAY


def test_a_send_within_the_gap_blocks_everything_and_the_gap_edge_is_allowed() -> None:
    assert nudge_budget([NOW - timedelta(minutes=30)], NOW, 5) == 0
    assert nudge_budget([NOW - NUDGE_GAP + timedelta(seconds=1)], NOW, 5) == 0
    assert nudge_budget([NOW - NUDGE_GAP], NOW, 5) == MAX_NUDGES_PER_DAY - 1


def test_the_daily_cap_counts_only_the_last_24_hours() -> None:
    sent = [
        NOW - timedelta(hours=3),
        NOW - timedelta(hours=5),
        NOW - timedelta(hours=10),
        NOW - timedelta(hours=30),  # outside the window
    ]
    assert nudge_budget(sent, NOW, 10) == MAX_NUDGES_PER_DAY - 3
    full = [NOW - timedelta(hours=h) for h in (3, 4, 5, 6, 7)]
    assert nudge_budget(full, NOW, 10) == 0


# --- nudge caps (service) -----------------------------------------------------------------------


def _service(zone: str = "UTC") -> tuple[ReminderService, MemoryReminders, list[datetime]]:
    repo, clock = MemoryReminders(zone), [NOW]
    return ReminderService(repo, lambda: clock[0]), repo, clock


def test_a_batch_is_capped_and_the_rest_are_held_back_not_lost() -> None:
    service, _, clock = _service()
    ids = [service.create(Frequency.DAILY, "09:00").id for _ in range(7)]
    clock[0] = datetime(2026, 3, 2, 9, 30, tzinfo=timezone.utc)
    first = service.due_nudges(limit=10)
    assert len(first.items) == MAX_NUDGES_PER_DAY
    assert first.held_back == 2
    assert {n.reminder_id for n in first.items} <= set(ids)


def test_nothing_is_shown_within_the_gap_of_the_last_batch() -> None:
    service, _, clock = _service()
    for _ in range(3):
        service.create(Frequency.DAILY, "09:00")
    clock[0] = datetime(2026, 3, 2, 9, 30, tzinfo=timezone.utc)
    assert len(service.due_nudges().items) == 3
    clock[0] += timedelta(hours=1)
    held = service.due_nudges()
    assert held.items == ()
    assert held.held_back == 0  # the three were claimed; nothing else is due yet


def test_due_pull_reminders_wait_while_the_gap_holds_and_are_shown_later() -> None:
    service, _, clock = _service()
    first = service.create(Frequency.DAILY, "09:00").id
    second = service.create(Frequency.DAILY, "10:00").id
    clock[0] = datetime(2026, 3, 2, 10, 30, tzinfo=timezone.utc)
    assert [n.reminder_id for n in service.due_nudges(limit=1).items] == [first]
    held = service.due_nudges()
    assert held.items == ()
    assert held.held_back == 1
    clock[0] += NUDGE_GAP
    assert [n.reminder_id for n in service.due_nudges().items] == [second]


def test_a_push_send_counts_toward_the_gap_because_the_user_was_just_contacted() -> None:
    service, repo, clock = _service()
    pull = service.create(Frequency.DAILY, "09:00").id
    email = service.create(Frequency.DAILY, "09:00").id
    repo.rows[email] = replace(repo.rows[email], channel=ReminderChannel.EMAIL)
    clock[0] = datetime(2026, 3, 2, 9, 30, tzinfo=timezone.utc)
    repo.rows[email] = replace(repo.rows[email], last_sent_at=clock[0] - timedelta(minutes=5))
    held = service.due_nudges()
    assert held.items == ()
    assert held.held_back == 1
    assert repo.rows[pull].last_sent_at is None
