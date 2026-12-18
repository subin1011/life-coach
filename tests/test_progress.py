from dataclasses import replace
from datetime import date

import pytest

from lifecoach.frameworks.breakdown import milestones
from lifecoach.frameworks.progress import expected_value, pace, percent_complete, streak_weeks
from lifecoach.models import Pace


def test_percent_complete_up_and_clamped(goal):
    assert percent_complete(goal, 5) == 50.0
    assert percent_complete(goal, 99) == 100.0
    assert percent_complete(goal, -4) == 0.0


def test_percent_complete_for_decreasing_goal(goal):
    losing = replace(goal, start_value=90, target_value=80)
    assert percent_complete(losing, 85) == 50.0


def test_expected_value_clamps_dates(goal):
    assert expected_value(goal, date(2025, 1, 1)) == 0
    assert expected_value(goal, date(2030, 1, 1)) == 10


@pytest.mark.parametrize(
    ("current", "expected"),
    [(9, Pace.AHEAD), (5.5, Pace.ON_TRACK), (0, Pace.BEHIND)],
)
def test_pace(goal, current, expected):
    assert pace(goal, current, date(2026, 2, 15)) is expected


def test_milestones_end_at_target(goal):
    result = milestones(goal, 4)
    assert len(result) == 4
    assert result[-1].value == 10
    assert result[-1].on == goal.deadline
    assert [m.value for m in result] == [2.5, 5.0, 7.5, 10.0]


def test_milestones_requires_positive_count(goal):
    with pytest.raises(ValueError, match="at least 1"):
        milestones(goal, 0)


def test_streak_counts_consecutive_weeks():
    today = date(2026, 1, 15)
    days = [date(2026, 1, 14), date(2026, 1, 7), date(2025, 12, 31)]
    assert streak_weeks(days, today) == 3


def test_streak_allows_current_week_empty_but_not_a_gap():
    today = date(2026, 1, 15)
    assert streak_weeks([date(2026, 1, 8)], today) == 1
    assert streak_weeks([date(2025, 12, 20)], today) == 0
    assert streak_weeks([], today) == 0
