"""In-memory ReminderRepository with the real token semantics, for service and tool tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from lifecoach.errors import ConflictError, NotFoundError
from lifecoach.reminders import Reminder
from lifecoach.storage.reminders import ReminderRepository

EPOCH = datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc)


class MemoryReminders(ReminderRepository):
    def __init__(self, tz: str = "UTC") -> None:
        self.rows: dict[str, Reminder] = {}
        self.tz = tz
        self.ticks = 0
        self.hook = None  # called before every save, to simulate a racing writer

    def save_reminder(self, reminder: Reminder) -> Reminder:
        if self.hook:
            self.hook(self)
        stored = self.rows.get(reminder.id)
        if stored is None and reminder.updated_at is not None:
            raise NotFoundError("missing")
        if stored is not None and stored.updated_at != reminder.updated_at:
            raise ConflictError("stale")
        self.ticks += 1
        saved = replace(
            reminder,
            created_at=reminder.created_at or EPOCH,
            updated_at=EPOCH + timedelta(microseconds=self.ticks),
        )
        self.rows[saved.id] = saved
        return saved

    def get_reminder(self, reminder_id: str) -> Reminder | None:
        return self.rows.get(reminder_id)

    def list_reminders(self, goal_id: str | None = None) -> list[Reminder]:
        found = [r for r in self.rows.values() if goal_id in (None, r.goal_id)]
        return sorted(found, key=lambda r: r.updated_at, reverse=True)  # type: ignore[arg-type,return-value]

    def delete_reminder(self, reminder_id: str) -> None:
        if self.rows.pop(reminder_id, None) is None:
            raise NotFoundError("missing")

    def list_due(self, now: datetime, limit: int = 50) -> list[Reminder]:
        due = [r for r in self.rows.values() if r.enabled and r.next_due_at <= now]  # type: ignore[operator]
        return sorted(due, key=lambda r: r.next_due_at)[:limit]  # type: ignore[arg-type,return-value]

    def user_timezone(self) -> str:
        return self.tz
