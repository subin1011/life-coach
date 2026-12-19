"""Metadata-only audit log of tool calls.

An :class:`AuditEvent` records *who* called *which tool* with *what outcome* and a request id, and
nothing else: never arguments, goal content, check-in notes or error messages. That is enforced
structurally, because the event has no field that could carry content. The outcome is ``ok`` or a
stable :class:`~lifecoach.errors.ErrorCode` value (``INTERNAL_ERROR`` for an unexpected failure).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Final, Protocol

from lifecoach.errors import CoachError

OUTCOME_OK: Final = "ok"
OUTCOME_INTERNAL_ERROR: Final = "INTERNAL_ERROR"

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuditEvent:
    """One tool call: caller, tool name, outcome and request id. Metadata only.

    ``request_id`` is generated per call (the JSON-RPC id is only unique within a session).
    """

    user_id: str
    tool: str
    outcome: str
    request_id: str


class AuditSink(Protocol):
    """Port: durably append one event."""

    def record(self, event: AuditEvent) -> None:
        """Store ``event`` (append-only)."""
        ...


class InMemoryAuditSink:
    """Keeps events in a list; for tests and single-user local runs."""

    def __init__(self) -> None:
        """Start empty."""
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        """Append ``event``."""
        self.events.append(event)


def outcome_of(error: BaseException | None) -> str:
    """``ok`` for no error, the stable error code for a :class:`CoachError`, else INTERNAL_ERROR."""
    if error is None:
        return OUTCOME_OK
    if isinstance(error, CoachError):
        return error.code.value
    return OUTCOME_INTERNAL_ERROR


def record_safely(sink: AuditSink, event: AuditEvent) -> None:
    """Record ``event`` without ever failing the caller's request.

    The audit trail must not become an outage: a sink failure is logged (tool and request id only,
    no content) and the call proceeds.
    """
    try:
        sink.record(event)
    except Exception:
        _log.exception("audit write failed (tool=%s request_id=%s)", event.tool, event.request_id)
