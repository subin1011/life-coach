"""Application service: orchestrates domains, frameworks and storage."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Final

from lifecoach.domains import DomainRegistry
from lifecoach.dto import (
    CheckInOut,
    DomainOut,
    GoalListOut,
    GoalOut,
    MilestonePlanOut,
    ProgressOut,
    ReviewOut,
    SmartCheckOut,
    SmartIssueOut,
    domain_out,
    goal_out,
    milestone_out,
)
from lifecoach.errors import (
    ConflictError,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.frameworks import progress
from lifecoach.frameworks.breakdown import milestones
from lifecoach.frameworks.smart import dimension_of, validate_goal
from lifecoach.ids import new_ulid
from lifecoach.models import CheckIn, Domain, Goal, GoalState, GoalStatus
from lifecoach.storage import Repository

MILESTONE_COUNT = 4
MAX_MILESTONES = 12
MAX_NOTE_LENGTH = 2000
_EDITABLE_STATUSES: Final = (GoalStatus.ACTIVE, GoalStatus.PAUSED)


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
class GoalChanges:
    """Fields to change on a goal; ``None`` leaves a field as it is."""

    title: str | None = None
    unit: str | None = None
    start_value: float | None = None
    target_value: float | None = None
    deadline: date | None = None
    why: str | None = None
    status: GoalStatus | None = None

    def given(self) -> dict[str, Any]:
        """Only the fields that were set."""
        return {k: v for k, v in vars(self).items() if v is not None}


class CoachService:
    """Use-cases. Time and id generation are injected so behaviour is deterministic."""

    def __init__(
        self,
        repo: Repository,
        domains: DomainRegistry,
        today: Callable[[], date] = date.today,
        new_id: Callable[[], str] = new_ulid,
    ) -> None:
        """Wire collaborators."""
        self._repo = repo
        self._domains = domains
        self._today = today
        self._new_id = new_id

    def add_goal(self, spec: GoalSpec) -> GoalOut:
        """Create a goal after SMART validation.

        Raises :class:`NotFoundError` for an unknown domain and
        :class:`ValidationFailedError` when the goal is not SMART.
        """
        goal = self._draft(spec)
        issues = validate_goal(goal, self._today())
        if issues:
            raise ValidationFailedError(issues)
        return goal_out(self._repo.save_goal(goal))

    def check_smart(self, spec: GoalSpec) -> SmartCheckOut:
        """Report whether ``spec`` would be a SMART goal today, and what to fix; saves nothing.

        Raises :class:`NotFoundError` for an unknown domain.
        """
        issues = validate_goal(self._draft(spec), self._today())
        return SmartCheckOut(
            is_smart=not issues,
            issues=tuple(SmartIssueOut(dimension=dimension_of(i), message=i) for i in issues),
        )

    def plan_milestones(self, goal_id: str, count: int = MILESTONE_COUNT) -> MilestonePlanOut:
        """Propose ``count`` evenly spaced milestones for a goal; nothing is stored.

        Raises :class:`ValidationFailedError` when ``count`` is outside ``1..MAX_MILESTONES``,
        and :class:`NotFoundError`, :class:`GoalNotFormattedError` or :class:`ConflictError`
        (archived) for a goal that cannot be planned.
        """
        if not 1 <= count <= MAX_MILESTONES:
            raise ValidationFailedError([f"count must be between 1 and {MAX_MILESTONES}."])
        goal = self._find(goal_id)
        if goal.state is GoalState.ARCHIVED:
            raise ConflictError(f"Goal '{goal_id}' is archived and can no longer be planned.")
        if goal.state is not GoalState.FORMATTED:
            raise GoalNotFormattedError(
                f"Goal '{goal_id}' is {goal.state.value}, not formatted; format it first."
            )
        return MilestonePlanOut(
            goal_id=goal.id, milestones=tuple(milestone_out(m) for m in milestones(goal, count))
        )

    def get_goal(self, goal_id: str) -> GoalOut:
        """One goal. Raises :class:`NotFoundError` when it does not exist."""
        return goal_out(self._find(goal_id))

    def list_goals(
        self,
        status: GoalStatus | None = None,
        domain: str | None = None,
        include_archived: bool = False,
    ) -> GoalListOut:
        """Goals oldest first, optionally narrowed by status and domain.

        Archived goals are left out unless ``include_archived`` is true.
        """
        goals = [
            goal_out(g)
            for g in self._repo.list_goals()
            if (include_archived or g.state is not GoalState.ARCHIVED)
            and status in (None, g.status)
            and domain in (None, g.domain)
        ]
        return GoalListOut(items=tuple(goals))

    def update_goal(self, goal_id: str, changes: GoalChanges) -> GoalOut:
        """Apply ``changes`` to a goal, re-checking that it is still SMART.

        Only ``active`` and ``paused`` can be set here (``done`` comes from reaching the target
        in a check-in). Raises :class:`NotFoundError`, :class:`GoalNotFormattedError` (draft),
        :class:`ConflictError` (archived, or changed by someone else meanwhile) and
        :class:`ValidationFailedError` (nothing to change, or the result is not SMART).
        """
        goal = self._editable(goal_id)
        given = changes.given()
        if not given:
            raise ValidationFailedError(["Give at least one field to change."])
        if changes.status is not None and changes.status not in _EDITABLE_STATUSES:
            raise ValidationFailedError(["Status can only be set to active or paused."])
        if goal.status is GoalStatus.DONE and changes.status is not None:
            raise ValidationFailedError(["A completed goal cannot be reopened or paused."])
        updated = replace(goal, **given)
        issues = validate_goal(updated, self._today())
        if issues:
            if changes.deadline is None and updated.deadline <= self._today():
                issues.append("Send a new deadline to edit a goal whose deadline has passed.")
            raise ValidationFailedError(issues)
        return goal_out(self._repo.save_goal(updated))

    def archive_goal(self, goal_id: str) -> GoalOut:
        """Retire a goal: hidden from listings, reports and reviews; its history is kept.

        Idempotent. Raises :class:`NotFoundError` for an unknown goal.
        """
        goal = self._find(goal_id)
        if goal.state is GoalState.ARCHIVED:
            return goal_out(goal)
        return goal_out(self._repo.save_goal(replace(goal, state=GoalState.ARCHIVED)))

    def check_in(self, goal_id: str, value: float, note: str = "") -> CheckInOut:
        """Record progress; marks the goal done when the target is reached.

        Raises :class:`NotFoundError` for an unknown goal,
        :class:`GoalNotFormattedError` when the goal has not been formatted,
        :class:`ConflictError` for an archived goal and :class:`ValidationFailedError` for a
        non-finite value or an over-long note.
        """
        if not math.isfinite(value):
            raise ValidationFailedError([f"Check-in value must be a finite number, got {value}."])
        if len(note) > MAX_NOTE_LENGTH:
            raise ValidationFailedError([f"Note must be at most {MAX_NOTE_LENGTH} characters."])
        goal = self._find(goal_id)
        if goal.state is GoalState.ARCHIVED:
            raise ConflictError(f"Goal '{goal_id}' is archived and can no longer be changed.")
        if goal.state is not GoalState.FORMATTED:
            raise GoalNotFormattedError(
                f"Goal '{goal_id}' is {goal.state.value}, not formatted; format it first."
            )
        entry = CheckIn(goal_id=goal_id, on=self._today(), value=value, note=note)
        self._repo.add_check_in(entry)
        rising = goal.target_value > goal.start_value
        reached = value >= goal.target_value if rising else value <= goal.target_value
        if reached:
            self._mark_done(goal)
        return CheckInOut(goal_id=entry.goal_id, on=entry.on, value=entry.value, note=entry.note)

    def progress(self, goal_id: str) -> ProgressOut:
        """Where one goal stands today (any status: active, paused or done).

        Raises :class:`NotFoundError` for an unknown goal, :class:`ConflictError` for an
        archived one (hidden from reports) and :class:`GoalNotFormattedError` for a draft.
        """
        goal = self._find(goal_id)
        if goal.state is GoalState.ARCHIVED:
            raise ConflictError(f"Goal '{goal_id}' is archived and has no progress report.")
        if goal.state is not GoalState.FORMATTED:
            raise GoalNotFormattedError(
                f"Goal '{goal_id}' is {goal.state.value}, not formatted; format it first."
            )
        return self._report(goal)

    def reports(self) -> list[ProgressOut]:
        """Status of every active goal."""
        return [
            self._report(g)
            for g in self._repo.list_goals()
            if g.status is GoalStatus.ACTIVE and g.state is not GoalState.ARCHIVED
        ]

    def weekly_review(self, domain: str | None = None) -> ReviewOut:
        """Streak + goal status + prompts, optionally for one domain.

        The streak counts check-ins on every goal that is not archived (paused and done goals
        included) in the chosen domain; reports cover active goals only. With no domain and no
        active goals the prompts of every domain are returned, so there is still something to ask.
        """
        today = self._today()
        reports = [r for r in self.reports() if domain in (None, r.goal.domain)]
        counted = {
            g.id
            for g in self._repo.list_goals()
            if g.state is not GoalState.ARCHIVED and domain in (None, g.domain)
        }
        dates = [c.on for c in self._repo.list_check_ins() if c.goal_id in counted]
        if domain:
            keys = [domain]
        else:
            keys = sorted({r.goal.domain for r in reports}) or [d.key for d in self._domains.all()]
        prompts = [p for key in keys for p in self._domain(key).review_prompts]
        return ReviewOut(
            streak_weeks=progress.streak_weeks(dates, today),
            reports=tuple(reports),
            prompts=tuple(prompts),
        )

    def domains(self) -> list[DomainOut]:
        """All configured life domains."""
        return [domain_out(domain) for domain in self._domains.all()]

    def _mark_done(self, goal: Goal) -> None:
        """Mark ``goal`` done; if it changed since it was read, re-read once and retry.

        The check-in is already stored, so a lost race must not surface as a failed check-in.
        """
        try:
            self._repo.save_goal(_with_status(goal, GoalStatus.DONE))
        except ConflictError:
            self._repo.save_goal(_with_status(self._find(goal.id), GoalStatus.DONE))

    def _draft(self, spec: GoalSpec) -> Goal:
        self._domain(spec.domain)
        return Goal(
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

    def _domain(self, key: str) -> Domain:
        try:
            return self._domains.get(key)
        except KeyError as error:
            raise NotFoundError(str(error.args[0])) from None

    def _editable(self, goal_id: str) -> Goal:
        goal = self._find(goal_id)
        if goal.state is GoalState.ARCHIVED:
            raise ConflictError(f"Goal '{goal_id}' is archived and can no longer be changed.")
        if goal.state is not GoalState.FORMATTED:
            raise GoalNotFormattedError(
                f"Goal '{goal_id}' is {goal.state.value}, not formatted; format it first."
            )
        return goal

    def _find(self, goal_id: str) -> Goal:
        for goal in self._repo.list_goals():
            if goal.id == goal_id:
                return goal
        raise NotFoundError(f"No goal with id '{goal_id}'")

    def _report(self, goal: Goal) -> ProgressOut:
        today = self._today()
        latest = self._repo.list_check_ins(goal.id)
        current = latest[-1].value if latest else goal.start_value
        upcoming = [m for m in milestones(goal, MILESTONE_COUNT) if m.on >= today]
        return ProgressOut(
            goal=goal_out(goal),
            current=current,
            percent=progress.percent_complete(goal, current),
            pace=progress.pace(goal, current, today),
            next_milestone=milestone_out(upcoming[0]) if upcoming else None,
        )


def _with_status(goal: Goal, status: GoalStatus) -> Goal:
    return replace(goal, status=status)
