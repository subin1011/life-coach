"""Entry point of ``lifecoach deliver-reminders``."""

from __future__ import annotations

import signal
import sys
import threading

from lifecoach.db.session import make_engine, make_session_factory
from lifecoach.delivery.build import NothingToDeliverError, build_worker
from lifecoach.observability import configure_logging
from lifecoach.settings import Settings, get_settings
from lifecoach.storage import RlsNotEnforcedError


def deliver_reminders(once: bool, settings: Settings | None = None) -> int:
    """Run the worker against the configured database; returns a process exit code."""
    active = settings or get_settings()
    configure_logging(active.log_level)
    try:
        worker = build_worker(active, make_session_factory(make_engine(active)))
    except (NothingToDeliverError, RlsNotEnforcedError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    if once:
        report = worker.run_once()
        detail = ", ".join(f"{o.value}={n}" for o, n in sorted(report.outcomes.items()))
        print(f"Claimed {report.claimed} reminder(s)" + (f": {detail}." if detail else "."))
        return 1 if report.failed else 0
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        worker.run_forever(active.delivery_interval_seconds, stop)
    except KeyboardInterrupt:
        stop.set()
    return 0
