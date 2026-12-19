"""SMART goal validation: Specific, Measurable, Achievable, Relevant, Time-bound."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any

from lifecoach.models import (
    GOAL_SCHEMA_VERSION,
    Goal,
    GoalSource,
    GoalState,
    GoalStatus,
    ReviewCadence,
)

MAX_HORIZON_DAYS = 366


class Dimension(str, Enum):
    """The five SMART dimensions; values are stable wire codes."""

    SPECIFIC = "specific"
    MEASURABLE = "measurable"
    ACHIEVABLE = "achievable"
    RELEVANT = "relevant"
    TIME_BOUND = "time_bound"


def dimension_of(issue: str) -> Dimension:
    """The dimension a :func:`validate_goal` message belongs to (its ``Name:`` prefix)."""
    label = issue.split(":", 1)[0].strip().lower().replace("-", "_")
    return Dimension(label)


def _measurable_issues(goal: Goal) -> list[str]:
    if not (math.isfinite(goal.start_value) and math.isfinite(goal.target_value)):
        return ["Measurable: start and target must be finite numbers."]
    if goal.start_value == goal.target_value:
        return ["Measurable: target must differ from the starting value."]
    return []


def validate_goal(goal: Goal, today: date) -> list[str]:
    """Return human-readable problems; an empty list means the goal is SMART."""
    issues: list[str] = []
    if not goal.title.strip():
        issues.append("Specific: give the goal a clear title.")
    if not goal.unit.strip():
        issues.append("Measurable: say what unit progress is measured in.")
    issues.extend(_measurable_issues(goal))
    if goal.deadline <= goal.start_date:
        issues.append("Time-bound: deadline must be after the start date.")
    elif goal.deadline <= today:
        issues.append("Time-bound: deadline must be in the future.")
    elif (goal.deadline - goal.start_date).days > MAX_HORIZON_DAYS:
        issues.append("Achievable: horizon over a year; split into smaller goals.")
    if not goal.why.strip():
        issues.append("Relevant: add why this goal matters to you.")
    return issues


class IssueCode(str, Enum):
    """Stable machine codes for formatted-goal problems; never rename, only add."""

    NOT_AN_OBJECT = "NOT_AN_OBJECT"
    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    MISSING_ID = "MISSING_ID"
    MISSING_DOMAIN = "MISSING_DOMAIN"
    MISSING_TITLE = "MISSING_TITLE"
    MISSING_UNIT = "MISSING_UNIT"
    MISSING_WHY = "MISSING_WHY"
    MISSING_START = "MISSING_START"
    MISSING_TARGET = "MISSING_TARGET"
    NO_START_DATE = "NO_START_DATE"
    NO_DEADLINE = "NO_DEADLINE"
    INVALID_TYPE = "INVALID_TYPE"
    INVALID_DATE = "INVALID_DATE"
    INVALID_ENUM = "INVALID_ENUM"
    TARGET_EQUALS_START = "TARGET_EQUALS_START"
    DEADLINE_NOT_AFTER_START = "DEADLINE_NOT_AFTER_START"
    UNSUPPORTED_SCHEMA_VERSION = "UNSUPPORTED_SCHEMA_VERSION"
    MILESTONE_OUT_OF_RANGE = "MILESTONE_OUT_OF_RANGE"
    STATE_MISMATCH = "STATE_MISMATCH"
    DEADLINE_IN_PAST = "DEADLINE_IN_PAST"  # time-relative; reported by gap analysis only
    HORIZON_TOO_LONG = "HORIZON_TOO_LONG"  # time-relative; reported by gap analysis only


@dataclass(frozen=True)
class Issue:
    """One problem in a formatted goal.

    ``code`` and ``pointer`` (RFC 6901) are the stable contract; ``message`` is for humans.
    """

    code: IssueCode
    pointer: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Serialise to JSON-safe primitives."""
        return {"code": self.code.value, "pointer": self.pointer, "message": self.message}


_DATE_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_REQUIRED_TEXT = {
    "id": IssueCode.MISSING_ID,
    "domain": IssueCode.MISSING_DOMAIN,
    "title": IssueCode.MISSING_TITLE,
    "unit": IssueCode.MISSING_UNIT,
    "why": IssueCode.MISSING_WHY,
}
_REQUIRED_NUMBERS = {
    "start_value": IssueCode.MISSING_START,
    "target_value": IssueCode.MISSING_TARGET,
}
_REQUIRED_DATES = {
    "start_date": IssueCode.NO_START_DATE,
    "deadline": IssueCode.NO_DEADLINE,
}
_ENUM_FIELDS: dict[str, type[Enum]] = {
    "status": GoalStatus,
    "source": GoalSource,
    "state": GoalState,
    "review_cadence": ReviewCadence,
}
_GOAL_KEYS = frozenset(
    [*_REQUIRED_TEXT, *_REQUIRED_NUMBERS, *_REQUIRED_DATES, *_ENUM_FIELDS]
    + ["schema_version", "origin_id", "updated_at", "milestones"]
)
_MILESTONE_KEYS = frozenset(["on", "value"])


def _pointer(*parts: str | int) -> str:
    """RFC 6901 JSON pointer; an empty path is the whole document."""
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # ints beyond float range
        return False


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not _DATE_SHAPE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _wrong_type(pointer: str, expected: str) -> Issue:
    return Issue(IssueCode.INVALID_TYPE, pointer, f"must be {expected}")


def _text_issues(raw: Mapping[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    for name, code in _REQUIRED_TEXT.items():
        value = raw.get(name)
        if _blank(value):
            issues.append(Issue(code, _pointer(name), f"{name} is required"))
        elif not isinstance(value, str):
            issues.append(_wrong_type(_pointer(name), "a string"))
    return issues


def _number_issues(raw: Mapping[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    found: dict[str, Any] = {}
    for name, code in _REQUIRED_NUMBERS.items():
        value = raw.get(name)
        if value is None:
            issues.append(Issue(code, _pointer(name), f"{name} is required"))
        elif not _is_number(value):
            issues.append(_wrong_type(_pointer(name), "a finite number"))
        else:
            found[name] = value
    if len(found) == len(_REQUIRED_NUMBERS) and found["start_value"] == found["target_value"]:
        issues.append(
            Issue(
                IssueCode.TARGET_EQUALS_START,
                _pointer("target_value"),
                "target_value must differ from start_value",
            )
        )
    return issues


def _date_issues(raw: Mapping[str, Any]) -> tuple[list[Issue], dict[str, date]]:
    issues: list[Issue] = []
    found: dict[str, date] = {}
    for name, code in _REQUIRED_DATES.items():
        value = raw.get(name)
        if _blank(value):
            issues.append(Issue(code, _pointer(name), f"{name} is required"))
        elif (parsed := _parse_date(value)) is None:
            issues.append(Issue(IssueCode.INVALID_DATE, _pointer(name), "must be YYYY-MM-DD"))
        else:
            found[name] = parsed
    if len(found) == len(_REQUIRED_DATES) and found["deadline"] <= found["start_date"]:
        issues.append(
            Issue(
                IssueCode.DEADLINE_NOT_AFTER_START,
                _pointer("deadline"),
                "deadline must be after start_date",
            )
        )
    return issues, found


def _enum_issues(raw: Mapping[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    for name, kind in _ENUM_FIELDS.items():
        if name in raw and raw[name] not in tuple(member.value for member in kind):
            allowed = ", ".join(member.value for member in kind)
            issues.append(
                Issue(IssueCode.INVALID_ENUM, _pointer(name), f"must be one of: {allowed}")
            )
    return issues


def _provenance_issues(raw: Mapping[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    version = raw.get("schema_version", 1)
    if isinstance(version, bool) or not isinstance(version, int):
        issues.append(_wrong_type(_pointer("schema_version"), "an integer"))
    elif not 1 <= version <= GOAL_SCHEMA_VERSION:
        issues.append(
            Issue(
                IssueCode.UNSUPPORTED_SCHEMA_VERSION,
                _pointer("schema_version"),
                f"supported versions: 1..{GOAL_SCHEMA_VERSION}",
            )
        )
    origin = raw.get("origin_id")
    if origin is not None and (not isinstance(origin, str) or not origin):
        issues.append(_wrong_type(_pointer("origin_id"), "a non-empty string or null"))
    return issues


def _zulu(value: Any) -> Any:
    """Rewrite a trailing ``Z`` as ``+00:00`` (``fromisoformat`` only accepts it on 3.11+)."""
    if isinstance(value, str) and value.endswith(("Z", "z")):
        return value[:-1] + "+00:00"
    return value


def _timestamp_issues(raw: Mapping[str, Any]) -> list[Issue]:
    value = raw.get("updated_at")
    if value is None:
        return []
    try:
        parsed = datetime.fromisoformat(_zulu(value))
    except (TypeError, ValueError):
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return [
            Issue(
                IssueCode.INVALID_DATE,
                _pointer("updated_at"),
                "must be an ISO-8601 timestamp with a UTC offset",
            )
        ]
    return []


def _unknown_issues(
    raw: Mapping[str, Any], allowed: frozenset[str], base: tuple[Any, ...]
) -> list[Issue]:
    return [
        Issue(
            IssueCode.UNKNOWN_FIELD, _pointer(*base, str(key)), "field is not part of the contract"
        )
        for key in raw
        if key not in allowed
    ]


def _milestone_issues(item: Any, index: int, window: tuple[date, date] | None) -> list[Issue]:
    where = ("milestones", index)
    if not isinstance(item, Mapping):
        return [_wrong_type(_pointer(*where), "an object")]
    issues = _unknown_issues(item, _MILESTONE_KEYS, where)
    if not _is_number(item.get("value")):
        issues.append(_wrong_type(_pointer(*where, "value"), "a finite number"))
    on = _parse_date(item.get("on"))
    if on is None:
        issues.append(Issue(IssueCode.INVALID_DATE, _pointer(*where, "on"), "must be YYYY-MM-DD"))
    elif window is not None and not window[0] <= on <= window[1]:
        issues.append(
            Issue(
                IssueCode.MILESTONE_OUT_OF_RANGE,
                _pointer(*where, "on"),
                "must fall between start_date and deadline",
            )
        )
    return issues


def _milestones_issues(raw: Mapping[str, Any], dates: dict[str, date]) -> list[Issue]:
    if "milestones" not in raw:
        return []
    milestones = raw["milestones"]
    if not isinstance(milestones, list):
        return [_wrong_type(_pointer("milestones"), "an array")]
    window = (
        (dates["start_date"], dates["deadline"]) if len(dates) == len(_REQUIRED_DATES) else None
    )
    return [
        issue
        for index, item in enumerate(milestones)
        for issue in _milestone_issues(item, index, window)
    ]


def validate_formatted_goal(raw: Any) -> list[Issue]:
    """Check a goal payload against the formatted-goal contract (``schemas/goal.v1.json``).

    Pure and deterministic: no clock, no I/O. Time-relative rules (deadline in the future,
    horizon length) stay in :func:`validate_goal`. Returns issues in a stable order; an empty
    list means the payload is a valid formatted goal.
    """
    if not isinstance(raw, Mapping):
        return [Issue(IssueCode.NOT_AN_OBJECT, _pointer(), "a goal must be a JSON object")]
    date_issues, dates = _date_issues(raw)
    return [
        *_unknown_issues(raw, _GOAL_KEYS, ()),
        *_text_issues(raw),
        *_number_issues(raw),
        *date_issues,
        *_enum_issues(raw),
        *_provenance_issues(raw),
        *_timestamp_issues(raw),
        *_milestones_issues(raw, dates),
    ]
