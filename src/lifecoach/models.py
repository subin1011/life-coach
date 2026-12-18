"""Core domain models. Pure data + (de)serialisation, no I/O."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any


class GoalStatus(str, Enum):
    """Lifecycle state of a goal."""

    ACTIVE = "active"
    DONE = "done"
    PAUSED = "paused"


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
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Goal:
        """Rebuild a goal from :meth:`to_dict` output."""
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
            status=GoalStatus(raw.get("status", "active")),
        )


@dataclass(frozen=True)
class CheckIn:
    """A dated measurement against a goal."""

    goal_id: str
    on: date
    value: float
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialise to JSON-safe primitives."""
        return {
            "goal_id": self.goal_id,
            "on": self.on.isoformat(),
            "value": self.value,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CheckIn:
        """Rebuild a check-in from :meth:`to_dict` output."""
        return cls(
            goal_id=raw["goal_id"],
            on=date.fromisoformat(raw["on"]),
            value=float(raw["value"]),
            note=raw.get("note", ""),
        )


@dataclass(frozen=True)
class Milestone:
    """An intermediate target on the way to a goal."""

    on: date
    value: float
