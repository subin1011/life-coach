"""Deterministic gap analysis for draft goals (ADR-0003).

Given a draft, report what is still missing or inconsistent before it can become a formatted goal,
and the one question each gap needs answered. Pure and deterministic: no I/O, no LLM, and the
clock is a parameter. Questions are fixed templates and never embed the draft's own text, which is
untrusted. The formatter (T22) consumes the report; it does not fill anything in here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any

from lifecoach.frameworks.smart import (
    MAX_HORIZON_DAYS,
    Issue,
    IssueCode,
    _pointer,
    validate_formatted_goal,
)
from lifecoach.localfile import DRAFT_CONTENT_FIELDS, DraftGoal
from lifecoach.models import GoalState


class GapKind(str, Enum):
    """Whether an answer is absent or the answers given contradict the contract."""

    MISSING = "missing"
    INCONSISTENT = "inconsistent"


# One fixed question per gap code; also the exhaustive list of codes analysis can report.
QUESTIONS: dict[IssueCode, str] = {
    IssueCode.MISSING_DOMAIN: "Which area of life is this goal about (career, fitness, ...)?",
    IssueCode.MISSING_TITLE: "What is the goal, in a short, specific phrase?",
    IssueCode.MISSING_UNIT: "What unit will you measure progress in (for example km, kg or INR)?",
    IssueCode.MISSING_START: "Where are you now, as a number in that unit?",
    IssueCode.MISSING_TARGET: "What number in that unit would mean you reached the goal?",
    IssueCode.NO_START_DATE: "On what date do you start (YYYY-MM-DD)?",
    IssueCode.NO_DEADLINE: "By what date do you want to reach it (YYYY-MM-DD)?",
    IssueCode.MISSING_WHY: "Why does this goal matter to you?",
    IssueCode.TARGET_EQUALS_START: (
        "The target equals your starting number. What target would be progress?"
    ),
    IssueCode.DEADLINE_NOT_AFTER_START: (
        "The deadline is not after the start date. What later date works?"
    ),
    IssueCode.DEADLINE_IN_PAST: "The deadline is not in the future. What later one works?",
    IssueCode.HORIZON_TOO_LONG: (
        "The goal spans more than a year. What deadline within a year of the start suits "
        "a first stage?"
    ),
}
_INCONSISTENT = frozenset(
    {
        IssueCode.TARGET_EQUALS_START,
        IssueCode.DEADLINE_NOT_AFTER_START,
        IssueCode.DEADLINE_IN_PAST,
        IssueCode.HORIZON_TOO_LONG,
    }
)
_ORDER = {name: index for index, name in enumerate(DRAFT_CONTENT_FIELDS)}


@dataclass(frozen=True)
class Gap:
    """One thing a draft still needs. ``code`` and ``pointer`` are the stable contract."""

    code: IssueCode
    pointer: str
    kind: GapKind
    question: str

    @property
    def field(self) -> str:
        """The draft field the answer belongs to."""
        return self.pointer.lstrip("/")

    def to_dict(self) -> dict[str, str]:
        """Serialise to JSON-safe primitives."""
        return {
            "code": self.code.value,
            "pointer": self.pointer,
            "field": self.field,
            "kind": self.kind.value,
            "question": self.question,
        }


@dataclass(frozen=True)
class GapReport:
    """What stands between a draft and a formatted goal."""

    goal_id: str
    gaps: tuple[Gap, ...]

    @property
    def ready(self) -> bool:
        """True when no gap was found. Without ``today`` the clock rules were not checked."""
        return not self.gaps

    def to_dict(self) -> dict[str, Any]:
        """Serialise to JSON-safe primitives."""
        return {
            "goal_id": self.goal_id,
            "ready": self.ready,
            "gaps": [gap.to_dict() for gap in self.gaps],
        }


def _gap(code: IssueCode, field: str) -> Gap:
    kind = GapKind.INCONSISTENT if code in _INCONSISTENT else GapKind.MISSING
    return Gap(code, _pointer(field), kind, QUESTIONS[code])


def _contract_gaps(draft: DraftGoal) -> list[Gap]:
    """Gaps the formatted-goal contract itself reports, so the two can never disagree."""
    raw = {k: v for k, v in draft.to_dict().items() if k not in ("notes", "provenance")}
    raw["state"] = GoalState.FORMATTED.value
    issues: list[Issue] = validate_formatted_goal(raw)
    # Direct lookup: a draft is structurally valid, so every issue left is a gap with a question.
    # A new contract code without a question fails loudly here rather than reading as "ready".
    return [_gap(i.code, i.pointer.lstrip("/")) for i in issues]


def _time_gaps(draft: DraftGoal, today: date) -> list[Gap]:
    """Rules relative to the clock; only meaningful once a deadline exists and follows the start."""
    start, deadline = draft.start_date, draft.deadline
    if deadline is None or (start is not None and deadline <= start):
        return []
    if deadline <= today:
        return [_gap(IssueCode.DEADLINE_IN_PAST, "deadline")]
    if start is not None and (deadline - start).days > MAX_HORIZON_DAYS:
        return [_gap(IssueCode.HORIZON_TOO_LONG, "deadline")]
    return []


def analyze_gaps(draft: DraftGoal, today: date | None = None) -> GapReport:
    """List the gaps in ``draft``, in the order the draft's fields are asked about.

    Pass ``today`` to also flag a deadline in the past or a horizon over a year; without it only
    clock-free gaps are reported. A field has at most one gap; a missing answer hides
    inconsistencies that depend on it. Input is a :class:`DraftGoal`, so a structurally invalid
    document is rejected earlier, by ``DraftGoal.from_dict``.
    """
    gaps = _contract_gaps(draft)
    if today is not None:
        gaps.extend(_time_gaps(draft, today))
    first_per_field = {g.field: g for g in reversed(gaps)}  # earliest gap per field wins
    ordered = sorted(first_per_field.values(), key=lambda g: _ORDER[g.field])
    return GapReport(goal_id=draft.id, gaps=tuple(ordered))
