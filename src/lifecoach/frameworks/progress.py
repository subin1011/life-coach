"""Progress maths: percent complete, pace against plan, weekly streaks."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from lifecoach.models import Goal, Pace

TOLERANCE = 0.10  # within 10% of the planned value counts as on track


def percent_complete(goal: Goal, current: float) -> float:
    """Return 0-100, clamped. Works for goals that go down (e.g. weight) or up."""
    span = goal.target_value - goal.start_value
    done = (current - goal.start_value) / span
    return round(min(max(done, 0.0), 1.0) * 100, 1)


def expected_value(goal: Goal, on: date) -> float:
    """Planned value on a date, assuming linear progress."""
    total_days = (goal.deadline - goal.start_date).days
    elapsed = min(max((on - goal.start_date).days, 0), total_days)
    return goal.start_value + (goal.target_value - goal.start_value) * elapsed / total_days


def pace(goal: Goal, current: float, today: date) -> Pace:
    """Compare ``current`` with the linear plan, within :data:`TOLERANCE` of the span."""
    span = goal.target_value - goal.start_value
    gap = (current - expected_value(goal, today)) / span
    if gap > TOLERANCE:
        return Pace.AHEAD
    if gap < -TOLERANCE:
        return Pace.BEHIND
    return Pace.ON_TRACK


def streak_weeks(check_in_dates: Iterable[date], today: date) -> int:
    """Consecutive ISO weeks with a check-in, ending this week or last week."""
    weeks = {_week_index(d) for d in check_in_dates}
    week = _week_index(today)
    if week not in weeks:
        week -= 1
    count = 0
    while week in weeks:
        count += 1
        week -= 1
    return count


def _week_index(day: date) -> int:
    """Monotonic week number (Monday-based) so weeks across years stay consecutive."""
    return (day.toordinal() - 1) // 7
