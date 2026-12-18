"""SMART goal validation: Specific, Measurable, Achievable, Relevant, Time-bound."""

from __future__ import annotations

from datetime import date

from lifecoach.models import Goal

MAX_HORIZON_DAYS = 366


def validate_goal(goal: Goal, today: date) -> list[str]:
    """Return human-readable problems; an empty list means the goal is SMART."""
    issues: list[str] = []
    if not goal.title.strip():
        issues.append("Specific: give the goal a clear title.")
    if not goal.unit.strip():
        issues.append("Measurable: say what unit progress is measured in.")
    if goal.start_value == goal.target_value:
        issues.append("Measurable: target must differ from the starting value.")
    if goal.deadline <= goal.start_date:
        issues.append("Time-bound: deadline must be after the start date.")
    elif goal.deadline <= today:
        issues.append("Time-bound: deadline must be in the future.")
    elif (goal.deadline - goal.start_date).days > MAX_HORIZON_DAYS:
        issues.append("Achievable: horizon over a year; split into smaller goals.")
    if not goal.why.strip():
        issues.append("Relevant: add why this goal matters to you.")
    return issues
