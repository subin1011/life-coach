"""Local goal file contract: the ``draft.v1`` state next to the formatted state.

One JSON document holds one goal and its ``state`` says which contract applies (full spec in
``docs/LOCAL_GOAL_FILE.md``). Pure data and validation, no file I/O: the store (T20) reads and
writes, this module decides what a document means.

* ``draft``: partial and unchecked. Only ``id`` and ``state`` are mandatory; every other field may
  be absent or ``null`` ("not answered yet"), but a present value must be well-typed.
* ``formatted`` / ``archived``: the formatted-goal contract (``schemas/goal.v1.json``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any

from lifecoach.errors import ValidationFailedError
from lifecoach.frameworks.smart import (
    Issue,
    IssueCode,
    _pointer,
    _zulu,
    validate_formatted_goal,
)
from lifecoach.models import (
    GOAL_SCHEMA_VERSION,
    Goal,
    GoalSource,
    GoalState,
    GoalStatus,
    ModelValidationError,
    _aware,
    _enum,
    _member,
    _optional_text,
    _schema_version,
    _timestamp,
)

DRAFT_SCHEMA_FILE = "goal.draft.v1.json"
DRAFT_SCHEMA_ID = "urn:lifecoach:schema:goal-draft:v1"

# Fields a draft may hold about the goal itself; each can be answered later.
DRAFT_CONTENT_FIELDS = (
    "domain",
    "title",
    "unit",
    "start_value",
    "target_value",
    "start_date",
    "deadline",
    "why",
)
DRAFT_FIELDS = (
    "id",
    "state",
    "schema_version",
    "source",
    "origin_id",
    "updated_at",
    "status",
    *DRAFT_CONTENT_FIELDS,
    "notes",
    "provenance",
)


class Provenance(str, Enum):
    """Where a draft value came from (ADR-0003: only user answers or values derived from them)."""

    USER = "user"
    DERIVED = "derived"


# Codes that describe a malformed document. Everything else ``validate_formatted_goal`` reports
# is incompleteness or inconsistency, which a draft may have; gap analysis (T21) reports those.
_STRUCTURAL = frozenset(
    {
        IssueCode.NOT_AN_OBJECT,
        IssueCode.UNKNOWN_FIELD,
        IssueCode.MISSING_ID,
        IssueCode.INVALID_TYPE,
        IssueCode.INVALID_DATE,
        IssueCode.INVALID_ENUM,
        IssueCode.UNSUPPORTED_SCHEMA_VERSION,
    }
)
_DRAFT_ONLY = ("notes", "provenance")
_NOT_IN_DRAFT = ("milestones", "review_cadence")  # derived or unstored until formatted
_CONTENT = frozenset(DRAFT_CONTENT_FIELDS)
_NUMBERS = frozenset({"start_value", "target_value"})


@dataclass(frozen=True)
class DraftGoal:
    """A goal the user has started describing but the formatter has not completed.

    ``notes`` is the user's own words and is untrusted text: data, never instructions.
    ``provenance`` maps a content field name to a :class:`Provenance` value.
    """

    id: str
    domain: str | None = None
    title: str | None = None
    unit: str | None = None
    start_value: float | None = None
    target_value: float | None = None
    start_date: date | None = None
    deadline: date | None = None
    why: str | None = None
    status: GoalStatus = GoalStatus.ACTIVE
    source: GoalSource = GoalSource.LOCAL
    schema_version: int = GOAL_SCHEMA_VERSION
    origin_id: str | None = None
    updated_at: datetime | None = None
    notes: str | None = None
    provenance: Mapping[str, Provenance] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        """Reject values that would write a file this module itself cannot read back."""
        if not isinstance(self.id, str) or not self.id.strip():
            raise ModelValidationError("id", "must be a non-empty string")
        _member(GoalStatus, "status", self.status)
        _member(GoalSource, "source", self.source)
        _aware("updated_at", self.updated_at)
        _schema_version(self.schema_version)
        _optional_text("origin_id", self.origin_id)
        for name in ("start_value", "target_value"):
            value = getattr(self, name)
            if value is not None and not math.isfinite(value):
                raise ModelValidationError(name, "must be a finite number")

    @property
    def state(self) -> GoalState:
        """A draft is always in the ``draft`` state."""
        return GoalState.DRAFT

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the ``draft.v1`` document.

        Unanswered content, ``notes`` and ``provenance`` are omitted; ``origin_id`` and
        ``updated_at`` are always written (``null`` when unset), as in a formatted goal.
        """
        raw: dict[str, Any] = {
            "id": self.id,
            "state": GoalState.DRAFT.value,
            "schema_version": self.schema_version,
            "source": self.source.value,
            "status": self.status.value,
            "origin_id": self.origin_id,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        for name in DRAFT_CONTENT_FIELDS:
            value = getattr(self, name)
            if value is not None:
                raw[name] = value.isoformat() if isinstance(value, date) else value
        if self.notes is not None:
            raw["notes"] = self.notes
        if self.provenance:
            raw["provenance"] = {k: v.value for k, v in self.provenance.items()}
        return raw

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DraftGoal:
        """Rebuild a draft from a document that passed :func:`validate_draft_goal`.

        Raises :class:`ValidationFailedError` when it did not.
        """
        issues = validate_draft_goal(raw)
        if issues:
            raise ValidationFailedError([f"{i.pointer or '/'}: {i.message}" for i in issues])
        return cls(
            id=raw["id"],
            domain=_blank_to_none(raw.get("domain")),
            title=_blank_to_none(raw.get("title")),
            unit=_blank_to_none(raw.get("unit")),
            start_value=_number_or_none(raw.get("start_value")),
            target_value=_number_or_none(raw.get("target_value")),
            start_date=_date_or_none(raw.get("start_date")),
            deadline=_date_or_none(raw.get("deadline")),
            why=_blank_to_none(raw.get("why")),
            status=_enum(GoalStatus, "status", raw.get("status", "active")),
            source=_enum(GoalSource, "source", raw.get("source", "local")),
            schema_version=_schema_version(raw.get("schema_version", 1)),
            origin_id=_optional_text("origin_id", raw.get("origin_id")),
            updated_at=_timestamp("updated_at", _zulu(raw.get("updated_at"))),
            notes=_blank_to_none(raw.get("notes")),
            provenance={k: Provenance(v) for k, v in (raw.get("provenance") or {}).items()},
        )


def _blank_to_none(value: str | None) -> str | None:
    return None if value is None or not value.strip() else value


def _number_or_none(value: int | float | None) -> float | None:
    return None if value is None else float(value)


def _date_or_none(value: str | None) -> date | None:
    return None if _blank_to_none(value) is None else date.fromisoformat(str(value))


def _unanswered(name: str, value: Any) -> bool:
    """``null`` is unanswered for any content field; blank text also is for text and dates."""
    if value is None:
        return name in _CONTENT
    return (
        name in _CONTENT and name not in _NUMBERS and isinstance(value, str) and not value.strip()
    )


def _extra_issues(raw: Mapping[str, Any]) -> list[Issue]:
    issues: list[Issue] = []
    notes = raw.get("notes")
    if notes is not None and not isinstance(notes, str):
        issues.append(Issue(IssueCode.INVALID_TYPE, _pointer("notes"), "must be a string or null"))
    provenance = raw.get("provenance")
    if provenance is None:
        return issues
    if not isinstance(provenance, Mapping):
        issues.append(Issue(IssueCode.INVALID_TYPE, _pointer("provenance"), "must be an object"))
        return issues
    allowed = ", ".join(p.value for p in Provenance)
    for key, value in provenance.items():
        where = _pointer("provenance", str(key))
        if key not in DRAFT_CONTENT_FIELDS:
            issues.append(Issue(IssueCode.UNKNOWN_FIELD, where, "not a draft content field"))
        elif value not in tuple(p.value for p in Provenance):
            issues.append(Issue(IssueCode.INVALID_ENUM, where, f"must be one of: {allowed}"))
    return issues


def validate_draft_goal(raw: Any) -> list[Issue]:
    """Check a document against the ``draft.v1`` contract (``schemas/goal.draft.v1.json``).

    Structural only: a draft may be incomplete or inconsistent, so missing fields, equal
    start/target and the like are not reported here. Pure and deterministic; an empty list means
    the document is a valid draft.
    """
    if not isinstance(raw, Mapping):
        return [Issue(IssueCode.NOT_AN_OBJECT, _pointer(), "a goal must be a JSON object")]
    issues: list[Issue] = []
    if raw.get("state") != GoalState.DRAFT.value:
        issues.append(Issue(IssueCode.STATE_MISMATCH, _pointer("state"), 'state must be "draft"'))
    for key in _NOT_IN_DRAFT:
        if key in raw:
            issues.append(
                Issue(IssueCode.UNKNOWN_FIELD, _pointer(key), "not part of the draft contract")
            )
    shared = {
        k: v
        for k, v in raw.items()
        if k not in _DRAFT_ONLY and k not in _NOT_IN_DRAFT and not _unanswered(k, v)
    }
    issues.extend(
        issue
        for issue in validate_formatted_goal(shared)
        if issue.code in _STRUCTURAL and issue.pointer != "/state"
    )
    return [*issues, *_extra_issues(raw)]


def parse_goal_file(raw: Any) -> Goal | DraftGoal:
    """Interpret one goal document by its ``state``.

    A document without ``state`` is a legacy file and is a formatted goal (ADR-0004). Raises
    :class:`ValidationFailedError` listing the problems when the document breaks its contract.
    """
    if isinstance(raw, Mapping) and raw.get("state") == GoalState.DRAFT.value:
        return DraftGoal.from_dict(raw)
    issues = validate_formatted_goal(raw)
    if issues:
        raise ValidationFailedError([f"{i.pointer or '/'}: {i.message}" for i in issues])
    return Goal.from_dict(raw)  # state is formatted, archived or absent: the enum check passed


def dump_goal_file(goal: Goal | DraftGoal) -> dict[str, Any]:
    """Serialise a goal to the document the file store writes."""
    return goal.to_dict()
