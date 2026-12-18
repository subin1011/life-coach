"""File-backed repository. Everything lives under the (git-ignored) data directory."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from lifecoach.errors import ValidationFailedError
from lifecoach.models import CheckIn, Goal
from lifecoach.storage.base import Repository

LOCAL_USER_ID = "local"
_SAFE_USER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


class JsonFileRepository(Repository):
    """Stores ``<root>/users/<user_id>/{goals,checkins}.json``."""

    def __init__(self, root: Path, user_id: str = LOCAL_USER_ID) -> None:
        """Create the repository for one user under ``root``.

        Raises :class:`ValidationFailedError` when ``user_id`` could escape its own folder.
        """
        if not _SAFE_USER_ID.fullmatch(user_id):
            raise ValidationFailedError(["user_id must be 1-128 letters, digits, '_' or '-'."])
        self._dir = root / "users" / user_id

    def save_goal(self, goal: Goal) -> None:
        """Insert or replace a goal by id."""
        goals = {g.id: g for g in self.list_goals()}
        goals[goal.id] = goal
        self._write("goals.json", [g.to_dict() for g in goals.values()])

    def list_goals(self) -> list[Goal]:
        """All goals in insertion order."""
        return [Goal.from_dict(raw) for raw in self._read("goals.json")]

    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in."""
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
