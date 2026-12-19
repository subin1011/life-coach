"""Deterministic formatter: apply the user's answers to a draft and produce a formatted goal.

ADR-0003: no LLM, no I/O, the clock is a parameter. The host model asks the user the questions
from gap analysis (T21) and sends the answers here. Only answers for fields that currently have a
gap are accepted, values are parsed strictly, and nothing is invented. Rejection messages are fixed
text and never echo the answer, which is untrusted.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from enum import Enum
from typing import Any

from lifecoach.errors import ValidationFailedError
from lifecoach.frameworks.gaps import GapReport, analyze_gaps
from lifecoach.frameworks.smart import validate_formatted_goal
from lifecoach.localfile import DRAFT_CONTENT_FIELDS, DraftGoal, Provenance
from lifecoach.models import Goal, GoalState

MAX_ROUNDS = 5  # question rounds before the formatter stops asking (ADR-0003)
MAX_TEXT_LENGTH = 200
MAX_MAGNITUDE = 1e12
_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", re.ASCII)
_TEXT = frozenset({"domain", "title", "unit", "why"})
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_NUMBERS = frozenset({"start_value", "target_value"})
_DATES = frozenset({"start_date", "deadline"})


class RejectionCode(str, Enum):
    """Why an answer was not applied; stable wire codes."""

    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    NOT_ASKED = "NOT_ASKED"
    INVALID_VALUE = "INVALID_VALUE"
    ROUND_LIMIT = "ROUND_LIMIT"


@dataclass(frozen=True)
class Rejection:
    """One answer that was not applied. ``field`` is ``?`` for an unknown key."""

    field: str
    code: RejectionCode
    message: str

    def to_dict(self) -> dict[str, str]:
        """Serialise to JSON-safe primitives."""
        return {"field": self.field, "code": self.code.value, "message": self.message}


@dataclass(frozen=True)
class FormatResult:
    """Outcome of one round: the updated draft, what was applied or rejected, what remains."""

    draft: DraftGoal
    applied: tuple[str, ...]
    rejected: tuple[Rejection, ...]
    report: GapReport
    round_number: int

    @property
    def exhausted(self) -> bool:
        """True when the round cap is reached and gaps remain: stop asking, tell the user."""
        return self.round_number >= MAX_ROUNDS and not self.report.ready

    def to_dict(self) -> dict[str, Any]:
        """Serialise to JSON-safe primitives (the draft itself is stored by the caller)."""
        return {
            "applied": list(self.applied),
            "rejected": [r.to_dict() for r in self.rejected],
            "round": self.round_number,
            "exhausted": self.exhausted,
            "report": self.report.to_dict(),
        }


class _InvalidAnswerError(ValueError):
    """An answer that cannot be used; never carries the answer itself."""


def _text(value: Any) -> str:
    text = unicodedata.normalize("NFC", value).strip() if isinstance(value, str) else ""
    if any(unicodedata.category(c).startswith("C") for c in text):
        raise _InvalidAnswerError("must not contain control characters")
    if not text:
        raise _InvalidAnswerError("must be non-empty text")
    if len(text) > MAX_TEXT_LENGTH:
        raise _InvalidAnswerError(f"must be at most {MAX_TEXT_LENGTH} characters")
    return text


def _number(value: Any) -> float:
    if isinstance(value, bool):
        raise _InvalidAnswerError("must be a finite number")
    if isinstance(value, str):
        value = value.strip()
        if not _NUMBER.fullmatch(value):
            raise _InvalidAnswerError("must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise _InvalidAnswerError("must be a finite number") from None
    if not math.isfinite(number) or abs(number) > MAX_MAGNITUDE:
        raise _InvalidAnswerError("must be a finite number")
    return number


def _date(value: Any) -> date:
    if type(value) is date:
        return value
    try:
        if isinstance(value, str) and _ISO_DATE.fullmatch(value.strip()):
            return date.fromisoformat(value.strip())
        raise ValueError
    except ValueError:
        raise _InvalidAnswerError("must be a date as YYYY-MM-DD") from None


def _parse(field: str, value: Any) -> Any:
    if field in _TEXT:
        return _text(value)
    if field in _NUMBERS:
        return _number(value)
    return _date(value)


def apply_answers(
    draft: DraftGoal, answers: Mapping[str, Any], today: date, round_number: int = 1
) -> FormatResult:
    """Apply one round of user answers to ``draft``.

    ``round_number`` is the 1-based round, kept by the caller; past ``MAX_ROUNDS`` nothing is
    applied. Fields without a current gap are rejected (``NOT_ASKED``), so an answered field is
    never overwritten and an answer cannot reach fields the user was not asked about. Accepted
    values get ``user`` provenance. The gap report is recomputed against ``today`` afterwards.
    """
    if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
        raise ValueError("round_number starts at 1")
    if round_number > MAX_ROUNDS:
        limit = Rejection("*", RejectionCode.ROUND_LIMIT, "question rounds are used up")
        return FormatResult(draft, (), (limit,), analyze_gaps(draft, today), round_number)
    asked = {gap.field for gap in analyze_gaps(draft, today).gaps}
    updates: dict[str, Any] = {}
    rejected: list[Rejection] = []
    for name, value in answers.items():
        if name not in DRAFT_CONTENT_FIELDS:
            # The unknown key is untrusted: never echo it back.
            rejected.append(Rejection("?", RejectionCode.UNKNOWN_FIELD, "not a goal field"))
        elif name not in asked:
            rejected.append(Rejection(name, RejectionCode.NOT_ASKED, "this field is not missing"))
        else:
            try:
                updates[name] = _parse(name, value)
            except _InvalidAnswerError as problem:
                rejected.append(Rejection(name, RejectionCode.INVALID_VALUE, str(problem)))
    provenance = {**draft.provenance, **{name: Provenance.USER for name in updates}}
    updated = replace(draft, **updates, provenance=provenance)
    return FormatResult(
        draft=updated,
        applied=tuple(name for name in DRAFT_CONTENT_FIELDS if name in updates),
        rejected=tuple(rejected),
        report=analyze_gaps(updated, today),
        round_number=round_number,
    )


def finalize(draft: DraftGoal, today: date) -> Goal:
    """Turn a complete draft into a formatted goal, keeping its id.

    Raises :class:`ValidationFailedError` listing the gap codes while any gap remains. ``notes`` and
    provenance stay on the draft: the formatted ``Goal`` has no field for them. ``updated_at`` is
    carried over unchanged; the store (T20) owns it.
    """
    report = analyze_gaps(draft, today)
    if not report.ready:
        raise ValidationFailedError([f"{g.pointer}: {g.code.value}" for g in report.gaps])
    goal = Goal.from_dict({**draft.to_dict(), "state": GoalState.FORMATTED.value})
    leftover = validate_formatted_goal(goal.to_dict())
    if leftover:  # defence in depth: gap analysis and the contract must agree
        raise ValidationFailedError([f"{i.pointer or '/'}: {i.code.value}" for i in leftover])
    return goal
