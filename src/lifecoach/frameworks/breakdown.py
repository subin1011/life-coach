"""Break a big goal into evenly spaced, measurable milestones."""

from __future__ import annotations

from lifecoach.models import Goal, Milestone


def milestones(goal: Goal, count: int) -> list[Milestone]:
    """Split a goal into ``count`` linear milestones; the last equals the goal target."""
    if count < 1:
        raise ValueError("count must be at least 1")
    total_days = (goal.deadline - goal.start_date).days
    span = goal.target_value - goal.start_value
    result: list[Milestone] = []
    for step in range(1, count + 1):
        fraction = step / count
        on = goal.start_date.fromordinal(goal.start_date.toordinal() + round(total_days * fraction))
        result.append(Milestone(on=on, value=round(goal.start_value + span * fraction, 2)))
    return result
