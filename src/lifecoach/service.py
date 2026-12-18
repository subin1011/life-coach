"""Application service: orchestrates domains, frameworks and storage."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date

from lifecoach.domains import DomainRegistry
from lifecoach.frameworks import progress
from lifecoach.frameworks.breakdown import milestones
from lifecoach.frameworks.smart import validate_goal
from lifecoach.models import CheckIn, Domain, Goal, GoalStatus, Milestone, Pace
from lifecoach.storage import Repository

MILESTONE_COUNT = 4


class ValidationError(ValueError):
    """Raised when a goal is not SMART."""

    def __init__(self, issues: list[str]) -> None:
        """Keep the issue list for display."""
        super().__init__("; ".join(issues))
        self.issues = issues


@dataclass(frozen=True)
class GoalSpec:
    """User input for a new goal (id and start date are assigned by the service)."""

    domain: str
    title: str
    unit: str
    target_value: float
    deadline: date
    start_value: float = 0.0
    why: str = ""


@dataclass(frozen=True)
class GoalReport:
    """Where one goal stands today."""

    goal: Goal
    current: float
    percent: float
    pace: Pace
    next_milestone: Milestone | None


@dataclass(frozen=True)
class WeeklyReview:
    """Accountability summary: streak, goal status, reflection prompts."""

    streak_weeks: int
    reports: list[GoalReport]
    prompts: list[str]


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


class CoachService:
    """Use-cases. Time and id generation are injected so behaviour is deterministic."""

    def __init__(
        self,
        repo: Repository,
        domains: DomainRegistry,
        today: Callable[[], date] = date.today,
        new_id: Callable[[], str] = _new_id,
    ) -> None:
        """Wire collaborators."""
        self._repo = repo
        self._domains = domains
        self._today = today
        self._new_id = new_id

    def add_goal(self, spec: GoalSpec) -> Goal:
        """Create a goal after SMART validation. Raises :class:`ValidationError`."""
        self._domains.get(spec.domain)
        goal = Goal(
            id=self._new_id(),
            domain=spec.domain,
            title=spec.title,
            unit=spec.unit,
            start_value=spec.start_value,
            target_value=spec.target_value,
            start_date=self._today(),
            deadline=spec.deadline,
            why=spec.why,
        )
        issues = validate_goal(goal, self._today())
        if issues:
            raise ValidationError(issues)
        self._repo.save_goal(goal)
        return goal

    def check_in(self, goal_id: str, value: float, note: str = "") -> CheckIn:
        """Record progress; marks the goal done when the target is reached."""
        goal = self._find(goal_id)
        entry = CheckIn(goal_id=goal_id, on=self._today(), value=value, note=note)
        self._repo.add_check_in(entry)
        rising = goal.target_value > goal.start_value
        reached = value >= goal.target_value if rising else value <= goal.target_value
        if reached:
            self._repo.save_goal(_with_status(goal, GoalStatus.DONE))
        return entry

    def reports(self) -> list[GoalReport]:
        """Status of every active goal."""
        return [self._report(g) for g in self._repo.list_goals() if g.status is GoalStatus.ACTIVE]

    def weekly_review(self, domain: str | None = None) -> WeeklyReview:
        """Streak + goal status + prompts, optionally for one domain."""
        today = self._today()
        reports = [r for r in self.reports() if domain in (None, r.goal.domain)]
        dates = [c.on for c in self._repo.list_check_ins()]
        keys = [domain] if domain else sorted({r.goal.domain for r in reports})
        prompts = [p for key in keys for p in self._domains.get(key).review_prompts]
        return WeeklyReview(progress.streak_weeks(dates, today), reports, prompts)

    def domains(self) -> list[Domain]:
        """All configured life domains."""
        return self._domains.all()

    def _find(self, goal_id: str) -> Goal:
        for goal in self._repo.list_goals():
            if goal.id == goal_id:
                return goal
        raise KeyError(f"No goal with id '{goal_id}'")

    def _report(self, goal: Goal) -> GoalReport:
        today = self._today()
        latest = self._repo.list_check_ins(goal.id)
        current = latest[-1].value if latest else goal.start_value
        upcoming = [m for m in milestones(goal, MILESTONE_COUNT) if m.on >= today]
        return GoalReport(
            goal=goal,
            current=current,
            percent=progress.percent_complete(goal, current),
            pace=progress.pace(goal, current, today),
            next_milestone=upcoming[0] if upcoming else None,
        )


def _with_status(goal: Goal, status: GoalStatus) -> Goal:
    return replace(goal, status=status)
