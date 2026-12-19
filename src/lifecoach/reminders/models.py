"""Reminder domain model. Content-free by design (ADR D6): no goal text is ever held here."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from uuid import uuid4

from lifecoach.errors import ValidationFailedError
from lifecoach.reminders.cadence import Cadence

DEFAULT_MESSAGE = "Your check-in is due."
MAX_MESSAGE_LENGTH = 280
_FORBIDDEN = frozenset({"Cc", "Cs", "Co", "Cn", "Zl", "Zp"})  # Cf (joiners) stays allowed


class ReminderChannel(str, Enum):
    """How a due reminder reaches the person (matches ``reminders_channel_chk``)."""

    EMAIL = "email"
    WEBHOOK = "webhook"
    ICS = "ics"
    PULL = "pull"


def new_reminder_id() -> str:
    """A fresh reminder id (UUID, the table's key type)."""
    return str(uuid4())


def validate_message(message: str) -> str:
    """Return ``message`` if it is a short, plain one-line text, else raise."""
    problems: list[str] = []
    if not message.strip():
        problems.append("message_template must not be empty.")
    if len(message) > MAX_MESSAGE_LENGTH:
        problems.append(f"message_template must be at most {MAX_MESSAGE_LENGTH} characters.")
    if any(unicodedata.category(char) in _FORBIDDEN for char in message):
        problems.append("message_template must not contain control characters.")
    if problems:
        raise ValidationFailedError(problems)
    return message


@dataclass(frozen=True)
class Reminder:
    """One reminder of one user, optionally tied to a goal by id only.

    ``updated_at`` is the optimistic-concurrency token (``None`` until first saved). Invariant: an
    enabled reminder always has ``next_due_at``; the lifecycle functions maintain it.
    """

    id: str
    channel: ReminderChannel
    cadence: Cadence
    goal_id: str | None = None
    message_template: str = DEFAULT_MESSAGE
    enabled: bool = True
    snooze_until: datetime | None = None
    next_due_at: datetime | None = None
    last_sent_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        """Enforce the message rules and the enabled-implies-due invariant."""
        validate_message(self.message_template)
        if self.enabled and self.next_due_at is None:
            raise ValidationFailedError(["An enabled reminder needs next_due_at."])
        for stamp in (self.snooze_until, self.next_due_at, self.last_sent_at):
            if stamp is not None and stamp.utcoffset() is None:
                raise ValidationFailedError(["Reminder times must include a timezone."])
