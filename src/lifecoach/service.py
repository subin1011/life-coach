"""Application service: orchestrates domains, frameworks and storage."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from typing import Any, Final, TypeVar

from pydantic import BaseModel

from lifecoach.domains import DomainRegistry
from lifecoach.dto import (
    EXPORT_FORMAT,
    AccountabilityOut,
    CheckInOut,
    DataExportOut,
    DeletionOut,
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
from lifecoach.frameworks.accountability import assess, message_for
from lifecoach.frameworks.breakdown import milestones
from lifecoach.frameworks.smart import dimension_of, validate_goal
from lifecoach.idempotency import checked_key, fingerprint
from lifecoach.ids import new_ulid
from lifecoach.models import CheckIn, Domain, Goal, GoalState, GoalStatus
from lifecoach.paging import DEFAULT_PAGE_SIZE, check_limit, decode_cursor, encode_cursor
from lifecoach.storage import Repository
from lifecoach.storage.base import Attempt, GoalQuery, utc_now

MILESTONE_COUNT = 4
ERASE_CONFIRMATION = "DELETE ALL MY DATA"
_CHECK_ID = "check-smart"  # placeholder id: check_smart stores nothing, so it takes none
MAX_MILESTONES = 12
MAX_NOTE_LENGTH = 2000
_EDITABLE_STATUSES: Final = (GoalStatus.ACTIVE, GoalStatus.PAUSED)
_Out = TypeVar("_Out", bound=BaseModel)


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
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        """Wire collaborators."""
        self._now = now
        self._repo = repo
        self._domains = domains
        self._today = today
        self._new_id = new_id

    def add_goal(self, spec: GoalSpec, idempotency_key: str | None = None) -> GoalOut:
        """Create a goal after SMART validation.

        With an ``idempotency_key``, repeating the call with the same arguments returns the goal
        as first created and writes nothing; the same key with other arguments is a
        :class:`ConflictError`. Raises :class:`NotFoundError` for an unknown domain and
        :class:`ValidationFailedError` when the goal is not SMART or the key is malformed.
        """
        key = checked_key(idempotency_key)
        goal_id = self._new_id()
        args = {**asdict(spec), "target_value": float(spec.target_value)}
        args["start_value"] = float(spec.start_value)
        return self._once(
            "create_goal",
            key,
            args,
            GoalOut,
            lambda repo, attempt: self._create(repo, spec, attempt.ref or goal_id, attempt.resumed),
            ref=goal_id,
        )

    def check_smart(self, spec: GoalSpec) -> SmartCheckOut:
        """Report whether ``spec`` would be a SMART goal today, and what to fix; saves nothing.

        Raises :class:`NotFoundError` for an unknown domain.
        """
        issues = validate_goal(self._draft(spec, _CHECK_ID), self._today())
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
        """One goal.

        Raises :class:`NotFoundError` when it does not exist and
        :class:`GoalNotFormattedError` for a draft.
        """
        goal = self._find(goal_id)
        if goal.state is GoalState.DRAFT:
            raise GoalNotFormattedError(
                f"Goal '{goal_id}' is draft, not formatted; format it first."
            )
        return goal_out(goal)

    def list_goals(  # noqa: PLR0913 (each argument is one tool input)
        self,
        status: GoalStatus | None = None,
        domain: str | None = None,
        include_archived: bool = False,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> GoalListOut:
        """One page of goals, oldest first (id order), optionally narrowed by status and domain.

        Archived goals are left out unless ``include_archived`` is true. ``cursor`` is the
        ``next_cursor`` of the previous page, used with the same filters. Raises
        :class:`ValidationFailedError` for a ``limit`` outside ``1..MAX_PAGE_SIZE`` or a malformed
        cursor.
        """
        check_limit(limit)
        after = None if cursor is None else decode_cursor(cursor)
        page = self._repo.query_goals(GoalQuery(status, domain, include_archived, after, limit))
        last = page.items[-1].id if page.more else None
        return GoalListOut(
            items=tuple(goal_out(g) for g in page.items),
            next_cursor=None if last is None else encode_cursor(last),
        )

    def update_goal(
        self, goal_id: str, changes: GoalChanges, expected_updated_at: datetime | None = None
    ) -> GoalOut:
        """Apply ``changes`` to a goal, re-checking that it is still SMART.

        ``expected_updated_at`` is the ``updated_at`` the caller last saw; when it differs from the
        stored version nothing is written and :class:`ConflictError` asks the caller to reload.
        Naive datetimes raise :class:`ValidationFailedError`.

        Only ``active`` and ``paused`` can be set here (``done`` comes from reaching the target
        in a check-in). Raises :class:`NotFoundError`, :class:`GoalNotFormattedError` (draft),
        :class:`ConflictError` (archived, or changed by someone else meanwhile) and
        :class:`ValidationFailedError` (nothing to change, or the result is not SMART).
        """
        goal = self._editable(goal_id, _checked_version(expected_updated_at))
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

    def archive_goal(self, goal_id: str, expected_updated_at: datetime | None = None) -> GoalOut:
        """Retire a goal: hidden from listings, reports and reviews; its history is kept.

        Idempotent: an already archived goal is returned as it is, whatever ``expected_updated_at``
        says. Otherwise a stale ``expected_updated_at`` raises :class:`ConflictError` and writes
        nothing. Raises :class:`NotFoundError` for an unknown goal,
        :class:`GoalNotFormattedError` for a draft and :class:`ValidationFailedError` for a naive
        datetime.
        """
        expected = _checked_version(expected_updated_at)
        goal = self._find(goal_id)
        if goal.state is GoalState.ARCHIVED:
            return goal_out(goal)
        _ensure_open(goal)
        _ensure_current(goal, expected)
        return goal_out(self._repo.save_goal(replace(goal, state=GoalState.ARCHIVED)))

    def check_in(
        self, goal_id: str, value: float, note: str = "", idempotency_key: str | None = None
    ) -> CheckInOut:
        """Record progress; marks the goal done when the target is reached.

        With an ``idempotency_key`` a repeat with the same arguments returns the original result
        and records nothing (the check-in and the done-mark are one unit of work). Raises
        :class:`NotFoundError` for an unknown goal, :class:`GoalNotFormattedError` when the goal
        has not been formatted, :class:`ConflictError` for an archived goal and
        :class:`ValidationFailedError` for a bad value, over-long note or malformed key.
        """
        if not math.isfinite(value):
            raise ValidationFailedError([f"Check-in value must be a finite number, got {value}."])
        if len(note) > MAX_NOTE_LENGTH:
            raise ValidationFailedError([f"Note must be at most {MAX_NOTE_LENGTH} characters."])
        key = checked_key(idempotency_key)
        return self._once(
            "check_in",
            key,
            {"goal_id": goal_id, "value": float(value), "note": note},
            CheckInOut,
            lambda repo, attempt: self._record(repo, goal_id, value, note, key),
        )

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
            if g.status is GoalStatus.ACTIVE and g.state is GoalState.FORMATTED
        ]

    def weekly_review(self, domain: str | None = None) -> ReviewOut:
        """Streak + goal status + prompts, optionally for one domain.

        The streak counts check-ins on every formatted goal (paused and done goals included;
        drafts and archived goals are not) in the chosen domain; reports cover active goals only.
        With no domain and no active goals the prompts of every domain are returned, so there is
        still something to ask.
        """
        today = self._today()
        reports = [r for r in self.reports() if domain in (None, r.goal.domain)]
        counted = {
            g.id
            for g in self._repo.list_goals()
            if g.state is GoalState.FORMATTED and domain in (None, g.domain)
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

    def accountability(self, domain: str | None = None) -> AccountabilityOut:
        """Check-in status (on track, due, missed, lapsed or new), streak and fixed guidance.

        Counts the same check-ins as :meth:`weekly_review`, so the two always agree. Fails with
        NOT_FOUND for an unknown domain.
        """
        if domain is not None:
            self._domain(domain)
        counted = {
            g.id
            for g in self._repo.list_goals()
            if g.state is GoalState.FORMATTED and domain in (None, g.domain)
        }
        dates = [c.on for c in self._repo.list_check_ins() if c.goal_id in counted]
        result = assess(dates, self._today())
        return AccountabilityOut(
            status=result.status,
            message=message_for(result.status),
            streak_weeks=result.streak_weeks,
            last_check_in_on=result.last_check_in_on,
            weeks_since_check_in=result.weeks_since_check_in,
        )

    def export_data(self) -> DataExportOut:
        """All of the user's data in the ``lifecoach.export.v1`` envelope (nothing is changed)."""
        data = self._repo.export_data()
        return DataExportOut(
            format=EXPORT_FORMAT,  # type: ignore[arg-type]
            exported_at=self._now(),
            goals=tuple(goal_out(g) for g in data.goals),
            check_ins=tuple(
                CheckInOut(goal_id=c.goal_id, on=c.on, value=c.value, note=c.note)
                for c in data.check_ins
            ),
            drafts=data.drafts,
        )

    def delete_all_data(self, confirm: str) -> DeletionOut:
        """Permanently erase every goal, draft and check-in of the user.

        ``confirm`` must equal :data:`ERASE_CONFIRMATION` exactly; anything else raises
        :class:`ValidationFailedError` and nothing is touched. Irreversible; export first.
        """
        if confirm != ERASE_CONFIRMATION:
            raise ValidationFailedError(
                [f'To erase all data, pass confirm exactly as "{ERASE_CONFIRMATION}".']
            )
        report = self._repo.delete_all_data()
        return DeletionOut(
            goals_deleted=report.goals,
            check_ins_deleted=report.check_ins,
            drafts_deleted=report.drafts,
        )

    def domains(self) -> list[DomainOut]:
        """All configured life domains."""
        return [domain_out(domain) for domain in self._domains.all()]

    def _once(  # noqa: PLR0913, PLR0917 (one call site per tool; each argument is distinct)
        self,
        tool: str,
        key: str | None,
        args: dict[str, Any],
        model: type[_Out],
        operation: Callable[[Repository, Attempt], _Out],
        ref: str | None = None,
    ) -> _Out:
        """Run ``operation`` directly, or at most once per ``key`` when there is one."""
        if key is None:
            return operation(self._repo, Attempt(ref))

        def run(repo: Repository, attempt: Attempt) -> dict[str, Any]:
            return operation(repo, attempt).model_dump(mode="json")

        stored = self._repo.run_idempotent(tool, key, fingerprint(args), run, ref)
        return model.model_validate(stored)

    def _create(self, repo: Repository, spec: GoalSpec, goal_id: str, resumed: bool) -> GoalOut:
        """Validate and store the goal; a resumed attempt that already stored it is done."""
        existing = repo.get_goal(goal_id) if resumed else None
        if existing is not None:
            return goal_out(existing)
        goal = self._draft(spec, goal_id)
        issues = validate_goal(goal, self._today())
        if issues:
            raise ValidationFailedError(issues)
        return goal_out(repo.save_goal(goal))

    def _record(  # noqa: PLR0913, PLR0917 (the arguments of one check-in plus its context)
        self,
        repo: Repository,
        goal_id: str,
        value: float,
        note: str,
        key: str | None,
    ) -> CheckInOut:
        """Store the check-in and, when the target is reached, mark the goal done.

        With a ``key``, first looks for a check-in an earlier attempt stored under it (a retry after
        a failure past the write must not duplicate it).
        """
        goal = _get(repo, goal_id)
        entry = _stored_check_in(repo, goal_id, key)
        if entry is None:
            _ensure_open(goal)
            entry = CheckIn(goal_id, self._today(), value, note, key)
            repo.add_check_in(entry)
        if _reached(goal, entry.value) and goal.state is not GoalState.ARCHIVED:
            self._mark_done(repo, goal)
        return CheckInOut(goal_id=entry.goal_id, on=entry.on, value=entry.value, note=entry.note)

    def _mark_done(self, repo: Repository, goal: Goal) -> None:
        """Mark ``goal`` done; if it changed since it was read, re-read once and retry.

        The check-in is already stored, so a lost race must not surface as a failed check-in.
        """
        try:
            repo.save_goal(_with_status(goal, GoalStatus.DONE))
        except ConflictError:
            repo.save_goal(_with_status(_get(repo, goal.id), GoalStatus.DONE))

    def _draft(self, spec: GoalSpec, goal_id: str) -> Goal:
        self._domain(spec.domain)
        return Goal(
            id=goal_id,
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

    def _editable(self, goal_id: str, expected: datetime | None = None) -> Goal:
        """The goal if it can be edited: not archived, formatted and (if given) at ``expected``."""
        goal = self._find(goal_id)
        _ensure_open(goal)
        _ensure_current(goal, expected)
        return goal

    def _find(self, goal_id: str) -> Goal:
        return _get(self._repo, goal_id)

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


def _get(repo: Repository, goal_id: str) -> Goal:
    goal = repo.get_goal(goal_id)
    if goal is None:
        if repo.is_draft(goal_id):
            raise GoalNotFormattedError(
                f"Goal '{goal_id}' is draft, not formatted; format it first."
            )
        raise NotFoundError(f"No goal with id '{goal_id}'")
    return goal


def _ensure_open(goal: Goal) -> None:
    """Raise unless ``goal`` is formatted and not archived (the gate for every change)."""
    if goal.state is GoalState.ARCHIVED:
        raise ConflictError(f"Goal '{goal.id}' is archived and can no longer be changed.")
    if goal.state is not GoalState.FORMATTED:
        raise GoalNotFormattedError(
            f"Goal '{goal.id}' is {goal.state.value}, not formatted; format it first."
        )


def _checked_version(expected: datetime | None) -> datetime | None:
    """``expected`` as aware UTC; a naive datetime is a :class:`ValidationFailedError`."""
    if expected is None:
        return None
    if expected.tzinfo is None or expected.utcoffset() is None:
        raise ValidationFailedError(
            ["expected_updated_at must include a timezone; send the updated_at you read."]
        )
    return expected.astimezone(timezone.utc)


def _ensure_current(goal: Goal, expected: datetime | None) -> None:
    """Raise :class:`ConflictError` when the caller's version is not the stored one."""
    if expected is not None and goal.updated_at != expected:
        raise ConflictError(
            f"Goal '{goal.id}' was changed since you read it (expected_updated_at is stale); "
            "reload it with get_goal and retry."
        )


def _reached(goal: Goal, value: float) -> bool:
    rising = goal.target_value > goal.start_value
    return value >= goal.target_value if rising else value <= goal.target_value


def _stored_check_in(repo: Repository, goal_id: str, key: str | None) -> CheckIn | None:
    """The check-in an earlier attempt stored under ``key``, if any (never without a key)."""
    if key is None:
        return None
    return next((c for c in repo.list_check_ins(goal_id) if c.idempotency_key == key), None)
