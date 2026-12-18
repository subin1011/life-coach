"""File-backed repository. Everything lives under the (git-ignored) data directory."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lifecoach.errors import NotFoundError
from lifecoach.models import CheckIn, Goal, GoalSource
from lifecoach.storage.base import Repository, check_version, next_version, validate_user_id

LOCAL_USER_ID = "local"


def utc_now() -> datetime:
    """Current time as an aware UTC datetime (the default repository clock)."""
    return datetime.now(timezone.utc)


class JsonFileRepository(Repository):
    """Stores ``<root>/users/<user_id>/{goals,checkins}.json``."""

    def __init__(
        self, root: Path, user_id: str = LOCAL_USER_ID, clock: Callable[[], datetime] = utc_now
    ) -> None:
        """Create the repository for one user under ``root``.

        ``clock`` stamps version tokens. Raises :class:`ValidationFailedError` when ``user_id``
        could escape its own folder.
        """
        validate_user_id(user_id)
        self._dir = root / "users" / user_id
        self._clock = clock

    def save_goal(self, goal: Goal) -> Goal:
        """Create or update a goal; see :meth:`Repository.save_goal` for the version contract.

        Single-user store: the read-compare-write is atomic per file replace but not locked
        across processes.
        """
        goals = {g.id: g for g in self.list_goals()}
        stored = goals.get(goal.id)
        previous = stored.updated_at if stored else None
        check_version(goal.id, exists=stored is not None, stored=previous, expected=goal.updated_at)
        saved = replace(
            goal, source=GoalSource.LOCAL, updated_at=next_version(previous, self._clock())
        )
        goals[goal.id] = saved
        self._write("goals.json", [g.to_dict() for g in goals.values()])
        return saved

    def list_goals(self) -> list[Goal]:
        """All goals in insertion order."""
        return [Goal.from_dict(raw) for raw in self._read("goals.json")]

    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in. Raises :class:`NotFoundError` when the goal does not exist."""
        if all(g.id != check_in.goal_id for g in self.list_goals()):
            raise NotFoundError(f"No goal with id '{check_in.goal_id}'")
        rows = self._read("checkins.json")
        rows.append(check_in.to_dict())
        self._write("checkins.json", rows)

    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        """Check-ins sorted by date, optionally filtered by goal."""
        items = [CheckIn.from_dict(raw) for raw in self._read("checkins.json")]
        if goal_id is not None:
            items = [c for c in items if c.goal_id == goal_id]
        return sorted(items, key=lambda c: c.on)

    def _read(self, name: str) -> list[dict[str, Any]]:
        path = self._dir / name
        if not path.exists():
            return []
        data: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def _write(self, name: str, rows: list[dict[str, Any]]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._dir / f"{name}.tmp"
        tmp.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        tmp.replace(self._dir / name)
