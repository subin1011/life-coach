"""Delivery outcomes and the channel adapter protocol."""

from __future__ import annotations

from enum import Enum
from typing import Protocol

from lifecoach.reminders import ReminderChannel
from lifecoach.storage.dispatch import Claim


class DeliveryOutcome(str, Enum):
    """What happened to one claimed occurrence."""

    SENT = "sent"
    NO_DESTINATION = "no_destination"  # the owner has no email / webhook endpoint set
    REJECTED = "rejected"  # the destination is unsafe or malformed; nothing was sent
    FAILED = "failed"  # the send was attempted and did not succeed


class ChannelAdapter(Protocol):
    """Sends one claim over one channel. Must not raise for ordinary failures; return an outcome."""

    channel: ReminderChannel

    def deliver(self, claim: Claim) -> DeliveryOutcome:
        """Deliver ``claim`` (at most once; the worker never retries)."""
