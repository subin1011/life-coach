"""Port for the push delivery worker: the one place that may look across users."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime

from lifecoach.reminders import ReminderChannel


@dataclass(frozen=True)
class Claim:
    """One reminder occurrence this worker now owns exclusively and must deliver or drop.

    Content-free: the template text, a goal *id*, times, and the destination of the owner.
    ``repr`` hides the destination so a stray log line cannot leak it.
    """

    reminder_id: str
    user_id: str
    channel: ReminderChannel
    message: str
    due_at: datetime
    claimed_at: datetime
    goal_id: str | None = None
    email: str | None = field(default=None, repr=False)
    webhook_url: str | None = field(default=None, repr=False)


class DispatchRepository(ABC):
    """Cross-tenant claiming of due push reminders (no read or write of anything else)."""

    @abstractmethod
    def claim_due(self, channels: Collection[ReminderChannel], limit: int) -> list[Claim]:
        """Atomically claim up to ``limit`` due reminders on ``channels``, earliest first.

        Claiming advances each reminder to its next occurrence (missed ones are skipped, never
        replayed) and commits before returning, so concurrent callers receive disjoint claims and
        a claimed occurrence is delivered at most once. A row whose stored cadence is unreadable
        is disabled (and logged by id) instead of being claimed, so it cannot block the queue.
        """
