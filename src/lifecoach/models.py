"""Core domain models. Pure data + (de)serialisation, no I/O."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any, TypeVar

_E = TypeVar("_E", bound=Enum)


class GoalStatus(str, Enum):
    """Lifecycle state of a goal."""

    ACTIVE = "active"
    DONE = "done"
    PAUSED = "paused"


class GoalSource(str, Enum):
    """The store a goal lives in: exactly one (docs/adr/0004-multi-store-model.md)."""

    CLOUD = "cloud"
    LOCAL = "local"


class GoalState(str, Enum):
    """How far a goal has been through the formatter."""

    DRAFT = "draft"
    FORMATTED = "formatted"
    ARCHIVED = "archived"


class ReviewCadence(str, Enum):
    """How often a formatted goal is reviewed (part of the formatted-goal contract)."""

    WEEKLY = "weekly"
    BIWEEKLY = "biweekly"
    MONTHLY = "monthly"


GOAL_SCHEMA_VERSION = 1


class ModelValidationError(ValueError):
    """Raised when serialised model data holds an invalid value.

    Distinct from ``errors.ValidationFailedError``, which reports SMART-quality issues.
    """

    def __init__(self, field: str, message: str) -> None:
        """Record the offending field name alongside the message."""
        super().__init__(f"{field}: {message}")
        self.field = field


def _enum(kind: type[_E], field: str, value: Any) -> _E:
    try:
        return kind(value)
    except ValueError:
        allowed = ", ".join(member.value for member in kind)
        raise ModelValidationError(field, f"{value!r} is not one of: {allowed}") from None


def _schema_version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ModelValidationError("schema_version", f"{value!r} is not an integer")
    if not 1 <= value <= GOAL_SCHEMA_VERSION:
        raise ModelValidationError(
            "schema_version", f"{value} is unsupported (supported: 1..{GOAL_SCHEMA_VERSION})"
        )
    return value


def _optional_text(field: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ModelValidationError(field, f"{value!r} must be a non-empty string or null")
    return value


def _aware(field: str, value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        raise ModelValidationError(field, "must include a UTC offset")
    return value


def _timestamp(field: str, value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ModelValidationError(field, f"{value!r} is not an ISO-8601 timestamp") from None
    return _aware(field, parsed)


def _member(kind: type[Enum], field: str, value: Any) -> None:
    if not isinstance(value, kind):
        raise ModelValidationError(field, f"{value!r} is not a {kind.__name__}")


class Pace(str, Enum):
    """How actual progress compares with the linear plan."""

    AHEAD = "ahead"
    ON_TRACK = "on_track"
    BEHIND = "behind"


@dataclass(frozen=True)
class Domain:
    """A life area (career, fitness, finance, ...) defined by configuration."""

    key: str
    name: str
    description: str
    metrics: tuple[str, ...] = ()
    review_prompts: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Domain:
        """Build a domain from its JSON-config dict."""
        return cls(
            key=raw["key"],
            name=raw["name"],
            description=raw.get("description", ""),
            metrics=tuple(raw.get("metrics", ())),
            review_prompts=tuple(raw.get("review_prompts", ())),
        )


@dataclass(frozen=True)
class Goal:
    """A SMART goal: measurable from start to target, bounded by dates."""

    id: str
    domain: str
    title: str
    unit: str
    start_value: float
    target_value: float
    start_date: date
    deadline: date
    why: str = ""
    status: GoalStatus = GoalStatus.ACTIVE
    source: GoalSource = GoalSource.LOCAL
    state: GoalState = GoalState.FORMATTED
    schema_version: int = GOAL_SCHEMA_VERSION
    origin_id: str | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        """Reject invalid enum, provenance, version and timestamp values at construction."""
        _member(GoalStatus, "status", self.status)
        _member(GoalSource, "source", self.source)
        _member(GoalState, "state", self.state)
        _aware("updated_at", self.updated_at)
        _schema_version(self.schema_version)
        _optional_text("origin_id", self.origin_id)

    def to_dict(self) -> dict[str, Any]:
        """Serialise to JSON-safe primitives."""
        return {
            "id": self.id,
            "domain": self.domain,
            "title": self.title,
            "unit": self.unit,
            "start_value": self.start_value,
            "target_value": self.target_value,
            "start_date": self.start_date.isoformat(),
            "deadline": self.deadline.isoformat(),
            "why": self.why,
            "status": self.status.value,
            "source": self.source.value,
            "state": self.state.value,
            "schema_version": self.schema_version,
            "origin_id": self.origin_id,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Goal:
        """Rebuild a goal from :meth:`to_dict` output.

        Payloads written before the provenance fields existed load as ``source=local``,
        ``state=formatted``, ``schema_version=1``. Raises :class:`ModelValidationError`
        for invalid enum, version, provenance or timestamp values.
        """
        return cls(
            id=raw["id"],
            domain=raw["domain"],
            title=raw["title"],
            unit=raw["unit"],
            start_value=float(raw["start_value"]),
            target_value=float(raw["target_value"]),
            start_date=date.fromisoformat(raw["start_date"]),
            deadline=date.fromisoformat(raw["deadline"]),
            why=raw.get("why", ""),
            status=_enum(GoalStatus, "status", raw.get("status", "active")),
            source=_enum(GoalSource, "source", raw.get("source", "local")),
            state=_enum(GoalState, "state", raw.get("state", "formatted")),
            schema_version=_schema_version(raw.get("schema_version", 1)),
            origin_id=_optional_text("origin_id", raw.get("origin_id")),
            updated_at=_timestamp("updated_at", raw.get("updated_at")),
        )


@dataclass(frozen=True)
class CheckIn:
    """A dated measurement against a goal."""

    goal_id: str
    on: date
    value: float
    note: str = ""
    idempotency_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise to JSON-safe primitives (the key is written only when there is one)."""
        raw: dict[str, Any] = {
            "goal_id": self.goal_id,
            "on": self.on.isoformat(),
            "value": self.value,
            "note": self.note,
        }
        if self.idempotency_key is not None:
            raw["idempotency_key"] = self.idempotency_key
        return raw

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CheckIn:
        """Rebuild a check-in from :meth:`to_dict` output."""
        return cls(
            goal_id=raw["goal_id"],
            on=date.fromisoformat(raw["on"]),
            value=float(raw["value"]),
            note=raw.get("note", ""),
            idempotency_key=raw.get("idempotency_key"),
        )


@dataclass(frozen=True)
class Milestone:
    """An intermediate target on the way to a goal."""

    on: date
    value: float
