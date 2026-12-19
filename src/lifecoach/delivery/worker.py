"""The delivery loop: claim due reminders, then send each one through its channel adapter."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from lifecoach.delivery.outcome import ChannelAdapter, DeliveryOutcome
from lifecoach.reminders import ReminderChannel
from lifecoach.storage.dispatch import DispatchRepository

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryReport:
    """Counts for one pass."""

    claimed: int = 0
    outcomes: dict[DeliveryOutcome, int] = field(default_factory=dict)

    @property
    def failed(self) -> int:
        """Claims that were attempted or rejected without a successful send."""
        return self.count(DeliveryOutcome.FAILED) + self.count(DeliveryOutcome.REJECTED)

    def count(self, outcome: DeliveryOutcome) -> int:
        """How many claims ended with ``outcome``."""
        return self.outcomes.get(outcome, 0)


class DeliveryWorker:
    """Claims first (committed), sends second: a double dispatch can never double-send.

    A send failure or a crash after the claim loses that one occurrence; there is no retry, by
    design (anti-spam, and a downed worker must not replay a backlog).
    """

    def __init__(
        self,
        repository: DispatchRepository,
        adapters: Iterable[ChannelAdapter],
        batch_size: int = 50,
    ) -> None:
        """Serve the channels of ``adapters``; channels without one are never claimed."""
        self._repository = repository
        self._adapters: dict[ReminderChannel, ChannelAdapter] = {a.channel: a for a in adapters}
        self._batch_size = batch_size

    def run_once(self, stop: threading.Event | None = None) -> DeliveryReport:
        """Claim up to one batch and deliver it; ``stop`` is checked between claims."""
        claims = self._repository.claim_due(list(self._adapters), self._batch_size)
        outcomes: Counter[DeliveryOutcome] = Counter()
        for claim in claims:
            if stop is not None and stop.is_set():
                _LOG.warning(
                    "Stopping mid-batch; reminder %s was claimed but not sent.", claim.reminder_id
                )
                outcomes[DeliveryOutcome.FAILED] += 1
                continue
            try:
                outcome = self._adapters[claim.channel].deliver(claim)
            except Exception:  # noqa: BLE001 - one bad adapter call must not stop the batch
                _LOG.exception("Adapter crashed on reminder %s.", claim.reminder_id)
                outcome = DeliveryOutcome.FAILED
            outcomes[outcome] += 1
            _LOG.info("Reminder %s: %s.", claim.reminder_id, outcome.value)
        return DeliveryReport(len(claims), dict(outcomes))

    def run_forever(self, interval: float, stop: threading.Event) -> None:
        """Poll until ``stop`` is set; a pass that raises is logged and the loop carries on."""
        while not stop.is_set():
            try:
                report = self.run_once(stop)
            except Exception:  # noqa: BLE001 - keep serving through a database blip
                _LOG.exception("Delivery pass failed.")
                report = DeliveryReport()
            # A full batch means more may be waiting: go again without sleeping.
            if report.claimed < self._batch_size:
                stop.wait(interval)
